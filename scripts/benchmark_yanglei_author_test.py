"""Explicitly authorized, fixed-protocol Yang Lei author-Test benchmark."""
import argparse, hashlib, json, os, re, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import numpy as np
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score, average_precision_score
from src.models.m5a import ResidualGRU
from src.models.scalers import TrainOnlyScaler
from src.models.pipeline import forecast
from src.models.kinematics import cv_displacement, project_forecast
from src.training.engine import severe_qc
from src.training.yanglei_cv import digest
from src.protocol.calibration_primitives import CountMetrics

DATA=Path(os.environ.get('AIT3040_DATASET_ROOT', '__AIT3040_DATASET_ROOT_REQUIRED__'))
TASK02=Path(os.environ.get('AIT3040_TASK02_DIR', '__AIT3040_TASK02_DIR_REQUIRED__'))
CAL=Path(os.environ.get('AIT3040_CALIBRATION_DIR', '__AIT3040_CALIBRATION_DIR_REQUIRED__'))
PKG=Path(os.environ.get('AIT3040_CANDIDATE_PACKAGE', '__AIT3040_CANDIDATE_PACKAGE_REQUIRED__'))
CV=Path(os.environ.get('AIT3040_CV_DIR', '__AIT3040_CV_DIR_REQUIRED__'))
META=Path(os.environ.get('AIT3040_DEVELOPMENT_METADATA', '__AIT3040_DEVELOPMENT_METADATA_REQUIRED__'))
PINS={'package_manifest':'db02ac43648799019347edab54c47cd41d116d12283f25d674d75f063b592f74',
      'checkpoint':'1df2d50fb365a2f2aafa8d6f88230fc0300b49987c138dfbc9257836d2bb7ce9',
      'task02_sums':'74a128ccdcf1f8c86a6ec45cbbd57242d29059e8105af54e1dd4d59cb8409c32',
      'view':'33e1ec442d37dfdb707107493901ab4640d5209287000e8753cb340a12809b06',
      'dataset_sums':'21f6bde168631928e98b6273aaab4e168bfb6eb755599a1fbc1cb8c364611441',
      'calibration':'19665df45f90912074c26254b3bafdf21361a6258a7afa2309230090fc11ede7',
      'risk':'8e33effb06d7f2e1fe855b1cb067fb2d27eb3aba9498e2af30be1b387534be7e'}
PROTOCOL={'population':'yang_lei_author_test_720','authorization':'USER_TASK07_EXPLICIT',
 'history':10,'horizon':15,'timestep_min':1,'coordinate':'common_EN_nm',
 'models':['CV','final_M5a_epoch45'],'cv_threshold':.555,'m5a_threshold':.495,'comparator':'>=',
 'test_threshold_selection':False,'model_selection_on_test':False,
 'scientific_gates':{'recall_min_both':.9,'m5a_minus_cv_recall_min':-.01,'m5a_minus_cv_f1_min':-.01,'m5a_cv_ade_ratio_max':1.10,'severe_qc_max':0},
 'gate_scope':'User explicitly applies these as fixed Test benchmark criteria; some were calibration gates in T14. Legacy composite D2 not applicable without source-specific groups.',
 'real_fpr_gate':'NOT_APPLICABLE','synthetic_recall_gate':'NOT_APPLICABLE','synthetic_close_gate':'NOT_APPLICABLE',
 'interpretation':'reused author benchmark, not external independent validation'}

def save_json(path,value):
    path=Path(path);tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(json.dumps(value,indent=2,allow_nan=False)+'\n',encoding='utf8');os.replace(tmp,path)

def validate_mapping(view,folds):
    if len(view)!=4800 or view.duplicated(['episode_id','vessel']).any():raise ValueError('mapping row or identity mismatch')
    if not view.groupby('episode_id').vessel.agg(lambda x:len(x)==2 and set(x)=={'A','B'}).all():raise ValueError('A/B mismatch')
    if not view.groupby('episode_id').author_split.nunique().eq(1).all():raise ValueError('split mismatch')
    test=set(view.loc[view.author_split=='test','episode_id']);dev=set(view.loc[view.author_split.isin(['train','validation']),'episode_id'])
    if len(test)!=720 or len(dev)!=1680 or dev&test:raise ValueError('author partition invalid')
    if set(folds.episode_id)!=dev or set(folds.episode_id)&test:raise ValueError('fold partition leakage')
    out=view[view.author_split=='test'].sort_values(['episode_id','vessel']).reset_index(drop=True)
    if len(out)!=1440 or not out.vessel.to_numpy().reshape(-1,2).tolist()==[['A','B']]*720:raise ValueError('pair alignment')
    return out,dev,test

