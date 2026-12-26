from __future__ import annotations

import os
from collections import OrderedDict
from contextvars import ContextVar
from pathlib import Path
from threading import Lock
from typing import Callable, Hashable, Iterable

import numpy as np
import torch


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


KG_HF_OFFLINE = _env_bool("KG_HF_OFFLINE", True)
if KG_HF_OFFLINE:
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    os.environ.setdefault("HF_DATASETS_OFFLINE", "1")

from kg_tool.models import Graph, Node
from kg_tool.progress import report_work, stage_listener
from kg_tool.text_runtime import prepare_text_transformers


PROJECT_ROOT = Path(__file__).resolve().parents[1]
LOCAL_MODEL_ROOT = PROJECT_ROOT / "models"
HF_CACHE_ROOT = Path.home() / ".cache" / "huggingface" / "hub"
DEFAULT_BERT_MODEL_NAME = "bert-base-chinese"
DEFAULT_SENTENCE_MODEL_NAME = DEFAULT_BERT_MODEL_NAME
IGNORED_TEXT_ATTRIBUTE_KEYS = {"id"}
_ENCODER_CACHE_LOCK = Lock()
_BERT_ENCODER_CACHE: dict[tuple[str, str, int], "BertTextEncoder"] = {}
_SENTENCE_ENCODER_CACHE: dict[tuple[str, str], "SentenceBertEncoder"] = {}


def resolve_default_sentence_model_name() -> str:
    configured = os.environ.get("KG_SENTENCE_MODEL") or os.environ.get("SENTENCE_MODEL_NAME")
    return configured.strip() if configured and configured.strip() else DEFAULT_SENTENCE_MODEL_NAME


def normalize_embeddings(matrix: np.ndarray) -> np.ndarray:
    matrix = np.asarray(matrix, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0.0] = 1.0
    return matrix / norms


def _embedding_cache_limit() -> int:
    raw = os.environ.get("KG_BERT_EMBEDDING_CACHE_SIZE", "20000").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 20000


class _EmbeddingCache:
    """Bounded per-encoder cache. Text includes attributes and neighborhood context."""

    def __init__(self):
        self.values: OrderedDict[Hashable, np.ndarray] = OrderedDict()
        self.lock = Lock()

    def encode(self, texts: list, compute: Callable[[list], np.ndarray]) -> np.ndarray:
        limit = _embedding_cache_limit()
        unique = dict.fromkeys(texts)
        found = {}
        if limit:
            with self.lock:
                for text in unique:
                    if text in self.values:
                        found[text] = self.values[text]
                        self.values.move_to_end(text)
        missing = [text for text in unique if text not in found]
        if missing:
            vectors = compute(missing)
            for text, vector in zip(missing, vectors, strict=True):
                # Do not retain an entire inference batch via one cached row.
                found[text] = vector.copy()
            if limit:
                with self.lock:
                    for text in missing:
                        self.values[text] = found[text]
                    while len(self.values) > limit:
                        self.values.popitem(last=False)
        return np.stack([found[text] for text in texts])


def _model_cache_dir(model_name: str) -> Path:
    normalized = model_name.replace("/", "--")
    return HF_CACHE_ROOT / f"models--{normalized}"


def _project_model_candidates(model_name: str) -> list[Path]:
    normalized = model_name.replace("/", "--")
    return [
        LOCAL_MODEL_ROOT / model_name,
        LOCAL_MODEL_ROOT / normalized,
    ]


def resolve_local_model_path(model_name: str) -> str | None:
    candidate = Path(model_name)
    if candidate.exists():
        return str(candidate)
    for project_candidate in _project_model_candidates(model_name):
        if project_candidate.exists():
            return str(project_candidate)
    snapshot_root = _model_cache_dir(model_name) / "snapshots"
    if not snapshot_root.exists():
        return None
    snapshots = sorted(path for path in snapshot_root.iterdir() if path.is_dir())
    if not snapshots:
        return None
    return str(snapshots[-1])


def _neighbor_contexts(graph: Graph, max_neighbors: int = 8) -> dict[str, list[str]]:
    contexts = {node_id: [] for node_id in graph.nodes}
    for edge in graph.edges:
        if edge.source in graph.nodes and edge.target in graph.nodes:
            target = graph.nodes[edge.target]
            source_items = contexts[edge.source]
            if len(source_items) < max_neighbors:
                source_items.append(f"{edge.type}->{target.type}:{target.name}")

            source = graph.nodes[edge.source]
            target_items = contexts[edge.target]
            if len(target_items) < max_neighbors:
                target_items.append(f"{edge.type}<-{source.type}:{source.name}")
    return contexts


