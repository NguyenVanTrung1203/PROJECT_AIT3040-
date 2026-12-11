import hashlib
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from src.runtime import verified_context as vc
from src.runtime.config import AUTHORITY, FINAL_LOCK_ID, load_config, resolve_threshold

ROOT = Path(__file__).resolve().parents[2]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    package = tmp_path / 'package'
    shutil.copytree(ROOT / 'artifacts/models/v1', package)
    pin_dir = tmp_path / 'pin'
    shutil.copytree(ROOT / 'artifacts/manifests', pin_dir)
    pin = pin_dir / 'v1_runtime_pin.json'
    lock = pin_dir / 'v1_runtime_lock.json'
    source = tmp_path / 'source'
    data = json.loads(lock.read_text(encoding='utf8'))
    for name in list(data['source_sha256']) + ['src/runtime/config.py']:
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    monkeypatch.setattr(vc, '__file__', str(source / 'src/runtime/verified_context.py'))
    env = {'AIT3040_MODEL_PACKAGE': str(package), 'AIT3040_MODEL_MANIFEST_PIN': str(pin),
           'AIT3040_RUNTIME_DEVICE': 'cpu', 'AIT3040_RUNTIME_AUTHORITY': AUTHORITY,
           'AIT3040_DEMO_MAX_VESSELS': '5', 'AIT3040_MAX_CONCURRENCY': '1',
           'AIT3040_MODEL_LOCK_ID': FINAL_LOCK_ID}
    return load_config(env), package, pin, lock, source


def test_portable_thresholds_and_identity(isolated):
    config, *_ = isolated
    metadata, _, _, _ = vc._load_final_package(config)
    assert metadata['candidate_lock']['scientific_benchmark_status'] == 'BENCHMARK_FAIL'
    assert metadata['candidate_lock']['activation_status'] == 'OFFICIAL_V1_ACADEMIC_DEMO_ACTIVE'
    package_manifest = json.loads((config.package_path / 'candidate_manifest.json').read_text(encoding='utf8'))
    runtime_manifest = json.loads((config.package_path / 'runtime_manifest.json').read_text(encoding='utf8'))
    assert package_manifest['package_role'] == 'CANDIDATE_NOT_ACTIVATED'
    assert runtime_manifest['runtime_role'] == 'OFFICIAL_V1_ACADEMIC_DEMO_ACTIVE'
    assert runtime_manifest['activation']['historical_candidate_manifest_role'] == package_manifest['package_role']
    assert str(resolve_threshold(config, ('M5a', 'M5a')).threshold) == '0.495'
    assert str(resolve_threshold(config, ('CV', 'CV')).threshold) == '0.555'


@pytest.mark.parametrize('name', ['model_weights.pt', 'training/x_scaler.json',
                                  'training/residual_scaler.json', 'candidate_manifest.json',
                                  'calibration/calibration_results.json', 'benchmark/completion.json'])
def test_artifact_tamper_rejected(isolated, name):
    config, package, *_ = isolated
    path = package / name
    path.write_bytes(path.read_bytes() + b' ')
    with pytest.raises(vc.VerifiedContextError):
        vc._load_final_package(config)


def test_pin_lock_source_and_path_tamper_rejected(isolated, monkeypatch):
    config, _, pin, lock, source = isolated
    original_pin, original_lock = pin.read_bytes(), lock.read_bytes()
    pin.write_bytes(original_pin + b' ')
    with pytest.raises(vc.VerifiedContextError):
        vc._load_final_package(config)
    pin.write_bytes(original_pin)
    lock.write_bytes(original_lock + b' ')
    with pytest.raises(vc.VerifiedContextError):
        vc._load_final_package(config)
    lock.write_bytes(original_lock)
    file = source / 'src/models/m5a.py'
    file.write_bytes(file.read_bytes() + b' ')
    with pytest.raises(vc.VerifiedContextError):
        vc._load_final_package(config)
    data = json.loads(original_pin)
    data['runtime_lock_path'] = '../escape.json'
    pin.write_text(json.dumps(data), encoding='utf8')
    monkeypatch.setattr(vc, 'FINAL_PIN_SHA', sha(pin))
    with pytest.raises(vc.VerifiedContextError):
        vc._load_final_package(config)
