"""Недельный счёт потерь на моделях. Задачи, модели и суммы выдуманы; журнал — временный файл."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest

import api_spend_log as spend
import api_waste

pytestmark = pytest.mark.unit

NOW = datetime(2031, 5, 12, 6, 0)
MODEL = "claude-sonnet-4-6"          # 1M токенов на вход = $3


@pytest.fixture
def journal(monkeypatch):
    monkeypatch.delenv("HEALTH_HOST_LOGS", raising=False)

    def write(*rows, path=None):
        with open(path or spend.LOG_PATH, "a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)
    return write


def call(days=1.0, fp="q1", stop="end_turn", task="m.task", tokens=1_000_000, **kw):
    return {"ts": (NOW - timedelta(days=days)).isoformat(timespec="seconds"), "agent": task,
            "model": MODEL, "tokens_in": tokens, "tokens_out": 0, "stop": stop,
            "answer_limit": 1000, "fp": fp, **kw}


def test_same_question_again_is_waste(journal):
    journal(call(3), call(2), call(1, fp="q2"))
    w = api_waste.week(NOW)
    assert w["total"] == pytest.approx(9) and w["by_cause"]["repeat"] == pytest.approx(3)
    assert w["by_task"] == {("m.task", "repeat"): [1, pytest.approx(3)]}


def test_first_question_may_be_from_last_week(journal):
    journal(call(8), call(6.5))
    w = api_waste.week(NOW)
    assert w["total"] == pytest.approx(3) and w["waste"] == pytest.approx(3)


def test_shifted_batch_of_known_items_is_waste(journal):
    """31.12.2026: границы пачек сдвинулись, запросы стали другими, и счёт показал 0 повторов."""
    journal(call(3, fp="q1", items=["a", "b"]), call(3, fp="q2", items=["c", "d"]),
            call(2, fp="q3", items=["new", "a"]), call(2, fp="q4", items=["b", "c"]))
    w = api_waste.week(NOW)
    assert w["by_task"] == {("m.task", "repeat"): [1, pytest.approx(3)]}


def test_items_reach_the_journal():
    with spend.items(["a", "b"]):
        spend.log_call("m.task", MODEL, 1, 1)
    spend.log_call("m.task", MODEL, 1, 1)
    rows = [json.loads(line) for line in spend.LOG_PATH.read_text().splitlines()]
    assert [r.get("items") for r in rows] == [["a", "b"], None]


@pytest.mark.parametrize("rows", [
    [call(6.9), call(0.1)],                                          # законно раз в неделю
    [call(2, task="llm_admission._call"), call(1, task="llm_admission._call")],
    [call(2, fp=None), call(1, fp=None)],                            # строки без отпечатка
    [call(1, stop="max_tokens", answer_limit=5)],                    # ответ «да/нет»
])
def test_not_waste(journal, rows):
    journal(*rows)
    assert api_waste.week(NOW)["waste"] == 0


def test_retry_after_cut_answer_counts_only_the_cut_one(journal):
    journal(call(2, stop="max_tokens"), call(1))
    w = api_waste.week(NOW)
    assert w["by_cause"] == {"failed": 0, "cut": pytest.approx(3), "repeat": 0}


def test_failed_run_takes_every_call_once(journal):
    journal(call(2, run="r1"), call(2, fp="q2", stop="max_tokens", run="r1"),
            {"ts": call(2)["ts"], "event": "run_failed", "run": "r1", "reason": "x"},
            call(1, run="r2"))
    w = api_waste.week(NOW)
    assert w["by_cause"] == {"failed": pytest.approx(6), "cut": 0, "repeat": 0}


def test_partner_journal_is_counted_too(journal, tmp_path, monkeypatch):
    host = tmp_path / "host"
    host.mkdir()
    monkeypatch.setenv("HEALTH_HOST_LOGS", str(host))
    journal(call(1), path=host / spend.LOG_PATH.name)
    assert api_waste.week(NOW)["total"] == pytest.approx(3)


def test_line_names_money_and_missing_price(journal, monkeypatch):
    import i18n
    monkeypatch.setattr(i18n, "lang_of", lambda *a, **k: "ru")
    assert api_waste.weekly_line(NOW) is None
    journal(call(2))
    assert "ничего не ушло" in api_waste.weekly_line(NOW)
    journal(call(1), {**call(1), "model": "claude-unknown-9"}, {**call(1), "model": "m"})
    line = api_waste.weekly_line(NOW)
    assert "$3.00 из $6.00" in line and "Без цены: 1" in line and len(line) <= 280


def test_run_marks_calls_and_failure():
    @spend.run("job")
    async def broken():
        spend.log_call("a", MODEL, 1, 1)
        raise ValueError("x")

    @spend.run("job")
    def empty():
        spend.log_call("b", MODEL, 1, 1)
        spend.run_failed("no_result")

    @spend.run("job")
    def fine():
        spend.log_call("c", MODEL, 1, 1)

    with pytest.raises(ValueError):
        asyncio.run(broken())
    empty()
    fine()
    spend.log_call("d", MODEL, 1, 1)
    spend.run_failed("outside")          # вне прогона помечать нечего
    rows = [json.loads(line) for line in spend.LOG_PATH.read_text().splitlines()]
    failed = {r["run"]: r["reason"] for r in rows if r.get("event")}
    by_agent = {r["agent"]: r.get("run") for r in rows if "agent" in r}
    assert failed == {by_agent["a"]: "ValueError", by_agent["b"]: "no_result"}
    assert by_agent["c"] and by_agent["c"] not in failed and by_agent["d"] is None


def test_client_writes_same_fingerprint_for_same_question(anthropic_mock):
    import llm_client
    import anthropic
    client = llm_client._GuardedClient(anthropic.Anthropic(api_key="fake"))
    for text in ("вопрос", "вопрос", "другой"):
        client.messages.create(task="m.task", model=MODEL, max_tokens=50,
                               messages=[{"role": "user", "content": text}])
    fps = [json.loads(line)["fp"] for line in spend.LOG_PATH.read_text().splitlines()]
    assert fps[0] == fps[1] != fps[2]


def test_cost_unknown_model_is_none_and_long_request_has_its_price():
    assert spend.cost_usd("claude-unknown-9", 1, 1) is None
    assert spend.cost_usd("claude-haiku-5-5", 100_000, 0) == pytest.approx(0.01)
    assert spend.cost_usd("claude-haiku-5-5", 200_000, 0) == pytest.approx(0.1)
    assert spend.cost_usd("claude-sonnet-4-6-20260101", 1_000_000, 0) == pytest.approx(3)
