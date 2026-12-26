import asyncio,json,sqlite3
from datetime import datetime
import pytest
import health_db,metrics_db
from tests.unit.test_autosleep_payload import payload,NOW

pytestmark=pytest.mark.integration

def save(p=None):return metrics_db.upsert_autosleep_session(p or payload(),received_at=NOW,fallback_timezone='Europe/Moscow')
def test_upsert_duplicate_and_no_fake_stages(db):
 health_db.upsert_metrics_from_json('2026-02-12',{'sleep':{'totalSleep':6,'deep':1,'rem':1,'source':'Apple Watch'}},source='AppleHealth')
 assert save()['canonical_updated']
 first=db.fetchone('SELECT raw FROM daily_metrics WHERE date=?',('2026-02-12',))[0]
 assert save()['duplicate']
 assert db.fetchone('SELECT raw FROM daily_metrics WHERE date=?',('2026-02-12',))[0]==first
 d=health_db.get_day('2026-02-12');assert d['sleep']['totalSleep']==7.25
 assert d['sleep']['source']=='AutoSleep' and d['sleep']['deep'] is None
 assert 'autosleep' not in d and not (d.get('apple_health') or {}).get('sleep_total')
 row=db.fetchone('SELECT sleep_total,sleep_deep,sleep_rem,sleep_score FROM daily_metrics WHERE date=?',('2026-02-12',))
 assert tuple(row)==(7.25,None,None,None)
 # A later real HAE packet cannot fill AutoSleep stage columns with Watch estimates.
 q=dict(state='complete_day',received_at='2026-02-12T12:00:00+00:00',packet_id='a'*64,source='AppleHealth',period='default',aggregation='day')
 health_db.upsert_metrics_from_json('2026-02-12',{'sleep':{'totalSleep':6,'deep':1,'source':'Apple Watch','_source':'AppleHealth'},'_hae_export':{'sleep':q}},source='AppleHealth')
 assert health_db.get_day('2026-02-12')['sleep']['totalSleep']==7.25
 assert db.fetchone('SELECT sleep_deep FROM daily_metrics WHERE date=?',('2026-02-12',))[0] is None

def test_oura_preserved_and_invalid_rollback(db):
 health_db.upsert_metrics_from_json('2026-02-12',{'sleep':{'totalSleep':8,'source':'Oura'}},source='Oura')
 with pytest.raises(ValueError):save()
 assert health_db.get_day('2026-02-12')['sleep']['totalSleep']==8

def test_older_revision_rejected(db):
 save();p=payload();p['time_asleep']['Сон']='7,0';p.pop('sleep_rings');p['captured_at']='2026-02-12T10:00:00+03:00'
 with pytest.raises(ValueError):save(p)
 assert health_db.get_day('2026-02-12')['sleep']['totalSleep']==7.25

def test_later_correction_and_audit(db):
 save();p=payload();p['time_asleep']['Сон']='7,0';p.pop('sleep_rings');p['captured_at']='2026-02-12T10:40:00+03:00'
 save(p);assert health_db.get_day('2026-02-12')['sleep']['totalSleep']==7
 raw=json.loads(db.fetchone('SELECT raw FROM daily_metrics WHERE date=?',('2026-02-12',))[0]);assert len(raw['autosleep_history'])==1

@pytest.fixture
def endpoint(tmp_path,monkeypatch,db):
 import dashboard_routers.api_hae_ingest as api
 monkeypatch.setattr(api,'_check_token',lambda *a:None)
 monkeypatch.setattr(api,'_DATA',tmp_path)
 monkeypatch.setattr(api,'get_utcnow',lambda:datetime.fromisoformat('2026-02-12T08:00:00+00:00'))
 monkeypatch.setenv('HEALTH_TZ','Europe/Moscow')
 return api

def request(p):
 class R:
  async def stream(self):yield json.dumps(p).encode()
 return R()

def test_authenticated_ingest_and_archive_whitelist(endpoint,tmp_path,db):
 p=payload();p['private_note']='synthetic secret never archive'
 result=asyncio.run(endpoint.autosleep_ingest(request(p),authorization='synthetic',x_api_key=None))
 assert result['canonical_updated']
 raw=next((tmp_path/'autosleep_direct').glob('*.json')).read_text()
 assert 'synthetic secret' not in raw
 assert health_db.get_day('2026-02-12')['sleep']['totalSleep']==7.25

