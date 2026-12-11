import importlib.util
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

script=Path(__file__).resolve().parents[2]/'scripts/benchmark_yanglei_author_test.py'
spec=importlib.util.spec_from_file_location('test_benchmark07',script);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

def mapping_fixture():
    rows=[]
    for i in range(2400):
        for vessel in ('A','B'):
            rows.append({'episode_id':i,'vessel':vessel,'vessel_id':str(i)+vessel,'author_split':'train' if i<1680 else 'test','stored_split':'train'})
    return pd.DataFrame(rows),pd.DataFrame({'episode_id':np.arange(1680),'role':'validation'})

def test_authorization_rejected_before_io(tmp_path):
    with pytest.raises(PermissionError):m.run(tmp_path/'out',False,'cpu')
    assert not (tmp_path/'out').exists()

def test_mapping_disjoint_and_pairs():
    view,folds=mapping_fixture();out,dev,test=m.validate_mapping(view,folds)
    assert len(out)==1440 and len(dev)==1680 and len(test)==720 and not dev&test
    bad=folds.copy();bad.loc[0,'episode_id']=2000
    with pytest.raises(ValueError,match='leakage'):m.validate_mapping(view,bad)
    bad=view.copy();bad.loc[0,'vessel']='B'
    with pytest.raises(ValueError):m.validate_mapping(bad,folds)

def test_metrics_threshold_and_acceptance():
    a=m.calculate_metrics([1,1,0,0],[.555,.8,.555,.1],.555)
    assert (a['tp'],a['fp'],a['tn'],a['fn'])==(2,1,1,0)
    b=m.calculate_metrics([1,1,0,0],[.495,.9,.2,.1],.495)
    result=m.acceptance({'CV':a,'M5a':b},{'m5a_ade_nm':.8,'cv_ade_nm':1.0},{'CV':0,'M5a':0})
    assert result['technical']=='PASS' and result['scientific']=='BENCHMARK_PASS'
    assert m.calculate_metrics([1,1],[.6,.7],.5)['roc_auc'] is None

def test_reuse_without_inference(tmp_path,monkeypatch):
    view,folds=mapping_fixture();mapping,_,_=m.validate_mapping(view,folds)
    monkeypatch.setattr(m,'preflight',lambda:(mapping,None,None,{'fixture':'synthetic','thresholds':{'CV':.555,'M5a':.495}}))
    eid=mapping.episode_id.to_numpy()[::2];y=eid%2
    table=pd.DataFrame({'episode_id':eid,'label':y,'scenario':np.tile(['crossing_port','crossing_starboard','head_on','overtaking'],180),'cv_score':np.where(y,.8,.1),'m5a_score':np.where(y,.8,.1),'cv_ade_nm':.1,'cv_fde_nm':.2,'m5a_ade_nm':.1,'m5a_fde_nm':.2})
    monkeypatch.setattr(m,'score_once',lambda *a:(table,np.zeros((1440,15,2)),np.zeros((1440,15,2)),{'CV':0,'M5a':0}))
    m.run(tmp_path,True,'cpu')
    monkeypatch.setattr(m,'score_once',lambda *a:pytest.fail('inference repeated'))
    m.run(tmp_path,True,'cpu')
    (tmp_path/'scenario_metrics.csv').write_text('bad')
    with pytest.raises(ValueError,match='artifact integrity'):m.run(tmp_path,True,'cpu')
