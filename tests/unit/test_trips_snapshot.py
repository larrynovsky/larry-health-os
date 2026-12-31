"""Поездки владельца — по снимку консьержа, не по общему календарю (trips-snapshot, 30.12).

Живой случай: в общем календаре лежал рейс, на котором летел не владелец, и задачи
#404/#413 привязались к чужому перелёту. Снимок присылает агент из trips.snapshot_senders; действует,
пока не придёт следующий; календарь — только пока снимков не было ни разу. Значения вымышлены.
"""
from __future__ import annotations

import json

import pytest

import _time_inject
import calendar_client as cc
import health_db
import trips_snapshot as ts
from tests.unit.test_agent_mail import K1, K2, _incoming, _job, _no_telegram, _rows, box  # noqa: F401

pytestmark = pytest.mark.unit

SENDER = "concierge-example"
NOW = "2032-12-30T08:00"


@pytest.fixture
def tdb(box, monkeypatch, tmp_path):  # noqa: F811 — фикстура box из test_agent_mail
    health_db._migrate_trip_snapshots()
    with health_db.get_conn() as c:
        c.execute("UPDATE system_config SET value_text=? WHERE key='trips.snapshot_senders'", (SENDER,))
    cache = {"fetched_at": "2032-12-30T05:00:00Z", "account": None, "time_max": "2033-01-30T00:00:00+00:00",
             "calendars": [{"id": "x", "summary": "primary"}],
             "events": [{"summary": "Flight ZZ333", "start": "2033-01-03T05:00:00Z", "end": "2033-01-03T08:00:00Z",
                         "is_all_day": False, "location": "", "event_type": "fromGmail"},
                        {"summary": "Ужин с друзьями", "start": "2033-01-02T17:00:00Z",
                         "end": "2033-01-02T19:00:00Z", "is_all_day": False, "location": "", "event_type": "default"}]}
    p = tmp_path / "calendar_cache.json"
    p.write_text(json.dumps(cache))
    monkeypatch.setattr(cc, "_cache_path", lambda: p)
    monkeypatch.setattr(cc, "_expected_account", lambda: None)
    _time_inject.set_test_clock(NOW)
    yield box
    _time_inject.clear_test_clock()


def _trip(id_, depart, flight, **kw):
    return {"id": id_, "kind": "flight", "depart": depart, "arrive": None, "from": "AAA", "to": "BBB",
            "flight": flight, "status": "planned", **kw}


def _letter(trips, *, peer=SENDER, generated="2032-12-30T07:00:00+02:00", mid="<snap-1>", **doc):
    body = {"schema": "health-trips-v1", "generated_at": generated, "source": peer, "trips": trips, **doc}
    return {"key": K1, "message_id": mid, "peer": peer, "subject": ts.SUBJECT,
            "wrapped": f'<письмо номер="{K1}">\n```json\n{json.dumps(body)}\n```\n</письмо>\nАдресная книга: …'}


MINE = _trip("m1", "2033-01-15T10:00:00+02:00", "XX111")
NOT_MINE = _trip("o1", "2033-01-03T07:00:00+02:00", "ZZ333", is_owner=False)


def _count():
    with health_db.get_conn() as c:
        return c.execute("SELECT count(*) FROM trip_snapshots").fetchone()[0]


def test_без_снимков_поездки_из_календаря_с_пометкой(tdb):
    assert ts.current() is None
    assert [e["title"] for e in cc.get_travel_events(30)] == ["Flight ZZ333"]
    assert "кто летит, не проверено" in cc.format_calendar_context(30)


def test_чужая_строка_снимка_не_хранится_и_календарный_рейс_не_поездка(tdb):
    assert ts.record_snapshot_letter(_letter([MINE, NOT_MINE])) == "saved"
    snap = ts.current()
    assert [t["id"] for t in snap["trips"]] == ["m1"]
    assert "ZZ333" not in json.dumps(snap)
    titles = [e["title"] for e in cc.get_travel_events(30)]
    assert titles == ["Перелёт XX111 AAA → BBB"], titles
    ctx = cc.format_calendar_context(30)
    assert "ZZ333" not in ctx and "XX111" in ctx and "Ужин" in ctx, ctx


def test_старый_снимок_действует_сколько_бы_ни_прошло(tdb):
    ts.record_snapshot_letter(_letter([MINE]))
    _time_inject.set_test_clock("2033-01-10T08:00")   # 11 суток без нового снимка
    assert [e["title"] for e in cc.get_travel_events(30)] == ["Перелёт XX111 AAA → BBB"]
    assert "ZZ333" not in cc.format_calendar_context(30)


def test_пустой_снимок_значит_поездок_нет(tdb):
    ts.record_snapshot_letter(_letter([]))
    assert cc.get_travel_events(30) == []
    assert "В ближайшие 30 дней поездок владельца нет" in cc.format_calendar_context(30)


