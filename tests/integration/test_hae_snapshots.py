"""Real parser → JSON → SQLite → public reader; all inputs synthetic."""
import json
from datetime import date
import pytest
import health_db
import import_apple_health as ia
from hae_snapshot_policy import ExportContext, describe_day

pytestmark=pytest.mark.integration
DAY='2026-02-12'
def context(period='default',stamp='2026-02-12T09:00:00+00:00'):
 return dict(period=period,aggregation='day',received_at=stamp,reference_day=DAY)
def packet(tmp_path,steps=3210,sleep=7.5,period='default',stamp='2026-02-12T09:00:00+00:00'):
 payload={'data':{'metrics':[
 {'name':'step_count','units':'count','data':[{'date':'2026-02-11 00:00:00 +0300','qty':steps}]},
 {'name':'sleep_analysis','units':'hr','data':[{'date':DAY+' 00:00:00 +0300','totalSleep':sleep,'source':'Apple Watch','sleepStart':'2026-02-11 23:30:00 +0300','sleepEnd':DAY+' 07:00:00 +0300'}]}]}}
 p=tmp_path/'packet.json';p.write_text(json.dumps(payload))
 return ia.process_hae_json(p,export_context=context(period,stamp))
@pytest.fixture
def daily_dir(tmp_path,monkeypatch,db):
 p=tmp_path/'daily';monkeypatch.setattr(ia,'HEALTH_DATA',p)
 return p

def test_partial_after_full_and_restart(daily_dir,tmp_path,db):
 full=packet(tmp_path);ia.save_daily_summaries(full)
 partial=packet(tmp_path,111,5.9,'sinceLastSync','2026-02-12T11:00:00+00:00');ia.save_daily_summaries(partial)
 assert health_db.get_day('2026-02-11')['steps']==3210
 assert health_db.get_day(DAY)['sleep']['totalSleep']==7.5
 assert db.fetchone('SELECT sleep_total FROM daily_metrics WHERE date=?',(DAY,))[0]==7.5
 archive=json.loads((daily_dir/(DAY+'.json')).read_text())
 ia.save_daily_summaries({DAY:archive})
 assert health_db.get_day(DAY)['sleep']['totalSleep']==7.5

def test_partial_first_then_complete(daily_dir,tmp_path,db):
 ia.save_daily_summaries(packet(tmp_path,111,5.9,'sinceLastSync'))
 assert health_db.get_day('2026-02-11')['steps']==111
 pending=health_db.get_day(DAY)
 assert pending['sleep']['totalSleep']==5.9 and 'sleep' in pending['_hae_pending_fields']
 assert '_hae_unverified' not in pending
 assert db.fetchone('SELECT sleep_total FROM daily_metrics WHERE date=?',(DAY,))[0]==5.9
 ia.save_daily_summaries(packet(tmp_path,stamp='2026-02-12T12:00:00+00:00'))
 assert health_db.get_day(DAY)['sleep']['totalSleep']==7.5
 assert health_db.get_day('2026-02-11')['steps']==3210

def test_existing_apple_sleep_and_other_metrics_stay_visible(daily_dir,tmp_path,db):
 health_db.upsert_metrics_from_json(DAY,{'sleep':{'totalSleep':5.9,'source':'Apple Watch'},'hrv':{'avg':40}},source='AppleHealth')
 ia.save_daily_summaries(packet(tmp_path,111,5.9,'sinceLastSync'))
 observed=health_db.get_day(DAY)
 assert observed['sleep']['totalSleep']==5.9
 assert observed['hrv']['avg']==40
 assert db.fetchone('SELECT sleep_total FROM daily_metrics WHERE date=?',(DAY,))[0]==5.9

def test_oura_before_and_after(daily_dir,tmp_path,db):
 health_db.upsert_metrics_from_json(DAY,{'sleep':{'totalSleep':8,'source':'Oura'}},source='Oura')
 ia.save_daily_summaries(packet(tmp_path,111,5.9,'sinceLastSync'))
 assert health_db.get_day(DAY)['sleep']['totalSleep']==8
 health_db.upsert_metrics_from_json('2026-02-11',{'steps':4000},source='Oura')
 assert health_db.get_day('2026-02-11')['steps']==4000

def test_db_failure_not_acknowledged(daily_dir,tmp_path,db,monkeypatch,caplog):
 def fail(*a,**kw): raise OSError('synthetic')
 monkeypatch.setattr(health_db,'upsert_metrics_from_json',fail)
 with pytest.raises(OSError): ia.save_daily_summaries(packet(tmp_path))
 assert 'HAE SQLite write failed' in caplog.text