def test_storage_failure_not_acknowledged(endpoint,monkeypatch):
 from fastapi import HTTPException
 def fail(*a,**kw):raise sqlite3.OperationalError('synthetic private detail')
 monkeypatch.setattr(metrics_db,'upsert_autosleep_session',fail)
 with pytest.raises(HTTPException) as e:asyncio.run(endpoint.autosleep_ingest(request(payload()),authorization='synthetic',x_api_key=None))
 assert e.value.status_code==503 and 'private detail' not in e.value.detail

def test_auth_before_body(endpoint,monkeypatch):
 from fastapi import HTTPException
 def deny(*a):raise HTTPException(401,'unauthorized')
 monkeypatch.setattr(endpoint,'_check_token',deny)
 with pytest.raises(HTTPException) as e:asyncio.run(endpoint.autosleep_ingest(object(),authorization=None,x_api_key=None))
 assert e.value.status_code==401

def test_transaction_rolls_back_snapshot_and_audit(db):
 save();before=db.fetchone('SELECT raw,sleep_total FROM daily_metrics WHERE date=?',('2026-02-12',))
 db.execute("CREATE TRIGGER reject_snapshot BEFORE UPDATE ON daily_metrics BEGIN SELECT RAISE(ABORT, 'synthetic storage failure'); END")
 p=payload();p['captured_at']='2026-02-12T10:40:00+03:00';p.pop('sleep_rings');p['time_asleep']['Сон']='7,0'
 with pytest.raises(sqlite3.Error):save(p)
 after=db.fetchone('SELECT raw,sleep_total FROM daily_metrics WHERE date=?',('2026-02-12',));assert tuple(after)==tuple(before)

def test_ingest_size_limit_before_db(endpoint,db):
 from fastapi import HTTPException
 class R:
  async def stream(self):yield b'x'*65537
 with pytest.raises(HTTPException) as e:asyncio.run(endpoint.autosleep_ingest(R(),authorization='synthetic',x_api_key=None))
 assert e.value.status_code==413
 assert db.fetchone('SELECT COUNT(*) FROM daily_metrics')[0]==0

def test_direct_primary_cannot_be_replaced_by_hae(db):
 # Same public HAE call on the pre-change implementation; stored fixture is synthetic.
 direct={'sleep':{'totalSleep':7.25,'source':'AutoSleep','_source':'AutoSleepDirect'},'_hae_quality':{}}
 db.execute('INSERT INTO daily_metrics(date,raw,sleep_total) VALUES (?,?,?)',('2026-02-12',json.dumps(direct),7.25))
 q=dict(state='complete_day',received_at='2026-02-12T12:00:00+00:00',packet_id='a'*64,source='AppleHealth',period='default',aggregation='day')
 health_db.upsert_metrics_from_json('2026-02-12',{'sleep':{'totalSleep':5,'deep':1,'source':'Apple Watch','_source':'AppleHealth'},'_hae_export':{'sleep':q}},source='AppleHealth')
 assert health_db.get_day('2026-02-12')['sleep']['totalSleep']==7.25
 assert db.fetchone('SELECT sleep_deep FROM daily_metrics WHERE date=?',('2026-02-12',))[0] is None


def test_endpoint_falls_back_to_tenant_timezone_only_when_missing(endpoint, monkeypatch):
    calls = []

    def resolve():
        calls.append(True)
        return "Europe/Moscow"

    monkeypatch.setattr("location_signal.tenant_timezone", resolve)
    one = payload()
    two = payload()
    del two["timezone"]
    assert asyncio.run(endpoint.autosleep_ingest(request(one), authorization="synthetic"))["canonical_updated"]
    assert calls == []
    assert asyncio.run(endpoint.autosleep_ingest(request(two), authorization="synthetic"))["duplicate"]
    assert calls == [True]


def test_flight_without_sleep_creates_no_archive_or_night(endpoint, tmp_path, db):
    sample = payload()
    sample["time_asleep"] = {"Сон": "0"}
    sample.pop("sleep_rings")
    result = asyncio.run(endpoint.autosleep_ingest(request(sample), authorization="synthetic"))
    assert result == {"ok": True, "status": "no_sleep", "canonical_updated": False}
    assert db.fetchone("SELECT COUNT(*) FROM daily_metrics")[0] == 0
    assert not (tmp_path / "autosleep_direct").exists()
