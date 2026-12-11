import argparse, hashlib, json, pathlib, platform, sys
import numpy as np
import pandas as pd
import sklearn
from sklearn.model_selection import StratifiedKFold, train_test_split

SEED = 20261110

def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for block in iter(lambda: f.read(1024*1024), b''): h.update(block)
    return h.hexdigest()

def main():
    global ROOT, AUTHOR, SPLIT
    ap=argparse.ArgumentParser();ap.add_argument('--output',type=pathlib.Path,required=True);ap.add_argument('--dataset-root',type=pathlib.Path,required=True);ap.add_argument('--author-root',type=pathlib.Path,required=True);ap.add_argument('--author-split',type=pathlib.Path,required=True);args=ap.parse_args()
    ROOT=args.dataset_root.resolve(); AUTHOR=args.author_root.resolve(); SPLIT=args.author_split.resolve()
    assert not args.output.exists(), 'output exists; refusing overwrite'
    rawfile=AUTHOR/'data/synthetic_ais_colregs_benchmark.csv'; src=AUTHOR/'code/train_eval_vectorized.py'
    checks={}
    for line in (AUTHOR/'docs/checksums_sha256.txt').read_text(encoding='utf-8').splitlines():
        if '  ' in line:
            h,p=line.split('  ',1);checks[p.removeprefix('./')]=h
    for f in [rawfile,src]: assert sha(f)==checks[f.relative_to(AUTHOR).as_posix()]
    raw=pd.read_csv(rawfile,usecols=['episode_id','vessel','MMSI','scenario','high_risk_label'])
    ep=raw.groupby('episode_id',sort=False).first(); ids=ep.index.to_numpy(); assert len(ids)==2400
    assert (raw.groupby('episode_id').high_risk_label.nunique()==1).all()
    tv,te=train_test_split(ids,test_size=.30,random_state=20260528,stratify=ep.high_risk_label)
    tr,va=train_test_split(tv,test_size=1/7,random_state=20260529,stratify=ep.loc[tv,'high_risk_label'])
    expected=pd.DataFrame({'episode_id':ids,'author_split':np.select([np.isin(ids,tr),np.isin(ids,va)],['train','validation'],default='test')})
    saved=pd.read_csv(SPLIT).rename(columns={'split':'author_split'}); compare=expected.merge(saved,on='episode_id',validate='one_to_one',suffixes=('_expected','_saved'))
    assert len(saved)==len(compare)==2400 and (compare.author_split_expected==compare.author_split_saved).all(), 'author split mismatch'
    for srcname in ('scenario','high_risk_label'): assert (raw.groupby('episode_id')[srcname].nunique()==1).all()
    rawv=raw.drop_duplicates(['episode_id','vessel','MMSI']); assert len(rawv)==4800 and (rawv.groupby('episode_id').vessel.agg(lambda x:set(x)=={'A','B'})).all()
    ownership=rawv.groupby('MMSI').episode_id.nunique(); shared=ownership[ownership>1]; print('shared synthetic MMSI',len(shared))
    assert len(shared)==0, 'shared MMSI requires group leakage audit before fold generation'
    maprows=[]; usedfiles=[]
    sums={line.split('  ',1)[1]:line.split('  ',1)[0] for line in (ROOT/'manifests/checksums_sha256.txt').read_text(encoding='utf-8').splitlines() if '  ' in line}
    for storage in ('train','validation','test'):
        base=ROOT/storage/'tensors'; ef=base/'encounter_tensor_index.csv'; vf=base/'vessel_tensor_index.csv'
        e=pd.read_csv(ef);e=e[e.data_source.str.lower().isin(['yang_lei','yanglei'])].copy();v=pd.read_csv(vf);v=v[v.data_source.str.lower().isin(['yang_lei','yanglei'])].copy()
        for f in (ef,vf,*[base/n for n in ('X_unscaled.npy','target_GRU_displacement_nm.npy','target_EN_nm.npy','anchor_positions_EN_nm.npy')]):
            rel=f.relative_to(ROOT).as_posix(); assert rel in sums and sha(f)==sums[rel],f'checksum failure {rel}'; usedfiles.append({'path':rel,'sha256':sums[rel]})
        arrays={n:np.load(base/n,mmap_mode='r',allow_pickle=False) for n in ('X_unscaled.npy','target_GRU_displacement_nm.npy','target_EN_nm.npy','anchor_positions_EN_nm.npy')}
        assert arrays['X_unscaled.npy'].shape[1:]==(10,4) and arrays['X_unscaled.npy'].dtype==np.float32
        assert arrays['target_GRU_displacement_nm.npy'].shape[1:]==(15,2) and arrays['target_GRU_displacement_nm.npy'].dtype==np.float32
        assert arrays['target_EN_nm.npy'].shape[1:]==(2,15,2) and arrays['target_EN_nm.npy'].dtype==np.float32
        assert arrays['anchor_positions_EN_nm.npy'].shape[1:]==(2,2) and arrays['anchor_positions_EN_nm.npy'].dtype==np.float64
        assert not e.encounter_id.duplicated().any() and not v.X_row.duplicated().any()
        for row in e.itertuples(index=False):
            pair=v[v.encounter_id==row.encounter_id]; assert len(pair)==2 and set(pair.vessel)=={'A','B'}
            assert int(row.encounter_index)<len(arrays['target_EN_nm.npy'])
            for z in pair.itertuples(index=False):
                assert int(z.X_row)<len(arrays['X_unscaled.npy']) and int(z.X_row)<len(arrays['target_GRU_displacement_nm.npy'])
                assert int(z.original_encounter_id)==int(row.original_encounter_id)
                maprows.append({'episode_id':int(row.original_encounter_id),'stored_split':storage,'encounter_id':row.encounter_id,'encounter_index':int(row.encounter_index),'vessel':z.vessel,'vessel_id':z.vessel_id,'x_row':int(z.X_row),'high_risk_label':int(row.high_risk_label)})
    view=pd.DataFrame(maprows); assert len(view)==4800 and view.episode_id.nunique()==2400
    view=view.merge(expected,on='episode_id',validate='many_to_one').merge(ep[['scenario','high_risk_label']].reset_index(),on='episode_id',validate='many_to_one',suffixes=('','_raw'))
    assert (view.high_risk_label==view.high_risk_label_raw).all();view=view.drop(columns='high_risk_label_raw')
    vv=view.merge(rawv,on=['episode_id','vessel'],validate='one_to_one'); assert (vv.vessel_id.str.split(':').str[-1].astype(str)==vv.MMSI.astype(str)).all(), 'vessel mapping mismatch'
    pairs=view.drop_duplicates('episode_id').sort_values('episode_id');dev=pairs[pairs.author_split!='test'].copy();test=pairs[pairs.author_split=='test'].copy()
    assert len(dev)==1680 and len(test)==720 and set(dev.episode_id).isdisjoint(test.episode_id)
    strat=dev.scenario.astype(str)+'|'+dev.high_risk_label.astype(str); assert strat.value_counts().min()>=5
    skf=StratifiedKFold(n_splits=5,shuffle=True,random_state=SEED);folds=[]
    for k,(train,val) in enumerate(skf.split(dev,strat),1):
        t=dev.iloc[train];v=dev.iloc[val];assert len(t)==1344 and len(v)==336 and not set(t.episode_id)&set(v.episode_id)
        folds.extend({'fold':k,'role':role,'episode_id':int(i)} for role,frame in [('train',t),('validation',v)] for i in frame.episode_id)
    fold=pd.DataFrame(folds); assert (fold[fold.role=='validation'].episode_id.value_counts()==1).all() and set(fold[fold.role=='validation'].episode_id)==set(dev.episode_id)
    assert not set(fold.episode_id)&set(test.episode_id)
    # No fold artifact is written until all provenance, hashes and leakage checks pass.
    args.output.mkdir(parents=True,exist_ok=False)
    view.sort_values(['episode_id','vessel']).to_csv(args.output/'dataset_view.csv',index=False)
    fold.to_csv(args.output/'fold_manifest.csv',index=False)
    for k in range(1,6):
        for role in ('train','validation'): fold[(fold.fold==k)&(fold.role==role)][['episode_id']].to_csv(args.output/f'fold_{k}_{role}_episode_ids.csv',index=False)
    summary={'status':'PASS','author_split_source':'derived by prior postprocess; reconstructed from checksum-verified author vectorized code and CSV','author_manifest_sha256':sha(SPLIT),'author_csv_sha256':sha(rawfile),'author_code_sha256':sha(src),'author_manifest_mismatches':int((compare.author_split_expected!=compare.author_split_saved).sum()),'counts':{'development':len(dev),'author_test':len(test),'fold_train':1344,'fold_validation':336},'author_test_reused_benchmark':True,'storage_counts':view.drop_duplicates('episode_id').groupby(['author_split','stored_split']).size().to_dict().__str__(),'development_label_scenario':dev.groupby(['scenario','high_risk_label']).size().to_dict().__str__(),'fold_label_scenario':fold[fold.role=='validation'].merge(dev,on='episode_id').groupby(['fold','scenario','high_risk_label']).size().to_dict().__str__(),'synthetic_mmsi_shared_episodes':len(shared),'group_limit':'No verified scenario family or dependency group; scenario used for stratification, not grouping. Episode independence not proven.','seed':SEED,'split_method':'StratifiedKFold on scenario Ã— risk label','python':platform.python_version(),'sklearn':sklearn.__version__,'numpy':np.__version__,'pandas':pd.__version__,'source_files':usedfiles,'test_data_note':'Test storage contains author development; source array hashes/headers inspected, no training or inference.'}
    (args.output/'manifest.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    files=sorted(f for f in args.output.iterdir() if f.is_file());(args.output/'SHA256SUMS.txt').write_text(''.join(f'{sha(f)}  {f.name}\n' for f in files),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
