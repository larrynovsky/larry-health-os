from datetime import date
import json,sqlite3
import pytest
import gp_agent,lifestyle_agents,metrics_db,health_db
from autosleep_payload import format_report_estimates
from tests.unit.test_autosleep_payload import payload,NOW

DAY=date(2026,2,12)
def save():
 return metrics_db.upsert_autosleep_session(payload(),received_at=NOW,fallback_timezone='Europe/Moscow')

def test_footer_reaches_actual_report_without_model_call(db,monkeypatch):
 save()
 monkeypatch.setattr(lifestyle_agents,'run_lifestyle_agents',lambda *a:{})
 def forbidden():raise AssertionError('No paid provider calls')
 monkeypatch.setattr(gp_agent,'_get_client',forbidden)
 report,_=gp_agent.generate_daily_report(DAY)
 assert 'Оценки AutoSleep:' in report
 assert 'глубокий сон — ≈2 ч 06 мин' in report
 assert 'качественный сон — ≈6 ч 30 мин' in report
 assert 'не стадии Apple Watch' in report
 assert 'autosleep' not in health_db.get_day(str(DAY))
 assert db.fetchone('SELECT sleep_deep,sleep_rem FROM daily_metrics WHERE date=?',(str(DAY),))[:] == (None,None)

def test_reader_excludes_unrelated_data_and_other_source(db):
 save();s=metrics_db.get_autosleep_report_snapshot(str(DAY))
 assert set(s)=={'day','source','snapshot_id','hours','estimates'}
 health_db.upsert_metrics_from_json(str(DAY),{'sleep':{'totalSleep':8,'source':'Oura'}},source='Oura')
 assert metrics_db.get_autosleep_report_snapshot(str(DAY)) is None

def test_wrong_day_not_reused(db):
 save();assert metrics_db.get_autosleep_report_snapshot('2026-02-13') is None
 assert format_report_estimates(metrics_db.get_autosleep_report_snapshot(str(DAY)),day='2026-02-13')==''

def test_missing_and_zero_distinct():
 s=dict(day=str(DAY),source='AutoSleepDirect',hours=8,estimates={'autosleep_deep_hours':0})
 text=format_report_estimates(s,day=str(DAY));assert 'глубокий сон — 0 мин' in text
 assert 'качественный' not in text
 assert format_report_estimates(dict(s,estimates={}),day=str(DAY))==''

@pytest.mark.parametrize('bad',[None,True,-1,float('nan'),float('inf'),9,'3,5'])
def test_invalid_value_not_rendered(bad):
 s=dict(day=str(DAY),source='AutoSleepDirect',hours=8,estimates={'autosleep_deep_hours':bad})
 assert format_report_estimates(s,day=str(DAY))==''

def test_changed_snapshot_does_not_append_stale_values(db):
 save();initial=gp_agent._autosleep_snapshot_for_report(DAY)
 p=payload();p['captured_at']='2026-02-12T10:40:00+03:00';p['sleep_rings']['Глубокий']='1,0'
 metrics_db.upsert_autosleep_session(p,received_at=NOW,fallback_timezone='Europe/Moscow')
 report=gp_agent._append_autosleep_report_data('synthetic report',DAY,initial)
 assert 'обновились во время' in report and '2 ч 06 мин' not in report

def test_unavailable_optional_storage_keeps_report(db,monkeypatch,caplog):
 save();initial=gp_agent._autosleep_snapshot_for_report(DAY)
 def fail(*a):raise sqlite3.OperationalError('synthetic sensitive details')
 monkeypatch.setattr(metrics_db,'get_autosleep_report_snapshot',fail)
 report=gp_agent._append_autosleep_report_data('independent main report',DAY,initial)
 assert report.startswith('independent main report') and 'недоступны' in report
 assert 'read failed type=OperationalError' in caplog.text
 assert 'sensitive details' not in caplog.text

