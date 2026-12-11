"""Development-only Yang Lei OOF calibration; no model inference or Test targets."""
import argparse, csv, hashlib, json, os, re, sys
from fractions import Fraction
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import numpy as np
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score,average_precision_score
from src.models.kinematics import cv_displacement,project_forecast
from src.training.engine import severe_qc, checkpoint_improved
from src.training.yanglei_cv import digest, verify_inputs, DATASET_SUMS_SHA256
from src.protocol.calibration_primitives import CountMetrics

DATA=Path(os.environ.get('AIT3040_DATASET_ROOT', '__AIT3040_DATASET_ROOT_REQUIRED__'))
TASK02=Path(os.environ.get('AIT3040_TASK02_DIR', '__AIT3040_TASK02_DIR_REQUIRED__'))
TRAIN=Path(os.environ.get('AIT3040_CV_DIR', '__AIT3040_CV_DIR_REQUIRED__'))
META=Path(os.environ.get('AIT3040_DEVELOPMENT_METADATA', '__AIT3040_DEVELOPMENT_METADATA_REQUIRED__'))
OLD=Path(os.environ.get('AIT3040_HISTORICAL_ADAPTER', '__AIT3040_HISTORICAL_ADAPTER_REQUIRED__'))
PINS={'task02_sums':'74a128ccdcf1f8c86a6ec45cbbd57242d29059e8105af54e1dd4d59cb8409c32',
      'view':'33e1ec442d37dfdb707107493901ab4640d5209287000e8753cb340a12809b06',
      'metadata':'05c9f6555d3c29caacc32a4af908314a5f76a538a496b9d4e406a351e00734b4',
      'dataset_sums':'21f6bde168631928e98b6273aaab4e168bfb6eb755599a1fbc1cb8c364611441',
      'historical_adapter':'0c732760843ce1fc458c6fd112a49565f2f4ae08d00d594d20972fce0028fcd3',
      'risk_reference':'8e33effb06d7f2e1fe855b1cb067fb2d27eb3aba9498e2af30be1b387534be7e'}
PROTOCOL={'population':'yang_lei_author_development_1680','grid_k':list(range(201)),'threshold':'k/200',
 'comparator':'>=','recall_min':'9/10','selection':['max_f1','max_recall','min_threshold'],
 'qc_severe_max':0,'real_fpr_gate':'NOT_APPLICABLE','synthetic_recall_gate':'NOT_APPLICABLE',
 'synthetic_close_gate':'NOT_APPLICABLE','historical_comparative_components':{'recall_delta_min':-0.01,'f1_delta_min':-0.01,'ade_ratio_max':1.10,'severe_max':0},
 'd2_whole_status':'NOT_APPLICABLE_SOURCE_SPECIFIC_GATES_ABSENT',
 'metrics_scope':'development_oof_threshold_selected_in_sample_not_independent'}

def save_json(p,obj):
    p=Path(p);t=p.with_suffix(p.suffix+'.tmp');t.write_text(json.dumps(obj,indent=2,allow_nan=False)+'\n',encoding='utf8');os.replace(t,p)

def checked_artifact(root, relative):
    root = Path(root).resolve(strict=True)
    relative = Path(relative)
    if relative.is_absolute() or not relative.parts or any(p in ('', '.', '..') for p in relative.parts):
        raise ValueError('unsafe artifact path')
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError('artifact symlink forbidden')
    if not current.is_file() or not current.resolve().is_relative_to(root):
        raise ValueError('artifact path escapes root or is missing')
    return current