def preflight():
    if (PKG/'status.json').is_file():
        return preflight_new()
    for f,key in [(PKG/'candidate_manifest.json','package_manifest'),(PKG/'training/latest.pt','checkpoint'),(TASK02/'SHA256SUMS.txt','task02_sums'),(TASK02/'dataset_view.csv','view'),(DATA/'manifests/checksums_sha256.txt','dataset_sums'),(CAL/'calibration_results.json','calibration'),(ROOT/'src/risk/reference_v4/risk_pipeline.py','risk')]:
        if digest(f)!=PINS[key]:raise ValueError('pin mismatch: '+key)
    files={}
    for line in (PKG/'SHA256SUMS.txt').read_text(encoding='utf8').splitlines():
        h,n=line.split('  ',1)
        if n in files or Path(n).is_absolute() or '..' in Path(n).parts or digest(PKG/n)!=h:raise ValueError('package integrity')
        files[n]=h
    got={p.relative_to(PKG).as_posix() for p in PKG.rglob('*') if p.is_file()}
    if got!=set(files)|{'SHA256SUMS.txt'}:raise ValueError('package inventory mismatch')
    manifest=json.loads((PKG/'candidate_manifest.json').read_text()); c=json.loads((CAL/'calibration_results.json').read_text())
    if manifest['epoch']!=45 or manifest['checkpoint_sha256']!=PINS['checkpoint'] or manifest['thresholds']['comparison']!='>=' or manifest['thresholds']['CV']!=.555 or manifest['thresholds']['M5a']!=.495:raise ValueError('candidate mismatch')
    if c['selected']['CV']['threshold']!=.555 or c['selected']['M5a']['threshold']!=.495:raise ValueError('calibration mismatch')
    sums={l.split('  ',1)[1]:l.split('  ',1)[0] for l in (TASK02/'SHA256SUMS.txt').read_text().splitlines() if '  ' in l}
    if digest(TASK02/'fold_manifest.csv')!=sums['fold_manifest.csv']:raise ValueError('fold manifest mismatch')
    data_sums={l.split('  ',1)[1]:l.split('  ',1)[0] for l in (DATA/'manifests/checksums_sha256.txt').read_text().splitlines() if '  ' in l}
    for storage,n in [('train',1440),('validation',835),('test',1320)]:
        for rel in (f'{storage}/data/{storage}_{n}.parquet',f'{storage}/tensors/X_unscaled.npy',f'{storage}/tensors/target_EN_nm.npy',f'{storage}/tensors/anchor_positions_EN_nm.npy'):
            if digest(DATA/rel)!=data_sums[rel]:raise ValueError('dataset file fingerprint mismatch: '+rel)
    for n in ['src/models/m5a.py','src/models/scalers.py','src/models/kinematics.py','src/models/pipeline.py','src/training/engine.py','src/risk/reference_v4/risk_pipeline.py']:
        if digest(ROOT/n)!=digest(PKG/'snapshot'/n):raise ValueError('runtime differs from candidate snapshot: '+n)
    scalers=[TrainOnlyScaler.load(PKG/'training'/n) for n in ('x_scaler.json','residual_scaler.json')]
    state=torch.load(PKG/'training/latest.pt',map_location='cpu',weights_only=False);model=ResidualGRU();model.load_state_dict(state['model'])
    if state['epoch']!=45 or sum(p.numel() for p in model.parameters())!=15390 or not all(torch.isfinite(p).all() for p in model.parameters()):raise ValueError('checkpoint invalid')
    view=pd.read_csv(TASK02/'dataset_view.csv',usecols=['episode_id','stored_split','encounter_id','encounter_index','vessel','vessel_id','x_row','author_split'])
    folds=pd.read_csv(TASK02/'fold_manifest.csv');mapping,dev,test=validate_mapping(view,folds)
    if any(s not in ('train','validation','test') for s in mapping.stored_split):raise ValueError('unknown storage')
    return mapping,model,scalers,{'pins':PINS,'package_files':len(files),'author_test_encounters':len(test),'author_test_vessels':len(mapping),'development_encounters':len(dev),'thresholds':{ 'CV':.555,'M5a':.495,'comparator':'>='},'user_authorized':True}


