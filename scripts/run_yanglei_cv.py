"""Run a fingerprint-bound Yang Lei fold; smoke outputs are never full artifacts."""
import argparse, hashlib, json, os, random, sys, uuid, shutil
from pathlib import Path
os.environ.setdefault('CUBLAS_WORKSPACE_CONFIG', ':4096:8')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np
import torch
import yaml
from torch.utils.data import DataLoader, Subset
from src.models.m5a import ResidualGRU
from src.models.pipeline import forecast
from src.models.scalers import TrainOnlyScaler
from src.training.engine import train_step, validate, checkpoint_improved, severe_qc
from src.training.yanglei_cv import YangLeiFoldDataset, fit_fold_scalers, digest

SEED = 20261110

def write_json(path, obj):
    path=Path(path)
    temp=path.with_name(path.name+'.tmp-'+uuid.uuid4().hex[:8])
    temp.write_text(json.dumps(obj, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    os.replace(temp,path)

def save_atomic(obj, path):
    temp = path.with_suffix('.tmp')
    torch.save(obj, temp)
    os.replace(temp, path)

def dependencies():
    names = ['configs/model_config.yaml','src/training/yanglei_cv.py','src/training/engine.py',
             'src/training/loss.py','src/models/m5a.py','src/models/scalers.py',
             'src/models/kinematics.py','src/models/pipeline.py','scripts/run_yanglei_cv.py']
    return {n:digest(ROOT/n) for n in names}

def identity(train, val, mode, device):
    return {'task02_sums':digest(train.run_dir/'SHA256SUMS.txt'), 'dataset_sums':digest(train.root/'manifests/checksums_sha256.txt'),
            'fold':train.fold,'train_ids':train.ids_sha256,'validation_ids':val.ids_sha256,'mode':mode,
            'seed':SEED,'device':str(device),'torch':str(torch.__version__),'dependencies':dependencies()}

def verify_files(folder, required):
    status=json.loads((folder/'status.json').read_text(encoding='utf-8'))
    generation=status.get('generation')
    if generation:
        for name in required:
            if name not in ('x_scaler.json','residual_scaler.json','run_config.yaml'):
                if generation+'/'+name not in status['hashes']:
                    raise ValueError('missing generation artifact: '+name)
        required=[name for name in required if name in ('x_scaler.json','residual_scaler.json','run_config.yaml')]
    for name in set(required) | set(status['hashes']):
        if name not in status['hashes'] or digest(folder/name)!=status['hashes'][name]:
            raise ValueError('artifact fingerprint mismatch: '+name)
    return status

def predict(model, dataset, xs, rs, device):
    preds=[]; ids=[]; vessels=[]; vessel_ids=[]; qcs=[]
    model.eval()
    with torch.no_grad():
        for batch in DataLoader(dataset,batch_size=256,shuffle=False):
            if any(s!='validation' for s in batch['split']): raise ValueError('OOF role violation')
            anchor=batch['anchor'].to(device); pred=forecast(model,xs,rs,batch['history'].to(device),anchor)
            preds.append(pred.cpu().numpy()); qcs.extend(severe_qc(pred,anchor).cpu().numpy().tolist())
            ids.extend(batch['episode_id'].tolist());vessels.extend(batch['vessel']);vessel_ids.extend(batch['vessel_id'])
    return {'episode_id':np.asarray(ids,dtype=np.int64),'vessel':np.asarray(vessels,dtype=str),
            'vessel_id':np.asarray(vessel_ids,dtype=str),'prediction_common_en_nm':np.concatenate(preds),
            'severe_qc':np.asarray(qcs,dtype=bool)}

def run_fold(args, fold, config):
    folder=Path(args.output_dir).resolve()/f'fold_{fold}'
    train=YangLeiFoldDataset(args.dataset_root,args.manifest_dir,fold,'train')
    val=YangLeiFoldDataset(args.dataset_root,args.manifest_dir,fold,'validation')
    device=torch.device(args.device)
    if device.type=='cuda' and not torch.cuda.is_available(): raise ValueError('CUDA unavailable')
    mode='SMOKE' if args.smoke else 'FULL'
    ident=identity(train,val,mode,device)
    if args.dry_run:
        print(json.dumps({'fold':fold,'mode':mode,'status':'VALIDATED','train':len(train),'validation':len(val)}));return
    if folder.exists():
        status=verify_files(folder,['x_scaler.json','residual_scaler.json','latest.pt','run_config.yaml'])
        if status['identity']!=ident: raise ValueError('run fingerprint mismatch; use a new output directory')
        if status['state']=='COMPLETE':
            if mode!='FULL': raise ValueError('smoke output cannot count as complete full fold')
            verify_files(folder,['best.pt','oof.npz','history.json','best_metrics.json'])
            print(json.dumps({'fold':fold,'status':'SKIPPED_VERIFIED'}));return
        if not args.resume or status['state'] not in (('IN_PROGRESS', 'SMOKE_ONLY') if mode=='SMOKE' else ('IN_PROGRESS',)): raise ValueError('existing fold requires valid --resume')
        xs=TrainOnlyScaler.load(folder/'x_scaler.json');rs=TrainOnlyScaler.load(folder/'residual_scaler.json')
        prior=folder/status['generation'] if status.get('generation') else folder
        saved=torch.load(prior/'latest.pt',map_location='cpu',weights_only=False)
        if saved['identity']!=ident: raise ValueError('checkpoint identity mismatch')
    else:
        Path(args.output_dir).mkdir(parents=True,exist_ok=True)
        folder.mkdir(exist_ok=False)
        xs,rs=fit_fold_scalers(train)
        xs.save(folder/'x_scaler.json');rs.save(folder/'residual_scaler.json')
        (folder/'run_config.yaml').write_bytes((ROOT/'configs/model_config.yaml').read_bytes())
        saved=None
        prior=None
    random.seed(SEED);np.random.seed(SEED);torch.manual_seed(SEED)
    if device.type=='cuda':torch.cuda.manual_seed_all(SEED)
    torch.use_deterministic_algorithms(True)
    model=ResidualGRU().to(device)
    if sum(p.numel() for p in model.parameters())!=15390: raise ValueError('unexpected architecture')
    opt=torch.optim.AdamW(model.parameters(),lr=.0025,weight_decay=.0001)
    generator=torch.Generator().manual_seed(SEED)
    start=1;best=float('inf');bad=0;best_epoch=None;history=[]
    if saved:
        model.load_state_dict(saved['model']);opt.load_state_dict(saved['optimizer']);start=saved['epoch']+1
        best=saved['best'];bad=saved['bad'];best_epoch=saved['best_epoch'];history=saved['history']
        random.setstate(saved['python_rng']);np.random.set_state(saved['numpy_rng']);torch.set_rng_state(saved['torch_rng'])
        generator.set_state(saved['loader_rng'])
        if device.type=='cuda':torch.cuda.set_rng_state_all(saved['cuda_rng'])
    if args.smoke:
        train_samples=Subset(train,list(range(8)));val_samples=Subset(val,list(range(8)))
    else:train_samples=train;val_samples=val
    train_loader=DataLoader(train_samples,batch_size=256,shuffle=True,generator=generator,num_workers=0)
    val_loader=DataLoader(val_samples,batch_size=256,shuffle=False,num_workers=0)
    for epoch in range(start,46):
        for batch in train_loader:train_step(model,opt,batch,xs,rs,device)
        metrics=validate(model,val_loader,xs,rs,device,require_real_ais=False)
        improved=checkpoint_improved(best,metrics['ade_nm'],metrics['severe_vessels'])
        gen_name='epochs/e%04d_%s' % (epoch, uuid.uuid4().hex[:8])
        stage=folder/(gen_name+'.tmp')
        stage.mkdir(parents=True,exist_ok=False)
        if improved:
            best=metrics['ade_nm'];best_epoch=epoch;bad=0
            save_atomic({'identity':ident,'epoch':epoch,'model':model.state_dict()},stage/'best.pt')
            write_json(stage/'best_metrics.json',metrics)
        else:
            bad+=1
            if best_epoch is not None:
                shutil.copyfile(prior/'best.pt',stage/'best.pt')
                shutil.copyfile(prior/'best_metrics.json',stage/'best_metrics.json')
        history.append({'epoch':epoch,'validation':metrics,'best_epoch':best_epoch,'patience':bad})
        write_json(stage/'history.json',history)
        state={'identity':ident,'model':model.state_dict(),'optimizer':opt.state_dict(),'epoch':epoch,
               'best':best,'bad':bad,'best_epoch':best_epoch,'history':history,'python_rng':random.getstate(),
               'numpy_rng':np.random.get_state(),'torch_rng':torch.get_rng_state(),
               'cuda_rng':torch.cuda.get_rng_state_all() if device.type=='cuda' else None,'loader_rng':generator.get_state()}
        save_atomic(state,stage/'latest.pt')
        names=['x_scaler.json','residual_scaler.json','run_config.yaml']
        gen_files=['latest.pt','history.json']
        if best_epoch is not None:gen_files+=['best.pt','best_metrics.json']
        complete=(epoch>=25 and bad>=8) or epoch==45
        state_name='IN_PROGRESS'
        if args.smoke:state_name='SMOKE_ONLY'
        elif complete:
            if best_epoch is None:state_name='FAILED_NO_QC_CHECKPOINT'
            else:
                b=torch.load(stage/'best.pt',map_location=device,weights_only=False)
                if b['identity']!=ident:raise ValueError('best identity mismatch')
                model.load_state_dict(b['model']);oof=predict(model,val,xs,rs,device)
                if len(oof['episode_id'])!=672 or oof['severe_qc'].any():raise ValueError('invalid OOF output')
                np.savez_compressed(stage/'oof.npz',**oof);gen_files+=['oof.npz'];state_name='COMPLETE'
        hashes={n:digest(folder/n) for n in names}
        hashes.update({gen_name+'/'+n:digest(stage/n) for n in gen_files})
        os.replace(stage,folder/gen_name)
        for name, expected in hashes.items():
            if digest(folder/name)!=expected:
                raise ValueError('generation verification failed: '+name)
        write_json(folder/'status.json',{'state':state_name,'identity':ident,'epoch':epoch,'best_epoch':best_epoch,
                                        'generation':gen_name,'scaler_train_ids_sha256':train.ids_sha256,'hashes':hashes})
        prior=folder/gen_name
        print(json.dumps({'fold':fold,'epoch':epoch,'state':state_name,'best_epoch':best_epoch}))
        if state_name=='FAILED_NO_QC_CHECKPOINT': raise RuntimeError('no checkpoint met the severe QC gate')
        if args.smoke or complete:break

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--dataset-root',required=True);ap.add_argument('--manifest-dir',required=True);ap.add_argument('--output-dir',required=True)
    ap.add_argument('--fold',choices=['1','2','3','4','5','all'],default='all');ap.add_argument('--device',choices=['cpu','cuda'],default='cuda')
    ap.add_argument('--resume',action='store_true');ap.add_argument('--smoke',action='store_true');ap.add_argument('--dry-run',action='store_true')
    args=ap.parse_args();cfg=yaml.safe_load((ROOT/'configs/model_config.yaml').read_text(encoding='utf-8'))['training']
    if (cfg['optimizer'],cfg['learning_rate'],cfg['weight_decay'],cfg['batch_size'],cfg['min_epochs'],cfg['max_epochs'],cfg['early_stopping_patience'])!=('AdamW',.0025,.0001,256,25,45,8):raise ValueError('unexpected training config')
    for fold in (range(1,6) if args.fold=='all' else [int(args.fold)]):run_fold(args,fold,cfg)

if __name__=='__main__':main()