def test_corrupt_or_inconsistent_storage_not_silently_promoted(db):
 save();row=db.fetchone('SELECT raw FROM daily_metrics WHERE date=?',(str(DAY),));raw=json.loads(row[0]);raw['autosleep']['hours']=5
 db.execute('UPDATE daily_metrics SET raw=? WHERE date=?',(json.dumps(raw),str(DAY)))
 with pytest.raises(ValueError):metrics_db.get_autosleep_report_snapshot(str(DAY))

def test_subminute_positive_value_not_reported_as_zero():
 s=dict(day=str(DAY),source='AutoSleepDirect',hours=8,estimates={'autosleep_deep_hours':0.001})
 text=format_report_estimates(s,day=str(DAY))
 assert 'глубокий сон — <1 мин' in text and '— 0 мин' not in text

def test_normal_model_report_keeps_factual_footer_outside_prompt(db,monkeypatch):
 from types import SimpleNamespace
 import llm_client
 save();requests=[]
 monkeypatch.delenv('MORNING_BRIEF_GATE',raising=False)
 monkeypatch.setenv('HEALTH_LLM_PROVIDER','openai')
 monkeypatch.setattr(lifestyle_agents,'run_lifestyle_agents',lambda *a:{'lifestyle_sleep':'SLEEP 2026-02-12\nDuration: 7.25h'})
 def create(**kwargs):requests.append(kwargs);return SimpleNamespace()
 monkeypatch.setattr(gp_agent,'_get_client',lambda:SimpleNamespace(messages=SimpleNamespace(create=create)))
 monkeypatch.setattr(llm_client,'answer_text',lambda response:'Основной текст отчёта.')
 text,_=gp_agent.generate_daily_report(DAY)
 assert text.startswith('Основной текст отчёта.')
 assert 'Оценки AutoSleep:' in text and 'глубокий сон — ≈2 ч 06 мин' in text
 assert len(requests)==1
 assert 'Оценки AutoSleep:' not in str(requests[0]['messages'])


def test_daily_reader_exposes_only_coherent_selected_source_evidence(db):
 save();day=health_db.get_day(str(DAY))
 evidence=day['sleep_source_estimates']
 assert evidence['day']==str(DAY) and evidence['source']=='AutoSleepDirect'
 assert evidence['estimates']=={'autosleep_deep_hours':2.1,'autosleep_quality_hours':6.5}
 assert 'autosleep_history' not in day and 'autosleep' not in day
 assert day['sleep']['deep'] is None and day['sleep']['rem'] is None
 health_db.upsert_metrics_from_json(str(DAY),{'sleep':{'totalSleep':8,'source':'Oura'}},source='Oura')
 assert 'sleep_source_estimates' not in health_db.get_day(str(DAY))


def test_inconsistent_snapshot_is_visible_but_not_reasoning_evidence(db,caplog):
 save();raw=json.loads(db.fetchone('SELECT raw FROM daily_metrics WHERE date=?',(str(DAY),))[0])
 raw['autosleep']['hours']=5
 db.execute('UPDATE daily_metrics SET raw=? WHERE date=?',(json.dumps(raw),str(DAY)))
 day=health_db.get_day(str(DAY))
 assert 'sleep_source_estimates' not in day and day['_sleep_estimates_unavailable']
 assert 'unavailable type=ValueError' in caplog.text
 assert '5' not in caplog.text


def test_autosleep_inputs_reach_daily_model_before_answer(db,monkeypatch):
 from types import SimpleNamespace
 import llm_client
 save();requests=[]
 monkeypatch.delenv('MORNING_BRIEF_GATE',raising=False)
 monkeypatch.setenv('HEALTH_LLM_PROVIDER','openai')
 def create(**kwargs):requests.append(kwargs);return SimpleNamespace()
 monkeypatch.setattr(gp_agent,'_get_client',lambda:SimpleNamespace(messages=SimpleNamespace(create=create)))
 monkeypatch.setattr(llm_client,'answer_text',lambda response:'Синтетический ответ.')
 before=db.fetchone('SELECT raw FROM daily_metrics WHERE date=?',(str(DAY),))[0]
 gp_agent.generate_daily_report(DAY)
 assert len(requests)==1
 user_text=str(requests[0]['messages'])
 assert 'глубокий сон — ≈2 ч 06 мин' in user_text
 assert 'качественный сон — ≈6 ч 30 мин' in user_text
 assert 'AutoSleepDirect' in user_text and 'не стадия N3' in user_text
 assert db.fetchone('SELECT raw FROM daily_metrics WHERE date=?',(str(DAY),))[0]==before
 assert db.fetchone('SELECT sleep_deep,sleep_rem FROM daily_metrics WHERE date=?',(str(DAY),))[:]==(None,None)