def compose_node_text(node: Node, neighbor_parts: list[str] | None = None) -> str:
    alias_text = "；".join(node.aliases[:6])
    attr_parts = []
    for key, value in node.attributes.items():
        if key.startswith("_") or key in IGNORED_TEXT_ATTRIBUTE_KEYS:
            continue
        attr_parts.append(f"{key}:{value}")
    pieces = [
        f"名称:{node.name}",
        f"类型:{node.type}",
    ]
    if alias_text:
        pieces.append(f"别名:{alias_text}")
    if node.description:
        pieces.append(f"描述:{node.description}")
    if attr_parts:
        pieces.append("属性:" + "；".join(attr_parts))
    if neighbor_parts:
        pieces.append("邻域:" + "；".join(neighbor_parts))
    return "。".join(pieces)


def build_node_texts(graph: Graph, node_order: Iterable[str] | None = None, max_neighbors: int = 8) -> tuple[list[str], list[str]]:
    ordered_ids = list(node_order or graph.nodes.keys())
    contexts = _neighbor_contexts(graph, max_neighbors=max_neighbors)
    texts = [compose_node_text(graph.nodes[node_id], contexts.get(node_id, [])) for node_id in ordered_ids]
    return ordered_ids, texts


def _resolve_device(device: str | None = None) -> str:
    if device:
        return device
    return "cuda" if torch.cuda.is_available() else "cpu"


def _mean_pool(last_hidden_state: torch.Tensor, attention_mask: torch.Tensor) -> torch.Tensor:
    mask = attention_mask.unsqueeze(-1).expand(last_hidden_state.size()).float()
    masked = last_hidden_state * mask
    summed = masked.sum(dim=1)
    counts = torch.clamp(mask.sum(dim=1), min=1e-9)
    return summed / counts


def _load_auto_model(model_source: str, local_only: bool, device: str) -> torch.nn.Module:
    from transformers import AutoModel

    load_kwargs: dict[str, object] = {"local_files_only": local_only}
    try:
        load_kwargs["low_cpu_mem_usage"] = True
        if device == "cuda":
            load_kwargs["dtype"] = torch.float16
        model = AutoModel.from_pretrained(model_source, **load_kwargs)
    except TypeError:
        load_kwargs.pop("low_cpu_mem_usage", None)
        load_kwargs.pop("dtype", None)
        model = AutoModel.from_pretrained(model_source, **load_kwargs)
    return model.to(device)


class BertTextEncoder:
    def __init__(
        self,
        model_name: str = DEFAULT_BERT_MODEL_NAME,
        device: str | None = None,
        max_length: int = 128,
    ) -> None:
        self.model_name = model_name
        self.device = _resolve_device(device)
        self.max_length = max_length
        self.cache = _EmbeddingCache()
        model_source = resolve_local_model_path(model_name) or model_name
        local_only = KG_HF_OFFLINE or model_source != model_name
        try:
            prepare_text_transformers()
            from transformers import AutoTokenizer

            self.tokenizer = AutoTokenizer.from_pretrained(model_source, local_files_only=local_only)
            self.model = _load_auto_model(model_source, local_only=local_only, device=self.device)
            self.model.eval()
        except Exception as exc:
            raise RuntimeError(
                f"无法加载 BERT 模型 {model_name}。请确认模型名可用，或先在联网环境下完成下载。"
            ) from exc

    @torch.inference_mode()
    def encode(self, texts: list[str], batch_size: int = 16) -> np.ndarray:
        hidden_size = int(self.model.config.hidden_size)
        if not texts:
            return np.zeros((0, hidden_size), dtype=np.float32)

        # Preserve original batch shapes: padding changes can perturb floating
        # point scores enough to reorder ties in the nearest-neighbor search.
        groups: dict[tuple[int, int], list[int]] = {}
        inputs = []
        for start in range(0, len(texts), batch_size):
            tokens = self.tokenizer(
                texts[start:start + batch_size], padding=True, truncation=True,
                max_length=self.max_length, return_tensors="pt",
            )
            size, width = tokens["input_ids"].shape
            groups.setdefault((size, width), []).extend(range(start, start + size))
            inputs.extend({field: values[i] for field, values in tokens.items()} for i in range(size))

        result = np.empty((len(texts), hidden_size), dtype=np.float32)
        processed = 0
        report_work(0, len(texts), '个节点')
        for (size, _), indices in groups.items():
            # Truncated texts with identical model inputs share one forward pass.
            keys = [(size, *(tensor.numpy().tobytes() for tensor in inputs[i].values())) for i in indices]
            representatives = dict(zip(keys, indices))

            def compute(pending):
                output = []
                for offset in range(0, len(pending), size):
                    rows = [inputs[representatives[key]] for key in pending[offset:offset + size]]
                    count = len(rows)
                    rows.extend([rows[-1]] * (size - count))
                    batch = {
                        field: torch.stack([row[field] for row in rows]).to(self.device)
                        for field in rows[0]
                    }
                    encoded = self.model(**batch)
                    pooled = _mean_pool(encoded.last_hidden_state, batch["attention_mask"])
                    output.append(normalize_embeddings(pooled[:count].cpu().numpy().astype(np.float32)))
                    if offset + count < len(pending):
                        report_work(processed + offset + count, len(texts), '个节点')
                return np.concatenate(output)

            result[indices] = self.cache.encode(keys, compute)
            processed += len(indices)
            report_work(processed, len(texts), '个节点')
        return result


