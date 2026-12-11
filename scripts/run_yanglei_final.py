"""Train V1 candidate from scratch on author Development, fixed 45 epochs."""
import argparse, hashlib, json, os, random, sys, uuid
from pathlib import Path
os.environ.setdefault('CUBLAS_WORKSPACE_CONFIG', ':4096:8')
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import numpy as np
import pandas as pd
import torch, yaml
from torch.utils.data import DataLoader, Dataset
from src.models.m5a import ResidualGRU
from src.models.scalers import TrainOnlyScaler
from src.training.engine import train_step
from src.training.yanglei_cv import YangLeiFoldDataset, fit_fold_scalers, digest
from scripts.run_yanglei_cv import save_atomic, write_json, verify_files

SEED=20261110
CV=Path(os.environ.get('AIT3040_CV_DIR', '__AIT3040_CV_DIR_REQUIRED__'))
CAL=Path(os.environ.get('AIT3040_CALIBRATION_DIR', '__AIT3040_CALIBRATION_DIR_REQUIRED__'))
META=Path(os.environ.get('AIT3040_DEVELOPMENT_METADATA', '__AIT3040_DEVELOPMENT_METADATA_REQUIRED__'))

def median_cv_epoch(values):
    if len(values) != 5 or any(type(e) is not int or not 1 <= e <= 45 for e in values):
        raise ValueError('new best epoch outside training protocol')
    return sorted(values)[2]


def validate_prerequisites(dataset_root=None, manifest_dir=None):
    first = json.loads((CV/'fold_1/status.json').read_text(encoding='utf8'))
    if first['identity']['dependencies'].get('src/training/yanglei_cv.py') != '0c732760843ce1fc458c6fd112a49565f2f4ae08d00d594d20972fce0028fcd3':
        if dataset_root is None or manifest_dir is None:
            raise ValueError('new run requires dataset and manifest paths')
        return validate_new_prerequisites(dataset_root, manifest_dir)
    pins={'cv_summary':(CV/'cross_validation_summary.json','65bd2864d07d5fdd7c79aca3b84235513719efc483f146c18c2a0845ec316b1c'),
          'metadata':(META,'05c9f6555d3c29caacc32a4af908314a5f76a538a496b9d4e406a351e00734b4'),
          'protocol':(CAL/'calibration_protocol.json','c638e9d8391dd1237fc553477a99edac53e8c1a25f8b5e316d5d95529bbe4b24'),
          'calibration':(CAL/'calibration_results.json','19665df45f90912074c26254b3bafdf21361a6258a7afa2309230090fc11ede7'),
          'risk':(ROOT/'src/risk/reference_v4/risk_pipeline.py','8e33effb06d7f2e1fe855b1cb067fb2d27eb3aba9498e2af30be1b387534be7e')}
    for name,(path,expected) in pins.items():
        if digest(path)!=expected:raise ValueError('prerequisite fingerprint mismatch: '+name)
    status=json.loads((CAL/'completion.json').read_text(encoding='utf8'))
    if status['state']!='COMPLETE':raise ValueError('calibration not complete')
    for name,h in status['artifacts'].items():
        if digest(CAL/name)!=h:raise ValueError('calibration artifact mismatch: '+name)
    c=json.loads((CAL/'calibration_results.json').read_text(encoding='utf8'))
    for model,threshold in [('CV',.555),('M5a',.495)]:
        if c['selected'][model]['status']!='PASS' or c['selected'][model]['threshold']!=threshold:raise ValueError('threshold mismatch')
    s=json.loads((CV/'cross_validation_summary.json').read_text(encoding='utf8'))
    if s['median_best_epoch']!=45 or len(s['folds'])!=5:raise ValueError('cross-validation epoch evidence mismatch')
    for row in s['folds']:
        status=json.loads((CV/f"fold_{row['fold']}"/'status.json').read_text(encoding='utf8'))
        if status['state']!='COMPLETE' or status['best_epoch']!=row['best_epoch']:raise ValueError('fold status mismatch')
    cfg=yaml.safe_load((ROOT/'configs/model_config.yaml').read_text(encoding='utf8'))['training']
    if (cfg['optimizer'],cfg['learning_rate'],cfg['weight_decay'],cfg['batch_size'])!=('AdamW',.0025,.0001,256):raise ValueError('training config mismatch')
    return {name:expected for name,(_,expected) in pins.items()}


