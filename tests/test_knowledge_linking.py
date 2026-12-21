import io
import json
import os
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import torch
from flask import Flask, g

from backend import fknow_routes, image_extract_service as images
from backend.kg_pipeline_service import normalize_extraction_result_to_triple_payload
from kg_tool import ml_linking, pipeline
from kg_tool.graphsage import _pair_scores
from kg_tool.ml_text import BertTextEncoder, _EmbeddingCache
from kg_tool.models import Edge, Graph, Node
from kg_tool.neo4j_writeback import _write_similar_edges
from kg_tool.progress import report_stage, stage_listener
from kg_tool.triple_ingest import parse_triple_payload


class ExtractionLinkingTest(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        fknow_routes.register_fknow_routes(app)
        self.client = app.test_client()
        self.build = self.enterContext(patch.object(
            fknow_routes, 'build_kg_from_extraction_result_safe', return_value={'status': 'ok'}))

    def test_automatic_build_and_followup_build_respect_the_same_choice(self):
        for source in ('document', 'image'):
            for automatic in (True, False):
                for enabled in (False, True):
                    with (self.subTest(source=source, automatic=automatic, enabled=enabled),
                          patch.dict(os.environ, KG_AUTO_BUILD=str(automatic)),
                          patch.object(fknow_routes, f'get_{source}_extraction_result', return_value={'sourceType': source})):
                        self.build.reset_mock()
                        result = self.client.post('/api/extract', data={
                            'sourceType': source, 'linkKnowledge': str(enabled).lower(),
                            'file': (io.BytesIO(b'data'), 'test.file'),
                        }).json
                        self.assertIs(result['linkKnowledge'], enabled)
                        if not automatic:
                            self.build.assert_not_called()
                            self.client.post('/api/kg/build', json={'extractionResult': result})
                        self.build.assert_called_once()
                        self.assertIs(self.build.call_args.kwargs['link_knowledge'], enabled)

    def test_build_request_overrides_previous_choice(self):
        self.client.post('/api/kg/build', json={'linkKnowledge': False, 'extractionResult': {'linkKnowledge': True}})
        self.assertIs(self.build.call_args.kwargs['link_knowledge'], False)

    def test_live_stage_arrives_before_build_finishes_and_keeps_request_graph(self):
        release = Event()

        @self.client.application.before_request
        def select_graph():
            g.knowledge_graph_database = 'current-graph'

        def build(result, **kwargs):
            report_stage('ingest')
            if not release.wait(5):
                raise TimeoutError('stages were buffered')
            return {'status': 'ok', 'database': g.knowledge_graph_database}

        self.build.side_effect = build
        with (patch.dict(os.environ, KG_AUTO_BUILD='true'),
              patch.object(fknow_routes, 'get_document_extraction_result', return_value={'fileName': '测试.txt'})):
            response = self.client.post('/api/extract', headers={'Accept': 'application/x-ndjson'},
                                        data={'sourceType': 'document', 'file': (io.BytesIO(b'text'), '测试.txt')},
                                        buffered=False)
            events = (json.loads(chunk) for chunk in response.response if chunk.strip())
            try:
                self.assertEqual(next(events), {'stage': 'document'})
                self.assertEqual(next(events), {'stage': 'ingest'})
                self.assertIsNone(stage_listener.get())
            finally:
                release.set()
            self.assertEqual(next(events)['result']['kgBuild']['database'], 'current-graph')
            self.assertEqual(list(events), [])
            response.close()

    def test_followup_build_can_stream_validation_errors(self):
        response = self.client.post('/api/kg/build', headers={'Accept': 'application/x-ndjson'},
                                    json={'linkKnowledge': 'invalid'})
        data = json.loads(response.data)
        self.assertEqual(data['status'], 400)
        self.assertIn('linkKnowledge', data['result']['error'])
        self.build.assert_not_called()

    def test_image_only_uses_identified_parts_and_structured_requirements(self):
        for raw, expected in [
            ({'technicalRequirements': ['防潮']}, (0, 0)),
            ({'partName': '插头', 'ocrText': '图纸页眉'}, (1, 0)),
            ({'partName': '插头', 'technicalRequirements': ['防潮', '防潮']}, (2, 1)),
        ]:
            summary = images._normalize_image_summary('测试图纸.png', raw)
            result = {'sourceType': 'image', **images._image_graph_payload(summary)}
            parsed = parse_triple_payload(normalize_extraction_result_to_triple_payload(result))
            self.assertEqual((len(parsed.entities), len(parsed.triples)), expected)


class LinkPerformanceTest(unittest.TestCase):
    def test_pair_scores_preserve_repeated_node_gradients(self):
        embeddings = torch.tensor([[1., 2.], [3., 4.], [5., 6.]], requires_grad=True)
        src = torch.tensor([0, 0, 1, 2])
        dst = torch.tensor([1, 2, 0, 0])
        scores = _pair_scores(embeddings, src, dst)
        torch.testing.assert_close(scores, torch.tensor([11., 17., 11., 17.]))
        scores.sum().backward()
        torch.testing.assert_close(embeddings.grad, torch.tensor([[16., 20.], [2., 4.], [2., 4.]]))

    def test_bert_dedup_preserves_padding_and_row_order(self):
        encoder = BertTextEncoder.__new__(BertTextEncoder)
        encoder.device = 'cpu'
        encoder.max_length = 3
        encoder.cache = _EmbeddingCache()

        def tokenize(texts, **kwargs):
            ids = [list(map(int, text[:encoder.max_length])) for text in texts]
            width = max(map(len, ids))
            values = torch.tensor([row + [0] * (width - len(row)) for row in ids])
            return {'input_ids': values, 'attention_mask': (values > 0).long()}

        def forward(input_ids, attention_mask):
            # The second coordinate depends on padding, so a shape-changing
            # optimization would silently alter this test's vectors.
            width = torch.full_like(input_ids, input_ids.shape[1])
            return SimpleNamespace(last_hidden_state=torch.stack([input_ids, width], dim=-1).float())

        encoder.tokenizer = tokenize
        encoder.model = Mock(side_effect=forward)
        encoder.model.config.hidden_size = 2
        texts = ['1', '2227', '1', '2228', '1', '3']
        result = encoder.encode(texts, batch_size=2)
        expected = np.array([[1, 3], [2, 3], [1, 3], [2, 3], [1, 1], [3, 1]], dtype=np.float32)
        np.testing.assert_allclose(result, expected / np.linalg.norm(expected, axis=1, keepdims=True))
        np.testing.assert_array_equal(encoder.encode(texts, batch_size=2), result)
        self.assertEqual(encoder.model.call_count, 2)

    def test_same_text_encoded_once_and_changed_context_recomputed(self):
        cache = _EmbeddingCache()
        encode = Mock(side_effect=lambda texts: np.array([[len(t)] for t in texts]))
        with patch.dict(os.environ, KG_BERT_EMBEDDING_CACHE_SIZE='2'):
            result = cache.encode(['A', 'BC', 'A'], encode)
            encode.assert_called_once_with(['A', 'BC'])
            self.assertEqual(result.tolist(), [[1], [2], [1]])
            cache.encode(['A', 'A 新邻居'], encode)
            encode.assert_called_with(['A 新邻居'])
            self.assertEqual(len(cache.values), 2)

    def test_batched_neighbors_match_independent_search_and_respect_focus(self):
        nodes = [Node(str(i), str(i), kind) for i, kind in enumerate(
            ['单机', '单机', '零部组件', '系统', '单机级故障模式', '组件级故障模式', '发生阶段'])]
        graph = Graph(nodes={n.id: n for n in nodes})
        cache = ml_linking._build_feature_cache(graph, list(graph.nodes))
        vectors = np.random.default_rng(15).normal(size=(len(nodes), 8)).astype(np.float32)
        config = ml_linking.MLLinkConfig(recall_semantic_top_k=3, relation_candidate_top_k=2)
        result = ml_linking._semantic_candidates(graph, vectors, cache, config, {'0', '1', '4', '6'})
        self.assertEqual(set(result), {'0', '1', '4'})
        for key, candidate in result.items():
            group = {'0', '1', '2', '3'} if key != '4' else {'4', '5'}
            expected = sorted(group - {key}, key=lambda k: vectors[int(key)] @ vectors[int(k)], reverse=True)
            self.assertEqual(candidate.recall, expected[:3])
            self.assertEqual(candidate.relation, expected[:2])

    def test_link_writeback_batches_and_preserves_before_images(self):
        def run(query, rows):
            return [{'idx': row['idx'], 'before_id': 'old' if row['idx'] == 0 else None,
                     'before_props': {'score': 1}, 'after_id': str(row['idx']), 'after_props': row['properties']}
                    for row in rows]

        tx = Mock()
        tx.run.side_effect = run
        edges = [Edge('left', str(i), '相似') for i in range(501)]
        count, _, changes = _write_similar_edges(tx, edges)
        self.assertEqual(count, 501)
        self.assertEqual(tx.run.call_count, 2)
        self.assertFalse(changes[0]['created'])
        self.assertEqual(changes[0]['before']['properties']['score'], 1)
        self.assertEqual(changes[-1]['target_element_id'], '500')

    def test_neighbors_with_ties_and_nonconsecutive_queries(self):
        nodes = [Node(str(i), '短路', '组件级故障模式') for i in range(75)]
        graph = Graph(nodes={n.id: n for n in nodes})
        cache = ml_linking._build_feature_cache(graph, list(graph.nodes))
        vectors = np.random.default_rng(7).normal(size=(len(nodes), 32)).astype(np.float32)
        vectors[::2] = vectors[0]
        original = vectors.copy()
        config = ml_linking.MLLinkConfig()
        focus = {'2', '19', '37', '74'}
        result = ml_linking._semantic_candidates(graph, vectors, cache, config, focus)
        np.testing.assert_array_equal(original, vectors)
        for key in focus:
            ids = [i for i in graph.nodes if i != key]
            scores = vectors[[int(i) for i in ids]] @ vectors[int(key)]
            for count, actual in [(48, result[key].recall), (16, result[key].relation)]:
                top = np.argpartition(scores, -count)[-count:]
                order = top[np.argsort(scores[top])[::-1]]
                self.assertEqual(actual, [ids[i] for i in order])

    def test_failed_link_is_not_reported_as_zero_matches(self):
        with (self.assertLogs('jh.pipeline', level='ERROR') as errors,
              patch.object(pipeline, 'upsert_triples_to_neo4j', return_value={'touched_node_ids': ['new']}),
              patch.object(pipeline, 'load_graph_from_neo4j', return_value=Graph()),
              patch.object(ml_linking, 'connect_graph_with_ml', side_effect=RuntimeError('model unavailable')) as link,
              patch.object(pipeline, 'write_link_results_to_neo4j') as write):
            result = pipeline.ingest_triples_link_and_index({}, None, '.', link_knowledge=True, record_version=False)
        self.assertEqual(link.call_args.kwargs['focus_node_ids'], {'new'})
        self.assertEqual(result['linking']['status'], 'failed')
        self.assertEqual(result['postprocess']['error'], 'model unavailable')
        self.assertEqual(errors.records[0].getMessage(), 'import.postprocess_failed')
        write.assert_not_called()
