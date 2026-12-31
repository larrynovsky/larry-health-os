"""Пересмотр гипотезы: норма в шкале значения, повтор арбитра, снятие старой ошибки.

Повод 27.12.2026: значение уходило консилиуму пересчитанным, а норма — нет; ответ арбитра
обрезался по лимиту и ронял весь пересмотр. Значения выдуманы.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

import hypothesis_consilium_eval as h

REVISED = {"observation": "o", "mechanism": "m", "prediction": "p", "test": "t"}
GOOD = json.dumps({"verdict": "partial", "confidence": 0.7, "reasoning": "r", "revised_hypothesis": REVISED})


@pytest.fixture
def package(db, clock):
    clock.set("2031-05-20")
    import health_db

    def build(name, value, unit, lo, hi):
        with health_db.get_conn() as c:
            c.execute("INSERT INTO lab_results(date, source, test_name, value, unit, ref_low, ref_high) "
                      "VALUES ('2031-05-10', 'doc:synthetic.pdf', ?, ?, ?, ?, ?)", (name, value, unit, lo, hi))
            c.commit()
        text = h._build_eval_data_package({"observation": "x"})
        return next(ln for ln in text.splitlines() if name in ln)
    return build


def test_norm_is_printed_in_the_scale_of_the_value(package):
    line = package("Methylmalonic_acid", 20.0, "µg/l", 10.0, 30.0)
    assert "169.36" in line and "nmol/L" in line
    assert "(норма 84.68–254.04)" in line


def test_one_sided_norm_is_printed(package):
    assert "(норма до 300.0)" in package("Methylmalonic_acid", 200.0, "nmol/L", None, 300.0)


def test_no_norm_prints_nothing(package):
    assert "норма" not in package("Methylmalonic_acid", 200.0, "nmol/L", None, None)


@pytest.fixture
def arbiter(monkeypatch):
    def run(*answers):
        left, calls = list(answers), []

        def create(**kw):
            calls.append(kw)
            a = left.pop(0)
            if isinstance(a, Exception):
                raise a
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=a)], stop_reason="end_turn")
        monkeypatch.setattr(h, "get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
        monkeypatch.setattr(h.hai_core, "get_model", lambda role: "m")
        return h._arbiter_extract_verdict("текст"), len(calls)
    return run


def test_good_answer_is_asked_once(arbiter):
    verdict, calls = arbiter(f"```json\n{GOOD}\n```")
    assert verdict["revised_hypothesis"] == REVISED and calls == 1


def test_rejected_needs_no_revision(arbiter):
    verdict, calls = arbiter('{"verdict": "rejected", "revised_hypothesis": null}')
    assert verdict["verdict"] == "rejected" and calls == 1


@pytest.mark.parametrize("bad", [GOOD[:-40], '{"verdict": "partial", "revised_hypothesis": null}',
                                 "не JSON", RuntimeError("сеть")])
def test_unusable_answer_is_asked_again(arbiter, bad):
    verdict, calls = arbiter(bad, GOOD)
    assert verdict["revised_hypothesis"] == REVISED and calls == 2


def test_two_bad_answers_stay_an_error_for_the_caller(arbiter):
    verdict, calls = arbiter("мусор", "мусор")
    assert not verdict.get("revised_hypothesis") and verdict["verdict"] == "partial" and calls == 2


@pytest.mark.parametrize("verdict", ["partial", "rejected"])
def test_successful_verdict_clears_the_old_error(db, verdict):
    import hypothesis_resolution as hr
    hid = db.add_hypothesis({"observation": "x", "test": "", "version": 0}, active=1)
    hr.set_eval_error(hid, "прошлый сбой")
    hr.resolve_hypothesis(hid, {"verdict": verdict, "confidence": 0.5, "reasoning": "r",
                                "revised_hypothesis": {**REVISED, "test": ""}})
    assert "eval_error" not in json.loads(hr._read_hypothesis_row(hid)["value"])


# ── несостоявшаяся проверка: от ответа арбитра до сообщения владельцу ─────────

@pytest.mark.parametrize("answer", ['{"verdict": "partial", "confidence": 0.7, "revised_hypothesis": null}',
                                    '{"verdict": "inconclusive", "confidence": 0.7}', '{"confidence": 0.7}'])
@pytest.mark.parametrize("lang, label", [("ru", "проверка не состоялась"), ("en", "the check did not complete")])
def test_failed_check_reaches_the_owner_as_failed(db, monkeypatch, answer, lang, label):
    """Ночной ремонт 27.12 (1180e71b): вердикт error сохранялся, а подписи у него не было."""
    import asyncio
    import health_db
    import i18n
    import jobs.scheduled as sched
    import notify
    from handlers import hypotheses as screen
    hid = db.add_hypothesis({"observation": "x", "test": "", "version": 0}, active=1)

    async def text(*a, **k):
        return "текст координатора"
    monkeypatch.setattr(h.llm_client, "guarded_client", lambda **k: None)
    monkeypatch.setattr(h, "_run_eval_round", lambda *a, **k: _done({}))
    monkeypatch.setattr(h, "_call_eval_coordinator_async", text)
    monkeypatch.setattr(h, "_arbiter_once", lambda *a: json.loads(answer))
    monkeypatch.setattr(h, "get_client", lambda: None)
    asyncio.run(h.evaluate_hypothesis_via_consilium(hid))
    assert health_db.get_hypothesis_outcome(hid)["verdict"] == "error"

    faults, sent, shown = [], [], []
    monkeypatch.setattr(notify, "fault", lambda tech, **k: faults.append(tech))
    monkeypatch.setattr(i18n, "lang_of", lambda *a, **k: lang)

    async def send(bot, chat_id, body):
        sent.append(body)
    monkeypatch.setattr(sched, "get_chat_id", lambda: 1)
    monkeypatch.setattr(sched, "send_long", send)
    asyncio.run(sched.deliver_unsent_outcomes(SimpleNamespace(bot=None)))
    assert len(sent) == 1 and label in sent[0]

    async def reply(body, **k):
        shown.append(body)
    monkeypatch.setattr(screen.hai, "get_open_hypotheses", lambda n: [
        {"memory_id": hid, "status": "open", "observation": "x"}])
    asyncio.run(screen._send_hypotheses(SimpleNamespace(reply_text=reply)))
    assert label in shown[0] and not faults


async def _done(value):
    return value


# ── класс целиком: значение и норма — одна величина ───────────────────────────

def test_doctor_query_prints_one_sided_norm(db, clock):
    clock.set("2031-05-20")
    import consult_prep
    import health_db
    with health_db.get_conn() as c:
        c.execute("INSERT INTO lab_results(date, source, test_name, value, unit, ref_high) VALUES "
                  "('2031-05-10', 'doc:synthetic.pdf', 'Methylmalonic_acid', 200.0, 'nmol/L', 300.0)")
        c.commit()
    assert "[норма до 300.0]" in consult_prep._build_labs_for_hyp(60)


# Кто переводит единицы сам и почему норма у него не теряется. Новое место печатает результат
# через labs_db.result_parts; если это невозможно — запись сюда с причиной.
CONVERTS = {
    "lab_canon.py": "дом правила",
    "labs_db.py": "result_parts и ряды: норма идёт через to_conventional_range либо не печатается",
    "lab_promote.py": "запись в канон: норма пересчитана там же",
    "lab_oracles.py": "физиологические границы, не норма бланка",
    "lab_triage.py": "сравнение двух значений между собой",
    "loinc_match.py": "переводит единицу, а не результат",
    "integrity_tests.py": "сверка значений; норма — to_conventional_range",
}


def test_only_known_places_convert_units():
    """30.07 чинили запись в канон, а остальных вызывающих сочли безопасными «они только читают»;
    один из них печатал норму в чужой шкале ещё пять месяцев."""
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    found = set()
    for f in root.rglob("*.py"):
        rel = f.relative_to(root)
        if rel.parts[0] in ("tests", "plans", "migrations") or any(x.startswith(".") for x in rel.parts):
            continue
        text = f.read_text(encoding="utf-8")
        if "to_conventional" in text and any(
                isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == "to_conventional"
                for n in ast.walk(ast.parse(text))):
            found.add(str(rel))
    assert found == set(CONVERTS), "перевод единиц в новом месте: печатай через labs_db.result_parts"