def selection(scores,labels,*,minimum=Fraction(9,10)):
    scores=np.asarray(scores); labels=np.asarray(labels)
    if len(scores)!=len(labels) or not len(scores) or not np.isfinite(scores).all() or not np.isin(labels,[0,1]).all():raise ValueError('invalid scores or labels')
    out=[]; candidates=[]
    for k in range(201):
        pred=scores>=k/200;pos=labels==1
        tp=int((pred&pos).sum());fp=int((pred&~pos).sum());fn=int((~pred&pos).sum());tn=int((~pred&~pos).sum())
        c=CountMetrics(tp,fp,fn,tn);recall=c.ratio('recall');f1=c.ratio('f1');precision=c.ratio('precision');fpr=c.ratio('fpr')
        feasible=recall is not None and recall>=minimum and f1 is not None
        out.append({'k':k,'threshold':k/200,'tp':tp,'fp':fp,'tn':tn,'fn':fn,'recall':float(recall) if recall is not None else None,'f1':float(f1) if f1 is not None else None,'precision':float(precision) if precision is not None else None,'fpr':float(fpr) if fpr is not None else None,'feasible':feasible})
        if feasible:candidates.append((f1,recall,-k,k))
    return out,(max(candidates)[-1] if candidates else None)

def validate_identity(oof, view, meta, folds, test_ids):
    if len(meta)!=1680 or meta.episode_id.duplicated().any() or set(meta.episode_id)&test_ids:raise ValueError('invalid development metadata')
    if len(oof)!=3360 or oof.duplicated(['episode_id','vessel']).any():raise ValueError('invalid OOF identities')
    if set(oof.episode_id)!=set(meta.episode_id) or set(oof.episode_id)&test_ids:raise ValueError('OOF/Test boundary')
    if not oof.groupby('episode_id').vessel.agg(lambda z:len(z)==2 and set(z)=={'A','B'}).all():raise ValueError('OOF A/B mismatch')
    if not set(view.episode_id)==set(meta.episode_id) or len(view)!=3360 or view.duplicated(['episode_id','vessel']).any():raise ValueError('view mismatch')
    j=oof.merge(view,on=['episode_id','vessel','vessel_id'],validate='one_to_one')
    if len(j)!=3360 or set(folds[folds.role=='validation'].episode_id)!=set(meta.episode_id):raise ValueError('identity join mismatch')
    return j

def metrics(labels,scores,k):
    y=np.asarray(labels,dtype=int);pred=np.asarray(scores)>=k/200
    tp=int(((y==1)&pred).sum());fn=int(((y==1)&~pred).sum());fp=int(((y==0)&pred).sum());tn=int(((y==0)&~pred).sum())
    c=CountMetrics(tp,fp,fn,tn);result={'support':len(y),'positive':int(y.sum()),'negative':int((1-y).sum()),'tp':tp,'fp':fp,'tn':tn,'fn':fn,'accuracy':(tp+tn)/len(y)}
    for metric in ('precision','recall','f1','fpr'):
        val=c.ratio(metric);result[metric]=float(val) if val is not None else None
    result['roc_auc']=float(roc_auc_score(y,scores)) if len(set(y))==2 else None
    result['average_precision']=float(average_precision_score(y,scores)) if y.sum()>0 else None
    return result

