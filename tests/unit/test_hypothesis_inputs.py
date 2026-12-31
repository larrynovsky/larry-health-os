"""Что видит консилиум, оценивая гипотезу, и что остаётся после оценки (нить hypo-inputs, 30.12).

Повод: бодрость прочли наоборот, заполненные опросники назвали отсутствующими, о данных из базы спросили
человека, ответ на снятый вопрос потеряли, а планы плодили повторные задачи. Все значения выдуманы.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import assessment_importer
import health_db
import hypothesis_consilium_eval as hce
import hypothesis_factors as hf
import hypothesis_resolution as hr
import survivorship_analyzer
import task_agent

pytestmark = pytest.mark.unit
TODAY = "2031-05-20"


@pytest.fixture
def base(db, clock):
    clock.set(TODAY)
    health_db.init_db()
    with health_db.get_conn() as c:
        c.executemany("INSERT INTO lab_results(date, source, test_name, value, unit) VALUES (?,?,?,?,?)", [
            ("2031-05-10", "instrument:mfsi_sf", "mfsi_sf_vigor", 75.0, "score_0_100"),
            ("2031-05-10", "instrument:mfsi_sf", "mfsi_sf_general_fatigue", 25.0, "score_0_100"),
            ("2031-05-12", "instrument:isi", "isi_total", 25.0, "score_0_100"),
            ("2031-05-12", "instrument:neznakomyj", "neznakomyj_x", 40.0, "score_0_100"),
            ("2031-04-01", "instrument:mfsi_sf", "mfsi_sf_total", -9.0, "score")])
    return db


def question(text="Сколько часов ты спал в ночь на 5 мая?", tg=77, source="hypothesis_factor"):
    tid = health_db.save_task(source=source, type_="question", content=text, fingerprint=f"question:factor:{tg}")
    with health_db.get_conn() as c:
        c.execute("UPDATE tasks SET tg_message_id=? WHERE id=?", (tg, tid))
    return tid


def hypothesis(test="План А", **kw):
    return health_db.save_memory(category="hypothesis", key=None, confidence=0.5, source="t", value=json.dumps(
        {"observation": "o", "test": test, "status": "open", "version": 0, **kw}, ensure_ascii=False))


def open_plans():
    with health_db.get_conn() as c:
        return [(r["id"], r["content"]) for r in c.execute(
            "SELECT id, content FROM tasks WHERE source='hypothesis_confirm' AND status='open' ORDER BY id")]


def test_у_балла_есть_предел_и_направление(base):
    text = "\n".join(assessment_importer.score_lines("2031-01-01", TODAY))
    assert "бодрость 75 из 100 (больше — лучше)" in text
    assert "общая 25 (из 100, больше — хуже)" in text
    assert "7 из 28" in text
    assert "neznakomyj: x 40.0 (из 100; каталога нет, направление неизвестно)" in text
    assert "mfsi_sf_total: -9.0 score (предел и направление не записаны)" in text
    assert "2031-05" not in "".join(assessment_importer.score_lines("2031-01-01", "2031-04-30"))


@pytest.mark.parametrize("scale,word", [("vigor", "лучше"), ("general_fatigue", "хуже")])
def test_находка_куратору_несёт_направление(base, scale, word):
    with health_db.get_conn() as c:
        c.execute("INSERT INTO daily_metrics(date, hrv) VALUES ('2031-05-09', 30)")
    from datetime import date
    import assessment_scheduler
    finding = survivorship_analyzer._compute_shadow_finding(
        assessment_scheduler.load_instrument("mfsi_sf"), scale, 75.0, "2031-05-10", {"proxies": ["hrv"]}, date(2031, 5, 20))
    assert finding["pro_scale"] == f"0–100, больше — {word}"


def test_опросники_видят_все_участники_консилиума(base, monkeypatch):
    assert "бодрость 75 из 100" in hce._build_eval_data_package({"observation": "x"})
    asked, seen = [], []

    class Coach:
        agent_name = "coach"

        async def generate_mdt_opinion(self, *, patient_question, **kw):
            asked.append(patient_question)
            return "мнение"

    import consilium_roster
    import lifestyle_agents
    import wellally_consult
    monkeypatch.setattr(lifestyle_agents, "AGENTS", [Coach()])
    monkeypatch.setattr(consilium_roster, "medical_roster", lambda: [])
    asyncio.run(hce._run_eval_round(None, "", {}))
    assert "бодрость 75 из 100" in asked[0]

    async def create(**kw):
        seen.append(kw["messages"][0]["content"])
        return "итог"
    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    monkeypatch.setattr(wellally_consult, "_read_specialist_prompt", lambda name: "")
    monkeypatch.setattr(hce.hai_core, "get_model", lambda role: "m")
    monkeypatch.setattr(hce.llm_client, "answer_text", lambda r: r)
    asyncio.run(hce._call_eval_coordinator_async(client, {"a": "б"}, "п" * 5000, "ОПРОСНИКИ И ЗАДАЧИ"))
    assert "ОПРОСНИКИ И ЗАДАЧИ" in seen[0]


def test_пустой_список_опросников_назван(db, clock):
    clock.set(TODAY)
    health_db.init_db()
    assert "ни одного не заполнено" in "\n".join(hce._questionnaires_block())


def test_координатору_показаны_чужие_задачи_но_не_своя(base):
    mid = hypothesis()
    own = hr._create_task_if_needed("План А", mid)
    other = health_db.save_task(source="gp", type_="action", content="Выдуманное обследование")
    gone = health_db.save_task(source="gp", type_="action", content="Ненужное обследование")
    health_db.resolve_task(gone, "не хочу", status="dismissed")
    question()
    text = "\n".join(hce._known_tasks_block(mid))
    assert f"№{other} [открыта] Выдуманное" in text and f"№{gone} [снята] Ненужное" in text
    assert f"№{own} " not in text and "спал" not in text


def test_новая_редакция_заменяет_задачу_гипотезы(base):
    first, second = hypothesis(), hypothesis("План Б")
    tid = hr._create_task_if_needed("План А", first)
    assert hr._create_task_if_needed("План А, уточнённый", first) == tid
    assert open_plans() == [(tid, "План А, уточнённый")]
    other = hr._create_task_if_needed("План Б", second)
    assert other != tid and len(open_plans()) == 2
    health_db.resolve_task(tid, "сделано")
    assert hr._create_task_if_needed("План В", first) not in (tid, other), "выполненную не переписываем"


def test_задача_без_отпечатка_узнаётся_по_прежнему_плану(base):
    mid = hypothesis("План новый", history=[{"test": "План старый"}])
    with health_db.get_conn() as c:
        old = c.execute("INSERT INTO tasks(source, type, content, status) VALUES "
                        "('hypothesis_confirm', 'followup', 'План старый', 'open')").lastrowid
    assert hr._create_task_if_needed("План новый", mid) == old
    assert open_plans() == [(old, "План новый")]


def test_о_дне_из_базы_не_спрашивают(base, monkeypatch):
    with health_db.get_conn() as c:
        c.execute("INSERT INTO daily_metrics(date, sleep_total, steps, raw) VALUES ('2031-05-05', 6.5, 4321, ?)",
                  (json.dumps({"activity": {"low_min": 100, "medium_min": 20, "high_min": None}}),))
        c.execute("INSERT INTO workouts(date, activity_type, duration_min) VALUES ('2031-05-05', 'Гребля', 35)")
    seen = []

    def create(*, task, messages, **kw):
        text = messages[0]["content"]
        seen.append(text)
        if task.endswith("judge"):
            return json.dumps({"factors": [{"factor": "сон", "quote": "сон", "status": "unknown",
                                            "question": "Сколько ты спал в ночь на 5 мая?", "day": "2031-05-05"},
                                           {"factor": "свет", "quote": "свет", "status": "unknown",
                                            "question": "Темно ли?", "day": "когда-то"}]})
        line = next(x for x in text.splitlines() if "измерено за день 2031-05-05" in x)
        return json.dumps({"answers": [{"n": 1, "evidence": line.split(":")[0], "evidence_quote": "Сон всего, ч: 6.5"}]})
    monkeypatch.setattr(hf.hai_core, "get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(hf.llm_client, "answer_text", lambda r: r)
    sleep, light = hf.judge_factors({"mechanism": "сон и свет"})
    assert sleep["status"] == "known" and "6.5" in sleep["proof"]
    assert light["status"] == "unknown"
    assert "в движении всего: 2.0 ч" in seen[1]
    assert "4321" in seen[1] and "Гребля 35" in seen[1] and "СЕГОДНЯ: 2031-05-20" in seen[0]


def test_ответ_на_снятый_вопрос_принимается(base):
    tid = question()
    health_db.resolve_task(tid, "снят системой", status="dismissed")
    assert health_db.get_task_by_tg_message(77)["id"] == tid
    assert task_agent.record_answer(tid, "семь часов")
    with health_db.get_conn() as c:
        row = c.execute("SELECT status, resolved_text FROM tasks WHERE id=?", (tid,)).fetchone()
        fact = c.execute("SELECT value FROM memory_facts WHERE source=?", (f"task:{tid}",)).fetchone()
    assert tuple(row) == ("completed", "семь часов") and "семь часов" in fact["value"]
    assert health_db.get_task_by_tg_message(77) is None, "реплай на отвеченный вопрос — разговор"
    assert not task_agent.record_answer(tid, "спасибо"), "ответ не затирается"


def test_решение_по_факту_ассистента_не_возвращается(base):
    tid = question(tg=78, source="assistant_fact:x")
    health_db.resolve_task(tid, "нет", status="dismissed")
    assert health_db.get_task_by_tg_message(78) is None and not task_agent.record_answer(tid, "да")
