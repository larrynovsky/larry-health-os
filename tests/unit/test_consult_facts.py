"""Консультация не додумывает факты о человеке (нить consult-facts, 28.12).

Модель подменена, база синтетическая, Telegram закрыт. Все значения выдуманы.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import health_db
import hypothesis_factors as hf
import memory_facts_db as mf
import wellally_consult as wc

GUESS = "забор шёл после прогулки"


def factor(status="unknown", name="прогулка перед забором", **kw):
    return {"factor": name, "kind": "habit", "quote": GUESS, "status": status, "proof": None, "task_id": None,
            "question": "Гулял ли ты перед забором 2 марта?", **kw}


@pytest.fixture
def consult(db, monkeypatch):
    """judge — ответы судьи по порядку; seen — что получил координатор."""
    st = SimpleNamespace(judge=[], said=[], seen=[], coordinator=[f"Причина в том, что {GUESS}.", "Причина пока неизвестна."])

    def judge(texts, said=()):
        st.said.append(list(said))
        answer = st.judge.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def create(*, task, system, messages, **kw):
        st.seen.append((system, messages[0]["content"]))
        answer = st.coordinator.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def opinions(*a, **kw):
        return {"Врач": f"Похоже, {GUESS}"}

    monkeypatch.setattr(hf, "judge_factors", judge)
    monkeypatch.setattr(hf.notify, "fault", lambda *a, **k: None)
    monkeypatch.setattr(wc, "_run_deliberation_round", opinions)
    monkeypatch.setattr(wc, "_build_data_package", lambda **kw: "ДАННЫЕ")
    monkeypatch.setattr(wc.llm_client, "answer_text", lambda r: r)
    monkeypatch.setattr(wc, "_get_async_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    st.ask = lambda text, session=None: asyncio.run(wc.run_consultation_cycle_async(text, session or wc.ConsultationSession()))
    return st


def picks(monkeypatch, *notes, raw=None):
    """Ответ модели отбора; возвращает список запросов к ней."""
    calls = []

    def create(**kw):
        calls.append(kw["messages"][0]["content"])
        return raw if raw is not None else json.dumps({"notes": list(notes)})
    monkeypatch.setattr(hf.hai_core, "get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(hf.llm_client, "answer_text", lambda r: r)
    return calls


def states():
    return sorted(f["value"] for f in mf.get_facts("state"))


def asked():
    return [q["content"] for q in health_db.get_open_questions()]


def test_неизвестное_переписано_и_спрошено(consult, db):
    consult.judge = [[factor()], []]
    out, session = consult.ask("Почему упал показатель?")
    assert GUESS not in out and out.startswith("Причина пока неизвестна.")
    assert "прогулка перед забором" in out, "человек видит, чего система не знает"
    assert asked() == ["Гулял ли ты перед забором 2 марта?"]
    assert session.rounds[-1].coordinator_response == out


def test_опровергнутое_исправляется_словами_человека(consult, db):
    consult.judge = [[factor("contradicted", proof="сказано 2026-03-01: не гулял")], []]
    out, _ = consult.ask("Почему?")
    assert "человек сказал другое: сказано 2026-03-01: не гулял" in consult.seen[1][1]
    assert out == "Причина пока неизвестна." and asked() == []


def test_подтверждённое_не_переписывается(consult, db):
    consult.judge = [[factor("known", proof="сказано: гулял")], []]
    out, _ = consult.ask("Почему?")
    assert out == f"Причина в том, что {GUESS}." and len(consult.seen) == 1


def test_оставшееся_названо_один_раз(consult, db):
    consult.judge = [[factor()], [factor(name="прогулка", task_id=1)]]
    out, _ = consult.ask("Почему?")
    assert out.count("прогулка") == 1 and len(asked()) == 1


@pytest.mark.parametrize("judge", [[hf.JudgeError("x"), hf.JudgeError("x")], [[factor()], hf.JudgeError("x")]])
def test_сбой_проверки_назван_в_ответе(consult, db, judge):
    consult.judge = judge
    out, _ = consult.ask("Почему?")
    assert hf.i18n.t("hypothesis_factors.report.unchecked") in out


def test_сбой_переписывания_не_теряет_ответ(consult, db):
    consult.judge = [[factor()], [factor(task_id=1)]]
    consult.coordinator = [f"Причина в том, что {GUESS}.", asyncio.TimeoutError()]
    out, _ = consult.ask("Почему?")
    assert out.startswith(f"Причина в том, что {GUESS}.") and "прогулка перед забором" in out


def test_сказанное_в_разговоре_улика_и_переживает_перезапуск(consult, db):
    consult.judge = [[], [], [], []]
    consult.coordinator = ["Гулял ли ты?", "Ясно."]
    _, session = consult.ask("Перед забором я спал")
    session = wc.ConsultationSession.from_dict(json.loads(json.dumps(session.to_dict())))
    consult.ask("нет", session)
    assert consult.said[-1] == consult.said[-2] == ["Перед забором я спал", "Гулял ли ты? → нет"]
    assert "Гулял ли ты? → нет" in consult.seen[-1][1]


def test_слова_человека_с_датой_видны_всем(db, monkeypatch):
    mf.save_fact("fact", "Выдуманные слова: гулял перед забором 2 марта", key="k", source="conversation")
    monkeypatch.setattr(hf, "evidence", lambda real=hf.evidence: [*real(), "анализ 2026-03-02: выдуманный 1"])
    package = wc._build_data_package(session=wc.ConsultationSession())
    block = package[package.index(wc.OWN_WORDS_HEAD):]
    assert "гулял перед забором 2 марта" in block and "анализ " not in block

    def broken():
        raise hf.JudgeError("x")
    monkeypatch.setattr(hf, "own_words", broken)
    assert "ничего не известно" in "".join(wc._own_words(None))


def test_правило_в_промптах(consult, db):
    consult.judge = [[], []]
    consult.ask("Почему?")
    assert hf.RULE in consult.seen[0][0]
    seen = []

    async def create(*, system, **kw):
        seen.append(system)
        return "ok"
    asyncio.run(wc._call_medical_specialist_async(
        SimpleNamespace(messages=SimpleNamespace(create=create)), "oncology", "ДАННЫЕ", asyncio.Semaphore(1)))
    assert hf.RULE in seen[0]


# ── сказанное переживает разговор (нить consult-memory, 29.12) ───────────────

def test_сказанное_остаётся_уликой_после_разговора(db, monkeypatch):
    calls = picks(monkeypatch, {"sentences": [2], "question": None})
    hf.remember_said("Почему нет сил? Неделю назад бросил бегать. Что делать?")
    assert states() == ["Неделю назад бросил бегать."]
    assert any(line.startswith("сказано ") and line.endswith("Неделю назад бросил бегать.") for line in hf.own_words())
    assert "S1. Почему нет сил?" in calls[0] and "S3. Что делать?" in calls[0]


def test_ответ_хранится_вместе_со_своим_вопросом(db, monkeypatch):
    calls = picks(monkeypatch, {"sentences": [1], "question": 1}, {"sentences": [2], "question": 2})
    hf.remember_said("1. нет\n2. иногда", "Мало данных.\n1. Ел ли ты утром 3 марта?\n2. **Бывает ли изжога?**")
    assert states() == ["Бывает ли изжога? → иногда", "Ел ли ты утром 3 марта? → нет"]
    assert "Мало данных" not in calls[0]
    # дата в вопросе не делает короткий ответ разовым событием — как у record_answer
    assert {f["temporal_class"] for f in mf.get_facts("state")} == {"standing"}


def test_просьба_не_сохраняется(db, monkeypatch):
    picks(monkeypatch)
    assert hf.remember_said("Объясни подробнее") == [] and states() == []


@pytest.mark.parametrize("raw", ["не json", '{"notes": [{"sentences": [9], "question": null}]}',
                                 '{"notes": [{"sentences": [1], "question": 7}]}', '{"notes": [{"sentences": 1}]}'])
def test_сбой_отбора_сохраняет_сообщение_целиком(db, monkeypatch, raw):
    picks(monkeypatch, raw=raw)
    hf.remember_said("Нет. Не ел с вечера.", "Ел ли ты утром?")
    assert states() == ["Ел ли ты утром? → Нет. Не ел с вечера."]


def test_пустое_сообщение_не_зовёт_модель(db, monkeypatch):
    calls = picks(monkeypatch)
    assert hf.remember_said("👍") == [] and calls == []


@pytest.fixture
def bot(monkeypatch):
    """Обработчики /consult с подменённым циклом; st.saved — что ушло в память, order — порядок."""
    from unittest.mock import AsyncMock
    import handlers.consult as hc
    st = SimpleNamespace(saved=[], order=[], faults=[], hc=hc, ctx=SimpleNamespace(user_data={}))

    def remember(text, answer=""):
        st.order.append("память")
        st.saved.append((text, answer))
        if text == "сбой":
            raise OSError("диск")

    async def cycle(user_message, session, **kw):
        st.order.append("консилиум")
        if user_message == "упади":
            raise RuntimeError("нет ответа")
        session.rounds.append(wc.ConsultationRound(coordinator_response="Ел ли ты утром?"))
        return "ответ", session

    async def fault(tech, key="", **kw):
        st.faults.append((tech, key if not kw else kw.get("person_key")))
        return "ошибка"
    monkeypatch.setattr(hf, "remember_said", remember)
    monkeypatch.setattr(wc, "run_consultation_cycle_async", cycle)
    monkeypatch.setattr(hc, "refresh_data", lambda: None)
    monkeypatch.setattr(hc, "send_long", AsyncMock())
    monkeypatch.setattr(hc, "send_md", AsyncMock())
    monkeypatch.setattr(hc.notify, "afault", fault)
    monkeypatch.setattr(hc.db, "save_consultation_session", lambda *a: None)

    def update(text):
        message = SimpleNamespace(text=text, chat_id=1, chat=SimpleNamespace(send_action=AsyncMock()),
                                  reply_text=AsyncMock(), get_bot=lambda: None)
        return SimpleNamespace(message=message, effective_chat=SimpleNamespace(id=1))
    st.start = lambda text: asyncio.run(hc.cmd_consult(update(text), st.ctx))
    st.go_on = lambda text: asyncio.run(hc.cmd_consult_continue(update(text), st.ctx))
    return st


def test_бот_сохраняет_каждую_реплику_до_консилиума(bot):
    assert bot.start("/consult Нет сил, бросил бегать") == bot.hc.CONSULTING
    bot.go_on("нет")
    assert bot.saved == [("Нет сил, бросил бегать", ""), ("нет", "Ел ли ты утром?")]
    assert bot.order == ["память", "консилиум"] * 2, "сбой консилиума или обрыв разговора слов не теряет"


def test_консультация_без_вопроса_ничего_не_сохраняет(bot):
    bot.start("/consult")
    assert bot.saved == [] and bot.order == ["консилиум"]


def test_сбой_памяти_не_роняет_консультацию_но_назван(bot):
    assert bot.start("/consult сбой") == bot.hc.CONSULTING
    assert bot.order == ["память", "консилиум"]
    assert bot.faults == [("handlers/consult.py: words not saved: OSError", None)]
