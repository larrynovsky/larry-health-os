import json, secrets, sqlite3
from pathlib import Path
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI
from fastapi.testclient import TestClient
import metrics_db, health_db
from dashboard_routers import api_hae_ingest as api

def test_iphone_replay(tmp_path,db,monkeypatch):
    body=Path(__file__).resolve().parents[1].joinpath("fixtures", "autosleep_ru.json").read_bytes()
    p=json.loads(body)
    assert p["schema"]=="larry.autosleep.v1"
    ring=p["sleep_rings"]
    names=[k for k in ("REM","rem_hours","БДГ") if k in ring]
    assert len(names)==1
    expected = 1.2
    now=datetime.fromisoformat(p["captured_at"]).astimezone(timezone.utc)+timedelta(seconds=5)
    monkeypatch.setattr(api,"get_utcnow",lambda:now)
    monkeypatch.setattr(api,"_DATA",tmp_path)
    monkeypatch.setenv("HEALTH_SECRETS_DIR",str(tmp_path))
    key=secrets.token_hex(32)
    (tmp_path/"hae_ingest_token").write_text(key)
    app=FastAPI()
    app.include_router(api.router)
    client=TestClient(app)
    url="/hae/autosleep"
    assert client.post(url,content=body).status_code==401
    def send():
        return client.post(url,content=body,headers={"Content-Type":"application/json","Authorization":"Bearer "+key})
    resp=send()
    assert resp.status_code==200
    result=resp.json()
    assert result["canonical_updated"] and not result["duplicate"]
    day=result["day"]
    keyname="autosleep_rem_hours"
    def readback():
        with sqlite3.connect("file:"+str(health_db.DB_PATH)+"?mode=ro",uri=True) as conn:
            row,=conn.execute("select raw,sleep_rem from daily_metrics where date=?",(day,)).fetchall()
            assert row[1] is None
            saved=json.loads(row[0])["autosleep"]
            assert saved["source"]=="AutoSleepDirect"
            assert saved["snapshot_id"]==result["snapshot_id"]
            assert saved["estimates"][keyname]==expected
        assert metrics_db.get_autosleep_report_snapshot(day)["estimates"][keyname]==expected
        assert metrics_db.get_autosleep_analysis_basis(day)["estimates"][keyname]==expected
        assert health_db.get_day(day)["sleep_source_estimates"]["estimates"][keyname]==expected
    readback()
    assert json.loads(next((tmp_path/"autosleep_direct").glob("*.json")).read_text())["estimates"][keyname]==expected
    assert send().json()["duplicate"]
    readback()