def test_mdt_brief_contains_source_estimates_without_stage_thresholds(db,monkeypatch):
 save();agent=lifestyle_agents.SleepAgent()
 # Large synthetic foreign-source baseline must not become an AutoSleep baseline.
 monkeypatch.setattr(health_db,'get_stats',lambda *a:{'avg_deep':9,'avg_rem':9,'n_days':30})
 text=agent.get_mdt_data_brief(DAY,DAY)
 assert 'глубокий сон — ≈2 ч 06 мин' in text and 'качественный сон — ≈6 ч 30 мин' in text
 assert 'не стадия N3' in text
 assert '540m' not in text and 'мало глубокого сна' not in text
 assert 'REM (Sleep Stages через AutoSleep)' not in text


def test_period_context_includes_dated_autosleep_evidence(db):
 import gp_context
 from datetime import timedelta
 save()
 text=gp_context.build_gp_context(DAY+timedelta(days=1),period_days=1)
 assert 'Источник сна 2026-02-12: AutoSleepDirect' in text
 assert 'глубокий сон — ≈2 ч 06 мин' in text and 'качественный сон — ≈6 ч 30 мин' in text
 assert 'не сравнивается с порогами/средними стадий' in text


def test_missing_estimates_are_not_zeros_in_analysis(db):
 p=payload();p.pop('sleep_rings')
 metrics_db.upsert_autosleep_session(p,received_at=NOW,fallback_timezone='Europe/Moscow')
 text=lifestyle_agents.SleepAgent().get_mdt_data_brief(DAY,DAY)
 assert 'не переданы' in text
 assert 'глубокий сон — 0' not in text and 'качественный сон — 0' not in text


def test_autosleep_inputs_reach_mdt_model_without_provider_calls(db,monkeypatch):
 import asyncio,llm_client
 from types import SimpleNamespace
 save();requests=[]
 monkeypatch.setenv('HEALTH_LLM_PROVIDER','openai')
 async def create(**kwargs):requests.append(kwargs);return SimpleNamespace()
 client=SimpleNamespace(messages=SimpleNamespace(create=create))
 monkeypatch.setattr(llm_client,'answer_text',lambda r:'Синтетическое мнение.')
 text=asyncio.run(lifestyle_agents.SleepAgent().generate_mdt_opinion(DAY,DAY,client=client))
 assert text=='Синтетическое мнение.' and len(requests)==1
 message=str(requests[0]['messages'])
 assert 'глубокий сон — ≈2 ч 06 мин' in message and 'качественный сон — ≈6 ч 30 мин' in message
 assert 'не стадия N3' in message


@pytest.mark.parametrize('source',['Oura','Apple Watch'])
def test_without_autosleep_existing_sleep_analysis_is_unchanged(db,source):
 health_db.upsert_metrics_from_json(str(DAY),{'sleep':{'totalSleep':7,'deep':1,'rem':1,'source':source}},
                                    source='Oura' if source=='Oura' else 'AppleHealth')
 d=health_db.get_day(str(DAY))
 assert 'sleep_source_estimates' not in d and '_sleep_estimates_unavailable' not in d
 assert d['sleep']['deep']==1 and d['sleep']['rem']==1
 text=lifestyle_agents.SleepAgent().get_mdt_data_brief(DAY,DAY)
 assert 'Deep: 60m' in text and 'REM: 60m' in text
 assert 'AutoSleep' not in text


