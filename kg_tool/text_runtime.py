"""Compatibility checks shared by the two text encoders and Flask's BERT loader."""
from __future__ import annotations

import logging
import sys
from importlib.metadata import PackageNotFoundError, requires
from threading import Lock

from packaging.requirements import Requirement

_lock = Lock()
_MEDIA_PROBES = {
    'torchvision': ('is_torchvision_available', 'is_torchvision_v2_available'),
    'torchaudio': ('is_torchaudio_available', 'is_speech_available'),
}


def _requires_different_torch(package: str, torch_version: str) -> bool:
    try:
        requirements = requires(package) or ()
    except PackageNotFoundError:
        return False

    for spec in requirements:
        dependency = Requirement(spec)
        if dependency.name.lower() != 'torch' or (dependency.marker and not dependency.marker.evaluate()):
            continue
        if dependency.specifier and not dependency.specifier.contains(torch_version, prereleases=True):
            return True
    return False


def prepare_text_transformers() -> None:
    """Exclude incompatible optional media extensions from Transformers' cached probes."""
    import torch
    from transformers.utils import import_utils

    with _lock:
        incompatible = [
            name for name, (primary, _) in _MEDIA_PROBES.items()
            if name not in sys.modules and getattr(import_utils, primary)()
            and _requires_different_torch(name, torch.__version__)
        ]
        if not incompatible:
            return

        # Transformers 5.8 caches presence without checking the torch ABI.
        # Recompute only its media checks, including any derived checks already
        # cached during startup. Leave Python's own import system untouched.
        original = import_utils._is_package_available

        def available(pkg_name, *args, **kwargs):
            if pkg_name in incompatible:
                return False, 'N/A'
            return original(pkg_name, *args, **kwargs)

        import_utils._is_package_available = available
        try:
            for package in incompatible:
                for name in _MEDIA_PROBES[package]:
                    probe = getattr(import_utils, name, None)
                    if hasattr(probe, 'cache_clear'):
                        probe.cache_clear()
                        probe()
        finally:
            import_utils._is_package_available = original
        for package in incompatible:
            logging.getLogger('jh.models').warning(
                'Text encoder skipped optional %s incompatible with torch %s', package, torch.__version__,
            )