def validate_new_prerequisites(dataset_root, manifest_dir):
    """Bind new calibration to independently revalidated CV, data and source."""
    from scripts import calibrate_yanglei_oof as calibration
    calibration.DATA, calibration.TASK02 = Path(dataset_root).resolve(), Path(manifest_dir).resolve()
    calibration.TRAIN, calibration.META = CV, META
    records, _ = calibration.new_run_provenance()
    status = json.loads((CAL/'completion.json').read_text(encoding='utf8'))
    required = {'calibration_protocol.json', 'input_fingerprint.json', 'risk_scores.csv', 'cv_predictions.npz',
                'score_status.json', 'calibration_results.json', 'threshold_sweep.csv', 'scenario_metrics.csv'}
    if status.get('state') != 'COMPLETE' or set(status.get('artifacts', {})) != required:
        raise ValueError('new calibration artifact inventory mismatch')
    for name, expected in status['artifacts'].items():
        if Path(name).name != name or digest(calibration.checked_artifact(CAL,name)) != expected:
            raise ValueError('new calibration artifact checksum mismatch')
    if json.loads((CAL/'calibration_protocol.json').read_text(encoding='utf8')) != calibration.PROTOCOL:
        raise ValueError('new calibration protocol mismatch')
    fp = json.loads((CAL/'input_fingerprint.json').read_text(encoding='utf8'))
    expected_pins = {'task02_sums':digest(Path(manifest_dir)/'SHA256SUMS.txt'),
                     'view':digest(Path(manifest_dir)/'dataset_view.csv'), 'metadata':digest(META),
                     'dataset_sums':digest(Path(dataset_root)/'manifests/checksums_sha256.txt'),
                     'risk_reference':digest(ROOT/'src/risk/reference_v4/risk_pipeline.py')}
    if (fp['folds'] != records or fp['pins'] != expected_pins or
        fp['protocol_sha256'] != digest(CAL/'calibration_protocol.json') or
        fp['source_sha256'] != digest(ROOT/'scripts/calibrate_yanglei_oof.py') or
        fp['risk_source_sha256'] != expected_pins['risk_reference']):
        raise ValueError('new calibration provenance mismatch')
    scoring = json.loads((CAL/'score_status.json').read_text(encoding='utf8'))
    if (scoring.get('state') != 'COMPLETE' or scoring.get('input_sha256') != digest(CAL/'input_fingerprint.json') or
        scoring.get('scores_sha256') != digest(CAL/'risk_scores.csv') or scoring.get('cv_sha256') != digest(CAL/'cv_predictions.npz')):
        raise ValueError('new calibration scoring provenance mismatch')
    result = json.loads((CAL/'calibration_results.json').read_text(encoding='utf8'))
    score_table = pd.read_csv(CAL/'risk_scores.csv').sort_values('episode_id').reset_index(drop=True)
    metadata = pd.read_csv(META).sort_values('episode_id').reset_index(drop=True)
    if (len(score_table) != 1680 or score_table.episode_id.duplicated().any() or
        not score_table[['episode_id','high_risk_label','scenario']].equals(metadata[['episode_id','high_risk_label','scenario']])):
        raise ValueError('new calibration scores do not match Development metadata')
    thresholds = {}
    for model, column in (('CV','cv_score'), ('M5a','m5a_score')):
        selected = result['selected'][model]
        k = selected.get('k')
        if selected.get('status') != 'PASS' or type(k) is not int or not 0 <= k <= 200 or selected.get('threshold') != k/200:
            raise ValueError('new calibration operating point invalid')
        _, expected_k = calibration.selection(score_table[column].to_numpy(), score_table.high_risk_label.to_numpy())
        if k != expected_k:
            raise ValueError('new calibration threshold selection mismatch')
        thresholds[model] = k/200
    epochs = [json.loads((CV/f'fold_{k}/status.json').read_text())['best_epoch'] for k in range(1,6)]
    return {**expected_pins, 'cv_fold_status_sha256':[r['status_sha256'] for r in records],
            'calibration_completion_sha256':digest(CAL/'completion.json'),
            'final_epochs':median_cv_epoch(epochs), 'thresholds':thresholds}