def test_чужой_отправитель_ничего_не_меняет(tdb):
    assert ts.record_snapshot_letter(_letter([MINE], peer="stranger-example")).startswith("refused")
    assert _count() == 0 and ts.current() is None


@pytest.mark.parametrize("bad", [
    {"schema": "health-trips-v0"},
    {"generated_at": "2032-12-30T07:00:00"},           # без зоны
    {"trips": [dict(MINE, status="maybe")]},
    {"trips": [dict(MINE, depart="завтра")]},
    {"trips": [dict(MINE, is_owner="yes")]},
    {"source": "other-example"},
])
def test_кривая_схема_ничего_не_меняет(tdb, bad):
    ts.record_snapshot_letter(_letter([MINE], mid="<good>"))
    trips = bad.pop("trips", [MINE])
    assert ts.record_snapshot_letter(_letter(trips, mid="<bad>", generated="2032-12-30T09:00:00+02:00", **bad)) \
        .startswith("refused")
    assert _count() == 1 and ts.current()["trips"] == [ts.parse_trips_letter(_letter([MINE])["wrapped"], SENDER)["trips"][0]]


def test_новый_снимок_заменяет_а_запоздавший_старый_нет(tdb):
    ts.record_snapshot_letter(_letter([MINE], mid="<a>", generated="2032-12-30T07:00:00+02:00"))
    later = _trip("m2", "2033-01-18T10:00:00+02:00", "XX222")
    ts.record_snapshot_letter(_letter([later], mid="<b>", generated="2032-12-31T07:00:00+02:00"))
    assert ts.record_snapshot_letter(_letter([MINE], mid="<c>", generated="2032-12-30T08:00:00+02:00")) == "older"
    assert [t["id"] for t in ts.current()["trips"]] == ["m2"]
    assert ts.record_snapshot_letter(_letter([later], mid="<b>", generated="2032-12-31T07:00:00+02:00")) == "duplicate"


def test_письмо_снимка_через_почтовый_джоб_пишется_и_не_идёт_модели(tdb, monkeypatch):
    """Путь от входящего письма до строки: джоб ловит снимок, модели и фактам письмо не отдаёт."""
    import agent_reply
    called = []
    monkeypatch.setattr(agent_reply, "reply_to_letter", lambda letter: called.append("reply"))
    letter = _letter([MINE, NOT_MINE])
    _incoming(tdb, **{"from": SENDER}, subject="Re: " + ts.SUBJECT, wrapped=letter["wrapped"],
              message_id="<snap-live>")
    bad = _letter([dict(MINE, status="maybe")])
    _incoming(tdb, key=K2, **{"from": SENDER}, subject=ts.SUBJECT, wrapped=bad["wrapped"], message_id="<snap-bad>")
    run = _job(monkeypatch, tdb, _no_telegram)
    monkeypatch.setattr(agent_reply, "queue_fact_questions", lambda letter: called.append("facts") or [])
    run()
    assert called == []
    assert [t["id"] for t in ts.current()["trips"]] == ["m1"]
    out = [r for r in _rows() if r["direction"] == "out"]
    assert [(r["kind"], json.loads(r["detail"]).get("reply_to")) for r in out] == [("notice", "<snap-bad>")], out


def test_шапка_веры_называет_снимок_а_не_календарь(tdb):
    import beliefs
    ts.record_snapshot_letter(_letter([MINE]))
    lines = beliefs._render_calendar("travel", cc.get_travel_events(60))
    assert any("по снимку консьержа от" in l and "XX111" in l for l in lines), lines
    assert not any("ZZ333" in l or "календар" in l for l in lines), lines


def test_поездок_нет_всегда_со_сроком_и_ближайшей_позже(tdb):
    """30.12: при days=30 строка «поездок нет» без срока, а рейс стоял сразу за горизонтом."""
    ts.record_snapshot_letter(_letter([_trip("q1", "2033-02-03T09:00:00+02:00", "ZZ444")]))
    ctx = cc.format_calendar_context(30)
    assert "В ближайшие 30 дней поездок владельца нет" in ctx and "03.02.2033" in ctx, ctx
    assert "ZZ444" in cc.format_calendar_context(60)
    line = cc.travel_absence_line(30)
    assert "30 дней" in line and "03.02.2033" in line, line


def test_поездок_нет_без_снимка_называет_срок_и_горизонт(tdb):
    _time_inject.set_test_clock("2033-01-20T08:00")   # календарный рейс 03.01 уже прошёл
    line = cc.travel_absence_line(5)
    assert line.startswith("В ближайшие 5 дней поездок в календаре нет") and "30.01.2033" in line, line


def test_инструмент_query_calendar_тоже_называет_срок(tdb):
    import hai_context
    ts.record_snapshot_letter(_letter([_trip("q1", "2033-02-03T09:00:00+02:00", "ZZ444")]))
    out = hai_context._execute_tool("query_calendar", {"days_ahead": 30, "travel_only": True})
    assert "30 дней" in out and "03.02.2033" in out, out
