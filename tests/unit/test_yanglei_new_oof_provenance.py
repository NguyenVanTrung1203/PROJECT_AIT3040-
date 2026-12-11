import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import torch

from scripts import calibrate_yanglei_oof as calibration
from scripts import run_yanglei_final as final
from scripts import benchmark_yanglei_author_test as benchmark
from scripts.run_yanglei_cv import dependencies
from src.training import yanglei_cv as adapter
from src.models.m5a import ResidualGRU


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ids_sha(ids):
    return hashlib.sha256(('\n'.join(map(str, sorted(ids))) + '\n').encode()).hexdigest()


def test_new_cv_oof_provenance_and_tampering(tmp_path, monkeypatch):
    data, manifest, train = (tmp_path / x for x in ('dataset', 'manifest', 'cv'))
    manifest.mkdir(); train.mkdir(); (data / 'manifests').mkdir(parents=True)
    sources, sums = [], []
    for split, count in [('train', 1440), ('validation', 835), ('test', 1320)]:
        names = ['encounter_tensor_index.csv', 'vessel_tensor_index.csv', 'X_unscaled.npy',
                 'target_GRU_displacement_nm.npy', 'target_EN_nm.npy', 'anchor_positions_EN_nm.npy']
        for name in names:
            rel = f'{split}/tensors/{name}'; path = data / rel
            path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(rel.encode())
            sources.append({'path': rel, 'sha256': sha(path)}); sums.append((sha(path), rel))
        rel = f'{split}/data/{split}_{count}.parquet'; path = data / rel
        path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(rel.encode()); sums.append((sha(path), rel))
    (data/'manifests/checksums_sha256.txt').write_text(''.join(f'{h}  {n}\n' for h,n in sums))
    dataset_sha = sha(data/'manifests/checksums_sha256.txt')
    monkeypatch.setattr(adapter, 'DATASET_SUMS_SHA256', dataset_sha)
    monkeypatch.setattr(calibration, 'DATASET_SUMS_SHA256', dataset_sha)
    view = pd.DataFrame([{'episode_id': i, 'author_split': 'train' if i < 1440 else ('validation' if i < 1680 else 'test'),
                          'stored_split':'train', 'encounter_id':f'e{i}', 'encounter_index':i, 'x_row':2*i+(v=='B'),
                          'vessel': v, 'vessel_id': f'{i}-{v}', 'high_risk_label': i % 2, 'scenario': 'head_on'}
                         for i in range(2400) for v in ('A', 'B')])
    view.to_csv(manifest/'dataset_view.csv', index=False)
    monkeypatch.setattr(adapter, 'CANONICAL_VIEW_SHA256', sha(manifest/'dataset_view.csv'))
    folds = pd.DataFrame([{'fold': k, 'episode_id': i, 'role': 'validation' if (k-1)*336 <= i < k*336 else 'train'}
                          for k in range(1, 6) for i in range(1680)])
    folds.to_csv(manifest/'fold_manifest.csv', index=False)
    (manifest/'manifest.json').write_text(json.dumps({'source_files': sources, 'new_run': True}))
    (manifest/'SHA256SUMS.txt').write_text(''.join(f'{sha(manifest/n)}  {n}\n' for n in ('dataset_view.csv','fold_manifest.csv','manifest.json')))
    meta = tmp_path/'metadata.csv'
    view[view.author_split != 'test'][['episode_id','high_risk_label','scenario']].drop_duplicates().to_csv(meta,index=False)
    monkeypatch.setattr(calibration, 'DATA', data); monkeypatch.setattr(calibration, 'TASK02', manifest)
    monkeypatch.setattr(calibration, 'TRAIN', train); monkeypatch.setattr(calibration, 'META', meta)
    deps = dependencies()
    for k in range(1, 6):
        folder = train/f'fold_{k}'; generation = 'epochs/e0025_12345678'; gen = folder/generation
        gen.mkdir(parents=True)
        part = folds[folds.fold == k]
        tr = set(part[part.role == 'train'].episode_id); va = set(part[part.role == 'validation'].episode_id)
        ident = {'fold':k,'mode':'FULL','task02_sums':sha(manifest/'SHA256SUMS.txt'), 'dataset_sums':dataset_sha,
                 'dependencies':deps,'train_ids':ids_sha(tr),'validation_ids':ids_sha(va)}
        for name,kind,width in [('x_scaler.json','input',4),('residual_scaler.json','residual',2)]:
            (folder/name).write_text(json.dumps({'version':1,'kind':kind,'mean':[0]*width,'scale':[1]*width}))
        (folder/'run_config.yaml').write_bytes((calibration.ROOT/'configs/model_config.yaml').read_bytes())
        torch.save({'identity':ident,'epoch':17,'model':ResidualGRU().state_dict()},gen/'best.pt')
        metrics={'ade_nm':.1,'severe_vessels':0}
        history=[{'epoch':epoch,'validation':{'ade_nm':.1 if epoch==17 else .2,'severe_vessels':0}} for epoch in range(1,26)]
        history[17]['validation']['ade_nm']=.1-5e-8  # Below the improvement tolerance, so epoch 17 remains selected.
        torch.save({'identity':ident,'epoch':25,'best_epoch':17,'best':.1,'bad':8,'history':history,'optimizer':{}},gen/'latest.pt')
        (gen/'history.json').write_text(json.dumps(history)); (gen/'best_metrics.json').write_text(json.dumps(metrics))
        rows = view[(view.author_split != 'test') & view.episode_id.isin(va)].sort_values(['episode_id','vessel'])
        np.savez(gen/'oof.npz',episode_id=rows.episode_id.to_numpy(),vessel=rows.vessel.to_numpy(dtype=str),
                 vessel_id=rows.vessel_id.to_numpy(dtype=str),prediction_common_en_nm=np.zeros((672,15,2)),severe_qc=np.zeros(672,dtype=bool))
        names=['x_scaler.json','residual_scaler.json','run_config.yaml']+[generation+'/'+x for x in ('best.pt','latest.pt','oof.npz','best_metrics.json','history.json')]
        (folder/'status.json').write_text(json.dumps({'state':'COMPLETE','identity':ident,'best_epoch':17,'epoch':25,'generation':generation,
                          'scaler_train_ids_sha256':ids_sha(tr),'hashes':{n:sha(folder/n) for n in names}}))
    records,oof = calibration.provenance()
    assert len(records)==5 and len(oof)==3360 and all(r['run_kind']=='new' for r in records)
    ids=np.arange(1680); labels=ids % 2
    scores=pd.DataFrame({'episode_id':ids,'high_risk_label':labels,'scenario':'head_on',
                         'cv_score':np.where(labels,.8,.1),'m5a_score':np.where(labels,.7,.2),
                         'cv_ade_nm':.1,'cv_fde_nm':.2,'m5a_ade_nm':.1,'m5a_fde_nm':.2})
    mapping=view[view.author_split != 'test'][['episode_id','vessel','vessel_id']]
    monkeypatch.setattr(calibration,'build_scores',lambda _: (scores,np.zeros((3360,15,2)),mapping))
    cal=tmp_path/'calibration';calibration.run(cal)
    monkeypatch.setattr(final,'CV',train);monkeypatch.setattr(final,'CAL',cal);monkeypatch.setattr(final,'META',meta)
    pins=final.validate_prerequisites(data,manifest)
    assert pins['final_epochs']==17 and set(pins['thresholds'])=={'CV','M5a'}
    final_dir=tmp_path/'final';generation='epochs/e0017_12345678';final_gen=final_dir/generation
    final_gen.mkdir(parents=True)
    for name in ('x_scaler.json','residual_scaler.json','run_config.yaml'):
        (final_dir/name).write_bytes((train/'fold_1'/name).read_bytes())
    fake_data=SimpleNamespace(ids_sha256=ids_sha(range(1680)),train=SimpleNamespace(run_dir=manifest))
    ident=final.identity(fake_data,torch.device('cpu'),pins)
    protocol={'mode':'final','epochs':17,'selection':'median CV best epoch; no final validation',
              'development_ids_sha256':fake_data.ids_sha256,'author_test':'excluded',
              'thresholds':{**pins['thresholds'],'comparator':'>='},'pins':pins}
    (final_dir/'training_protocol.json').write_text(json.dumps(protocol))
    final_history=[{'epoch':epoch,'vessels':3360,'loss':{'total':.1}} for epoch in range(1,18)]
    torch.save({'identity':ident,'epoch':17,'model':ResidualGRU().state_dict(),'history':final_history,'optimizer':{}},final_gen/'latest.pt')
    (final_gen/'history.json').write_text(json.dumps(final_history))
    names=['x_scaler.json','residual_scaler.json','run_config.yaml','training_protocol.json',generation+'/latest.pt',generation+'/history.json']
    (final_dir/'status.json').write_text(json.dumps({'state':'COMPLETE','identity':ident,'epoch':17,'generation':generation,
                                                    'hashes':{n:sha(final_dir/n) for n in names}}))
    for name,value in [('DATA',data),('TASK02',manifest),('CAL',cal),('PKG',final_dir),('CV',train),('META',meta)]:
        monkeypatch.setattr(benchmark,name,value)
    with pytest.raises(PermissionError): benchmark.run(tmp_path/'unauthorized',False,'cpu')
    test_mapping,_,_,package_identity=benchmark.preflight()
    assert len(test_mapping)==1440 and package_identity['kind']=='NEW_RUN'
    test_ids=test_mapping.episode_id.to_numpy()[::2];test_labels=test_ids % 2
    fake_scores=pd.DataFrame({'episode_id':test_ids,'label':test_labels,'scenario':'head_on',
                              'cv_score':np.where(test_labels,.8,.1),'m5a_score':np.where(test_labels,.7,.2),
                              'cv_ade_nm':.1,'cv_fde_nm':.2,'m5a_ade_nm':.1,'m5a_fde_nm':.2})
    monkeypatch.setattr(benchmark,'score_once',lambda *args:(fake_scores,np.zeros((1440,15,2)),np.zeros((1440,15,2)),{'CV':0,'M5a':0}))
    benchmark_dir=tmp_path/'benchmark';benchmark.run(benchmark_dir,True,'cpu')
    saved_protocol=json.loads((benchmark_dir/'benchmark_protocol.json').read_text())
    assert saved_protocol['m5a_threshold']==pins['thresholds']['M5a'] and saved_protocol['models'][1]=='final_M5a_epoch17'
    model_file=final_gen/'latest.pt';model_bytes=model_file.read_bytes();model_file.write_bytes(model_bytes+b'x')
    with pytest.raises(ValueError,match='artifact checksum'): benchmark.preflight()
    model_file.write_bytes(model_bytes)
    results=cal/'calibration_results.json';original=results.read_bytes();results.write_bytes(original+b' ')
    with pytest.raises(ValueError,match='calibration artifact checksum'):
        final.validate_prerequisites(data,manifest)
    results.write_bytes(original)
    altered=json.loads(original); altered['selected']['CV']['k']=1; altered['selected']['CV']['threshold']=.005
    results.write_text(json.dumps(altered))
    completion=cal/'completion.json'; saved_completion=completion.read_bytes(); status=json.loads(saved_completion)
    status['artifacts']['calibration_results.json']=sha(results); completion.write_text(json.dumps(status))
    with pytest.raises(ValueError,match='threshold selection mismatch'):
        final.validate_prerequisites(data,manifest)
    results.write_bytes(original);completion.write_bytes(saved_completion)
    status_path=train/'fold_1/status.json';saved_status=status_path.read_bytes();bad=json.loads(saved_status)
    bad['identity']['train_ids']='0'*64;status_path.write_text(json.dumps(bad))
    with pytest.raises(ValueError,match='fold identity'):
        calibration.provenance()
    status_path.write_bytes(saved_status)
    artifact=train/'fold_1/epochs/e0025_12345678/oof.npz';artifact.write_bytes(artifact.read_bytes()+b'x')
    with pytest.raises(ValueError,match='artifact'):
        calibration.provenance()