def get_bert_text_encoder(
    model_name: str = DEFAULT_BERT_MODEL_NAME,
    device: str | None = None,
    max_length: int = 128,
) -> BertTextEncoder:
    key = (model_name, device or "", max_length)
    with _ENCODER_CACHE_LOCK:
        encoder = _BERT_ENCODER_CACHE.get(key)
        if encoder is None:
            encoder = BertTextEncoder(model_name=model_name, device=device, max_length=max_length)
            _BERT_ENCODER_CACHE[key] = encoder
        return encoder


_index_batch = ContextVar('index_batch', default=None)


def _count_index_batch(module, args, output):
    # SentenceTransformer sorts and pads inputs internally. Observe completed
    # batches without changing inference order, padding or the resulting vectors.
    count = _index_batch.get()
    if count is not None and isinstance(output, dict) and 'sentence_embedding' in output:
        count(len(output['sentence_embedding']))


class SentenceBertEncoder:
    def __init__(
        self,
        model_name: str | None = None,
        device: str | None = None,
    ) -> None:
        self.model_name = model_name or resolve_default_sentence_model_name()
        self.cache = _EmbeddingCache()
        model_name = self.model_name
        self.device = _resolve_device(device)
        model_source = resolve_local_model_path(self.model_name) or self.model_name
        local_only = KG_HF_OFFLINE or model_source != self.model_name
        try:
            prepare_text_transformers()
            from sentence_transformers import SentenceTransformer

            self.model = SentenceTransformer(model_source, device=self.device, local_files_only=local_only)
            self.model[-1].register_forward_hook(_count_index_batch)
        except Exception as exc:
            raise RuntimeError(
                f"无法加载 Sentence-BERT 模型 {model_name}。请确认模型名可用，或先在联网环境下完成下载。"
            ) from exc

    def encode(self, texts: list[str], batch_size: int = 32) -> np.ndarray:
        if not texts:
            embedding_dim = int(self.model.get_sentence_embedding_dimension())
            return np.zeros((0, embedding_dim), dtype=np.float32)
        def encode_missing(pending: list[str]) -> np.ndarray:
            done = 0

            def count(size):
                nonlocal done
                done += size
                report_work(done, len(pending), '段文本')

            token = _index_batch.set(count if stage_listener.get() else None)
            try:
                report_work(0, len(pending), '段文本')
                embeddings = self.model.encode(
                    pending,
                    batch_size=batch_size,
                    convert_to_numpy=True,
                    normalize_embeddings=True,
                    show_progress_bar=False,
                )
            finally:
                _index_batch.reset(token)
            return np.asarray(embeddings, dtype=np.float32)

        return self.cache.encode(texts, encode_missing)



def get_sentence_bert_encoder(
    model_name: str | None = None,
    device: str | None = None,
) -> SentenceBertEncoder:
    resolved_name = model_name or resolve_default_sentence_model_name()
    key = (resolved_name, device or "")
    with _ENCODER_CACHE_LOCK:
        encoder = _SENTENCE_ENCODER_CACHE.get(key)
        if encoder is None:
            encoder = SentenceBertEncoder(model_name=resolved_name, device=device)
            _SENTENCE_ENCODER_CACHE[key] = encoder
        return encoder
