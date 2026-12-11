import os
import ast, importlib.util
from pathlib import Path
import numpy as np
import pytest
import torch
from src.models.m5a import ResidualGRU
from src.training.yanglei_cv import fit_fold_scalers

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('final06',ROOT/'scripts/run_yanglei_final.py')
mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
DATA=os.environ.get('AIT3040_DATASET_ROOT', 'DATASET_FINAL')
MANIFEST=os.environ.get('AIT3040_TASK02_DIR', 'task02_manifest')

def test_development_boundary_and_fresh_model():
    d=mod.DevelopmentDataset(DATA,MANIFEST)
    assert len(d)==3360 and len(set(x[0] for x in d.mapping))==1680
    assert all(d[i]['split']=='train' for i in (0,1,len(d)-2,len(d)-1))
    original=d.train.rows.loc[0,'author_split']
    try:
        d.train.rows.loc[0,'author_split']='test'
        with pytest.raises(ValueError,match='author Test'):d.train[0]
    finally:d.train.rows.loc[0,'author_split']=original
    torch.manual_seed(mod.SEED);model=ResidualGRU()
    assert sum(p.numel() for p in model.parameters())==15390
    assert model(torch.zeros(2,10,4)).shape==(2,15,2)

def test_scaler_boundary_small_fixture():
    class Tiny:
        role='train'
        def __len__(self):return 4
        def __getitem__(self,i):
            return {'history':torch.ones(10,4)*i,'target':torch.ones(15,2)*i}
    a,b=fit_fold_scalers(Tiny());assert np.isfinite(a.mean).all() and np.isfinite(b.mean).all()
    x=Tiny();x.role='validation'
    with pytest.raises(ValueError,match='logical train'):fit_fold_scalers(x)

def test_fixed_45_no_validation_or_checkpoint_selection():
    assert mod.median_cv_epoch([44, 45, 45, 45, 43]) == 45
    assert mod.median_cv_epoch([5, 4, 3, 2, 1]) == 3
    with pytest.raises(ValueError): mod.median_cv_epoch([0, 1, 2, 3, 4])
    with pytest.raises(ValueError): mod.median_cv_epoch([1, 2, 3])