def provenance():
    first = json.loads((TRAIN/'fold_1/status.json').read_text(encoding='utf8'))
    if first['identity']['dependencies'].get('src/training/yanglei_cv.py') != PINS['historical_adapter']:
        return new_run_provenance()
    for p,key in [(TASK02/'SHA256SUMS.txt','task02_sums'),(TASK02/'dataset_view.csv','view'),(META,'metadata'),(DATA/'manifests/checksums_sha256.txt','dataset_sums'),(OLD,'historical_adapter'),(ROOT/'src/risk/reference_v4/risk_pipeline.py','risk_reference')]:
        if digest(p)!=PINS[key]:raise ValueError('pin mismatch '+key)
    sums={line.split('  ',1)[1]:line.split('  ',1)[0] for line in (TASK02/'SHA256SUMS.txt').read_text(encoding='utf8').splitlines() if '  ' in line}
    for n in ['fold_manifest.csv','manifest.json']:
        if digest(TASK02/n)!=sums[n]:raise ValueError('task02 input mismatch '+n)
    ds={line.split('  ',1)[1]:line.split('  ',1)[0] for line in (DATA/'manifests/checksums_sha256.txt').read_text(encoding='utf8').splitlines() if '  ' in line}
    for split,n in [('train',1440),('validation',835),('test',1320)]:
        paths=[f'{split}/data/{split}_{n}.parquet',f'{split}/tensors/X_unscaled.npy',
               f'{split}/tensors/target_EN_nm.npy',f'{split}/tensors/anchor_positions_EN_nm.npy']
        for rel in paths:
            if digest(DATA/rel)!=ds[rel]:raise ValueError('source mismatch '+rel)
    records=[];oofs=[]
    for k in range(1,6):
        folder=TRAIN/f'fold_{k}';s=json.loads((folder/'status.json').read_text(encoding='utf8'));ident=s['identity'];gen=folder/s['generation']
        if s['state']!='COMPLETE' or ident['fold']!=k or ident['mode']!='FULL' or ident['task02_sums']!=PINS['task02_sums'] or ident['dataset_sums']!=PINS['dataset_sums'] or ident['dependencies']['src/training/yanglei_cv.py']!=PINS['historical_adapter']:raise ValueError('fold identity invalid')
        for name,h in s['hashes'].items():
            if digest(folder/name)!=h:raise ValueError('fold hash mismatch')
        for name,h in ident['dependencies'].items():
            if name!='src/training/yanglei_cv.py' and digest(ROOT/name)!=h:raise ValueError('historical source mismatch '+name)
        needed=['best.pt','latest.pt','oof.npz','best_metrics.json','history.json']
        if any(s['generation']+'/'+n not in s['hashes'] for n in needed):raise ValueError('missing fold artifact')
        best=torch.load(gen/'best.pt',map_location='cpu',weights_only=False)
        if best['identity']!=ident or best['epoch']!=s['best_epoch']:raise ValueError('best checkpoint mismatch')
        with np.load(gen/'oof.npz',allow_pickle=False) as z:
            if z['prediction_common_en_nm'].shape!=(672,15,2) or not np.isfinite(z['prediction_common_en_nm']).all() or z['severe_qc'].any():raise ValueError('OOF shape/QC invalid')
            oofs.append(pd.DataFrame({'episode_id':z['episode_id'],'vessel':z['vessel'],'vessel_id':z['vessel_id'],'fold':k,'forecast':list(z['prediction_common_en_nm'])}))
        records.append({'fold':k,'status_sha256':digest(folder/'status.json'),'best_sha256':digest(gen/'best.pt'),'oof_sha256':digest(gen/'oof.npz')})
    return records,pd.concat(oofs,ignore_index=True)


