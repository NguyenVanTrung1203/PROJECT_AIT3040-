import importlib.util
import json
import random
from pathlib import Path
import numpy as np
import pytest
import torch
from torch.utils.data import DataLoader, Dataset
from src.models.m5a import ResidualGRU
from src.models.scalers import TrainOnlyScaler
from src.training.engine import train_step

SCRIPT=Path(__file__).resolve().parents[2]/'scripts'/'run_yanglei_cv.py'
spec=importlib.util.spec_from_file_location('runner04',SCRIPT)
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)

class Tiny(Dataset):
    role='train'
    ids_sha256='fixture-train'
    def __init__(self,*args):
        self.role=args[-1] if args else 'train'
        self.ids_sha256='fixture-'+self.role
    def __len__(self):return 8
    def __getitem__(self,i):
        x=torch.zeros(10,4);x[:,2]=8+i*.01
        target=torch.zeros(15,2);target[:,0]=torch.arange(1,16)*(8+i*.01)/60
        return {'history':x,'target':target,'anchor':torch.zeros(2,dtype=torch.float64),
                'split':self.role,'source':'yang_lei','episode_id':i//2,'vessel':'A' if i%2==0 else 'B','vessel_id':str(i)}

def scalers():
    x=torch.stack([Tiny()[i]['history'] for i in range(8)]).numpy()
    return TrainOnlyScaler('input').fit(x,split='train'),TrainOnlyScaler('residual').fit(np.zeros((8,15,2),dtype=np.float32),split='train')

def same(a,b):
    if isinstance(a,torch.Tensor):return torch.equal(a,b)
    if isinstance(a,np.ndarray):return np.array_equal(a,b)
    if isinstance(a,dict):return a.keys()==b.keys() and all(same(a[k],b[k]) for k in a)
    if isinstance(a,(tuple,list)):return len(a)==len(b) and all(same(x,y) for x,y in zip(a,b))
    return a==b

def training(interrupt):
    random.seed(20261110);np.random.seed(20261110);torch.manual_seed(20261110);torch.use_deterministic_algorithms(True)
    torch.set_num_threads(1)
    model=ResidualGRU();opt=torch.optim.AdamW(model.parameters(),lr=.0025,weight_decay=.0001)
    xs,rs=scalers();gen=torch.Generator().manual_seed(20261110);orders=[];best=float('inf');bad=0;best_epoch=None
    for epoch in range(1,4):
        if interrupt and epoch==2:
            state={'model':model.state_dict(),'optimizer':opt.state_dict(),'rng':torch.get_rng_state(),
                   'python':random.getstate(),'numpy':np.random.get_state(),'loader':gen.get_state(),
                   'best':best,'bad':bad,'best_epoch':best_epoch,'epoch':epoch-1}
            import io
            buffer=io.BytesIO();torch.save(state,buffer);buffer.seek(0);state=torch.load(buffer,weights_only=False)
            model=ResidualGRU();opt=torch.optim.AdamW(model.parameters(),lr=.0025,weight_decay=.0001)
            model.load_state_dict(state['model']);opt.load_state_dict(state['optimizer'])
            torch.set_rng_state(state['rng']);random.setstate(state['python']);np.random.set_state(state['numpy']);gen.set_state(state['loader'])
            best,bad,best_epoch=state['best'],state['bad'],state['best_epoch'];assert state['epoch']==1
        for batch in DataLoader(Tiny(),batch_size=4,shuffle=True,generator=gen):
            orders.append(tuple(zip(batch['episode_id'].tolist(),batch['vessel'])))
            train_step(model,opt,batch,xs,rs,torch.device('cpu'))
        metric=float(epoch);improved=runner.checkpoint_improved(best,metric,0)
        if improved:best,bad,best_epoch=metric,0,epoch
        else:bad+=1
        random.random();np.random.random();torch.rand(1)
    return {'model':model.state_dict(),'optimizer':opt.state_dict(),'orders':orders,'best':best,'bad':bad,
            'best_epoch':best_epoch,'epoch':epoch,'rng':torch.get_rng_state(),'numpy':np.random.get_state(),
            'python':random.getstate(),'loader':gen.get_state()}

def test_resume_matches_uninterrupted_cpu():
    assert same(training(False),training(True))

def test_checkpoint_and_status_write_failure_preserves_previous(tmp_path,monkeypatch):
    p=tmp_path/'checkpoint.pt';runner.save_atomic({'epoch':1},p)
    status=tmp_path/'status.json';runner.write_json(status,{'epoch':1})
    actual=runner.os.replace
    def fail(src,dst):
        if Path(dst) in (p,status):raise OSError('injected interruption')
        return actual(src,dst)
    monkeypatch.setattr(runner.os,'replace',fail)
    with pytest.raises(OSError):runner.save_atomic({'epoch':2},p)
    with pytest.raises(OSError):runner.write_json(status,{'epoch':2})
    assert torch.load(p,weights_only=False)['epoch']==1
    assert json.loads(status.read_text())['epoch']==1

def test_generation_interruption_resume_uses_previous_epoch(tmp_path,monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(runner,'YangLeiFoldDataset',Tiny)
    monkeypatch.setattr(runner,'fit_fold_scalers',lambda train:scalers())
    monkeypatch.setattr(runner,'identity',lambda *args:{'fixture':'SMOKE'})
    args=SimpleNamespace(output_dir=str(tmp_path),dataset_root='unused',manifest_dir='unused',device='cpu',smoke=True,dry_run=False,resume=False)
    runner.run_fold(args,1,{})
    folder=tmp_path/'fold_1';before=json.loads((folder/'status.json').read_text());assert before['epoch']==1
    actual=runner.write_json
    def fail(path,obj):
        if Path(path).name=='status.json':raise OSError('injected status interruption')
        return actual(path,obj)
    monkeypatch.setattr(runner,'write_json',fail);args.resume=True
    with pytest.raises(OSError):runner.run_fold(args,1,{})
    assert json.loads((folder/'status.json').read_text())==before
    runner.verify_files(folder,['x_scaler.json','residual_scaler.json','latest.pt','run_config.yaml'])
    monkeypatch.setattr(runner,'write_json',actual);runner.run_fold(args,1,{})
    after=json.loads((folder/'status.json').read_text());assert after['epoch']==2 and after['state']=='SMOKE_ONLY'
