"""Датчик Oura судит синхронизацию, а не наличие ночных данных (решение владельца 06.12, §14).

Что краснеет, если вернуть старое или сломать новое:
- порог не судится → test_stale_own_tenant_fails;
- сиблинг краснит ночной прогон владельца или получает дату → test_stale_sibling_warns_without_date;
- судят события, а не метку (ночей нет — тревога) → test_no_nights_but_fresh_sync_is_quiet;
- «сейчас» берётся с часов машины, а не из модуля → все тесты (дата 2040, §20);
- нет метки — молчание → test_never_synced_is_loud.
Данные выдуманы.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, time

import pytest

pytestmark = pytest.mark.unit

TODAY = date(2040, 3, 20)
NOW = datetime.combine(TODAY, time(6, 0))


def _tenant(mark_hours_ago=None, nights=0):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE memory (key TEXT, value TEXT, active INT, updated_at TEXT)")
    c.execute("CREATE TABLE daily_metrics (date TEXT, hrv REAL, sleep_total REAL)")
    for i in range(nights):
        c.execute("INSERT INTO daily_metrics VALUES (?, 40, 7)", (f"2040-03-{19 - i:02d}",))
    if mark_hours_ago is not None:
        from datetime import timedelta
        ts = (NOW - timedelta(hours=mark_hours_ago)).isoformat(timespec="seconds")
        c.execute("INSERT INTO memory VALUES ('last_import_oura', ?, 1, ?)", (ts, ts))
    return c


@pytest.fixture
def sensor(monkeypatch):
    import integrity_tests as I
    got = {"warn": [], "fail": []}
    monkeypatch.setattr(I, "today", TODAY)
    monkeypatch.setattr(I, "get_now", lambda tz=None: NOW)
    monkeypatch.setattr(I.db, "get_conit_limit", lambda source: 26.0)
    monkeypatch.setattr(I, "warn", lambda label, detail="": got["warn"].append((label, detail)))
    monkeypatch.setattr(I, "fail_", lambda label, detail="": got["fail"].append((label, detail)))

    def run(*tenants):
        monkeypatch.setattr(I, "_iter_tenant_ro", lambda: iter(tenants))
        return I.check_tenant_oura_sync()
    return run, got


def test_fresh_sync_is_quiet(sensor):
    run, got = sensor
    assert run(("owner", _tenant(10, nights=7), True)) == {"owner": 10.0}
    assert got == {"warn": [], "fail": []}


def test_no_nights_but_fresh_sync_is_quiet(sensor):
    """Кольцо не надето неделю, поток жив — не тревога: владелец вправе не носить и не тренироваться."""
    run, got = sensor
    run(("owner", _tenant(3, nights=0), True), ("partner", _tenant(3, nights=0), False))
    assert got == {"warn": [], "fail": []}


def test_stale_own_tenant_fails(sensor):
    run, got = sensor
    run(("owner", _tenant(30, nights=7), True))
    assert len(got["fail"]) == 1 and "30 ч" in got["fail"][0][0] and not got["warn"]


def test_stale_sibling_warns_without_date(sensor):
    run, got = sensor
    run(("partner", _tenant(30, nights=7), False))
    assert not got["fail"] and len(got["warn"]) == 1
    assert "2040" not in got["warn"][0][0] + got["warn"][0][1]


def test_never_synced_is_loud(sensor):
    run, got = sensor
    run(("owner", _tenant(None, nights=7), True))
    assert any("ни разу" in w[0] for w in got["warn"])