def test_same_daily_call_saves_sleep_analysis_for_dashboard(db,monkeypatch):
 from types import SimpleNamespace
 import llm_client,agent_reports_db
 from autosleep_analysis import START,END,evidence_id
 save();health_db.upsert_metrics_from_json('2026-02-11',{'hrv':{'avg':44,'unit':'ms','source':'SyntheticWatch'}},source='AppleHealth')
 requests=[];monkeypatch.setenv('HEALTH_LLM_PROVIDER','openai');monkeypatch.delenv('MORNING_BRIEF_GATE',raising=False)
 def create(**kw):requests.append(kw);return SimpleNamespace()
 monkeypatch.setattr(gp_agent,'_get_client',lambda:SimpleNamespace(messages=SimpleNamespace(create=create)))
 paragraph='Сон по AutoSleep: качество сопоставимо с собственной историей. ВСР за предыдущий день; это не ночная ВСР. Истории мало.'
 monkeypatch.setattr(llm_client,'answer_text',lambda r:'Начало. '+START+paragraph+END+' Конец.')
 report,_=gp_agent.generate_daily_report(DAY)
 assert len(requests)==1 and paragraph in report and START not in report
 assert START in str(requests[0]['messages']) and 'descriptive_baseline' in str(requests[0]['messages'])
 basis=metrics_db.get_autosleep_analysis_basis(str(DAY))
 with health_db.get_conn() as conn:record=agent_reports_db.get_autosleep_analysis(conn,day=str(DAY),fingerprint=evidence_id(basis))
 assert record['text']==paragraph and record['fresh']
 assert record['generated_at'] and record['method']=='existing_daily_gp_call'
 assert basis['hrv_day']=='2026-02-11' and basis['hrv']['avg']==44
 assert db.fetchone("SELECT COUNT(*) FROM agent_reports WHERE agent_type='autosleep_analysis'")[0]==1


def test_assessment_store_is_idempotent_and_changed_basis_is_stale(db):
 import agent_reports_db
 from autosleep_analysis import evidence_id
 save();basis=metrics_db.get_autosleep_analysis_basis(str(DAY));fingerprint=evidence_id(basis)
 kw=dict(generated_at='2026-02-12T09:00:00+00:00',context_id='c'*64)
 a=agent_reports_db.save_autosleep_analysis(str(DAY),fingerprint,'Synthetic assessment',**kw)
 assert agent_reports_db.save_autosleep_analysis(str(DAY),fingerprint,'Retry assessment',**kw)==a
 p=payload();p['captured_at']='2026-02-12T10:40:00+03:00';p['sleep_rings']['Глубокий']='1,0'
 metrics_db.upsert_autosleep_session(p,received_at=NOW,fallback_timezone='Europe/Moscow')
 with health_db.get_conn() as conn:record=agent_reports_db.get_autosleep_analysis(conn,day=str(DAY),fingerprint=evidence_id(metrics_db.get_autosleep_analysis_basis(str(DAY))))
 assert record['text']=='Synthetic assessment' and not record['fresh']


def test_history_baselines_exclude_today_and_foreign_source(db):
 import hashlib
 save()
 from datetime import timedelta
 previous=payload();previous['captured_at']='2026-02-11T10:30:00+03:00'
 previous['time_asleep']={'Сон':'6','Начать':'Ср, 11.02.26, 12:30 AM','До':'Ср, 11.02.26, 08:30 AM'}
 previous['sleep_rings']={'Сон':'6','Глубокий':'1','Качеств.':'5'}
 metrics_db.upsert_autosleep_session(previous,received_at=NOW-timedelta(days=1),fallback_timezone='Europe/Moscow')
 health_db.upsert_metrics_from_json('2026-02-10',{'sleep':{'source':'Oura','totalSleep':10,'deep':9}},source='Oura')
 basis=metrics_db.get_autosleep_analysis_basis(str(DAY))
 assert basis['descriptive_baseline']['7d']['hours']=={'n':1,'mean_hours':6}
 assert basis['descriptive_baseline']['7d']['autosleep_deep_hours']=={'n':1,'mean_hours':1}
 assert basis['descriptive_baseline']['7d']['autosleep_quality_hours']=={'n':1,'mean_hours':5}


