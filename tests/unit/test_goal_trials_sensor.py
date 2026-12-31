"""Ночной датчик check_goal_trials_moving: краснеет на застрявшей пробе, молчит при выключенных целях.
Данные выдуманы; функция берётся из исходника integrity_tests (импорт файла запускает весь прогон)."""
from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import pytest

import goal_trials as gt
from tests.unit.test_goal_trials import _active, _night, world  # noqa: F401

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]


def _sensor():
    tree = ast.parse((ROOT / "integrity_tests.py").read_text())
    node, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "check_goal_trials_moving"]
    ns = {}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "integrity_tests.py", "exec"), ns)
    return ns["check_goal_trials_moving"]


@pytest.fixture
def on(db, world):  # noqa: F811
    db.execute("INSERT INTO system_config(key,value_num,category,source) VALUES ('goals.enabled',1,'goals','t')")
    return world


def test_живая_проба_зелёная_и_неушедшее_сообщение_красное(on):
    _active()
    _sensor()()
    on.day += timedelta(days=2)
    with pytest.raises(AssertionError, match="не ушло"):
        _sensor()()


def test_набранный_но_не_закрытый_отрезок_красный(db, on):
    _, tid = _active()
    gt.start_trial(tid)
    for m in gt.unsent():
        gt.mark_sent(m["id"])
    for _ in range(16):
        on.day += timedelta(days=1)
        _night(db, on.day, 7.0)
    with pytest.raises(AssertionError, match="отрезок не закрыт"):
        _sensor()()


def test_предложение_не_выходит_красное(on):
    gid = gt.create_goal("желание")
    gt.defer_proposal(gid)
    _sensor()()
    gt.defer_proposal(gid)
    with pytest.raises(AssertionError, match="не вышло"):
        _sensor()()


def test_выключенные_цели_не_судятся(db, on):
    _active()
    on.day += timedelta(days=2)
    db.execute("DELETE FROM system_config WHERE key='goals.enabled'")
    assert _sensor()() == {"goals": "выключено"}
