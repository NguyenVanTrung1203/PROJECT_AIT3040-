import hashlib
import json

import pandas as pd
import pytest

from src.training import yanglei_cv as cv


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_new_manifest_validated_against_independent_view_and_partition(tmp_path, monkeypatch):
    dataset = tmp_path / 'data'
    run = tmp_path / 'run'
    run.mkdir()
    (dataset / 'manifests').mkdir(parents=True)
    source = []
    for split in ('train', 'validation', 'test'):
        for name in ('encounter_tensor_index.csv', 'vessel_tensor_index.csv', 'X_unscaled.npy',
                     'target_GRU_displacement_nm.npy', 'target_EN_nm.npy', 'anchor_positions_EN_nm.npy'):
            rel = f'{split}/tensors/{name}'
            file = dataset / rel
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(rel.encode())
            source.append({'path': rel, 'sha256': sha(file)})
    sums = dataset / 'manifests/checksums_sha256.txt'
    sums.write_text(''.join(f"{row['sha256']}  {row['path']}\n" for row in source))
    monkeypatch.setattr(cv, 'DATASET_SUMS_SHA256', sha(sums))
    view = pd.DataFrame({'episode_id': range(2400),
                         'author_split': ['train'] * 1440 + ['validation'] * 240 + ['test'] * 720})
    view.to_csv(run / 'dataset_view.csv', index=False)
    monkeypatch.setattr(cv, 'CANONICAL_VIEW_SHA256', sha(run / 'dataset_view.csv'))
    rows = []
    for fold in range(1, 6):
        for episode in range(1680):
            role = 'validation' if (fold - 1) * 336 <= episode < fold * 336 else 'train'
            rows.append({'fold': fold, 'role': role, 'episode_id': episode})
    pd.DataFrame(rows).to_csv(run / 'fold_manifest.csv', index=False)
    (run / 'manifest.json').write_text(json.dumps({'source_files': source, 'new_run': True}))

    def write_sums():
        (run / 'SHA256SUMS.txt').write_text(''.join(
            f'{sha(run / name)}  {name}\n' for name in ('dataset_view.csv', 'fold_manifest.csv', 'manifest.json')))

    write_sums()
    cv.verify_inputs(run, dataset)
    folds = pd.read_csv(run / 'fold_manifest.csv')
    folds.loc[0, 'episode_id'] = 2000
    folds.to_csv(run / 'fold_manifest.csv', index=False)
    write_sums()  # An attacker also updates their own checksums.
    with pytest.raises(ValueError, match='fold partition'):
        cv.verify_inputs(run, dataset)
