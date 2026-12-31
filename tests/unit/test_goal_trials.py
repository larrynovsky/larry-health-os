"""Жизнь цели и пробы (goal_trials, sleep-goals 30.12). База синтетическая, все значения выдуманы.

Ночи строятся датчиком случайных чисел с фиксированным зерном; «сегодня» подменяется.
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta

import pytest

import goal_trials as gt
import health_db

pytestmark = pytest.mark.unit
TODAY = date(2041, 6, 1)
PROPOSAL = dict(title="Прогулка вечером", behavior="20 минут шагом после ужина", frequency="ежедневно",
                why="выдумано", back="без прогулки", watch="боль", duration_why="выдумано", evidence=["x"],
                articles=[], pubmed_answered=True, nights=14, lag_nights=0, reversible=True, needs_doctor=False,
                safety={"note": "риска не видно"}, threshold=20.0)


class Clock:
    day = TODAY

    def today(self):
        return self.day

    def now(self):
        return datetime(self.day.year, self.day.month, self.day.day, 12, 0)


def _night(db, day, hours, tz="+02:00", nap=False, **extra):
    woke = datetime(day.year, day.month, day.day, 6, 0) + timedelta(days=1 if nap else 0)
    slept = woke - timedelta(hours=hours or 1)
    db.add_daily_metrics(str(day), sleep_total=hours, sleep_start=slept.strftime("%Y-%m-%dT%H:%M:%S.000") + tz,
                         sleep_end=woke.strftime("%Y-%m-%dT%H:%M:%S.000") + tz, **extra)


@pytest.fixture
def world(db, monkeypatch):
    health_db._migrate_goals()
    clock = Clock()
    monkeypatch.setattr(gt, "get_today", clock.today)
    monkeypatch.setattr(gt, "get_now", clock.now)
    monkeypatch.setattr(gt.region_pack, "value", lambda key, *a: "Etc/GMT-2")
    dice, rows = random.Random(7), []
    for i in range(500):
        woke = datetime(TODAY.year, TODAY.month, TODAY.day, 6) - timedelta(days=i)
        hours = 6 + dice.gauss(0, 0.5)
        rows.append((str(woke.date()), hours, *(f"{t:%Y-%m-%dT%H:%M:%S}.000+02:00"
                                                for t in (woke - timedelta(hours=hours), woke))))
    with db.conn() as c:
        c.executemany("INSERT INTO daily_metrics(date, sleep_total, sleep_start, sleep_end) VALUES (?,?,?,?)", rows)
    return clock


def _active(**over):
    gid = gt.create_goal("хочу спать дольше")
    assert gt.save_goal_proposal(gid, dict(metric="sleep_total", sign=1, target=430.0, label="сон", why="x",
                                           evidence=["x"], now=360.0), "вход")
    assert gt.move_goal(gid, "accept")
    return gid, gt.save_trial(gid, dict(PROPOSAL, **over), "вход")


def _live(db, clock, nights, hours, **kw):
    """Прожить nights ночей и после каждой дать боту пройти."""
    for _ in range(nights):
        clock.day += timedelta(days=1)
        _night(db, clock.day, hours, **kw)
        gt.advance_trials()


def _kinds():
    return [m["kind"] for m in gt.unsent()]


# ── ряды ──────────────────────────────────────────────────────────────────

def test_ряд_без_нулей_дневного_сна_и_поездок(db, world):
    _night(db, TODAY, 0.0)
    _night(db, TODAY - timedelta(days=1), 2.0, nap=True)
    away = TODAY - timedelta(days=20)
    _night(db, away, 9.0, tz="+07:00")
    days = [d for d, _ in gt.series("sleep_total", TODAY - timedelta(days=30))]
    assert TODAY not in days and TODAY - timedelta(days=1) not in days
    assert not {away + timedelta(days=k) for k in range(4)} & set(days)      # поездка + 3 ночи привыкания
    assert away + timedelta(days=4) in days and away - timedelta(days=1) in days


def test_время_подъёма_в_двух_форматах_и_через_полночь(db, world):
    db.add_daily_metrics(str(TODAY), sleep_total=7.0, sleep_start="2041-05-31 23:30:00 +0200",
                         sleep_end="2041-06-01 06:45:00 +0200")
    assert gt.clock(gt.series("wake_time", TODAY)[0][1]) == "6:45"
    assert gt.clock(gt.series("bed_time", TODAY)[0][1]) == "23:30"
    assert gt.series("sleep_total", TODAY)[0][1] == 420                      # часы → минуты


def test_неизвестный_показатель_не_уходит_в_sql(world):
    with pytest.raises(ValueError):
        gt.series("date; DROP TABLE goals")


# ── порог ─────────────────────────────────────────────────────────────────

def test_порог_из_собственного_шума_и_возврат_его_снижает(world):
    with_return, without = (gt.threshold("sleep_total", 1, 14, 0, r) for r in (True, False))
    assert 0 < with_return < without
    assert gt.threshold("sleep_total", 1, 28, 0, False) < without            # дольше — точнее


def test_короткая_история_честно_отказывает(db, world):
    db.execute("DELETE FROM daily_metrics WHERE date < ?", (str(TODAY - timedelta(days=60)),))
    with pytest.raises(gt.NotEnoughData):
        gt.threshold("sleep_total", 1, 14)


# ── итог ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("during,after,answer,expected", [
    (400, 365, "most", "helped"), (400, 395, "most", "unclear"), (370, 360, "most", "unclear"),
    (358, 360, "most", "no"), (330, 360, "most", "worse"), (330, 360, None, "worse"),
    (400, 360, "half", "unclear"), (400, 360, None, "unclear"), (400, None, "most", "helped"),
    (380, 360, "most", "helped"), (340, 360, "rarely", "worse")])
def test_итог(during, after, answer, expected):
    assert gt.trial_verdict(1, 20, 360, during, after, answer) == expected


def test_итог_для_показателя_который_снижают():
    assert gt.trial_verdict(-1, 5, 70, 60, 69, "most") == "helped"
    assert gt.trial_verdict(-1, 5, 70, 76, 70, "most") == "worse"


# ── ход пробы ─────────────────────────────────────────────────────────────

def test_проба_целиком_помогла(db, world):
    gid, tid = _active()
    t = gt.start_trial(tid)
    assert t["status"] == "running" and t["threshold"] > 0
    frozen = (t["threshold"], t["before_mean"])
    assert gt.start_trial(tid) == {}                                              # второе нажатие
    assert [p["title"] for p in health_db.get_active_protocols()] == ["Прогулка вечером"]
    _live(db, world, 13, 7.5)
    assert gt.get_trial(tid)["status"] == "running" and gt.progress(gt.get_trial(tid)) == 13
    _live(db, world, 1, 7.5)
    t = gt.get_trial(tid)
    assert t["status"] == "returning" and t["during_mean"] == 450
    assert health_db.get_active_protocols() == []                           # на возврате протокол снят
    assert gt.answer_compliance(tid, "most")
    _live(db, world, 14, 6.0)
    t = gt.get_trial(tid)
    assert (t["status"], t["verdict"], t["after_mean"]) == ("done", "helped", 360)
    assert (t["threshold"], t["before_mean"]) == frozen
    assert _kinds() == ["goal_card", "trial_card", "returning", "result"]
    assert gt.due_proposals() == [(gid, "trial")]                           # цель жива — ищем дальше
    pid = gt.keep(tid)
    assert pid and gt.keep(tid) is None
    assert len(health_db.get_active_protocols()) == 1


def test_поездка_не_срывает_пробу(db, world):
    _, tid = _active()
    gt.start_trial(tid)
    _live(db, world, 5, 7.5)
    _live(db, world, 6, 9.9, tz="+07:00")
    assert gt.progress(gt.get_trial(tid)) == 5
    _live(db, world, 3, 9.9)                                                # привыкание после поездки
    assert gt.progress(gt.get_trial(tid)) == 5
    _live(db, world, 9, 7.5)
    t = gt.get_trial(tid)
    assert t["status"] == "returning" and t["during_mean"] == 450


def test_ночи_привыкания_к_перемене_не_считаются(db, world):
    _, tid = _active(lag_nights=4)
    gt.start_trial(tid)
    _live(db, world, 4, 3.0)
    assert gt.progress(gt.get_trial(tid)) == 0
    _live(db, world, 14, 7.5)
    assert gt.get_trial(tid)["during_mean"] == 450


def test_без_возврата_и_без_ответа_о_соблюдении(db, world):
    _, tid = _active(reversible=False)
    gt.start_trial(tid)
    _live(db, world, 14, 7.5)
    assert gt.get_trial(tid)["status"] == "answering" and _kinds()[-1] == "ask"
    _live(db, world, 2, 7.5)
    assert gt.get_trial(tid)["status"] == "answering"
    _live(db, world, 1, 7.5)
    t = gt.get_trial(tid)
    assert (t["status"], t["verdict"], t["after_mean"]) == ("done", "unclear", None)


def test_перерыв_без_данных_заканчивает_пробу(db, world):
    _, tid = _active()
    gt.start_trial(tid)
    world.day += timedelta(days=42)
    gt.advance_trials()
    assert gt.get_trial(tid)["status"] == "running"
    world.day += timedelta(days=1)
    gt.advance_trials()
    assert gt.get_trial(tid)["status"] == "stalled" and _kinds()[-1] == "stalled"
    assert health_db.get_active_protocols() == []


def test_ухудшение_говорится_один_раз_и_не_раньше_недели(db, world):
    _, tid = _active()
    gt.start_trial(tid)
    _live(db, world, 6, 3.0)
    assert "worse" not in _kinds()
    _live(db, world, 3, 3.0)
    assert _kinds().count("worse") == 1 and gt.get_trial(tid)["status"] == "running"


def test_цель_достигнута_когда_среднее_дошло(db, world):
    gid, tid = _active(reversible=False)
    gt.start_trial(tid)
    _live(db, world, 14, 7.5)
    gt.answer_compliance(tid, "most")
    gt.advance_trials()
    assert gt.get_goal(gid)["status"] == "reached" and _kinds()[-2:] == ["result", "reached"]
    assert gt.due_proposals() == []


def test_мало_ночей_до_пробы_не_даёт_начать(db, world):
    _, tid = _active()
    db.execute("DELETE FROM daily_metrics WHERE date > ?", (str(TODAY - timedelta(days=35)),))
    with pytest.raises(gt.NotEnoughData):
        gt.start_trial(tid)
    assert gt.get_trial(tid)["status"] == "proposed"


# ── слово человека ────────────────────────────────────────────────────────

def test_проба_через_врача_не_начинается_без_него(world):
    _, tid = _active(needs_doctor=True)
    assert gt.start_trial(tid) == {} and gt.get_trial(tid)["status"] == "proposed"
    assert gt.ask_doctor(tid)
    assert gt.start_trial(tid)["status"] == "running"


def test_обычной_пробе_врач_не_нужен(world):
    _, tid = _active()
    assert gt.ask_doctor(tid) is False


def test_вторая_открытая_проба_невозможна(world):
    gid, tid = _active()
    assert gt.save_trial(gid, PROPOSAL, "вход") is None
    assert len(gt.trials(gid)) == 1


def test_три_отказа_подряд_и_бот_молчит_пока_не_позовут(world):
    gid, tid = _active()
    for i in range(3):
        assert gt.get_goal(gid)["status"] == "active"
        assert gt.decline(tid, "не моё")
        assert gt.decline(tid) is False
        world.day += timedelta(days=1)
        tid = gt.save_trial(gid, PROPOSAL, "вход") or tid
    assert gt.get_goal(gid)["status"] == "paused" and _kinds()[-1] == "paused"
    assert gt.due_proposals() == []
    assert gt.resume(gid) and gt.due_proposals() == [(gid, "trial")]
    world.day += timedelta(days=1)
    assert gt.decline(gt.save_trial(gid, PROPOSAL, "вход"))
    assert gt.get_goal(gid)["status"] == "active"                           # счёт отказов начат заново


def test_не_хочу_сразу_ставит_на_паузу(world):
    gid, tid = _active()
    assert gt.decline(tid, pause=True)
    assert gt.get_goal(gid)["status"] == "paused"


def test_закрытие_цели_останавливает_пробу_и_протокол(world):
    gid, tid = _active()
    gt.start_trial(tid)
    assert gt.move_goal(gid, "close") and gt.move_goal(gid, "close") is False
    assert gt.get_trial(tid)["status"] == "stopped" and health_db.get_active_protocols() == []


def test_остановка(world):
    _, tid = _active()
    assert gt.stop(tid) is False                                            # ещё не начата
    gt.start_trial(tid)
    assert gt.stop(tid) and gt.stop(tid) is False
    assert health_db.get_active_protocols() == []


def test_поправка_цели_возвращает_предложение_с_замечанием(world):
    gid = gt.create_goal("хочу спать дольше")
    p = dict(metric="sleep_total", sign=1, target=430.0, label="сон", why="x", evidence=["x"], now=360.0)
    gt.save_goal_proposal(gid, p, "вход")
    gt.mark_sent(gt.unsent()[0]["id"])
    assert gt.move_goal(gid, "again", "лучше про подъём")
    assert gt.get_goal(gid)["comment"] == "лучше про подъём" and gt.due_proposals() == [(gid, "goal")]
    gt.save_goal_proposal(gid, p, "вход")
    assert _kinds() == ["goal_card"]                                        # вторая карточка тоже уйдёт


def test_сбой_предложения_откладывает_платный_вызов(world):
    gid = gt.create_goal("желание")
    assert gt.due_proposals() == [(gid, "goal")]
    assert gt.defer_proposal(gid) == 1 and gt.due_proposals() == []
    world.day += timedelta(days=1)
    assert gt.due_proposals() == [(gid, "goal")]
    assert gt.defer_proposal(gid) == 2
    world.day += timedelta(days=1)
    assert gt.due_proposals() == []                                         # второй сбой — ждём вдвое дольше
    world.day += timedelta(days=1)
    assert gt.due_proposals() == [(gid, "goal")]


def test_другая_перемена_за_время_пробы_названа_и_итог_неясен(db, world):
    _, tid = _active()
    gt.start_trial(tid)
    health_db.save_protocol(dict(title="Другое", behavior="выдумано", frequency="ежедневно"))
    with health_db.get_conn() as c:
        c.execute("UPDATE protocols SET created_at=? WHERE title='Другое'", (f"{TODAY} 10:00:00",))
    assert gt.other_changes(gt.get_trial(tid)) == ["Другое"]
    _live(db, world, 14, 7.5)
    gt.answer_compliance(tid, "most")
    _live(db, world, 14, 6.0)
    assert gt.get_trial(tid)["verdict"] == "unclear"                        # без второй перемены — helped


# ── датчик ────────────────────────────────────────────────────────────────

def test_датчик_видит_каждый_вид_застревания(db, world):
    gid, tid = _active()
    assert gt.stuck_trials() == []
    world.day += timedelta(days=2)
    assert len(gt.stuck_trials()) == 2 and "не ушло" in gt.stuck_trials()[0]
    for m in gt.unsent():
        gt.mark_sent(m["id"])
    assert gt.stuck_trials() == []
    gt.defer_proposal(gid), gt.defer_proposal(gid)
    assert "не вышло 2" in gt.stuck_trials()[0]
    db.execute("UPDATE goals SET fails=0")
    world.day = TODAY
    gt.start_trial(tid)
    for _ in range(16):                                                     # ночи есть, а прохода нет
        world.day += timedelta(days=1)
        _night(db, world.day, 7.0)
    assert "отрезок не закрыт" in gt.stuck_trials()[0]


def test_выключено_пока_владелец_не_включил(world):
    assert gt.enabled() is False
    with health_db.get_conn() as c:
        c.execute("INSERT INTO system_config(key,value_num,category,source) VALUES ('goals.enabled',1,'goals','t')")
    assert gt.enabled() is True
