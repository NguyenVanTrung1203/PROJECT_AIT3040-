import os
import json
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
import torch
from torch.utils.data import DataLoader, Subset
from src.models.m5a import ResidualGRU
from src.models.pipeline import forecast
from src.models.scalers import TrainOnlyScaler
from src.training.engine import checkpoint_improved, severe_qc, validate
from src.training.yanglei_cv import YangLeiFoldDataset, fit_fold_scalers, verify_inputs

DATA = Path(os.environ.get('AIT3040_DATASET_ROOT', 'DATASET_FINAL'))
MANIFEST = Path(os.environ.get('AIT3040_TASK02_DIR', 'task02_manifest'))
SMOKE = Path(os.environ.get('AIT3040_SMOKE_FOLD_DIR', 'smoke_fold_1'))

@pytest.fixture(scope='module')
def datasets():
    return YangLeiFoldDataset(DATA,MANIFEST,1,'train'), YangLeiFoldDataset(DATA,MANIFEST,1,'validation')

def test_fold_author_test_guard_and_pairs(datasets):
    train,val=datasets
    assert len(train)==2688 and len(val)==672
    assert not set(train.rows.episode_id)&set(val.rows.episode_id)
    for ds in (train,val):
        assert ds.rows.groupby('episode_id').vessel.agg(lambda x: set(x)=={'A','B'} and len(x)==2).all()
        assert not ds.rows.author_split.eq('test').any()
    original=train.rows.loc[0,'author_split']
    try:
        train.rows.loc[0,'author_split']='test'
        with pytest.raises(ValueError,match='author Test'): train[0]
    finally:train.rows.loc[0,'author_split']=original

def test_scaler_rejects_validation(datasets):
    with pytest.raises(ValueError,match='logical train'):fit_fold_scalers(datasets[1])

def test_selection_and_yanglei_validation(datasets):
    train,val=datasets
    samples=[train[i] for i in range(8)]
    from src.models.kinematics import cv_displacement
    x=np.stack([s['history'].numpy() for s in samples]);y=np.stack([s['target'].numpy() for s in samples])
    xs=TrainOnlyScaler('input').fit(x,split='train');rs=TrainOnlyScaler('residual').fit(y-cv_displacement(torch.from_numpy(x[:,-1,2:])).numpy(),split='train')
    torch.manual_seed(20261110); model=ResidualGRU(); assert sum(p.numel() for p in model.parameters())==15390
    assert model(xs.transform(torch.from_numpy(x))).shape==(8,15,2)
    metrics=validate(model,DataLoader(Subset(val,range(8)),batch_size=8),xs,rs,torch.device('cpu'),require_real_ais=False)
    assert np.isfinite(metrics['ade_nm']) and metrics['real_ais_ade_nm'] is None
    with pytest.raises(ValueError,match='Real AIS validation metadata unavailable'):
        validate(model,DataLoader(Subset(val,range(8)),batch_size=8),xs,rs,torch.device('cpu'))
    assert checkpoint_improved(float('inf'),.1,0) and not checkpoint_improved(float('inf'),.1,1)
    with pytest.raises(ValueError):checkpoint_improved(float('inf'),float('nan'),0)

def test_smoke_resume_and_fingerprints():
    state=json.loads((SMOKE/'status.json').read_text(encoding='utf-8'))
    assert state['state']=='SMOKE_ONLY' and state['epoch']==2 and state['identity']['mode']=='SMOKE'
    assert state['identity']['train_ids']==state['scaler_train_ids_sha256']
    from src.training.yanglei_cv import digest
    for name,expected in state['hashes'].items():assert digest(SMOKE/name)==expected
    assert not (SMOKE/'oof.npz').exists()

def test_manifest_mismatch_rejected(tmp_path):
    (tmp_path/'SHA256SUMS.txt').write_text('invalid',encoding='utf-8')
    with pytest.raises(ValueError,match='fingerprint mismatch'):verify_inputs(tmp_path,DATA)

def test_oof_export_smoke_subset(datasets):
    import importlib.util
    path=Path(__file__).resolve().parents[2]/'scripts'/'run_yanglei_cv.py'
    spec=importlib.util.spec_from_file_location('yanglei_runner_for_test',path)
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    xs=TrainOnlyScaler.load(SMOKE/'x_scaler.json');rs=TrainOnlyScaler.load(SMOKE/'residual_scaler.json')
    state=torch.load(SMOKE/'best.pt',map_location='cpu',weights_only=False)
    model=ResidualGRU();model.load_state_dict(state['model'])
    out=mod.predict(model,Subset(datasets[1],range(8)),xs,rs,torch.device('cpu'))
    assert out['prediction_common_en_nm'].shape==(8,15,2)
    assert len(set(out['episode_id']))==4
    assert all(list(out['vessel']).count(c)==4 for c in ['A','B'])
    assert not set(out['episode_id']) & set(pd.read_csv(MANIFEST/'dataset_view.csv').query("author_split == 'test'").episode_id)

def test_verified_skip_and_mismatch_fail_closed(tmp_path,monkeypatch,capsys):
    import importlib.util
    from types import SimpleNamespace
    path=Path(__file__).resolve().parents[2]/'scripts'/'run_yanglei_cv.py'
    spec=importlib.util.spec_from_file_location('yanglei_runner_skip_test',path)
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    class Dummy:
        def __init__(self,*args,**kwargs):pass
    monkeypatch.setattr(mod,'YangLeiFoldDataset',Dummy)
    monkeypatch.setattr(mod,'identity',lambda *args:{'fixture':'FULL'})
    folder=tmp_path/'fold_1';folder.mkdir()
    files=['x_scaler.json','residual_scaler.json','latest.pt','run_config.yaml','best.pt','oof.npz','history.json','best_metrics.json']
    for name in files:(folder/name).write_text('synthetic fixture',encoding='utf-8')
    status={'state':'COMPLETE','identity':{'fixture':'FULL'},'hashes':{n:mod.digest(folder/n) for n in files}}
    (folder/'status.json').write_text(json.dumps(status),encoding='utf-8')
    args=SimpleNamespace(output_dir=str(tmp_path),dataset_root='unused',manifest_dir='unused',device='cpu',smoke=False,dry_run=False,resume=False)
    mod.run_fold(args,1,{})
    assert 'SKIPPED_VERIFIED' in capsys.readouterr().out
    (folder/'latest.pt').write_text('corrupted',encoding='utf-8')
    with pytest.raises(ValueError,match='fingerprint mismatch'):mod.run_fold(args,1,{})