def new_run_provenance():
    """Validate new fold artifacts against the pinned author view and source tree."""
    from scripts.run_yanglei_cv import dependencies
    from src.models.scalers import TrainOnlyScaler
    from src.models.m5a import ResidualGRU
    if digest(ROOT/'src/risk/reference_v4/risk_pipeline.py') != PINS['risk_reference']:
        raise ValueError('risk reference fingerprint mismatch')
    verify_inputs(TASK02, DATA)
    view = pd.read_csv(TASK02/'dataset_view.csv', usecols=['episode_id', 'author_split', 'vessel', 'vessel_id'])
    folds = pd.read_csv(TASK02/'fold_manifest.csv')
    dev = view[view.author_split.isin(['train', 'validation'])]
    test_ids = set(view.loc[view.author_split == 'test', 'episode_id'].astype(int))
    # Stream the pinned view; inspect author role before accessing label/scenario.
    # Test identity is permitted for partition checks, but Test labels are not consumed.
    allowed_meta = []
    with (TASK02/'dataset_view.csv').open(encoding='utf8', newline='') as stream:
        for row in csv.DictReader(stream):
            if row['author_split'] in ('train', 'validation'):
                allowed_meta.append({'episode_id':int(row['episode_id']),
                                     'high_risk_label':int(row['high_risk_label']), 'scenario':row['scenario']})
    expected_meta = pd.DataFrame(allowed_meta).drop_duplicates().sort_values('episode_id').reset_index(drop=True)
    metadata = pd.read_csv(META)[['episode_id', 'high_risk_label', 'scenario']].sort_values('episode_id').reset_index(drop=True)
    if len(metadata) != 1680 or metadata.episode_id.duplicated().any() or not metadata.equals(expected_meta):
        raise ValueError('development metadata differs from verified author view')
    sums = {line.split('  ', 1)[1]: line.split('  ', 1)[0] for line in (DATA/'manifests/checksums_sha256.txt').read_text().splitlines() if '  ' in line}
    for split, count in [('train',1440), ('validation',835), ('test',1320)]:
        rel = f'{split}/data/{split}_{count}.parquet'
        if rel not in sums or digest(DATA/rel) != sums[rel]:
            raise ValueError('data source fingerprint mismatch: '+rel)
    expected_deps = dependencies()
    records, oofs = [], []
    for k in range(1, 6):
        folder = TRAIN/f'fold_{k}'
        status = json.loads((folder/'status.json').read_text(encoding='utf8'))
        ident = status['identity']
        generation = status['generation']
        if (folder.is_symlink() or not re.fullmatch(r'epochs/e[0-9]{4}_[0-9a-f]{8}', generation) or
            int(generation[8:12]) != status['epoch']):
            raise ValueError('unsafe fold generation path')
        gen = folder/generation
        parts = folds[folds.fold == k]
        train_ids = set(parts.loc[parts.role == 'train', 'episode_id'].astype(int))
        val_ids = set(parts.loc[parts.role == 'validation', 'episode_id'].astype(int))
        id_hash = lambda ids: hashlib.sha256(('\n'.join(map(str, sorted(ids)))+'\n').encode()).hexdigest()
        if (status['state'] != 'COMPLETE' or ident['fold'] != k or ident['mode'] != 'FULL' or
            ident['task02_sums'] != digest(TASK02/'SHA256SUMS.txt') or ident['dataset_sums'] != DATASET_SUMS_SHA256 or
            ident['dependencies'] != expected_deps or ident['train_ids'] != id_hash(train_ids) or
            ident['validation_ids'] != id_hash(val_ids) or status.get('scaler_train_ids_sha256') != id_hash(train_ids)):
            raise ValueError('new fold identity mismatch')
        required = ['x_scaler.json', 'residual_scaler.json', 'run_config.yaml'] + [generation+'/'+n for n in ('best.pt','latest.pt','oof.npz','best_metrics.json','history.json')]
        for name in required:
            if name not in status['hashes'] or digest(checked_artifact(folder, name)) != status['hashes'][name]:
                raise ValueError('new fold artifact mismatch: '+name)
        for name in status['hashes']:
            if digest(checked_artifact(folder, name)) != status['hashes'][name]:
                raise ValueError('new fold artifact checksum mismatch')
        if digest(folder/'run_config.yaml') != digest(ROOT/'configs/model_config.yaml'):
            raise ValueError('new fold model configuration mismatch')
        TrainOnlyScaler.load(folder/'x_scaler.json'); TrainOnlyScaler.load(folder/'residual_scaler.json')
        metrics = json.loads((gen/'best_metrics.json').read_text())
        if metrics['severe_vessels'] != 0 or not np.isfinite(metrics['ade_nm']):
            raise ValueError('new fold best checkpoint failed QC')
        history = json.loads((gen/'history.json').read_text(encoding='utf8'))
        if (len(history) != status['epoch'] or not 1 <= status['best_epoch'] <= status['epoch'] <= 45 or
            [row['epoch'] for row in history] != list(range(1, status['epoch']+1))):
            raise ValueError('new fold training history mismatch')
        if status['epoch'] < 45 and (status['epoch'] < 25 or status['epoch'] - status['best_epoch'] < 8):
            raise ValueError('new fold stopped outside early stopping protocol')
        selected_ade, selected_epoch, bad_epochs = float('inf'), None, 0
        for row in history:
            validation = row['validation']
            if checkpoint_improved(selected_ade, validation['ade_nm'], validation['severe_vessels']):
                selected_ade, selected_epoch, bad_epochs = validation['ade_nm'], row['epoch'], 0
            else:
                bad_epochs += 1
        if selected_epoch != status['best_epoch'] or selected_ade != metrics['ade_nm']:
            raise ValueError('new fold checkpoint selection mismatch')
        best = torch.load(gen/'best.pt', map_location='cpu', weights_only=False)
        if best['identity'] != ident or best['epoch'] != status['best_epoch']:
            raise ValueError('new fold checkpoint identity mismatch')
        latest = torch.load(gen/'latest.pt', map_location='cpu', weights_only=False)
        if (latest.get('identity') != ident or latest.get('epoch') != status['epoch'] or
            latest.get('best_epoch') != status['best_epoch'] or latest.get('history') != history or
            latest.get('best') != metrics['ade_nm'] or latest.get('bad') != bad_epochs or
            not isinstance(latest.get('optimizer'), dict)):
            raise ValueError('new fold latest checkpoint identity mismatch')
        model = ResidualGRU()
        model.load_state_dict(best['model'], strict=True)
        if sum(p.numel() for p in model.parameters()) != 15390 or not all(torch.isfinite(p).all() for p in model.parameters()):
            raise ValueError('new fold checkpoint model invalid')
        with np.load(gen/'oof.npz', allow_pickle=False) as z:
            if z['prediction_common_en_nm'].shape != (672,15,2) or not np.isfinite(z['prediction_common_en_nm']).all() or z['severe_qc'].any():
                raise ValueError('new OOF shape/QC invalid')
            frame = pd.DataFrame({'episode_id':z['episode_id'], 'vessel':z['vessel'], 'vessel_id':z['vessel_id'], 'fold':k, 'forecast':list(z['prediction_common_en_nm'])})
        if set(frame.episode_id.astype(int)) != val_ids or set(frame.episode_id.astype(int)) & test_ids or frame.duplicated(['episode_id','vessel']).any():
            raise ValueError('new OOF partition mismatch')
        expected = dev[dev.episode_id.isin(val_ids)][['episode_id','vessel','vessel_id']]
        if len(frame.merge(expected, on=['episode_id','vessel','vessel_id'], validate='one_to_one')) != 672:
            raise ValueError('new OOF vessel identity mismatch')
        oofs.append(frame)
        records.append({'fold':k,'status_sha256':digest(folder/'status.json'),'best_sha256':digest(gen/'best.pt'),'oof_sha256':digest(gen/'oof.npz'), 'run_kind':'new'})
    return records, pd.concat(oofs, ignore_index=True)

