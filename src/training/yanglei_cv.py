"""Logical Yang Lei fold boundary; independent of V1's locked evaluation boundary."""
import hashlib
import json
from pathlib import Path, PureWindowsPath, PurePosixPath
import numpy as np
import pandas as pd
import torch
from torch.utils.data import Dataset
from src.models.kinematics import cv_displacement
from src.models.scalers import TrainOnlyScaler

TASK02_SUMS_SHA256 = '74a128ccdcf1f8c86a6ec45cbbd57242d29059e8105af54e1dd4d59cb8409c32'
DATASET_SUMS_SHA256 = '21f6bde168631928e98b6273aaab4e168bfb6eb755599a1fbc1cb8c364611441'
CANONICAL_VIEW_SHA256 = '33e1ec442d37dfdb707107493901ab4640d5209287000e8753cb340a12809b06'
TRAINING_VIEW_COLUMNS = ('episode_id', 'stored_split', 'encounter_id', 'encounter_index',
                         'vessel', 'vessel_id', 'x_row', 'author_split')


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def verify_inputs(run_dir, dataset_root):
    run_dir, dataset_root = Path(run_dir).resolve(), Path(dataset_root).resolve()
    historical = digest(run_dir / 'SHA256SUMS.txt') == TASK02_SUMS_SHA256
    seen = set()
    for line in (run_dir / 'SHA256SUMS.txt').read_text(encoding='utf-8').splitlines():
        if '  ' not in line:
            raise ValueError('TASK 02 checksum manifest fingerprint mismatch')
        sha, name = line.split('  ', 1)
        if Path(name).name != name or name in seen or digest(run_dir / name) != sha:
            raise ValueError('TASK 02 artifact mismatch')
        seen.add(name)
    if not {'dataset_view.csv', 'fold_manifest.csv', 'manifest.json'} <= seen:
        raise ValueError('missing required TASK 02 artifact')
    if digest(dataset_root / 'manifests/checksums_sha256.txt') != DATASET_SUMS_SHA256:
        raise ValueError('dataset lock fingerprint mismatch')
    if not historical:
        # A new split file is accepted only against the independently pinned
        # author-view mapping and a validated complete five-fold partition.
        if digest(run_dir / 'dataset_view.csv') != CANONICAL_VIEW_SHA256:
            raise ValueError('new manifest has untrusted author-view identity')
        view = pd.read_csv(run_dir / 'dataset_view.csv', usecols=['episode_id', 'author_split'])
        development = set(view.loc[view.author_split.isin(['train', 'validation']), 'episode_id'].astype(int))
        test = set(view.loc[view.author_split == 'test', 'episode_id'].astype(int))
        folds = pd.read_csv(run_dir / 'fold_manifest.csv')
        if len(development) != 1680 or len(test) != 720 or development & test:
            raise ValueError('invalid author partition')
        if set(folds.columns) != {'fold', 'role', 'episode_id'} or len(folds) != 5 * 1680:
            raise ValueError('invalid five-fold manifest')
        validation_counts = {}
        for fold in range(1, 6):
            part = folds[folds.fold == fold]
            train_rows = part[part.role == 'train'].episode_id.astype(int)
            valid_rows = part[part.role == 'validation'].episode_id.astype(int)
            train, valid = set(train_rows), set(valid_rows)
            if (len(part) != 1680 or len(train_rows) != 1344 or len(valid_rows) != 336 or
                len(train) != 1344 or len(valid) != 336 or train & valid or train | valid != development):
                raise ValueError('invalid fold partition')
            for episode in valid:
                validation_counts[episode] = validation_counts.get(episode, 0) + 1
        if set(validation_counts) != development or any(v != 1 for v in validation_counts.values()):
            raise ValueError('invalid OOF coverage')
    manifest = json.loads((run_dir / 'manifest.json').read_text(encoding='utf-8'))
    dataset_sums = dict(line.split('  ', 1)[::-1] for line in
                        (dataset_root / 'manifests/checksums_sha256.txt').read_text(encoding='utf8').splitlines() if '  ' in line)
    source_paths = set()
    for entry in manifest['source_files']:
        # Preserve historical absolute provenance, but map its dataset-relative suffix
        # onto the caller-provided root without trusting an arbitrary path.
        historical = PureWindowsPath(entry['path']) if '\\' in entry['path'] else PurePosixPath(entry['path'])
        parts = historical.parts
        if historical.is_absolute():
            matches = [i for i, part in enumerate(parts) if part == 'DATASET_FINAL']
            if len(matches) != 1:
                raise ValueError('unexpected dataset source path')
            parts = parts[matches[0] + 1:]
        if not parts or parts[0] not in ('train', 'validation', 'test') or any(p in ('', '.', '..') for p in parts):
            raise ValueError('unexpected dataset source path')
        rel = Path(*parts)
        if rel.as_posix() in source_paths or dataset_sums.get(rel.as_posix()) != entry['sha256']:
            raise ValueError('dataset source not in pinned manifest')
        source_paths.add(rel.as_posix())
        target = (dataset_root / rel).resolve()
        if not target.is_relative_to(dataset_root):
            raise ValueError('dataset source path escapes root')
        if digest(target) != entry['sha256']:
            raise ValueError('dataset source fingerprint mismatch: ' + str(rel))
    required = {f'{split}/tensors/{name}' for split in ('train', 'validation', 'test') for name in
                ('encounter_tensor_index.csv', 'vessel_tensor_index.csv', 'X_unscaled.npy',
                 'target_GRU_displacement_nm.npy', 'target_EN_nm.npy', 'anchor_positions_EN_nm.npy')}
    if source_paths != required:
        raise ValueError('dataset source inventory mismatch')
    return manifest