class DevelopmentDataset(Dataset):
    role='train'
    def __init__(self,dataset_root,manifest_dir):
        self.train=YangLeiFoldDataset(dataset_root,manifest_dir,1,'train')
        self.validation=YangLeiFoldDataset(dataset_root,manifest_dir,1,'validation')
        a=set(self.train.rows.episode_id.astype(int));b=set(self.validation.rows.episode_id.astype(int))
        if len(a)!=1344 or len(b)!=336 or a&b or len(a|b)!=1680:raise ValueError('Development partition invalid')
        self.mapping=sorted([(int(row.episode_id),row.vessel,0,i) for i,row in self.train.rows.iterrows()]+[(int(row.episode_id),row.vessel,1,i) for i,row in self.validation.rows.iterrows()])
        if len(self.mapping)!=3360 or len(set((x[0],x[1]) for x in self.mapping))!=3360:raise ValueError('Development vessels invalid')
        self.ids_sha256=hashlib.sha256(('\n'.join(map(str,sorted(a|b)))+'\n').encode()).hexdigest()
    def __len__(self):return len(self.mapping)
    def __getitem__(self,index):
        episode,vessel,part,i=self.mapping[index]
        sample=(self.train if part==0 else self.validation)[i]
        if sample['episode_id']!=episode or sample['vessel']!=vessel:raise ValueError('Development identity mismatch')
        sample['split']='train'
        return sample

def identity(data,device,pins):
    names=['scripts/run_yanglei_final.py','scripts/run_yanglei_cv.py','src/training/yanglei_cv.py','src/training/engine.py','src/training/loss.py','src/models/m5a.py','src/models/scalers.py','src/models/kinematics.py','src/models/pipeline.py','configs/model_config.yaml']
    return {'kind':'YANG_LEI_FINAL_FROM_SCRATCH','seed':SEED,'epochs':pins.get('final_epochs',45),'device':str(device),'torch':str(torch.__version__),'development_ids_sha256':data.ids_sha256,'task02_sums_sha256':digest(data.train.run_dir/'SHA256SUMS.txt'),'pins':pins,'source_sha256':{n:digest(ROOT/n) for n in names}}