def build_scores(oof):
    from src.risk.reference_v4 import risk_pipeline as ref
    meta=pd.read_csv(META);mapping=pd.read_csv(TASK02/'dataset_view.csv',usecols=['episode_id','stored_split','encounter_id','encounter_index','vessel','vessel_id','x_row','author_split'])
    test_ids=set(mapping.loc[mapping.author_split=='test','episode_id']);dev=mapping[mapping.author_split.isin(['train','validation'])].copy();folds=pd.read_csv(TASK02/'fold_manifest.csv')
    j=validate_identity(oof,dev,meta,folds,test_ids)
    valid=folds[folds.role=='validation'][['episode_id','fold']]
    a=j.merge(valid,on=['episode_id','fold'],validate='many_to_one')
    if len(a)!=3360:raise ValueError('fold OOF mismatch')
    a=a.merge(meta,on='episode_id',validate='many_to_one',suffixes=('','_meta')).sort_values(['episode_id','vessel']).reset_index(drop=True)
    histories=[];xs=np.empty((3360,10,4),np.float32);anchors=np.empty((3360,2),np.float64);truth=np.empty((3360,15,2),np.float64)
    for storage,group in a.groupby('stored_split'):
        p=DATA/storage/'tensors'; x=np.load(p/'X_unscaled.npy',mmap_mode='r',allow_pickle=False);anc=np.load(p/'anchor_positions_EN_nm.npy',mmap_mode='r',allow_pickle=False);target=np.load(p/'target_EN_nm.npy',mmap_mode='r',allow_pickle=False)
        inds=group.index.to_numpy();slots=(group.vessel=='B').astype(int).to_numpy();idx=group.encounter_index.to_numpy(dtype=int);rows=group.x_row.to_numpy(dtype=int)
        xs[inds]=x[rows];anchors[inds]=anc[idx,slots];truth[inds]=target[idx,slots]
        n={'train':1440,'validation':835,'test':1320}[storage]
        # Dataset predicate admits only Development encounter identities and history columns.
        ids=group.encounter_id.unique().tolist()
        h=pd.read_parquet(DATA/storage/'data'/f'{storage}_{n}.parquet',columns=['encounter_id','vessel','vessel_id','relative_minute','timestamp_utc','anchor_timestamp','SOG','COG','is_history'],filters=[('encounter_id','in',ids),('is_history','==',True)])
        if not set(h.encounter_id)<=set(ids) or len(h)!=len(group)*10:raise ValueError('history boundary or coverage')
        h=h.merge(group[['encounter_id','vessel','vessel_id']].assign(row_index=inds),on=['encounter_id','vessel','vessel_id'],validate='many_to_one').sort_values(['row_index','relative_minute'])
        if not np.array_equal(h.relative_minute.to_numpy(),np.tile(np.arange(-9,1),len(group))) or not (h.timestamp_utc==h.anchor_timestamp+pd.to_timedelta(h.relative_minute,unit='min')).all():raise ValueError('history temporal alignment')
        vals=h[['SOG','COG']].to_numpy(dtype=np.float64).reshape(-1,10,2);histories.append((h.row_index.to_numpy().reshape(-1,10)[:,0],vals))
    hist=np.empty((3360,10,2),np.float64)
    for idx,vals in histories:hist[idx]=vals
    if not all(np.isfinite(z).all() for z in (xs,anchors,truth,hist)):raise ValueError('nonfinite input')
    if (hist[:,:,0]<0).any() or (hist[:,:,0]>50).any() or (hist[:,:,1]<0).any() or (hist[:,:,1]>=360).any():raise ValueError('SOG/COG QC')
    if not np.array_equal(a.vessel.to_numpy().reshape(-1,2),np.tile(['A','B'],(1680,1))):raise ValueError('A/B order')
    m5=np.stack(a.forecast.to_list()).astype(np.float64);ta=torch.from_numpy(anchors);vel=torch.from_numpy(xs[:,-1,2:].astype(np.float64));cv=project_forecast(ta[:,None,:]+cv_displacement(vel),ta,vel).numpy()
    qc_m=severe_qc(torch.from_numpy(m5),ta).numpy();qc_c=severe_qc(torch.from_numpy(cv),ta).numpy()
    if qc_m.any() or qc_c.any():raise ValueError('severe QC > 0')
    paired_x=xs.reshape(-1,2,10,4);paired_anchor=anchors.reshape(-1,2,2);paired_hist=hist.reshape(-1,2,10,2)
    vel_history=paired_x[:,:,:,2:].astype(np.float64);pos=paired_x[:,:,:,:2].astype(np.float64)+paired_anchor[:,:,None,:]
    roles,_=ref.infer_roles(pos,vel_history);rule=ref.rule_component(paired_hist[:,:,:,1],paired_hist[:,:,:,0],roles);feat={'last':paired_anchor,'vel':vel_history,'rule':rule}
    cv_scores,cv_detail=ref.calculate(feat,cv.reshape(-1,2,15,2));mscores,mdetail=ref.calculate(feat,m5.reshape(-1,2,15,2))
    for obj in (cv_scores,mscores):
        if not all(np.isfinite(x).all() for x in obj.values()) or (obj['CC-DRI']<0).any() or (obj['CC-DRI']>1).any():raise ValueError('invalid risk score')
    dc=np.linalg.norm(cv-truth,axis=2);dm=np.linalg.norm(m5-truth,axis=2)
    epi=a.iloc[::2][['episode_id','high_risk_label','scenario']].reset_index(drop=True)
    epi['cv_score']=cv_scores['CC-DRI'];epi['m5a_score']=mscores['CC-DRI'];epi['cv_ade_nm']=dc.mean(1).reshape(-1,2).mean(1);epi['m5a_ade_nm']=dm.mean(1).reshape(-1,2).mean(1);epi['cv_fde_nm']=dc[:,-1].reshape(-1,2).mean(1);epi['m5a_fde_nm']=dm[:,-1].reshape(-1,2).mean(1)
    return epi,cv,a[['episode_id','vessel','vessel_id']]

