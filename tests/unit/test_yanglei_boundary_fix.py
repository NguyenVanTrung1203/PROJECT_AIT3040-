import os
"""Targeted boundary regression; mutation is restricted to a temporary copy."""
import hashlib
import shutil
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
import torch
from src.training import yanglei_cv
from src.training.engine import checkpoint_improved

DATA = Path(os.environ.get('AIT3040_DATASET_ROOT', 'DATASET_FINAL'))
MANIFEST = Path(os.environ.get('AIT3040_TASK02_DIR', 'task02_manifest'))

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def test_test_metadata_mutation_cannot_change_folds_or_training_inputs(tmp_path, monkeypatch):
    # This monkeypatch is local to the fixture; production verification remains enabled.
    monkeypatch.setattr(yanglei_cv, 'verify_inputs', lambda *args: None)
    for name in ('dataset_view.csv','fold_manifest.csv'):
        shutil.copyfile(MANIFEST/name, tmp_path/name)
    original_fold_hash=sha(tmp_path/'fold_manifest.csv')
    original=pd.read_csv(tmp_path/'dataset_view.csv')
    assignments=pd.read_csv(tmp_path/'fold_manifest.csv')
    masks=original.author_split.eq('test')
    assert masks.sum()==1440
    baseline={}
    for fold in range(1,6):
        for role in ('train','validation'):
            ds=yanglei_cv.YangLeiFoldDataset(DATA,tmp_path,fold,role)
            assert 'high_risk_label' not in ds.rows and 'scenario' not in ds.rows
            ids=set(assignments.loc[(assignments.fold==fold)&(assignments.role==role),'episode_id'])
            expected=original[original.episode_id.isin(ids)].sort_values(['episode_id','vessel']).reset_index(drop=True)
            pd.testing.assert_frame_equal(ds.rows,expected[list(ds.rows.columns)])
            baseline[(fold,role)]=(ds.ids_sha256, ds.rows.copy(deep=True))
    train=yanglei_cv.YangLeiFoldDataset(DATA,tmp_path,1,'train')
    validation=yanglei_cv.YangLeiFoldDataset(DATA,tmp_path,1,'validation')
    old_samples=[train[i] for i in (0,len(train)-1)]+[validation[i] for i in (0,len(validation)-1)]
    old_scalers=yanglei_cv.fit_fold_scalers(train)
    torch.manual_seed(20261110)
    order_before=torch.randperm(len(train),generator=torch.Generator().manual_seed(20261110))
    global_rng_before=torch.get_rng_state().clone()
    original.loc[masks,'high_risk_label']=1-original.loc[masks,'high_risk_label']
    original.loc[masks,'scenario']='MUTATED_TEST_ONLY'
    original.to_csv(tmp_path/'dataset_view.csv',index=False)
    assert sha(tmp_path/'fold_manifest.csv')==original_fold_hash
    for fold in range(1,6):
        for role in ('train','validation'):
            ds=yanglei_cv.YangLeiFoldDataset(DATA,tmp_path,fold,role)
            old_id,old_rows=baseline[(fold,role)]
            assert ds.ids_sha256==old_id
            pd.testing.assert_frame_equal(ds.rows,old_rows)
    new_train=yanglei_cv.YangLeiFoldDataset(DATA,tmp_path,1,'train')
    new_validation=yanglei_cv.YangLeiFoldDataset(DATA,tmp_path,1,'validation')
    new_samples=[new_train[i] for i in (0,len(new_train)-1)]+[new_validation[i] for i in (0,len(new_validation)-1)]
    for a,b in zip(old_samples,new_samples):
        for key in ('history','target','anchor'):assert torch.equal(a[key],b[key])
        for key in ('split','episode_id','vessel','vessel_id'):assert a[key]==b[key]
    new_scalers=yanglei_cv.fit_fold_scalers(new_train)
    for a,b in zip(old_scalers,new_scalers):
        assert np.array_equal(a.mean,b.mean) and np.array_equal(a.scale,b.scale)
    assert torch.equal(order_before,torch.randperm(len(new_train),generator=torch.Generator().manual_seed(20261110)))
    assert torch.equal(global_rng_before,torch.get_rng_state())
    # A fixed synthetic forecast gives the same validation metric and selection.
    old_metric=float(torch.stack([s['target'].abs().mean() for s in old_samples[2:]]).mean())
    new_metric=float(torch.stack([s['target'].abs().mean() for s in new_samples[2:]]).mean())
    assert old_metric==new_metric
    assert checkpoint_improved(float('inf'),old_metric,0)==checkpoint_improved(float('inf'),new_metric,0)
    with pytest.raises(ValueError,match='logical train'):
        yanglei_cv.fit_fold_scalers(new_validation)

def test_reader_only_requests_non_label_columns(monkeypatch):
    requested=[]
    original=pd.read_csv
    def capture(path,*args,**kwargs):
        if Path(path).name=='dataset_view.csv':requested.append(set(kwargs.get('usecols',[])))
        return original(path,*args,**kwargs)
    monkeypatch.setattr(yanglei_cv,'verify_inputs',lambda *args:None)
    monkeypatch.setattr(yanglei_cv.pd,'read_csv',capture)
    yanglei_cv.YangLeiFoldDataset(DATA,MANIFEST,1,'train')
    assert requested==[set(yanglei_cv.TRAINING_VIEW_COLUMNS)]
    assert not requested[0]&{'high_risk_label','scenario'}