def preflight_new():
    """Validate a fresh final-training output and its upstream calibration chain."""
    from scripts import run_yanglei_final as final
    from scripts.calibrate_yanglei_oof import checked_artifact
    if '__AIT3040_' in str(CV) or '__AIT3040_' in str(META):
        raise ValueError('new run requires CV directory and development metadata')
    final.CV, final.CAL, final.META = CV, CAL, META
    pins = final.validate_new_prerequisites(DATA, TASK02)
    status = json.loads((PKG/'status.json').read_text(encoding='utf8'))
    generation = status.get('generation', '')
    if (not re.fullmatch(r'epochs/e[0-9]{4}_[0-9a-f]{8}', generation) or
        int(generation[8:12]) != status.get('epoch')):
        raise ValueError('final package generation path invalid')
    names = {'x_scaler.json', 'residual_scaler.json', 'run_config.yaml', 'training_protocol.json',
             generation+'/latest.pt', generation+'/history.json'}
    if status.get('state') != 'COMPLETE' or set(status.get('hashes', {})) != names:
        raise ValueError('final package inventory invalid')
    for name, expected in status['hashes'].items():
        if digest(checked_artifact(PKG,name)) != expected:
            raise ValueError('final package artifact checksum mismatch')
    ident = status['identity']
    if (ident.get('kind') != 'YANG_LEI_FINAL_FROM_SCRATCH' or ident.get('pins') != pins or
        ident.get('task02_sums_sha256') != digest(TASK02/'SHA256SUMS.txt') or
        ident.get('epochs') != pins['final_epochs'] or status.get('epoch') != pins['final_epochs']):
        raise ValueError('final package provenance mismatch')
    expected_names=['scripts/run_yanglei_final.py','scripts/run_yanglei_cv.py','src/training/yanglei_cv.py',
                    'src/training/engine.py','src/training/loss.py','src/models/m5a.py','src/models/scalers.py',
                    'src/models/kinematics.py','src/models/pipeline.py','configs/model_config.yaml']
    if ident.get('source_sha256') != {n:digest(ROOT/n) for n in expected_names} or digest(PKG/'run_config.yaml') != digest(ROOT/'configs/model_config.yaml'):
        raise ValueError('final package source/config identity mismatch')
    protocol = json.loads((PKG/'training_protocol.json').read_text(encoding='utf8'))
    if (protocol.get('mode') != 'final' or protocol.get('author_test') != 'excluded' or
        protocol.get('epochs') != pins['final_epochs'] or protocol.get('pins') != pins or
        protocol.get('development_ids_sha256') != ident.get('development_ids_sha256') or
        protocol.get('thresholds') != {**pins['thresholds'], 'comparator': '>='}):
        raise ValueError('final package protocol mismatch')
    state = torch.load(PKG/generation/'latest.pt', map_location='cpu', weights_only=False)
    if state.get('identity') != ident or state.get('epoch') != status['epoch']:
        raise ValueError('final checkpoint identity mismatch')
    history=json.loads((PKG/generation/'history.json').read_text(encoding='utf8'))
    if (state.get('history') != history or len(history) != status['epoch'] or
        [row.get('epoch') for row in history] != list(range(1,status['epoch']+1)) or
        any(row.get('vessels') != 3360 or not np.isfinite(row.get('loss',{}).get('total',float('nan'))) for row in history) or
        not isinstance(state.get('optimizer'),dict)):
        raise ValueError('final checkpoint training history mismatch')
    model = ResidualGRU(); model.load_state_dict(state['model'], strict=True)
    if sum(p.numel() for p in model.parameters()) != 15390 or not all(torch.isfinite(p).all() for p in model.parameters()):
        raise ValueError('final checkpoint model invalid')
    scalers = [TrainOnlyScaler.load(PKG/n) for n in ('x_scaler.json', 'residual_scaler.json')]
    view = pd.read_csv(TASK02/'dataset_view.csv',usecols=['episode_id','stored_split','encounter_id','encounter_index','vessel','vessel_id','x_row','author_split'])
    folds = pd.read_csv(TASK02/'fold_manifest.csv'); mapping,dev,test=validate_mapping(view,folds)
    dev_hash=hashlib.sha256(('\n'.join(map(str, sorted(dev)))+'\n').encode()).hexdigest()
    if ident.get('development_ids_sha256') != dev_hash:
        raise ValueError('final Development identity mismatch')
    return mapping,model,scalers,{'kind':'NEW_RUN','pins':pins,'final_status_sha256':digest(PKG/'status.json'),
        'checkpoint_sha256':digest(PKG/generation/'latest.pt'),'author_test_encounters':len(test),
        'author_test_vessels':len(mapping),'development_encounters':len(dev),
        'thresholds':{**pins['thresholds'],'comparator':'>='},'user_authorized':True}