def test_endpoint_archives_unique_files_and_only_safe_context(daily_dir,tmp_path,db,monkeypatch):
 import asyncio
 import dashboard_routers.api_hae_ingest as api
 import hae_checker
 monkeypatch.setattr(api,'_check_token',lambda *a:None)
 monkeypatch.setattr(api,'_REST_DIR',tmp_path/'rest')
 monkeypatch.setattr(api,'get_today',lambda:date(2026,2,12))
 monkeypatch.setattr(hae_checker,'judge_payload',lambda p:[])
 monkeypatch.setattr(ia,'_mark_apple_health_fresh',lambda:None)
 packet(tmp_path)
 body=(tmp_path/'packet.json').read_bytes()
 class Request:
  headers={'automation-period':'Default','automation-aggregation':'Days','Authorization':'SYNTHETIC SECRET','automation-name':'SYNTHETIC PERSON'}
  async def body(self):return body
 for _ in range(2):
  result=asyncio.run(api.hae_ingest(Request(),authorization='synthetic',x_api_key=None))
  assert result['rows_written']==2
 files=list((tmp_path/'rest').glob('*.json'));assert len(files)==2
 for f in files:
  sidecar=json.loads((tmp_path/'rest'/(f.name+'.context')).read_text())
  assert set(sidecar)=={'period','aggregation','received_at','reference_day'}
  assert sidecar['period']=='default' and sidecar['aggregation']=='day'

def test_endpoint_db_failure_does_not_mark_fresh(daily_dir,tmp_path,db,monkeypatch):
 import asyncio
 import dashboard_routers.api_hae_ingest as api
 from fastapi import HTTPException
 monkeypatch.setattr(api,'_check_token',lambda *a:None)
 monkeypatch.setattr(api,'_REST_DIR',tmp_path/'rest')
 def fail(*a,**kw):raise OSError('synthetic private payload must not escape')
 monkeypatch.setattr(ia,'save_daily_summaries',fail)
 marks=[];monkeypatch.setattr(ia,'_mark_apple_health_fresh',lambda:marks.append(True))
 class Request:
  headers={}
  async def body(self):return b'{"data":{"metrics":[]}}'
 with pytest.raises(HTTPException) as exc:
  asyncio.run(api.hae_ingest(Request(),authorization='synthetic',x_api_key=None))
 assert exc.value.status_code==503 and 'private payload' not in exc.value.detail
 assert not marks and len(list((tmp_path/'rest').glob('*.json')))==1

def test_report_without_sensor_briefs_explains_partial_data(db,monkeypatch):
 import gp_agent,lifestyle_agents
 monkeypatch.setattr(lifestyle_agents,'run_lifestyle_agents',lambda *a:{})
 monkeypatch.setattr(health_db,'get_day',lambda d:{'_hae_pending_fields':['sleep','steps']})
 text,result=gp_agent.generate_daily_report(date(2026,2,12))
 assert 'неполный экспорт' in text and result is None

def test_regression_partial_snapshot_cannot_replace_canonical_total(daily_dir,db):
 # Same public call on both versions; old implementation ignores completeness metadata.
 def snapshot(total,steps,state):
  q=dict(state=state,source='AppleHealth',packet_id=('a' if state=='complete_day' else 'b')*64,
         received_at='2026-02-12T09:00:00+00:00',period='default',aggregation='day')
  return {DAY:{'sleep':{'totalSleep':total,'source':'Apple Watch','_source':'AppleHealth'},
               'steps':steps,'_hae_export':{'sleep':q,'steps':q}}}
 ia.save_daily_summaries(snapshot(7.5,3210,'complete_day'))
 ia.save_daily_summaries(snapshot(5.9,111,'partial'))
 actual=health_db.get_day(DAY)
 assert actual['sleep']['totalSleep']==7.5
 assert actual['steps']==3210
 assert json.loads((daily_dir/(DAY+'.json')).read_text())['steps']==3210


@pytest.mark.parametrize('total',[3210,0])
def test_closed_day_activity_after_direct_sleep_reaches_report_reader(daily_dir,tmp_path,db,total):
 from datetime import datetime
 import metrics_db
 from tests.unit.test_autosleep_payload import payload,NOW
 from lifestyle_agents import MovementAgent
 def activity(stamp,reference,value):
  path=tmp_path/'activity.json'
  path.write_text(json.dumps({'data':{'metrics':[
   {'name':'step_count','units':'count','data':[{'date':DAY+' 00:00:00 +0300','qty':value}]},
   {'name':'active_energy','units':'kcal','data':[{'date':DAY+' 00:00:00 +0300','qty':120}]},
   {'name':'walking_running_distance','units':'km','data':[{'date':DAY+' 00:00:00 +0300','qty':2.1}]}]}}))
  return ia.process_hae_json(path,export_context=dict(period='default',aggregation='day',received_at=stamp,reference_day=reference))
 ia.save_daily_summaries(activity('2026-02-12T09:00:00+00:00',DAY,10))
 metrics_db.upsert_autosleep_session(payload(),received_at=NOW,fallback_timezone='Europe/Moscow')
 before=db.fetchone('SELECT raw FROM daily_metrics WHERE date=?',(DAY,))[0]
 direct=json.loads(before)['autosleep']
 full=activity('2026-02-13T09:00:00+00:00','2026-02-13',total)
 ia.save_daily_summaries(full)
 observed=health_db.get_day(DAY)
 assert observed['steps']==total and observed['active_kcal']==120 and observed['distance_km']==2.1
 assert 'steps' not in observed.get('_hae_pending_fields',[])
 assert observed['sleep']['totalSleep']==7.25 and observed['sleep']['_source']=='AutoSleepDirect'
 assert db.fetchone('SELECT steps,sleep_total,sleep_deep,sleep_rem FROM daily_metrics WHERE date=?',(DAY,))[:]==(total,7.25,None,None)
 stored=json.loads(db.fetchone('SELECT raw FROM daily_metrics WHERE date=?',(DAY,))[0])
 assert stored['autosleep']==direct
 assert json.loads((daily_dir/(DAY+'.json')).read_text())['steps']==total
 ia.save_daily_summaries(full)
 assert db.fetchone('SELECT raw FROM daily_metrics WHERE date=?',(DAY,))[0]==json.dumps(stored,ensure_ascii=False)
 if total:
  agent=MovementAgent();assert agent.has_data(observed)
  brief=agent.generate_brief(observed,{}, {},date(2026,2,12))
  assert '3,210' in brief


