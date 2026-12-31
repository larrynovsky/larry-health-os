"""Цели и пробы словами и страница /goals (goal_view, goals-page 31.12). База синтетическая, значения выдуманы."""
from __future__ import annotations

from datetime import timedelta

import pytest

import goal_trials as gt
import goal_view
import health_db
from tests.unit.test_goal_trials import TODAY, _active, _live, world  # noqa: F401

pytestmark = pytest.mark.unit


@pytest.fixture
def site(world, monkeypatch, dashboard_client):  # noqa: F811
    monkeypatch.setattr(goal_view, "get_today", world.today)
    with health_db.get_conn() as c:
        c.execute("INSERT INTO system_config(key,value_num,category,source) VALUES ('goals.enabled',1,'goals','t')")
    return lambda path="/goals": dashboard_client[0].get(path).text


def test_числа_с_единицами():
    assert goal_view.metric_words("sleep_total", 370) == "6 ч 10 мин"
    assert goal_view.metric_words("hrv", 23.84) == "23.8"
    assert goal_view.shift("sleep_total", -18.6) == "-19 мин"
    assert goal_view.size("sleep_total", -18.6) == "19 мин"


def test_выключено_и_пусто_говорят_разное(site):
    assert "/goal" in site() and "выключены" not in site()
    with health_db.get_conn() as c:
        c.execute("DELETE FROM system_config WHERE key='goals.enabled'")
    assert "выключены" in site()


def test_без_таблиц_страница_и_главная_живы(site):
    with health_db.get_conn() as c:
        for table in ("goal_messages", "goal_trials", "goals"):
            c.execute(f"DROP TABLE {table}")
    assert "выключены" in site() and "/goals" in site("/")


def test_идущая_проба_показывает_ход_и_прячет_средние(db, world, site):  # noqa: F811
    gid, tid = _active(lag_nights=2)
    gt.start_trial(tid)
    _live(db, world, 7, 9.9)
    view = goal_view.goals_page()["current"][0]["current"]
    assert view["done"] == 5 and view["result"] == []
    page = site()
    assert "засчитано ночей: 5 из 14" in page and "Прогулка вечером" in page and "7 ч 10 мин" in page
    assert "9 ч 54 мин" not in page                          # среднее за пробу до итога не видно


def test_ранний_срок_итога_совпадает_с_ходом_пробы(db, world, site):  # noqa: F811
    gid, tid = _active(lag_nights=2)
    trial = gt.start_trial(tid)
    promised = goal_view.earliest_end(trial, 0)
    assert promised == TODAY + timedelta(days=2 * (14 + 2))
    while gt.get_trial(tid)["status"] in ("running", "returning"):
        t = gt.get_trial(tid)
        assert goal_view.earliest_end(t, gt.progress(t)) == promised
        _live(db, world, 1, 6.0)
    assert world.day == promised


def test_пропущенные_ночи_отодвигают_срок(db, world, site):  # noqa: F811
    gid, tid = _active()
    before = goal_view.earliest_end(gt.start_trial(tid), 0)
    world.day += timedelta(days=5)                           # пять ночей без данных
    assert goal_view.earliest_end(gt.get_trial(tid), 0) == before + timedelta(days=5)


def test_законченная_проба_с_итогом_и_цифрами(db, world, site):  # noqa: F811
    gid, tid = _active()
    gt.start_trial(tid)
    _live(db, world, 14, 8.0)
    gt.answer_compliance(tid, "most")
    _live(db, world, 14, 6.0)
    gt.advance_trials()
    goal = goal_view.goals_page()["current"][0]
    assert goal["current"] is None and goal["past"][0]["verdict"] == "helped"
    page = site()
    assert "помогло" in page and "8 ч 0 мин" in page and "прошлые пробы (1)" in page


def test_чужой_текст_не_становится_разметкой(world, site):  # noqa: F811
    _active(title="<script>x</script>", evidence=["<b>y</b>"])
    page = site()
    assert "<script>x" not in page and "<b>y" not in page and "&lt;script&gt;x" in page


def test_отвергнутое_предложение_цели_не_показано(world, site):  # noqa: F811
    gid = gt.create_goal("хочу спать дольше")
    gt.save_goal_proposal(gid, dict(metric="sleep_total", sign=1, target=430.0, label="сон-прежний", why="x",
                                    evidence=["x"], now=360.0), "вход")
    gt.move_goal(gid, "again", "другое")
    page = site()
    assert "бот подбирает цель" in page and "сон-прежний" not in page


@pytest.mark.parametrize("move,caption", [("close", "законченные цели (1)"), ("pause", "на паузе")])
def test_закрытая_и_на_паузе(world, site, move, caption):  # noqa: F811
    gid, _ = _active()
    gt.move_goal(gid, move)
    assert caption in site()