def test_assessment_storage_failure_preserves_main_report(db,monkeypatch,caplog):
 from types import SimpleNamespace
 import llm_client,agent_reports_db
 from autosleep_analysis import START,END
 save();monkeypatch.setenv('HEALTH_LLM_PROVIDER','openai')
 monkeypatch.setattr(gp_agent,'_get_client',lambda:SimpleNamespace(messages=SimpleNamespace(create=lambda **kw:SimpleNamespace())))
 monkeypatch.setattr(llm_client,'answer_text',lambda r:START+'Синтетический анализ сна.'+END+' Основной отчёт.')
 def fail(*a,**kw):raise sqlite3.OperationalError('sensitive synthetic payload must not be logged')
 monkeypatch.setattr(agent_reports_db,'save_autosleep_analysis',fail)
 report,_=gp_agent.generate_daily_report(DAY)
 assert 'Основной отчёт' in report and START not in report
 assert 'persistence unavailable type=OperationalError' in caplog.text
 assert 'sensitive synthetic payload' not in caplog.text


def test_analysis_context_revision_creates_new_record_without_duplicate_retry(db):
 import agent_reports_db
 kw=dict(generated_at='2026-02-12T09:00:00+00:00')
 a=agent_reports_db.save_autosleep_analysis(str(DAY),'a'*64,'First',context_id='b'*64,**kw)
 b=agent_reports_db.save_autosleep_analysis(str(DAY),'a'*64,'Updated clinical context',context_id='c'*64,**kw)
 assert a!=b
 assert agent_reports_db.save_autosleep_analysis(str(DAY),'a'*64,'Retry',context_id='c'*64,**kw)==b


def test_rem_reaches_report_and_basis_without_promoting_stage_column(db):
    sample = payload()
    sample["sleep_rings"]["rem_hours"] = "1,25"
    metrics_db.upsert_autosleep_session(sample, received_at=NOW, fallback_timezone="Europe/Moscow")

    row = health_db.get_day(str(DAY))
    assert row["sleep_source_estimates"]["estimates"]["autosleep_rem_hours"] == 1.25
    assert "REM (Sleep Stages через AutoSleep) — ≈1 ч 15 мин" in lifestyle_agents.SleepAgent().get_mdt_data_brief(DAY, DAY)
    assert metrics_db.get_autosleep_analysis_basis(str(DAY))["estimates"]["autosleep_rem_hours"] == 1.25
    assert db.fetchone("SELECT sleep_rem FROM daily_metrics WHERE date = ?", (str(DAY),))[0] is None


def test_assessment_uses_only_earlier_comparable_personal_hrv(db, monkeypatch):
    save()

    def add_hrv(day, value, source):
        provider = "Oura" if source == "Oura" else "AppleHealth"
        health_db.upsert_metrics_from_json(day, {
            "hrv": {"avg": value, "unit": "ms", "source": source},
        }, source=provider)

    add_hrv("2026-02-09", 27, "AppleHealth")
    add_hrv("2026-02-08", 31, "AppleHealth")
    add_hrv("2026-02-10", 80, "Oura")
    add_hrv("2026-02-11", 42, "AppleHealth")
    add_hrv("2026-02-12", 70, "AppleHealth")

    basis = metrics_db.get_autosleep_analysis_basis(str(DAY))
    assert basis["hrv"]["avg"] == 42
    assert basis["personal_hrv_history"] == {"n": 2, "min_n": 14, "sufficient": False}

    import hae_snapshot_policy
    settings = dict(hae_snapshot_policy.evidence_settings(), hrv_history_min_n=2)
    monkeypatch.setattr(hae_snapshot_policy, "evidence_settings", lambda: settings)
    basis = metrics_db.get_autosleep_analysis_basis(str(DAY))
    assert basis["personal_hrv_history"] == {
        "n": 2, "min_n": 2, "sufficient": True, "min_ms": 27, "max_ms": 31}