def calculate_metrics(y,score,threshold):
    y=np.asarray(y,dtype=int);score=np.asarray(score,dtype=float)
    if len(y)==0 or len(y)!=len(score) or not np.isin(y,[0,1]).all() or not np.isfinite(score).all():raise ValueError('invalid metric input')
    pred=score>=threshold;pos=y==1;tp=int((pred&pos).sum());fp=int((pred&~pos).sum());fn=int((~pred&pos).sum());tn=int((~pred&~pos).sum());m=CountMetrics(tp,fp,fn,tn)
    out={'support':len(y),'positive':int(pos.sum()),'negative':int((~pos).sum()),'tp':tp,'fp':fp,'tn':tn,'fn':fn,'accuracy':(tp+tn)/len(y)}
    for k in ('precision','recall','f1','fpr'):
        r=m.ratio(k);out[k]=float(r) if r is not None else None
    out['roc_auc']=float(roc_auc_score(y,score)) if len(set(y))==2 else None
    out['average_precision']=float(average_precision_score(y,score)) if pos.sum() else None
    return out

def acceptance(overall,trajectory,qc):
    cr,mr=overall['CV']['recall'],overall['M5a']['recall']
    cf,mf=overall['CV']['f1'],overall['M5a']['f1']
    gates={'severe_qc_zero':qc['CV']==0 and qc['M5a']==0,
       'cv_recall_ge_0_90':None if cr is None else cr>=.9,
       'm5a_recall_ge_0_90':None if mr is None else mr>=.9,
       'recall_delta_ge_minus_0_01':None if cr is None or mr is None else mr-cr>=-.01,
       'f1_delta_ge_minus_0_01':None if cf is None or mf is None else mf-cf>=-.01,
       'ade_ratio_le_1_10':None if trajectory['cv_ade_nm']<=0 else trajectory['m5a_ade_nm']<=1.1*trajectory['cv_ade_nm']}
    science='BENCHMARK_INCONCLUSIVE' if any(x is None for x in gates.values()) else ('BENCHMARK_PASS' if all(gates.values()) else 'BENCHMARK_FAIL')
    return {'technical':'PASS','scientific':science,'gates':gates,'legacy_D2':'NOT_APPLICABLE','source_specific_gates':'NOT_APPLICABLE'}