def run(output):
    output=Path(output).resolve();output.mkdir(parents=True,exist_ok=True)
    pp=output/'calibration_protocol.json'
    if pp.exists():
        if json.loads(pp.read_text(encoding='utf8'))!=PROTOCOL:raise ValueError('existing protocol differs')
    else:save_json(pp,PROTOCOL)
    # Protocol and source fingerprint are fixed before any score/threshold inspection.
    records,oof=provenance()
    historical=not records or records[0].get('run_kind') != 'new'
    pins = PINS if historical else {'task02_sums':digest(TASK02/'SHA256SUMS.txt'), 'view':digest(TASK02/'dataset_view.csv'),
                                    'metadata':digest(META), 'dataset_sums':digest(DATA/'manifests/checksums_sha256.txt'),
                                    'risk_reference':digest(ROOT/'src/risk/reference_v4/risk_pipeline.py')}
    fp={'pins':pins,'protocol_sha256':digest(pp),'source_sha256':digest(Path(__file__)),
        'risk_source_sha256':digest(ROOT/'src/risk/reference_v4/risk_pipeline.py'),'folds':records}
    ip=output/'input_fingerprint.json'
    if ip.exists():
        if json.loads(ip.read_text(encoding='utf8'))!=fp:raise ValueError('input fingerprint mismatch')
    else:save_json(ip,fp)
    scorefile=output/'risk_scores.csv';cvfile=output/'cv_predictions.npz';scorestatus=output/'score_status.json'
    if scorestatus.exists():
        st=json.loads(scorestatus.read_text());
        if st['input_sha256']!=digest(ip) or st['scores_sha256']!=digest(scorefile) or st['cv_sha256']!=digest(cvfile):raise ValueError('saved scoring fingerprint mismatch')
        table=pd.read_csv(scorefile)
    else:
        if scorefile.exists() or cvfile.exists():raise ValueError('incomplete scoring files; do not overwrite')
        table,cv,ids=build_scores(oof)
        temp=scorefile.with_suffix('.tmp');table.to_csv(temp,index=False);os.replace(temp,scorefile)
        temp=output/'cv_predictions.tmp.npz';np.savez_compressed(temp,episode_id=ids.episode_id.to_numpy(),vessel=ids.vessel.to_numpy(dtype=str),vessel_id=ids.vessel_id.to_numpy(dtype=str),prediction_common_en_nm=cv);os.replace(temp,cvfile)
        save_json(scorestatus,{'state':'COMPLETE','input_sha256':digest(ip),'scores_sha256':digest(scorefile),'cv_sha256':digest(cvfile),'severe_qc':0,'risk_engine_executions':2})
    if (output/'completion.json').exists():
        st=json.loads((output/'completion.json').read_text());
        for n,h in st['artifacts'].items():
            if digest(output/n)!=h:raise ValueError('completed artifact mismatch')
        print(json.dumps({'status':'REUSED','output':str(output)}));return
    labels=table.high_risk_label.to_numpy(dtype=int); selected={};overall={};scenarios=[];sweeps=[]
    for model,col in [('CV','cv_score'),('M5a','m5a_score')]:
        sweep,k=selection(table[col],labels);sweeps.extend(dict(model=model,**x) for x in sweep)
        selected[model]={'status':'PASS' if k is not None else 'NOT_FEASIBLE','k':k,'threshold':k/200 if k is not None else None}
        if k is not None:
            overall[model]=metrics(labels,table[col],k)
            for scene,g in table.groupby('scenario'):scenarios.append({'model':model,'scenario':scene,**metrics(g.high_risk_label,g[col],k)})
    cal=output/'calibration_results.json';sweepfile=output/'threshold_sweep.csv';scenariofile=output/'scenario_metrics.csv'
    if any(p.exists() for p in (cal,sweepfile,scenariofile)):raise ValueError('partial calibration output; no overwrite')
    result={'selected':selected,'overall':overall,'trajectory':{key:float(table[key].mean()) for key in ('cv_ade_nm','cv_fde_nm','m5a_ade_nm','m5a_fde_nm')},'severe_qc':0,'scope':'OOF development threshold selection; not independent','gates':{'real_fpr':'NOT_APPLICABLE','synthetic_recall':'NOT_APPLICABLE','synthetic_close':'NOT_APPLICABLE','legacy_D2':'NOT_APPLICABLE_SOURCE_SPECIFIC_GATES_ABSENT'}}
    if all(selected[x]['k'] is not None for x in ('CV','M5a')):
        result['legacy_comparable_components']={'recall_delta_m5a_minus_cv':overall['M5a']['recall']-overall['CV']['recall'],'f1_delta_m5a_minus_cv':overall['M5a']['f1']-overall['CV']['f1'],'ade_ratio':result['trajectory']['m5a_ade_nm']/result['trajectory']['cv_ade_nm']}
    save_json(cal,result);pd.DataFrame(sweeps).to_csv(sweepfile,index=False);pd.DataFrame(scenarios).to_csv(scenariofile,index=False)
    names=['calibration_protocol.json','input_fingerprint.json','risk_scores.csv','cv_predictions.npz','score_status.json','calibration_results.json','threshold_sweep.csv','scenario_metrics.csv']
    save_json(output/'completion.json',{'state':'COMPLETE' if all(x['status']=='PASS' for x in selected.values()) else 'NOT_FEASIBLE','artifacts':{n:digest(output/n) for n in names}})
    (output/'SHA256SUMS.txt').write_text(''.join(f'{digest(output/n)}  {n}\n' for n in names+['completion.json']),encoding='utf8')
    print(json.dumps(result,indent=2))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output-dir',required=True);parser.add_argument('--dataset-root', default=str(DATA));parser.add_argument('--manifest-dir', default=str(TASK02));parser.add_argument('--cv-dir', default=str(TRAIN));parser.add_argument('--development-metadata', default=str(META));parser.add_argument('--historical-adapter', default=str(OLD));args=parser.parse_args();DATA=Path(args.dataset_root).resolve();TASK02=Path(args.manifest_dir).resolve();TRAIN=Path(args.cv_dir).resolve();META=Path(args.development_metadata).resolve();OLD=Path(args.historical_adapter).resolve();
    if '__AIT3040_' in str(args.dataset_root): parser.error('--dataset-root or corresponding AIT3040 environment variable is required')
    if '__AIT3040_' in str(args.manifest_dir): parser.error('--manifest-dir or corresponding AIT3040 environment variable is required')
    if '__AIT3040_' in str(args.cv_dir): parser.error('--cv-dir or corresponding AIT3040 environment variable is required')
    if '__AIT3040_' in str(args.development_metadata): parser.error('--development-metadata or corresponding AIT3040 environment variable is required')
    if '__AIT3040_' in str(args.historical_adapter):
        first=json.loads((TRAIN/'fold_1/status.json').read_text(encoding='utf8'))
        if first['identity']['dependencies'].get('src/training/yanglei_cv.py') == PINS['historical_adapter']:
            parser.error('--historical-adapter is required to verify the historical run')
    run(args.output_dir)
