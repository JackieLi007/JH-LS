import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from kg_tool.text_runtime import _requires_different_torch


ROOT = Path(__file__).resolve().parents[1]


class TextModelRuntimeTests(unittest.TestCase):
    def run_isolated(self, source):
        # Each case needs fresh Python import caches, independent of test order.
        result = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', '-c', source],
            cwd=ROOT, capture_output=True, encoding='utf-8', timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_non_model_linking_utilities_do_not_import_transformers(self):
        self.run_isolated("""
import sys
sys.modules['sentence_transformers'] = sys.modules['transformers'] = None
from kg_tool import ml_linking, indexing
from kg_tool.ml_text import normalize_embeddings
assert normalize_embeddings([[3, 4]]).shape == (1, 2)
""")

    def test_only_incompatible_active_torch_requirements_are_excluded(self):
        requirements = ['torch==2.10.0', 'torch<2; python_version < "3"', 'numpy>=1']
        with patch('kg_tool.text_runtime.requires', return_value=requirements):
            self.assertFalse(_requires_different_torch('torchvision', '2.10.0+cu126'))
            self.assertTrue(_requires_different_torch('torchvision', '2.7.0+cu126'))

    def test_text_encoding_with_incompatible_media_packages(self):
        self.run_isolated("""
import sys
from unittest.mock import patch
import torch
import transformers
from transformers.utils import import_utils
from kg_tool.text_runtime import prepare_text_transformers

availability = import_utils._is_package_available
original_path = list(sys.path)
version = torch.__version__
media = ('torchvision', 'torchaudio')
checks = (transformers.utils.is_torchvision_available, transformers.utils.is_torchaudio_available,
          transformers.utils.is_torchvision_v2_available, transformers.utils.is_speech_available)
for check in checks:
    check()  # Earlier imports may already have cached every availability check.
with patch('kg_tool.text_runtime.requires', return_value=['torch==0.0.1']):
    prepare_text_transformers()
    prepare_text_transformers()
assert all(name not in sys.modules for name in media)
assert import_utils._is_package_available is availability
assert sys.path == original_path
assert torch.__version__ == version
assert not any(check() for check in checks)
from sentence_transformers import SentenceTransformer
from transformers import BertConfig, BertModel
config = BertConfig(hidden_size=12, num_attention_heads=2, num_hidden_layers=1,
                    intermediate_size=24, vocab_size=16)
encoded = BertModel(config)(torch.tensor([[1, 2, 3]])).last_hidden_state
assert tuple(encoded.shape) == (1, 3, 12) and torch.isfinite(encoded).all()
""")
