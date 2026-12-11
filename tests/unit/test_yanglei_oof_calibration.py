import importlib.util
import json
from fractions import Fraction
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

path=Path(__file__).resolve().parents[2]/'scripts'/'calibrate_yanglei_oof.py'
spec=importlib.util.spec_from_file_location('yanglei_calibration',path)
c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)

def test_grid_counts_comparator_and_exact_ties():
    s,k=c.selection(np.array([0.5,0.5,0.1,0.1]),np.array([1,1,0,0]))
    assert len(s)==201 and s[100]['tp']==2 and s[100]['fp']==0
    assert k==21  # 0.105 is the lowest threshold with F1=1 and recall=1
    assert c.metrics([1,1,0,0],[.5,.5,.1,.1],100)['tp']==2

def test_no_feasible_and_invalid_inputs():
    sweep,k=c.selection([.1,.2],[0,0]);assert k is None and not any(x['feasible'] for x in sweep)
    with pytest.raises(ValueError):c.selection([float('nan')],[1])

def test_identity_join_and_author_test_rejection():
    ids=np.arange(1680);meta=pd.DataFrame({'episode_id':ids,'high_risk_label':ids%2,'scenario':'head_on'})
    view=pd.DataFrame([{'episode_id':i,'vessel':v,'vessel_id':f'{i}_{v}'} for i in ids for v in ('A','B')])
    oof=view.sample(frac=1,random_state=1).copy();folds=pd.DataFrame({'episode_id':ids,'role':'validation'})
    assert len(c.validate_identity(oof,view,meta,folds,{9999}))==3360
    with pytest.raises(ValueError,match='metadata'):c.validate_identity(oof,view,meta,folds,{0})
    bad=oof.copy();bad.iloc[0,bad.columns.get_loc('vessel_id')]='wrong'
    with pytest.raises(ValueError,match='join'):c.validate_identity(bad,view,meta,folds,{9999})

def test_reuse_and_corruption_rejected(tmp_path,monkeypatch):
    monkeypatch.setattr(c,'provenance',lambda:([{'fixture':'synthetic'}],None))
    ids=np.arange(1680);y=ids%2
    data=pd.DataFrame({'episode_id':ids,'high_risk_label':y,'scenario':'head_on','cv_score':np.where(y,.8,.1),'m5a_score':np.where(y,.7,.2),'cv_ade_nm':.1,'cv_fde_nm':.2,'m5a_ade_nm':.1,'m5a_fde_nm':.2})
    mapping=pd.DataFrame({'episode_id':np.repeat(ids,2),'vessel':np.tile(['A','B'],1680),'vessel_id':['x']*3360})
    monkeypatch.setattr(c,'build_scores',lambda _: (data,np.zeros((3360,15,2)),mapping))
    c.run(tmp_path)
    monkeypatch.setattr(c,'build_scores',lambda _:pytest.fail('score rerun'))
    monkeypatch.setattr(c,'selection',lambda *args,**kwargs:pytest.fail('threshold sweep rerun'))
    c.run(tmp_path)
    (tmp_path/'threshold_sweep.csv').write_text('tampered',encoding='utf8')
    with pytest.raises(ValueError,match='completed artifact mismatch'):c.run(tmp_path)