def test_since_last_sync_default_keeps_multiple_provisional_packets(daily_dir, tmp_path, db, monkeypatch):
    import asyncio
    from datetime import datetime, timedelta
    import dashboard_routers.api_hae_ingest as api
    import hae_checker
    from lifestyle_agents import MovementAgent, SleepAgent

    clock = datetime.fromisoformat("2026-02-12T10:00:00+00:00")
    monkeypatch.setattr(api, "_check_token", lambda *args: None)
    monkeypatch.setattr(api, "_REST_DIR", tmp_path / "rest")
    monkeypatch.setattr(api, "get_today", lambda: date.fromisoformat(DAY))
    monkeypatch.setattr(api, "get_utcnow", lambda: clock)
    monkeypatch.setattr(hae_checker, "judge_payload", lambda _: [])
    monkeypatch.setattr(ia, "_mark_apple_health_fresh", lambda: None)

    class Request:
        headers = {"automation-period": "Since Last Sync", "automation-aggregation": "Default"}

        def __init__(self, step_count, distance):
            observations = [
                ("step_count", "count", step_count),
                ("active_energy", "kcal", 60),
                ("walking_running_distance", "km", distance),
            ]
            metrics = [
                {"name": name, "units": unit, "data": [{"date": f"{DAY} 08:00:00 +0300", "qty": qty}]}
                for name, unit, qty in observations
            ]
            metrics.append({
                "name": "sleep_analysis", "units": "hr", "data": [
                    {"date": f"{DAY} 00:00:00 +0300", "totalSleep": 6, "source": "Apple Watch"}
                ],
            })
            self.data = json.dumps({"data": {"metrics": metrics}}).encode()

        async def body(self):
            return self.data

    for steps, distance in ((150, 0.3), (400, 0.7), (280, 0.5), (150, 0.3)):
        clock += timedelta(minutes=21)
        result = asyncio.run(api.hae_ingest(Request(steps, distance), authorization=None, x_api_key=None))
        assert set(result["pending_complete_snapshot"]) >= {"steps", "active_kcal", "distance_km", "sleep"}

    observed = health_db.get_day(DAY)
    assert observed["steps"] == 280
    assert observed["active_kcal"] == 60
    assert observed["distance_km"] == 0.5
    assert observed["sleep"]["totalSleep"] == 6
    assert set(observed["_hae_pending_fields"]) >= {"steps", "active_kcal", "distance_km", "sleep"}
    values = db.fetchone("SELECT steps, active_kcal, distance_km, sleep_total FROM daily_metrics WHERE date=?", (DAY,))
    assert tuple(values) == (280, 60, 0.5, 6)
    assert "avg_sleep" not in health_db.get_stats(7, date.fromisoformat(DAY))

    for agent in (MovementAgent(), SleepAgent()):
        summary = agent.generate_brief(observed, {}, {}, date.fromisoformat(DAY))
        assert "предварительно" in summary
        assert "⚠" not in summary

    archive = json.loads((daily_dir / f"{DAY}.json").read_text())
    ia.save_daily_summaries({DAY: archive})
    assert health_db.get_day(DAY) == observed


def test_read_recovers_provisional_value_from_previous_patch(db):
    raw = {
        "_hae_quality": {"steps": {"state": "partial", "source": "AppleHealth"}},
        "_hae_unverified": {"steps": {"previous": 627, "latest": 301}},
    }
    db.execute("INSERT INTO daily_metrics (date, raw) VALUES (?, ?)", (DAY, json.dumps(raw)))
    observed = health_db.get_day(DAY)
    assert observed["steps"] == 627
    assert "steps" in observed["_hae_pending_fields"]
    assert "_hae_unverified" not in observed