def score_once(mapping,model,scalers,device):
    from src.risk.reference_v4 import risk_pipeline as ref
    x=np.empty((1440,10,4),np.float32);anchors=np.empty((1440,2),np.float64);truth=np.empty((1440,15,2),np.float64);hist=np.empty((1440,10,2),np.float64);metadata=[]
    for storage,group in mapping.groupby('stored_split'):
        base=DATA/storage/'tensors';xx=np.load(base/'X_unscaled.npy',mmap_mode='r',allow_pickle=False);aa=np.load(base/'anchor_positions_EN_nm.npy',mmap_mode='r',allow_pickle=False);yy=np.load(base/'target_EN_nm.npy',mmap_mode='r',allow_pickle=False)
        positions=group.index.to_numpy();slot=(group.vessel=='B').astype(int).to_numpy();indices=group.encounter_index.to_numpy(dtype=int)
        x[positions]=xx[group.x_row.to_numpy(dtype=int)];anchors[positions]=aa[indices,slot];truth[positions]=yy[indices,slot]
        n={'train':1440,'validation':835,'test':1320}[storage];ids=group.encounter_id.unique().tolist()
        cols=['encounter_id','vessel','vessel_id','relative_minute','timestamp_utc','anchor_timestamp','SOG','COG','is_history','high_risk_label','scenario']
        h=pd.read_parquet(DATA/storage/'data'/f'{storage}_{n}.parquet',columns=cols,filters=[('encounter_id','in',ids),('is_history','==',True)])
        if not set(h.encounter_id)<=set(ids) or len(h)!=10*len(group):raise ValueError('history population mismatch')
        h=h.merge(group[['encounter_id','vessel','vessel_id']].assign(row_index=positions),on=['encounter_id','vessel','vessel_id'],validate='many_to_one').sort_values(['row_index','relative_minute'])
        if not np.array_equal(h.relative_minute.to_numpy(),np.tile(np.arange(-9,1),len(group))) or not (h.timestamp_utc==h.anchor_timestamp+pd.to_timedelta(h.relative_minute,unit='min')).all():raise ValueError('history time mismatch')
        vals=h[['SOG','COG']].to_numpy(dtype=np.float64).reshape(-1,10,2);hist[h.row_index.to_numpy().reshape(-1,10)[:,0]]=vals
        d=h.groupby('encounter_id',sort=False).agg(label=('high_risk_label','first'),label_n=('high_risk_label','nunique'),scenario=('scenario','first'),scenario_n=('scenario','nunique')).reset_index()
        if not d.label_n.eq(1).all() or not d.scenario_n.eq(1).all():raise ValueError('inconsistent metadata')
        metadata.append(d[['encounter_id','label','scenario']])
    if not all(np.isfinite(z).all() for z in (x,anchors,truth,hist)):raise ValueError('nonfinite input')
    if (hist[:,:,0]<0).any() or (hist[:,:,0]>50).any() or (hist[:,:,1]<0).any() or (hist[:,:,1]>=360).any():raise ValueError('history QC')
    model=model.to(device);model.eval();xs,rs=scalers;m5=[]
    with torch.no_grad():
        for i in range(0,1440,256):
            h=torch.from_numpy(x[i:i+256]).to(device);a=torch.from_numpy(anchors[i:i+256]).to(device);m5.append(forecast(model,xs,rs,h,a).cpu().numpy())
    m5=np.concatenate(m5);ta=torch.from_numpy(anchors);vel=torch.from_numpy(x[:,-1,2:].astype(np.float64));cv=project_forecast(ta[:,None,:]+cv_displacement(vel),ta,vel).numpy()
    mq=severe_qc(torch.from_numpy(m5),ta).numpy();cq=severe_qc(torch.from_numpy(cv),ta).numpy()
    if not np.isfinite(m5).all() or not np.isfinite(cv).all():raise ValueError('nonfinite forecast')
    pairx=x.reshape(-1,2,10,4);paira=anchors.reshape(-1,2,2);pairh=hist.reshape(-1,2,10,2);vh=pairx[:,:,:,2:].astype(np.float64);pos=pairx[:,:,:,:2].astype(np.float64)+paira[:,:,None,:]
    roles,_=ref.infer_roles(pos,vh);rule=ref.rule_component(pairh[:,:,:,1],pairh[:,:,:,0],roles);feat={'last':paira,'vel':vh,'rule':rule}
    scores_cv,_=ref.calculate(feat,cv.reshape(-1,2,15,2));scores_m,_=ref.calculate(feat,m5.reshape(-1,2,15,2))
    for scores in (scores_cv,scores_m):
        if not all(np.isfinite(a).all() for a in scores.values()) or (scores['CC-DRI']<0).any() or (scores['CC-DRI']>1).any():raise ValueError('risk score invalid')
    dc=np.linalg.norm(cv-truth,axis=2);dm=np.linalg.norm(m5-truth,axis=2)
    tab=mapping.iloc[::2][['episode_id','encounter_id']].merge(pd.concat(metadata),on='encounter_id',validate='one_to_one').sort_values('episode_id').reset_index(drop=True)
    if not np.array_equal(tab.episode_id.to_numpy(),mapping.episode_id.to_numpy().reshape(-1,2)[:,0]):raise ValueError('score identity order mismatch')
    if not tab.scenario.isin(['crossing_port','crossing_starboard','head_on','overtaking']).all() or not tab.label.isin([0,1]).all():raise ValueError('labels/scenarios invalid')
    tab['cv_score']=scores_cv['CC-DRI'];tab['m5a_score']=scores_m['CC-DRI'];tab['cv_ade_nm']=dc.mean(1).reshape(-1,2).mean(1);tab['cv_fde_nm']=dc[:,-1].reshape(-1,2).mean(1);tab['m5a_ade_nm']=dm.mean(1).reshape(-1,2).mean(1);tab['m5a_fde_nm']=dm[:,-1].reshape(-1,2).mean(1)
    return tab,cv,m5,{'CV':int(cq.sum()),'M5a':int(mq.sum())}