def main():
    global CV, CAL, META
    parser=argparse.ArgumentParser();parser.add_argument('--dataset-root',required=True);parser.add_argument('--manifest-dir',required=True);parser.add_argument('--output-dir',required=True);parser.add_argument('--device',choices=['cpu','cuda'],default='cuda');parser.add_argument('--resume',action='store_true');parser.add_argument('--dry-run',action='store_true');parser.add_argument('--cv-dir', default=str(CV));parser.add_argument('--calibration-dir', default=str(CAL));parser.add_argument('--development-metadata', default=str(META));args=parser.parse_args();CV=Path(args.cv_dir).resolve();CAL=Path(args.calibration_dir).resolve();META=Path(args.development_metadata).resolve();
    if '__AIT3040_' in str(args.cv_dir): parser.error('--cv-dir or corresponding AIT3040 environment variable is required')
    if '__AIT3040_' in str(args.calibration_dir): parser.error('--calibration-dir or corresponding AIT3040 environment variable is required')
    if '__AIT3040_' in str(args.development_metadata): parser.error('--development-metadata or corresponding AIT3040 environment variable is required')
    pins=validate_prerequisites(args.dataset_root,args.manifest_dir);data=DevelopmentDataset(args.dataset_root,args.manifest_dir);device=torch.device(args.device)
    final_epochs=pins.get('final_epochs',45);thresholds=pins.get('thresholds',{'CV':.555,'M5a':.495})
    if device.type=='cuda' and not torch.cuda.is_available():raise ValueError('CUDA unavailable')
    ident=identity(data,device,pins);folder=Path(args.output_dir).resolve()
    if folder.is_relative_to(Path(args.dataset_root).resolve()) or folder.is_relative_to(ROOT) or folder.is_relative_to(Path(args.manifest_dir).resolve()) or folder.is_relative_to(CV) or folder.is_relative_to(CAL):raise ValueError('output overlaps protected input')
    if args.dry_run:
        torch.manual_seed(SEED);model=ResidualGRU();assert sum(p.numel() for p in model.parameters())==15390
        print(json.dumps({'status':'PREFLIGHT_PASS','encounters':1680,'vessels':len(data),'epochs':final_epochs,'device':str(device),'development_ids_sha256':data.ids_sha256}));return
    if folder.exists():
        status=verify_files(folder,['x_scaler.json','residual_scaler.json','latest.pt','run_config.yaml'])
        if status['identity']!=ident:raise ValueError('run identity mismatch; no overwrite')
        prior=folder/status['generation'];saved=torch.load(prior/'latest.pt',map_location='cpu',weights_only=False)
        if saved['identity']!=ident or saved['epoch']!=status['epoch']:raise ValueError('checkpoint mismatch')
        if status['state']=='COMPLETE':
            if status['epoch']!=final_epochs:raise ValueError('invalid COMPLETE epoch')
            print(json.dumps({'status':'REUSED','epoch':final_epochs}));return
        if not args.resume or status['state']!='IN_PROGRESS':raise ValueError('valid --resume required')
        xs=TrainOnlyScaler.load(folder/'x_scaler.json');rs=TrainOnlyScaler.load(folder/'residual_scaler.json')
    else:
        folder.mkdir(parents=True,exist_ok=False);xs,rs=fit_fold_scalers(data);xs.save(folder/'x_scaler.json');rs.save(folder/'residual_scaler.json');(folder/'run_config.yaml').write_bytes((ROOT/'configs/model_config.yaml').read_bytes());saved=None
        write_json(folder/'training_protocol.json',{'mode':'final','epochs':final_epochs,'selection':'median CV best epoch; no final validation','development_ids_sha256':data.ids_sha256,'author_test':'excluded','thresholds':{**thresholds,'comparator':'>='},'pins':pins})
    random.seed(SEED);np.random.seed(SEED);torch.manual_seed(SEED)
    if device.type=='cuda':torch.cuda.manual_seed_all(SEED)
    torch.use_deterministic_algorithms(True);model=ResidualGRU().to(device)
    if sum(p.numel() for p in model.parameters())!=15390:raise ValueError('architecture mismatch')
    optimizer=torch.optim.AdamW(model.parameters(),lr=.0025,weight_decay=.0001);generator=torch.Generator().manual_seed(SEED);start=1;history=[]
    if saved:
        model.load_state_dict(saved['model']);optimizer.load_state_dict(saved['optimizer']);start=saved['epoch']+1;history=saved['history']
        random.setstate(saved['python_rng']);np.random.set_state(saved['numpy_rng']);torch.set_rng_state(saved['torch_rng']);generator.set_state(saved['loader_rng'])
        if device.type=='cuda':torch.cuda.set_rng_state_all(saved['cuda_rng'])
    loader=DataLoader(data,batch_size=256,shuffle=True,generator=generator,num_workers=0,drop_last=False)
    for epoch in range(start,final_epochs+1):
        n=0; sums={}
        for batch in loader:
            loss=train_step(model,optimizer,batch,xs,rs,device);count=len(batch['history']);n+=count
            for key,value in loss.items():sums[key]=sums.get(key,0.)+value*count
        if n!=3360 or not all(np.isfinite(x) for x in sums.values()):raise ValueError('nonfinite loss or incomplete coverage')
        history.append({'epoch':epoch,'vessels':n,'loss':{k:v/n for k,v in sums.items()}})
        gen='epochs/e%04d_%s'%(epoch,uuid.uuid4().hex[:8]);stage=folder/(gen+'.tmp');stage.mkdir(parents=True,exist_ok=False)
        state={'identity':ident,'model':model.state_dict(),'optimizer':optimizer.state_dict(),'epoch':epoch,'history':history,'python_rng':random.getstate(),'numpy_rng':np.random.get_state(),'torch_rng':torch.get_rng_state(),'cuda_rng':torch.cuda.get_rng_state_all() if device.type=='cuda' else None,'loader_rng':generator.get_state()}
        save_atomic(state,stage/'latest.pt');write_json(stage/'history.json',history)
        hashes={n:digest(folder/n) for n in ['x_scaler.json','residual_scaler.json','run_config.yaml','training_protocol.json']};hashes.update({gen+'/'+n:digest(stage/n) for n in ['latest.pt','history.json']})
        os.replace(stage,folder/gen)
        for name,h in hashes.items():
            if digest(folder/name)!=h:raise ValueError('checkpoint generation corruption')
        write_json(folder/'status.json',{'state':'COMPLETE' if epoch==final_epochs else 'IN_PROGRESS','identity':ident,'epoch':epoch,'generation':gen,'hashes':hashes})
        print(json.dumps({'epoch':epoch,'loss':history[-1]['loss']['total'],'state':'COMPLETE' if epoch==final_epochs else 'IN_PROGRESS'}),flush=True)

if __name__=='__main__':main()