class YangLeiFoldDataset(Dataset):
    """Expose only a prevalidated logical train or validation fold."""
    def __init__(self, dataset_root, run_dir, fold, role):
        if role not in ('train', 'validation') or fold not in range(1, 6):
            raise ValueError('invalid fold/role')
        self.root, self.run_dir, self.fold, self.role = Path(dataset_root).resolve(), Path(run_dir).resolve(), fold, role
        verify_inputs(self.run_dir, self.root)
        # Never load risk labels or scenarios, including those of Author Test,
        # into the training/validation data frame. Test IDs are used only for
        # the disjointness check below; checksum verification reads raw bytes.
        view = pd.read_csv(self.run_dir / 'dataset_view.csv', usecols=list(TRAINING_VIEW_COLUMNS))
        manifest = pd.read_csv(self.run_dir / 'fold_manifest.csv')
        selected = manifest[(manifest.fold == fold) & (manifest.role == role)]
        ids = set(selected.episode_id.astype(int))
        if len(selected) != len(ids) or len(ids) != (1344 if role == 'train' else 336):
            raise ValueError('fold count or uniqueness mismatch')
        all_dev = set(view.loc[view.author_split.isin(['train', 'validation']), 'episode_id'].astype(int))
        test_ids = set(view.loc[view.author_split == 'test', 'episode_id'].astype(int))
        if len(all_dev) != 1680 or len(test_ids) != 720 or all_dev & test_ids or not ids <= all_dev or ids & test_ids:
            raise ValueError('author Test boundary violated')
        self.rows = view[view.episode_id.isin(ids)].sort_values(['episode_id', 'vessel']).reset_index(drop=True)
        if len(self.rows) != 2 * len(ids) or not self.rows.groupby('episode_id').vessel.agg(lambda x: set(x) == {'A', 'B'} and len(x) == 2).all():
            raise ValueError('vessel pair mapping invalid')
        if not self.rows.author_split.isin(['train', 'validation']).all():
            raise ValueError('author Test cannot be loaded')
        self.ids_sha256 = hashlib.sha256(('\n'.join(map(str, sorted(ids))) + '\n').encode()).hexdigest()
        self.arrays = {}
        for storage in self.rows.stored_split.unique():
            if storage not in ('train', 'validation', 'test'):
                raise ValueError('unknown storage split')
            base = self.root / storage / 'tensors'
            self.arrays[storage] = {key: np.load(base / file, mmap_mode='r', allow_pickle=False) for key, file in {
                'history': 'X_unscaled.npy', 'target': 'target_GRU_displacement_nm.npy',
                'common': 'target_EN_nm.npy', 'anchor': 'anchor_positions_EN_nm.npy'}.items()}

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        row = self.rows.iloc[index]
        if row.author_split not in ('train', 'validation'):
            raise ValueError('author Test access denied')
        a = self.arrays[row.stored_split]
        slot = 0 if row.vessel == 'A' else 1
        return {'history': torch.from_numpy(np.array(a['history'][int(row.x_row)], dtype=np.float32, copy=True)),
                'target': torch.from_numpy(np.array(a['target'][int(row.x_row)], dtype=np.float32, copy=True)),
                'anchor': torch.from_numpy(np.array(a['anchor'][int(row.encounter_index), slot], dtype=np.float64, copy=True)),
                'split': self.role, 'source': 'yang_lei', 'episode_id': int(row.episode_id),
                'vessel': row.vessel, 'vessel_id': row.vessel_id}


def fit_fold_scalers(train):
    if train.role != 'train':
        raise ValueError('fold scalers require logical train')
    samples = [train[i] for i in range(len(train))]
    x = np.stack([s['history'].numpy() for s in samples])
    target = np.stack([s['target'].numpy() for s in samples])
    cv = cv_displacement(torch.from_numpy(x[:, -1, 2:].copy())).numpy()
    return TrainOnlyScaler('input').fit(x, split='train'), TrainOnlyScaler('residual').fit(target - cv, split='train')
