"""Нить temp-guards (решения владельца 12.11): порог температуры живёт в таблице порогов,
сторож тихой пропажи «сон есть, градусов нет». Сторож «автоматизация тренировок HAE молчит» снят
06.12 (решение владельца): датчик потока судит синхронизацию, а не наличие тренировок.

Что краснеет, если вернуть старое:
- уровень перцентиля снова литерал в коде → test_level_comes_from_table (95 и 97.5 дают разный ответ);
- параметров нет в таблице, а сигнал молчит без звука → test_missing_params_are_loud;
- сторож температуры не считает серии → test_runs_*; не подключён → test_check_temperature_warns;
Данные выдуманы.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from tests.unit.test_activity_temp import seed_temp_params

pytestmark = pytest.mark.unit


def _history(db, target, values):
    for i, v in enumerate(values, start=1):
        db.add_daily_metrics(str(target - timedelta(days=i)), temp_deviation=v, sleep_total=7.0)


def test_level_comes_from_table(db):
    """Ночь между p95 и p97.5 истории: при 95 в таблице сигнал есть, при 97.5 — нет."""
    import safety_net as sn
    target = date(2040, 3, 11)
    _history(db, target, [round(0.003 * i, 3) for i in range(200)])   # 0.000 … 0.597
    db.add_daily_metrics(str(target), temp_deviation=0.575)           # p95≈0.567, p97.5≈0.582
    seed_temp_params(db, pct=95)
    assert sn._temperature_alert(target)
    seed_temp_params(db, pct=97.5)
    assert sn._temperature_alert(target) is None


def test_missing_params_are_loud(db, monkeypatch):
    import safety_net as sn
    seen = []
    monkeypatch.setattr(sn, "_emit_fallback_alert", lambda scope, err: seen.append(scope))
    db.execute("UPDATE absolute_thresholds SET active=0 WHERE metric='temp_deviation'")
    db.add_daily_metrics("2040-03-11", temp_deviation=0.9)
    assert sn._temperature_alert(date(2040, 3, 11)) is None
    assert seen == ["temperature"]


@pytest.mark.parametrize("nights,expected", [
    ([True, False, True, False, False, True], (0, 2)),
    ([True, False, False, True, False, False, False], (3, 2)),
    ([], (0, 0)),
    ([False], (1, 0)),
])
def test_runs_current_and_longest(nights, expected):
    import metrics_db
    assert metrics_db.temp_missing_runs(nights) == expected


def test_check_temperature_warns(db, monkeypatch):
    import integrity_tests as I
    got = []
    monkeypatch.setattr(I, "warn", lambda label, detail="": got.append(label))
    monkeypatch.setattr(I, "today", date(2040, 3, 20))
    for i in range(1, 20):
        db.add_daily_metrics(str(date(2040, 3, 20) - timedelta(days=i)), sleep_total=7.0,
                             temp_deviation=None if i in (1, 2, 3, 10) else 0.1)
    assert I.check_temperature_arrives() == (3, 1)
    assert any("температура ночью не приходит" in g for g in got)
