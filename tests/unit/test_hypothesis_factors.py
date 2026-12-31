"""Гипотеза не опирается на то, чего о человеке никто не знает (нить hypo-factors, 27.12).

Синтетическая БД через продакшн-миграции; модель подменена, Telegram закрыт. Все значения выдуманы.
"""
from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import hai_hypotheses as hh
import health_db
import hypothesis_factors as hf
import i18n
import memory_facts_db as mf
import task_agent

ROOT = Path(__file__).resolve().parents[2]
NOISE = "ночным шумом с улицы"
H = dict(observation="Сон короче обычного", mechanism=f"Сдвиг фазы, вызванный {NOISE}, и поздняя прогулка",
         prediction="Через две недели сон длиннее", test="Записывать отбой")


def factor(status="unknown", quote=NOISE, name="шум ночью", **kw):
    return {"factor": name, "quote": quote, "status": status, "evidence": None, "evidence_quote": None,
            "question_id": None, "question": "Шумно ли у тебя ночью?", **kw}


@pytest.fixture
def llm(db, monkeypatch):
    """Модель по сценарию: answers[задача] — список ответов; seen — что ей показали."""
    state = SimpleNamespace(answers={"judge": [], "rewrite": [], "confirm": [], "clarify": []}, seen=[], faults=[], notices=[])

    def create(*, task, messages, **kw):
        name = task.split(".")[1]
        state.seen.append((name, messages[0]["content"]))
        if name == "confirm" and not state.answers[name]:
            return '{"answers": []}'
        if name == "clarify" and not state.answers[name]:   # по умолчанию все ответы понятны
            return json.dumps({"answers": [{"n": n, "clear": True} for n in range(1, 10)]})
        answer = state.answers[name].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)

    monkeypatch.setattr(hf.hai_core, "get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(hf.llm_client, "answer_text", lambda r: r)
    monkeypatch.setattr(hf.notify, "fault", lambda text, *a, **k: state.faults.append(text))
    monkeypatch.setattr(hh, "_notify_specialist", lambda text, reply_markup=None: state.notices.append(text))
    return state


def born(trigger="literature", **kw):
    mid = hh.save_hypothesis(**{**H, **kw}, trigger=trigger, resolution_type="needs_specialist")
    health_db.save_cbcr_payload(memory_id=mid, payload_json=json.dumps({"patient_view": {
        "noticed": "Сон короче", "might_mean": f"Может быть связано с {NOISE}", "do_now": "Записывай отбой",
        "consult_when": "Если не пройдёт"}}, ensure_ascii=False), structural_score=1, confidence_level="low",
        generated_by="t", model="t")
    settle(mid)
    return mid


def settle(mid):
    with health_db.get_conn() as c:
        c.execute("UPDATE memory SET created_at=datetime('now','-1 hour') WHERE id=?", (mid,))


def row(mid):
    with health_db.get_conn() as c:
        r = c.execute("SELECT category, active, value FROM memory WHERE id=?", (mid,)).fetchone()
    return r["category"], r["active"], json.loads(r["value"])


def questions():
    return [q for q in health_db.get_open_questions() if q["source"] == "hypothesis_factor"]


def judged(*factors):
    return {"factors": list(factors)}


def test_неизвестный_фактор_спрашивают_до_начала(llm):
    mid = born()
    assert row(mid)[0] == hf.DRAFT and hh.get_open_hypotheses() == []
    llm.answers["judge"] = [judged(factor())]
    assert hf.advance_drafts() == []
    assert [q["content"] for q in questions()] == ["Шумно ли у тебя ночью?"]
    assert hf.advance_drafts() == [] and [n for n, _ in llm.seen] == ["judge", "confirm"], "пока ответа нет, модель не зовём"
    assert row(mid)[0] == hf.DRAFT and hh.get_open_hypotheses() == [] and llm.notices == []


def test_ответ_человека_входит_в_текст_и_гипотеза_начинается(llm):
    mid = born(forecast=[{"metric": "x"}])
    llm.answers["judge"] = [judged(factor())]
    hf.advance_drafts()
    assert task_agent.record_answer(questions()[0]["id"], "Окна во двор, ночью тихо")
    llm.answers["rewrite"] = [{"edits": [
        {"path": "mechanism", "old": f", вызванный {NOISE},", "new": ""},
        {"path": "prediction", "old": "две недели", "new": "месяц"},
        {"path": "cbcr.patient_view.might_mean", "old": NOISE, "new": "сдвигом фазы"}], "empty": False}]
    assert hf.advance_drafts() == [mid]
    assert "со слов человека: «Шумно ли у тебя ночью?» — Окна во двор, ночью тихо" in llm.seen[-1][1]
    category, _, payload = row(mid)
    assert category == "hypothesis" and payload["mechanism"] == "Сдвиг фазы и поздняя прогулка"
    assert "forecast" not in payload, "числа прогноза принадлежали прежнему тексту"
    assert len(llm.notices) == 1 and "сдвигом фазы" in llm.notices[0] and NOISE not in llm.notices[0]
    assert [h["memory_id"] for h in hh.get_open_hypotheses()] == [mid]
    assert hf.advance_drafts() == [] and len(llm.notices) == 1


def test_правка_видит_все_слова_и_не_стирает_болезнь(llm):
    """Короткий ответ сверяется с остальными словами; пункт о болезни код пустым не оставит (данные выдуманы)."""
    mf.save_fact("fact", "Выдуманные слова: иногда ночью шумно", key="k", source="conversation")
    texts = {"mechanism": "Причина — выдуманная хворь", "cbcr.medical_view.differential.0.diagnosis": "Выдуманная хворь"}
    sign = dict(factor="хворь", quote="выдуманная хворь", status="contradicted", proof="«Болит?» — нет", kind="body")
    drop = {"edits": [{"path": "cbcr.medical_view.differential.0.diagnosis", "old": "Выдуманная хворь", "new": ""}]}
    swap = {"edits": [{"path": "mechanism", "old": "выдуманная хворь", "new": "отдых"}]}
    note = {"edits": [{"path": "mechanism", "old": "хворь", "new": "хворь (не проверена)"}]}
    gone = {"edits": [], "empty": True}
    llm.answers["rewrite"] = [drop, note, drop, swap, drop, gone, gone]
    assert "не проверена" in hf.rewrite(texts, [sign])["mechanism"]
    assert "иногда ночью шумно" in llm.seen[-1][1]
    with pytest.raises(hf.JudgeError):
        hf.rewrite(texts, [sign])
    assert hf.rewrite(texts, [{**sign, "kind": "habit"}])["cbcr.medical_view.differential.0.diagnosis"] == ""
    with pytest.raises(hf.JudgeError):
        hf.rewrite(texts, [sign])


def test_негодная_правка_о_болезни_не_губит_годную(llm):
    """Выдуманный пример: одна правка вычёркивает болезнь, другая дописывает слова человека."""
    texts = {"mechanism": "Причина — выдуманная хворь", "prediction": "Сон длиннее"}
    sign = dict(factor="хворь", quote="выдуманная хворь", status="contradicted", proof="«Болит?» — нет", kind="body")
    llm.answers["rewrite"] = [{"edits": [
        {"path": "mechanism", "old": "выдуманная хворь", "new": "отдых"},
        {"path": "prediction", "old": "Сон длиннее", "new": "Сон длиннее (боли человек не замечал)"}]}]
    assert hf.rewrite(texts, [sign]) == {**texts, "prediction": "Сон длиннее (боли человек не замечал)"}


def unclear(question="Ты ответил «как обычно». Обычно — это шумно?"):
    return {"answers": [{"n": 1, "known": "сна стало меньше", "against": None, "clear": False, "question": question}]}


def test_неясный_ответ_переспрашивают_один_раз(llm):
    """Уточнение уходит сразу, пока другие вопросы ещё открыты; гипотеза ждёт и его; второго уточнения нет."""
    mf.save_fact("fact", "Выдуманные слова: сплю чутко", key="k", source="conversation")
    mid = born()
    llm.answers["judge"] = [judged(factor(), factor(name="прогулка", quote="поздняя прогулка", question="Гуляешь ли ты вечером?"))]
    hf.advance_drafts()
    first, second = questions()
    task_agent.record_answer(first["id"], "как обычно")
    llm.answers["clarify"] = [unclear()]
    assert hf.advance_drafts() == []
    shown = llm.seen[-1][1]
    assert "как обычно" in shown and "сплю чутко" in shown and "Гуляешь" not in shown
    assert [q["content"] for q in questions()] == [second["content"], "Ты ответил «как обычно». Обычно — это шумно?"]
    task_agent.record_answer(second["id"], "да, в девять вечера")
    assert hf.advance_drafts() == [] and row(mid)[0] == hf.DRAFT, "уточнение ещё без ответа"
    task_agent.record_answer(questions()[0]["id"], "опять как обычно")
    clean = {"edits": [{"path": p, "old": NOISE, "new": "сдвигом режима"} for p in ("mechanism", "cbcr.patient_view.might_mean")]}
    llm.answers["rewrite"] = [clean]
    assert hf.advance_drafts() == [mid] and questions() == []
    assert [n for n, _ in llm.seen].count("clarify") == 2, "на каждый ответ один взгляд, на уточнение — ни одного"
    assert "— как обычно; уточнение: «Ты ответил «как обычно». Обычно — это шумно?» — опять как обычно" in llm.seen[-1][1]


def test_уточнение_одно_на_все_гипотезы_и_его_можно_отклонить(llm):
    born()
    born(observation="Другое выдуманное наблюдение")
    llm.answers["judge"] = [judged(factor()), judged(factor())]
    hf.advance_drafts()
    task_agent.record_answer(questions()[0]["id"], "как обычно")
    llm.answers["clarify"] = [unclear(), unclear("То же другими словами?")]
    hf.advance_drafts()
    assert len(questions()) == 1
    health_db.resolve_task(questions()[0]["id"], "", status="dismissed")
    llm.answers["rewrite"] = [{"edits": [{"path": p, "old": NOISE, "new": "сдвигом режима"}
                                         for p in ("mechanism", "cbcr.patient_view.might_mean")]}] * 2
    assert len(hf.advance_drafts()) == 2 and questions() == [], "отказ уточнять не запирает гипотезу"
    assert "уточнение" not in llm.seen[-1][1]


@pytest.mark.parametrize("explained, asked", [
    ("вставал к ребёнку", 0), ("этого он не говорил", 1), ("как обычно", 1), ("", 1), (None, 1)])
def test_уже_объяснённое_не_переспрашивают(llm, explained, asked):
    """Слова из explained код ищет в других словах человека; выдумка и сам ответ объяснением не считаются."""
    mf.save_fact("fact", "Выдуманные слова: вставал к ребёнку", key="k", source="conversation")
    born()
    llm.answers["judge"] = [judged(factor())]
    hf.advance_drafts()
    task_agent.record_answer(questions()[0]["id"], "как обычно")
    reply = unclear()
    reply["answers"][0]["explained"] = explained
    llm.answers.update(clarify=[reply], rewrite=[{"edits": []}] * 2)
    hf.advance_drafts()
    assert len(questions()) == asked


def test_непроверенный_ответ_не_считается_понятным(llm):
    mid = born()
    llm.answers["judge"] = [judged(factor())]
    hf.advance_drafts()
    task_agent.record_answer(questions()[0]["id"], "как обычно")
    llm.answers["clarify"] = [{"answers": []}]
    assert hf.advance_drafts() == [] and row(mid)[0] == hf.DRAFT and llm.faults
    assert "rewrite" not in [n for n, _ in llm.seen], "правка не начинается по непроверенному ответу"


def test_вес_год_назад_виден_отдельно(db, monkeypatch):
    import metrics_db
    monkeypatch.setattr(metrics_db, "render_all_metrics", lambda days, end=None: f"шапка\nВес {days} {end}")
    then = hf.get_today() - hf.timedelta(days=275)
    assert f"измерено год назад: Вес 90 {then}" in hf.evidence()


def test_известное_не_спрашивают(llm):
    mf.save_fact("fact", "Ночью в спальне тихий двор", key="k", source="conversation")
    mid = born()
    number = next(i for i, line in enumerate(hf.evidence(), 1) if "тихий" in line)
    llm.answers["judge"] = [judged(factor("known", evidence=f"E{number}", evidence_quote="«тихий двор»"))]
    assert hf.advance_drafts() == [mid] and questions() == []
    assert "тихий" in row(mid)[2]["factors"]["known"][0]["proof"]


@pytest.mark.parametrize("proof", [dict(evidence="E999", evidence_quote="двор"),
                                   dict(evidence="E1", evidence_quote="чего в строке нет"),
                                   dict(evidence="E1", evidence_quote="")])
def test_ссылка_на_улику_проверяется_кодом(llm, proof):
    mf.save_fact("fact", "Ночью в спальне тихий двор", key="k", source="conversation")
    llm.answers["judge"] = [judged(factor("known", **proof))]
    assert hf.judge_factors(dict(H))[0]["status"] == "unknown"


def test_догадки_модели_не_улики(llm):
    for source in ("arbiter_unverified", "backfill"):
        mf.save_fact("state", f"Ночью шумно с улицы {source}", key=source, source=source)
    mf.save_fact("question", "Шумно ли ночью с улицы", key="q", source="conversation")
    born("manual")
    assert not [line for line in hf.evidence() if "шумн" in line.lower()]


def test_измерение_не_опровергает_а_слова_опровергают(llm, monkeypatch):
    monkeypatch.setattr(hf, "evidence", lambda: ["измерено: шаги 8000", "сказано 2026-01-01: хожу мало"])
    llm.answers["judge"] = [judged(factor("contradicted", evidence="E1", evidence_quote="шаги 8000"),
                                   factor("contradicted", evidence="E2", evidence_quote="хожу мало"))]
    assert [f["status"] for f in hf.judge_factors(dict(H))] == ["known", "contradicted"]


def test_опросник_и_карта_улики(llm):
    """Что человек уже отметил в опроснике, второй раз не спрашивают; считается последний ответ."""
    with health_db.get_conn() as c:
        for name, day, answers in (("isi", "2026-01-01", {"q4": 3}), ("onboarding", "2026-01-01", {}),
                                   ("isi", "2026-02-01", {"q1": 0, "q5": "__skipped__"})):
            c.execute("INSERT INTO assessment_sessions (instrument_id, wording_version_hash, chat_id, started_at, "
                      "completed_at, answers_json, status) VALUES (?,'h','1',?,?,?,'completed')",
                      (name, day, day, json.dumps(answers)))
    health_db.upsert_problem("t1", "Выдуманный диагноз", status="resolved")
    lines = hf.evidence()
    said = [line for line in lines if line.startswith("спрошено")]
    assert len(said) == 1 and "заснуть" in said[0] and "2026-02-01: none" in said[0]
    assert "диагноз в карте: Выдуманный диагноз (resolved)" in lines
    llm.answers["judge"] = [judged(factor("contradicted", kind="body", evidence=f"E{lines.index(said[0]) + 1}",
                                          evidence_quote="none"))]
    assert hf.judge_factors(dict(H))[0]["status"] == "contradicted"
    with health_db.get_conn() as c:   # опросник пропал — это сбой, а не «человек ничего не говорил»
        c.execute("UPDATE assessment_sessions SET instrument_id='нет_такого' WHERE instrument_id='isi'")
    with pytest.raises(hf.JudgeError):
        hf.judge_factors(dict(H))


def test_вес_за_год_тренировки_и_список_лечения_улики(llm, monkeypatch):
    """О том, что уже измерено или записано, человека не спрашивают (значения выдуманы)."""
    from datetime import timedelta
    day = lambda n: str(hf.get_today() - timedelta(days=n))  # noqa: E731
    import workouts_db
    workouts_db.upsert_workout(day(3), {"activity_type": "Выдуманная ходьба", "start_time": f"{day(3)}T08:00:00",
                                        "duration_min": 30, "source": "t"})
    with health_db.get_conn() as c:
        c.executemany("INSERT INTO daily_metrics (date, weight) VALUES (?,?)", [(day(200), 80.0), (day(5), 70.0)])
    health_db.upsert_medication(name="Выдуманин", status="active", confirmation="manual")
    lines = hf.evidence()
    assert any(line.startswith("измерено за год: Вес") and "75" in line for line in lines), lines
    assert any("Выдуманная ходьба — 1 раз" in line and "часы начала: 08" in line for line in lines)
    whole = next(line for line in lines if line.startswith("список лечения"))
    assert "Выдуманин (active)" in whole
    llm.answers["judge"] = [judged(factor("contradicted", evidence=f"E{lines.index(whole) + 1}",
                                          evidence_quote="Других препаратов в нём нет"))]
    assert hf.judge_factors(dict(H))[0]["status"] == "contradicted"


def test_второй_взгляд_перед_вопросом(llm):
    """Судья пропустил улику, заданный вопрос или повтор — второй проход их находит, код сверяет цитату."""
    mf.save_fact("fact", "Ночью в спальне тихий двор", key="k", source="conversation")
    number = next(i for i, line in enumerate(hf.evidence(), 1) if "тихий" in line)
    llm.answers["judge"] = [judged(factor(), factor(name="второй", question="Иначе?"), factor(name="третий"),
                                   factor(name="четвёртый", question="Другое?"))]
    llm.answers["confirm"] = [{"answers": [
        {"n": 1, "evidence": f"E{number}", "evidence_quote": "тихий двор"},
        {"n": 2, "evidence": f"E{number}", "evidence_quote": "такого там нет"},
        {"n": 3, "same_as": 1}, {"n": 4, "same_as": 2}]}]
    out = hf.judge_factors(dict(H))
    assert [f["status"] for f in out] == ["contradicted", "unknown", "contradicted", "unknown"]
    assert "тихий" in out[0]["proof"] and out[3]["question"] == "Иначе?"
    hf.ask_about(out)
    assert len(questions()) == 1, "повтор — тот же вопрос, а не ещё один"
    q = questions()[0]["id"]
    llm.answers["judge"] = [judged(factor(question="Совсем другими словами?"))]
    llm.answers["confirm"] = [{"answers": [{"n": 1, "question_id": f"Q{q}"}]}]
    assert hf.judge_factors(dict(H))[0]["task_id"] == q


def test_проявление_тела_остаётся_непроверенным_пунктом(llm):
    """Привычку без улики из текста убирают; процесс в теле остаётся, но с пометкой, не как был."""
    noted = {"edits": [{"path": "mechanism", "old": NOISE, "new": f"{NOISE} (человек не подтверждал)"}]}
    sign = {"proof": None, "quote": NOISE, "factor": "изжога"}
    llm.answers["rewrite"] = [noted, {"edits": []}, {"edits": []}, noted, noted]   # вторая — повтор
    texts = {"mechanism": H["mechanism"]}
    assert "не подтверждал" in hf.rewrite(texts, [{**sign, "kind": "body"}])["mechanism"]
    assert "[тело] изжога" in llm.seen[-1][1]
    with pytest.raises(hf.JudgeError):
        hf.rewrite(texts, [{**sign, "kind": "body"}])
    with pytest.raises(hf.JudgeError):
        hf.rewrite(texts, [{**sign, "kind": "habit"}])


def test_один_вопрос_на_две_гипотезы(llm):
    first, second = born(), born(observation="Другое наблюдение")
    llm.answers["judge"] = [judged(factor()), judged(factor(question="Иными словами о шуме?", question_id="Q1"))]
    hf.advance_drafts()
    assert len(questions()) == 1
    assert {row(m)[2]["factors"]["open"][0]["task_id"] for m in (first, second)} == {questions()[0]["id"]}


def test_отклонённый_вопрос_не_повторяется_и_фактор_уходит(llm):
    mid = born()
    llm.answers["judge"] = [judged(factor())]
    hf.advance_drafts()
    health_db.resolve_task(questions()[0]["id"], "", status="dismissed")
    llm.answers["rewrite"] = [{"edits": []}]
    assert hf.advance_drafts() == [] and row(mid)[0] == hf.DRAFT, "неизвестный фактор остался — не начинаем"
    assert questions() == [] and llm.faults


def test_после_сверки_ничего_не_осталось(llm):
    mid = born()
    llm.answers["judge"] = [judged(factor())]
    hf.advance_drafts()
    task_agent.record_answer(questions()[0]["id"], "Ночью тихо")
    llm.answers["rewrite"] = [{"edits": [], "empty": True}]
    assert hf.advance_drafts() == []
    category, active, payload = row(mid)
    assert (category, active, payload["status"]) == (hf.DRAFT, 0, "rejected") and payload["rejection_reason"]
    assert llm.notices == []


def test_сбой_судьи_держит_черновик_и_громкий(llm):
    mid = born()
    llm.answers["judge"] = ["не JSON", RuntimeError("сеть")]
    assert hf.advance_drafts() == [] and row(mid)[0] == hf.DRAFT and len(llm.faults) == 1
    assert NOISE not in llm.faults[0]
    assert hf.advance_drafts() == [] and len(llm.seen) == 2, "следующая попытка — не раньше чем через час"


def test_со_слов_человека_без_черновика(llm):
    assert row(born("symptom_intake"))[0] == row(born("manual", observation="о2"))[0] == "hypothesis"
    assert row(born("новый_источник"))[0] == hf.DRAFT


def test_дедуп_видит_черновик(llm):
    import hypothesis_semantic_check as sc
    mid = born()
    assert mid in [c["memory_id"] for c in sc._collect_candidates(90, True)]


def test_заключение_не_правится_а_дополняется(llm):
    text = f"Совет: заняться {NOISE}. Без нагрузки до результата."
    llm.answers["judge"] = [judged(factor())]
    out = hf.ground_report(text)
    assert out.startswith(text) and "шум ночью" in out[len(text):] and len(questions()) == 1
    llm.answers["judge"] = [judged()]
    assert hf.ground_report(text) == text
    llm.answers["judge"] = ["", ""]
    assert hf.ground_report(text).endswith(i18n.t("hypothesis_factors.report.unchecked")) and llm.faults


def test_слова_из_разговора_улика(llm):
    said = "Ночью у меня тихо"
    llm.answers["judge"] = [judged(factor("contradicted", evidence_quote=said, evidence="E1"))]
    n = len(hf.evidence()) + 1
    llm.answers["judge"][0]["factors"][0]["evidence"] = f"E{n}"
    out = hf.judge_factors(dict(H), [said])
    assert out[0]["status"] == "contradicted" and said in out[0]["proof"]


def test_новая_редакция_без_домысла(llm, monkeypatch):
    import hypothesis_resolution as hr
    mid = born("manual")
    revised = {**H, "observation": "Сон 6 часов"}
    clean = {"edits": [{"path": "mechanism", "old": f", вызванный {NOISE},", "new": ""}]}
    llm.answers.update(judge=[judged(factor())], rewrite=[clean])
    hr.resolve_hypothesis(mid, {"verdict": "partial", "revised_hypothesis": revised})
    payload = row(mid)[2]
    assert payload["observation"] == "Сон 6 часов" and NOISE not in payload["mechanism"] and len(questions()) == 1
    llm.answers["judge"] = ["", ""]
    hr.resolve_hypothesis(mid, {"verdict": "partial", "revised_hypothesis": {**H, "observation": "непроверенное"}})
    assert row(mid)[2]["observation"] == "Сон 6 часов" and llm.faults


def test_повторная_проверка_начатой(llm):
    mid = born("manual")
    before = row(mid)[2]["created_date"]
    assert hf.recheck([mid]) == 1 and row(mid)[0] == hf.DRAFT
    llm.answers["judge"] = [judged()]
    assert hf.advance_drafts() == [] and row(mid)[0] == "hypothesis"
    assert row(mid)[2]["created_date"] == before and llm.notices == []


def test_датчик_застрявшего_черновика(llm):
    mid = born()
    assert hf.stuck_drafts(6) == []
    with health_db.get_conn() as c:
        c.execute("UPDATE memory SET updated_at=datetime('now','-7 hours') WHERE id=?", (mid,))
    assert hf.stuck_drafts(6) == [mid]
    llm.answers["judge"] = [judged(factor())]
    hf.advance_drafts()
    with health_db.get_conn() as c:
        c.execute("UPDATE memory SET updated_at=datetime('now','-7 hours') WHERE id=?", (mid,))
    assert hf.stuck_drafts(6) == [], "ждёт ответа человека — не поломка"


def test_проводка():
    """Проверка стоит на пути: заключение — до арбитра, правило — в промптах, джоб — в расписании."""
    source = (ROOT / "hypothesis_consilium_eval.py").read_text(encoding="utf-8")
    assert source.index("(hypothesis_factors.ground_report, coordinator_text)") < source.index(
        "verdict_dict = _arbiter_extract_verdict(coordinator_text)")
    for name in ("hypothesis_consilium_eval.py", "monthly_consilium.py", "cbcr_hypothesis.py"):
        used = [n for n in ast.walk(ast.parse((ROOT / name).read_text(encoding="utf-8")))
                if isinstance(n, ast.Attribute) and n.attr == "RULE"]
        assert used, name
    assert "advance_hypothesis_drafts_job,\n" in (ROOT / "jobs/scheduled.py").read_text(encoding="utf-8")


def test_джоб_не_падает_и_громкий(llm, monkeypatch):
    import jobs.scheduled as js
    monkeypatch.setattr(hf, "advance_drafts", lambda: (_ for _ in ()).throw(ValueError("x")))
    monkeypatch.setattr(js.notify, "fault", lambda text, *a, **k: llm.faults.append(text))
    asyncio.run(js.advance_hypothesis_drafts_job(None))
    assert llm.faults