def run(output,authorized,device):
    if not authorized:raise PermissionError('explicit --authorize-author-test required')
    output=Path(output).resolve()
    for protected in (DATA,TASK02,CAL,PKG,ROOT):
        if output==protected or output.is_relative_to(protected):raise ValueError('output in protected input')
    # Explicit authorization is checked before preflight can read Test identities.
    mapping,model,scalers,identity=preflight()
    protocol=dict(PROTOCOL)
    protocol['cv_threshold']=identity['thresholds']['CV'];protocol['m5a_threshold']=identity['thresholds']['M5a']
    if identity.get('kind') == 'NEW_RUN':
        protocol['models']=['CV',f"final_M5a_epoch{identity['pins']['final_epochs']}"]
        protocol['authorization']='EXPLICIT_AUTHOR_TEST_FLAG'
    output.mkdir(parents=True,exist_ok=True);pp=output/'benchmark_protocol.json'
    if pp.exists():
        if json.loads(pp.read_text())!=protocol:raise ValueError('protocol mismatch')
    else:save_json(pp,protocol)
    # No Test feature/target/label/scenario is read before this preflight succeeds.
    identity['protocol_sha256']=digest(pp);identity['runner_sha256']=digest(Path(__file__));identity['device']=device
    if device=='cuda' and not torch.cuda.is_available():raise ValueError('CUDA unavailable')
    ip=output/'input_fingerprint.json'
    if ip.exists():
        if json.loads(ip.read_text())!=identity:raise ValueError('input identity mismatch')
    else:save_json(ip,identity)
    complete=output/'completion.json'
    if complete.exists():
        c=json.loads(complete.read_text())
        for n,h in c['artifacts'].items():
            if digest(output/n)!=h:raise ValueError('artifact integrity failure')
        print(json.dumps({'status':'REUSED','output':str(output)}));return
    score=output/'episode_results.csv';cvfile=output/'cv_predictions.npz';mfile=output/'m5a_predictions.npz';stage=output/'scoring_status.json'
    if stage.exists():
        s=json.loads(stage.read_text());
        if s['input_sha256']!=digest(ip) or any(digest(output/n)!=h for n,h in s['hashes'].items()):raise ValueError('existing score artifact mismatch')
        tab=pd.read_csv(score);qc=s['qc']
    else:
        if any(p.exists() for p in (score,cvfile,mfile)):raise ValueError('incomplete scoring; refuse overwrite')
        tab,cv,m5,qc=score_once(mapping,model,scalers,torch.device(device))
        tmp=output/'episode_results.tmp';tab.to_csv(tmp,index=False);os.replace(tmp,score)
        for file,arr in [(cvfile,cv),(mfile,m5)]:
            tmp=output/(file.stem+'.tmp.npz');np.savez_compressed(tmp,episode_id=mapping.episode_id.to_numpy(),vessel=mapping.vessel.to_numpy(dtype=str),vessel_id=mapping.vessel_id.to_numpy(dtype=str),prediction_common_en_nm=arr);os.replace(tmp,file)
        save_json(stage,{'state':'COMPLETE','input_sha256':digest(ip),'qc':qc,'hashes':{p.name:digest(p) for p in (score,cvfile,mfile)},'m5a_inference_passes':1,'cv_prediction_passes':1,'risk_engine_calls':2})
    overall={};scenes=[]
    for model,col,threshold in [('CV','cv_score',protocol['cv_threshold']),('M5a','m5a_score',protocol['m5a_threshold'])]:
        overall[model]=calculate_metrics(tab.label,tab[col],threshold)
        for scene,g in tab.groupby('scenario'):
            d=calculate_metrics(g.label,g[col],threshold);d.update({'model':model,'scenario':scene,'ade_nm':float(g[model.lower()+'_ade_nm'].mean()),'fde_nm':float(g[model.lower()+'_fde_nm'].mean())});scenes.append(d)
    traj={n:float(tab[n].mean()) for n in ('cv_ade_nm','cv_fde_nm','m5a_ade_nm','m5a_fde_nm')}
    traj['ade_improvement_percent']=100*(1-traj['m5a_ade_nm']/traj['cv_ade_nm']);traj['fde_improvement_percent']=100*(1-traj['m5a_fde_nm']/traj['cv_fde_nm'])
    acc=acceptance(overall,traj,qc);result={'overall':overall,'trajectory':traj,'qc':qc,'acceptance':acc,'note':'fixed OOF thresholds, reused author benchmark; no independent external validation'}
    paths=[output/'benchmark_results.json',output/'scenario_metrics.csv',output/'acceptance.json',output/'author_test_identity.csv']
    if any(p.exists() for p in paths):raise ValueError('partial result outputs; refuse overwrite')
    save_json(paths[0],result);pd.DataFrame(scenes).to_csv(paths[1],index=False);save_json(paths[2],acc);mapping[['episode_id','vessel','vessel_id']].to_csv(paths[3],index=False)
    names=['benchmark_protocol.json','input_fingerprint.json','episode_results.csv','cv_predictions.npz','m5a_predictions.npz','scoring_status.json','benchmark_results.json','scenario_metrics.csv','acceptance.json','author_test_identity.csv']
    save_json(complete,{'state':'COMPLETE','artifacts':{n:digest(output/n) for n in names}})
    (output/'SHA256SUMS.txt').write_text(''.join(f'{digest(output/n)}  {n}\n' for n in names+['completion.json']),encoding='utf8')
    print(json.dumps(result,indent=2))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output-dir',required=True);parser.add_argument('--authorize-author-test',action='store_true');parser.add_argument('--device',choices=['cpu','cuda'],default='cuda');parser.add_argument('--dataset-root', default=str(DATA));parser.add_argument('--manifest-dir', default=str(TASK02));parser.add_argument('--calibration-dir', default=str(CAL));parser.add_argument('--candidate-package', default=str(PKG));parser.add_argument('--cv-dir',default=str(CV));parser.add_argument('--development-metadata',default=str(META));args=parser.parse_args();DATA=Path(args.dataset_root).resolve();TASK02=Path(args.manifest_dir).resolve();CAL=Path(args.calibration_dir).resolve();PKG=Path(args.candidate_package).resolve();CV=Path(args.cv_dir).resolve();META=Path(args.development_metadata).resolve();
    if '__AIT3040_' in str(args.dataset_root): parser.error('--dataset-root or corresponding AIT3040 environment variable is required')
    if '__AIT3040_' in str(args.manifest_dir): parser.error('--manifest-dir or corresponding AIT3040 environment variable is required')
    if '__AIT3040_' in str(args.calibration_dir): parser.error('--calibration-dir or corresponding AIT3040 environment variable is required')
    if '__AIT3040_' in str(args.candidate_package): parser.error('--candidate-package or corresponding AIT3040 environment variable is required')
    run(args.output_dir,args.authorize_author_test,args.device)
