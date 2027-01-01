"""Один дом аллергий — список проблем (нить allergy-home, 01.01.2027). Аллергены и даты выдуманы.

Держит: закрытая запись видна врачебным контекстам; «нет» в опроснике её не прячет, а становится вопросом.
"""
import json

import pytest

pytestmark = pytest.mark.unit


def _record(status="resolved", name="выдумицин"):
    import problems_db
    problems_db.upsert_problem("al1", f"Аллергия: {name}", status=status, domain="allergy",
                               notes="справка 2011-02-03, реакция не описана", source="doc:test")


def _profile_row(db):
    return [r[0] for r in db.execute("SELECT value_text FROM patient_profile WHERE key='medical.allergies'").fetchall()]


def _frame():
    import patient_context
    return [x for x in patient_context.medical_frame_lines() if x.startswith("Аллерги")]


@pytest.mark.parametrize("status, mark", [("resolved", "закрыта, но врачом не снята"),
                                          ("watchful_waiting", "под вопросом"), ("active_monitoring", "записана")])
def test_allergy_is_in_every_medical_context_in_any_status(db, status, mark):
    import hai_context
    import mcp_tools
    _record(status)
    (line,) = _frame()
    assert "выдумицин" in line and mark in line and "справка 2011-02-03" in line
    for ask in ({}, {"status": "resolved"}):
        out = mcp_tools.call("problems", ask)
        assert "выдумицин" in json.dumps(out, ensure_ascii=False) and "справка 2011-02-03" in json.dumps(out, ensure_ascii=False)
    assert "выдумицин" in hai_context.build_smart_context("какие у меня проблемы и диагноз?")


@pytest.mark.parametrize("no", ["Нет", "нет.", "none", "Нет, никаких", "Не было", "нет аллергий"])
def test_no_in_questionnaire_does_not_hide_a_record(db, no):
    import profile_db
    _record()
    profile_db.apply_stated("allergies", no, source="medical_history")
    profile_db.apply_stated("allergies", no, source="medical_history")
    (line,) = _frame()
    assert "выдумицин" in line and _profile_row(db) == []
    asked = db.execute("SELECT content, priority FROM tasks WHERE type='question' AND status='open'").fetchall()
    assert len(asked) == 1 and "выдумицин" in asked[0][0] and asked[0][1] == "high"


def test_person_is_not_asked_about_their_own_record(db):
    """Запись со слов человека он уже подтвердил: «нет» её не прячет и вопроса не заводит, о чужой спрашивает."""
    import problems_db
    import profile_db
    problems_db.upsert_problem("al2", "Аллергия: примерин", status="active_monitoring", domain="allergy",
                               source="manual:patient:2011-02-03")
    profile_db.apply_stated("allergies", "Нет", source="medical_history")
    ask = "SELECT content FROM tasks WHERE type='question' AND status='open'"
    assert db.execute(ask).fetchall() == [] and "примерин" in _frame()[0]
    _record()
    profile_db.apply_stated("allergies", "Нет", source="medical_history")
    ((text,),) = [tuple(r) for r in db.execute(ask)]
    assert "выдумицин" in text and "примерин" not in text


def test_record_beats_an_older_no(db):
    """«Нет» записали раньше, справка пришла позже."""
    import profile_db
    profile_db.apply_stated("allergies", "Нет", source="onboarding")
    assert _frame() == ["Аллергии и непереносимости (со слов): Нет"]
    _record()
    assert "выдумицин" in _frame()[0]
    assert "выдумицин" in profile_db.get_profile_context()["medical"]["allergies"]
    import patient_context
    assert any("выдумицин" in x for x in patient_context.medical_frame_lines({"allergies": "Нет"}))


@pytest.mark.parametrize("words", ["нет кроме выдумицина", "Нет, кроме выдумицина", "no but vydumicin выдумицина"])
def test_no_except_something_is_not_a_no(db, words):
    import profile_db
    profile_db.apply_stated("allergies", words, source="onboarding")
    assert "выдумицина" in _frame()[0] and _profile_row(db) == []


def test_named_allergy_is_seen_at_once_and_recorded_only_by_yes(db):
    import problems_db
    import profile_db
    import proposals_db
    _record(name="пыльца выдумки")
    for _ in range(2):
        profile_db.apply_stated("allergies", "Пыльца выдумки; орех-небылица, нет", source="onboarding")
    (line,) = _frame()
    assert "орех-небылица" in line and "ждёт его «да»" in line and line.count("выдумки") == 1
    assert len(problems_db.get_allergies()) == 1 and _profile_row(db) == []
    db.execute("UPDATE problem_list_proposals SET created_at=datetime('now','-400 day'), "
               "last_proposed_at=datetime('now','-400 day')")
    assert proposals_db.expire_aged_proposals(60) == 0 and "орех-небылица" in _frame()[0]
    (pid,) = [r[0] for r in db.execute("SELECT id FROM problem_list_proposals").fetchall()]
    assert proposals_db.apply_proposal(pid) == 1
    assert len(problems_db.get_allergies()) == 2 and "орех-небылица — записана" in _frame()[0]


def test_unreadable_record_is_not_read_as_no(db, monkeypatch):
    import patient_context
    import problems_db
    monkeypatch.setattr(problems_db, "get_problem_list", lambda *a: 1 / 0)
    lines = patient_context.medical_frame_lines({"allergies": "Нет"})
    assert any("НЕ ПРОЧИТАНА" in x for x in lines) and not any("(со слов): Нет" in x for x in lines)


@pytest.mark.parametrize("name", ["medical_history", "onboarding"])
def test_question_asks_for_all_not_only_undocumented(name):
    from pathlib import Path
    d = json.loads((Path("methodology/instruments") / f"{name}.json").read_text(encoding="utf-8"))
    text = json.dumps(next(i for i in d["items"] if i["id"] == "allergies"), ensure_ascii=False)
    assert "даже если они" in text and "никогда" in text


def test_rejected_by_button_is_signed(db, monkeypatch):
    import asyncio
    import handlers.problems as hp
    seen = []

    async def reject(message, prop_id, note=None):
        seen.append((prop_id, note))

    async def remove(query, target):
        return None
    monkeypatch.setattr(hp, "_reject_proposal", reject)
    monkeypatch.setattr(hp.actions, "remove_target", remove)
    asyncio.run(hp.btn_reject_proposal(type("Q", (), {"message": None}), None, "7"))
    assert seen == [(7, "кнопка в Telegram")]


def test_dashboard_edit_goes_the_same_way(db):
    import problems_db
    import profile_db
    from dashboard_routers import api_profile
    profile_db.apply_stated("allergies", "Нет", source="onboarding")
    page = api_profile.api_profile_save("medical.allergies", "орех-небылица").body.decode()
    assert "орех-небылица" in page and _profile_row(db) == [""]
    assert "орех-небылица" in problems_db.allergies_text() and "орех-небылица" in _frame()[0]
