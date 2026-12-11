"""S5-only byte-bound loading and batch-boundary Model Lock verification."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
import threading
from types import MappingProxyType
from typing import Mapping
import time

import numpy as np
import torch

from src.models.m5a import ResidualGRU
from src.models.scalers import TrainOnlyScaler
from src.risk.adapter import REFERENCE_HASH, verify_reference
from src.runtime.config import (AUTHORITY, RuntimeConfig, FINAL_LOCK_ID, FINAL_PIN_SHA, FINAL_THRESHOLDS)



class VerifiedContextError(RuntimeError):
    """A package, authority, or byte-bound loading check failed."""


@dataclass(frozen=True)
class BatchToken:
    context_identity: str
    config_identity: str
    model_generation: str
    lock_id: str
    pin_sha256: str
    session_id: str
    session_generation: int
    snapshot_id: str
    anchor_utc: str
    source_identity: str
    fixture_sha256: str
    candidate_set: tuple[tuple[str, tuple[str, str]], ...]
    deadline_monotonic: float
    cancellation: threading.Event
    nonce: str

    def assert_live(self):
        if self.cancellation.is_set():
            raise VerifiedContextError('batch cancelled')
        if time.monotonic() >= self.deadline_monotonic:
            raise VerifiedContextError('batch deadline expired')

    def assert_binding(self, context: 'VerifiedRuntimeContext', snapshot, candidate):
        self.assert_live()
        if (context.identity != self.context_identity or context.config_identity != self.config_identity or
                context.model_generation != self.model_generation or self.lock_id != context.config.lock_id or
                self.pin_sha256 != context.identity_obj['pin_sha256'] or
                snapshot.session_id != self.session_id or snapshot.session_version != self.session_generation or
                snapshot.snapshot_id != self.snapshot_id or snapshot.anchor_utc != self.anchor_utc or
                snapshot.source_identity != self.source_identity or snapshot.fixture_sha256 != self.fixture_sha256 or
                (candidate.pair_id, tuple(candidate.vessels)) not in self.candidate_set):
            raise VerifiedContextError('batch token binding mismatch')


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_package_file(root: Path, relative: str) -> bytes:
    if (not isinstance(relative, str) or not relative or '\\' in relative):
        raise VerifiedContextError('invalid package relative path')
    rel = PurePosixPath(relative)
    if rel.is_absolute() or any(part in ('', '.', '..') for part in rel.parts):
        raise VerifiedContextError('package path traversal')
    path = root.joinpath(*rel.parts)
    for parent in (path, *path.parents):
        if parent == root.parent:
            break
        if parent.is_symlink():
            raise VerifiedContextError('package symlink is forbidden')
    if not path.is_file() or not path.resolve().is_relative_to(root):
        raise VerifiedContextError('package file is missing or escaping')
    return path.read_bytes()


def _load_package(config: RuntimeConfig) -> tuple[dict, dict[str, bytes], str, dict]:
    return _load_final_package(config)


def _load_final_package(config: RuntimeConfig):
    """Verify the separate pinned candidate lock without modifying the T14 lock."""

    # The trusted pin and lock live outside the model package.
    if type(config) is not RuntimeConfig or config.lock_id != FINAL_LOCK_ID:
        raise VerifiedContextError('candidate configuration mismatch')
    root = config.package_path.resolve(strict=True)
    pin = config.pin_path
    if not root.is_dir() or pin.is_symlink() or not pin.is_file() or pin.resolve().is_relative_to(root):
        raise VerifiedContextError('independent pin must be outside package')
    pin_bytes = pin.read_bytes()
    if _sha256(pin_bytes) != FINAL_PIN_SHA:
        raise VerifiedContextError('independent pin mismatch')
    pin_data = json.loads(pin_bytes)
    lock_bytes = _read_package_file(pin.resolve().parent, pin_data['runtime_lock_path'])
    if _sha256(lock_bytes) != pin_data['runtime_lock_sha256']:
        raise VerifiedContextError('runtime lock mismatch')
    lock = json.loads(lock_bytes)
    if (lock['lock_id'] != FINAL_LOCK_ID or lock['product_version'] != 'V1' or
        lock['scope'] != 'ACADEMIC_PROTOTYPE' or lock['scientific_benchmark_status'] != 'BENCHMARK_FAIL' or
        lock['thresholds'] != {'M5a': '0.495', 'CV': '0.555'} or lock['comparator'] != '>='):
        raise VerifiedContextError('runtime lock semantics mismatch')
    expected = lock['artifact_sha256']
    actual = {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()}
    if actual != set(expected) or any(p.is_symlink() for p in root.rglob('*')):
        raise VerifiedContextError('package inventory mismatch')
    contents = {}
    for name, digest in expected.items():
        contents[name] = _read_package_file(root, name)
        if _sha256(contents[name]) != digest:
            raise VerifiedContextError('artifact hash mismatch: ' + name)
    original = json.loads(contents['candidate_manifest.json'])
    provenance = json.loads(contents['runtime_manifest.json'])
    if (original['checkpoint_sha256'] != lock['original_checkpoint_sha256'] or original['epoch'] != 45 or
        original['product_version'] != 'V1' or provenance['original_checkpoint_sha256'] != lock['original_checkpoint_sha256'] or
        provenance['safe_weights_sha256'] != _sha256(contents['model_weights.pt']) or
        original.get('package_role') != 'CANDIDATE_NOT_ACTIVATED' or
        provenance.get('runtime_role') != 'OFFICIAL_V1_ACADEMIC_DEMO_ACTIVE' or
        provenance.get('activation') != {'status': 'ACTIVE', 'scope': 'ACADEMIC_PROTOTYPE',
                                        'historical_candidate_manifest_role': 'CANDIDATE_NOT_ACTIVATED',
                                        'scientific_benchmark_status': 'BENCHMARK_FAIL'}):
        raise VerifiedContextError('checkpoint provenance mismatch')
    source_root = Path(__file__).resolve().parents[2]
    for name, digest in lock['source_sha256'].items():
        if _sha256(_read_package_file(source_root, name)) != digest:
            raise VerifiedContextError('source mismatch: ' + name)
    config_bytes = _read_package_file(source_root, 'src/runtime/config.py')
    normalized, count = re.subn(rb'FINAL_PIN_SHA = "[0-9a-f]{64}"', b'FINAL_PIN_SHA = "<PIN>"', config_bytes)
    if count != 1 or _sha256(normalized) != lock['config_normalized_sha256']:
        raise VerifiedContextError('configuration source mismatch')
    verify_reference()
    identity_obj = {'lock_id': FINAL_LOCK_ID, 'runtime_lock_sha256': _sha256(lock_bytes),
                    'pin_sha256': _sha256(pin_bytes), 'weights_sha256': _sha256(contents['model_weights.pt']),
                    'source_sha256': lock['source_sha256']}
    identity = _sha256(json.dumps(identity_obj, sort_keys=True, separators=(',', ':')).encode())
    release = {'lock_id': FINAL_LOCK_ID, 'package_identity': lock['artifact_sha256']['candidate_manifest.json'],
               'operating_points': {'M5a': {'threshold': '0.495'}, 'CV': {'threshold': '0.555'}, 'comparator': '>='}}
    contents['_candidate_weights'] = contents['model_weights.pt']
    return {'manifest': release, 'identity_obj': identity_obj, 'candidate_lock': lock}, contents, identity, identity_obj


def resolve_final_threshold(config, manifest, active_models, *, official_alert=False):
    from src.runtime.config import ThresholdResult
    if (official_alert or config.official_alerts or config.scope!='ACADEMIC_PROTOTYPE' or
        config.authority!=AUTHORITY or config.lock_id!=FINAL_LOCK_ID):
        return ThresholdResult(False,None,'SCOPE_UNAUTHORIZED')
    if not isinstance(active_models,tuple) or len(active_models)!=2 or active_models[0]!=active_models[1] or active_models[0] not in FINAL_THRESHOLDS:
        return ThresholdResult(False,None,'MODEL_UNAVAILABLE')
    model=active_models[0];points=manifest.get('operating_points',{})
    if (config.m5a_threshold!=FINAL_THRESHOLDS['M5a'] or config.cv_threshold!=FINAL_THRESHOLDS['CV'] or
        manifest.get('lock_id')!=FINAL_LOCK_ID or points.get('comparator')!='>=' or
        Decimal(str(points.get(model,{}).get('threshold'))) != FINAL_THRESHOLDS[model]):
        return ThresholdResult(False,None,'THRESHOLD_INVALID')
    return ThresholdResult(True,FINAL_THRESHOLDS[model],None,AUTHORITY,'>=')


def _load_scaler(data: bytes, expected_kind: str) -> TrainOnlyScaler:
    try:
        value = json.loads(data.decode('utf-8'))
        if value.get('version') != 1 or value.get('kind') != expected_kind:
            raise ValueError('scaler kind/version mismatch')
        scaler = TrainOnlyScaler(expected_kind)
        scaler.mean = np.asarray(value['mean'], dtype=np.float64)
        scaler.scale = np.asarray(value['scale'], dtype=np.float64)
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise VerifiedContextError('scaler bytes are invalid') from exc
    if (scaler.mean.shape != (scaler.tail[-1],) or scaler.scale.shape != scaler.mean.shape or
            not np.isfinite(scaler.mean).all() or not np.isfinite(scaler.scale).all() or (scaler.scale <= 0).any()):
        raise VerifiedContextError('scaler parameters are invalid')
    return scaler


@dataclass(frozen=True)
class VerifiedInference:
    model: torch.nn.Module
    x_scaler: TrainOnlyScaler
    residual_scaler: TrainOnlyScaler
    device: torch.device


def _load_inference(config: RuntimeConfig, metadata: dict, contents: Mapping[str, bytes]) -> VerifiedInference:
    try:
        state = torch.load(BytesIO(contents['_candidate_weights']), map_location='cpu', weights_only=True)
        if state['epoch'] != 45:
            raise ValueError('candidate epoch mismatch')
        model = ResidualGRU()
        model.load_state_dict(state['model_state'], strict=True)
        if sum(p.numel() for p in model.parameters()) != 15390:
            raise ValueError('candidate parameter count')
        if config.device == 'cuda' and not torch.cuda.is_available():
            raise ValueError('CUDA unavailable')
        device = torch.device(config.device)
        model.to(device).eval()
        return VerifiedInference(model, _load_scaler(contents['training/x_scaler.json'], 'input'),
                                 _load_scaler(contents['training/residual_scaler.json'], 'residual'), device)
    except Exception as exc:
        raise VerifiedContextError('candidate model loading failed') from exc


def _config_identity(config: RuntimeConfig) -> str:
    values = {'package_path': str(config.package_path.resolve()), 'pin_path': str(config.pin_path.resolve()),
              'device': config.device, 'authority': config.authority,
              'max_vessels': config.max_vessels, 'max_concurrency': config.max_concurrency,
              'lock_id': config.lock_id, 'm5a_threshold': str(config.m5a_threshold),
              'cv_threshold': str(config.cv_threshold), 'scope': config.scope,
              'official_alerts': config.official_alerts}
    return _sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode('utf-8'))


class VerifiedRuntimeContext:
    """One model generation loaded from the exact bytes verified at startup."""

    def __init__(self, config: RuntimeConfig, identity: str, identity_obj: dict,
                 generation: str, backend: VerifiedInference):
        self.config = config
        self.identity = identity
        self.identity_obj = MappingProxyType(dict(identity_obj))
        self.config_identity = _config_identity(config)
        self.model_generation = generation
        self.backend = backend
        self._invalidated = False
        self._lock = threading.RLock()
        self._manifest = None
        self._boundary_verification_count = 0
        self._threshold_semantic_check_count = 0

    @classmethod
    def load(cls, config: RuntimeConfig):
        try:
            metadata, contents, identity, identity_obj = _load_package(config)
            backend = _load_inference(config, metadata, contents)
            generation = os.urandom(16).hex()
            context = cls(config, identity, identity_obj, generation, backend)
            context.bind_verified_manifest(metadata)
            if not context._resolve_threshold(metadata['manifest'], ('M5a', 'M5a')).available:
                raise VerifiedContextError('M5a threshold authority is unavailable')
            if not context._resolve_threshold(metadata['manifest'], ('CV', 'CV')).available:
                raise VerifiedContextError('CV threshold authority is unavailable')
            return context
        except Exception as exc:
            if isinstance(exc, VerifiedContextError):
                raise
            raise VerifiedContextError('verified runtime context initialization failed') from exc

    @property
    def invalidated(self) -> bool:
        with self._lock:
            return self._invalidated

    def invalidate(self):
        with self._lock:
            self._invalidated = True

    def verify_boundary(self) -> dict:
        """Verify package, source, risk reference and both threshold points once."""
        with self._lock:
            if self._invalidated:
                raise VerifiedContextError('runtime context is invalidated; restart from a valid package')
            self._boundary_verification_count += 1
            try:
                if _config_identity(self.config) != self.config_identity:
                    raise VerifiedContextError('runtime configuration identity changed')
                metadata, _, identity, _ = _load_package(self.config)
                if identity != self.identity:
                    raise VerifiedContextError('verified package identity changed')
                self._resolve_threshold(metadata['manifest'], ('M5a', 'M5a'))
                self._resolve_threshold(metadata['manifest'], ('CV', 'CV'))
                self._manifest = metadata['manifest']
                return metadata
            except Exception as exc:
                self._invalidated = True
                if isinstance(exc, VerifiedContextError):
                    raise
                raise VerifiedContextError('runtime package boundary verification failed') from exc

    def _resolve_threshold(self, manifest: dict, active_models: tuple[str, str], *, official_alert: bool = False):
        from src.runtime.config import ThresholdResult
        with self._lock:
            self._threshold_semantic_check_count += 1
        cfg = self.config
        return resolve_final_threshold(cfg, manifest, active_models, official_alert=official_alert)

    def resolve_threshold(self, active_models: tuple[str, str], *, official_alert: bool = False):
        with self._lock:
            if self._invalidated or self._manifest is None:
                from src.runtime.config import ThresholdResult
                return ThresholdResult(False, None, 'AUTHORITY_UNAVAILABLE')
            manifest = self._manifest
        if self.invalidated:
            from src.runtime.config import ThresholdResult
            return ThresholdResult(False, None, 'AUTHORITY_UNAVAILABLE')
        # Threshold semantics are re-evaluated against the boundary-verified manifest.
        return self._resolve_threshold(manifest, active_models, official_alert=official_alert)

    def bind_verified_manifest(self, metadata: dict):
        with self._lock:
            if self._invalidated or metadata.get('identity_obj') is None:
                raise VerifiedContextError('runtime context cannot bind an unverified manifest')
            self._manifest = metadata['manifest']

    @property
    def boundary_verification_count(self):
        with self._lock:
            return self._boundary_verification_count

    @property
    def threshold_semantic_check_count(self):
        with self._lock:
            return self._threshold_semantic_check_count
