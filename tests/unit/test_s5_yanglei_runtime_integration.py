from pathlib import Path
import torch
from src.runtime.config import AUTHORITY, FINAL_LOCK_ID

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / 'artifacts/models/v1'
PIN = ROOT / 'artifacts/manifests/v1_runtime_pin.json'


def test_candidate_backend_s5_minutes_9_and_15(monkeypatch):
    import asyncio
    from backend.app.main import app
    from backend.app.runtime_http import RuntimeState
    from backend.tests.test_s5_04a_runtime_http import client_call,create,coverage,evaluate
    from tests.unit.test_s5_03_runtime_risk import validator
    for key,value in {'AIT3040_MODEL_PACKAGE':str(PKG),'AIT3040_MODEL_MANIFEST_PIN':str(PIN),
      'AIT3040_RUNTIME_DEVICE':'cpu','AIT3040_RUNTIME_AUTHORITY':AUTHORITY,'AIT3040_DEMO_MAX_VESSELS':'5',
      'AIT3040_MAX_CONCURRENCY':'1','AIT3040_MODEL_LOCK_ID':FINAL_LOCK_ID,'AIT3040_M5A_THRESHOLD':'0.495',
      'AIT3040_CV_THRESHOLD':'0.555'}.items():monkeypatch.setenv(key,value)
    torch.set_num_threads(1);runtime=RuntimeState();monkeypatch.setattr(app.state,'s5_runtime',runtime);monkeypatch.setattr(app.state,'replay_api',runtime.replay)
    async def run(client):
        session=await create(client);schema=validator('risk_response_v1.schema.json')
        for minute in (9,15):
            c=await client.post(f"/api/v1/replay/sessions/{session['session_id']}/control",headers={'Idempotency-Key':f'seek-{minute}'},json={'action':'SEEK','expected_version':session['version'],'target_time':f'2024-11-01T00:{minute:02d}:00Z'})
            assert c.status_code==200,c.text;session=c.json();assert session['status']=='PAUSED'
            cov=await coverage(client,session);assert len(cov['pairs'])==10
            counts={'alert':0,'no_alert':0,'unavailable':0}
            for i,pair in enumerate(cov['pairs']):
                response=await evaluate(client,session,cov,pair,f'new-{minute}-{i}');assert response.status_code==200,response.text
                risk=response.json()['risk'];schema.validate(risk);decision=risk['alert_triggered']
                if risk['forecast_status']=='AVAILABLE':
                    assert risk['model_status']['active_model']=='M5A';assert risk['threshold']==.495
                    assert len(risk['forecast']['forecast_timestamps'])==15
                    assert decision==(risk['risk_score']>=.495)
                counts['unavailable' if decision is None else ('alert' if decision else 'no_alert')]+=1
            print('CANDIDATE_DEMO',minute,counts,flush=True)
            if minute==9:assert counts['unavailable']>0
            else:assert counts['unavailable']==0
    try:asyncio.run(client_call(run))
    finally:runtime.close()

