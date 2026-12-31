"""Короткое сообщение после пересборки конституций: дела и вопросы врачу, числа — из базы, не от модели.

Модель и Telegram подменены на границе; отбор пунктов, база и сборка текста — настоящие. Значения выдуманы."""
import json
from datetime import date
from types import SimpleNamespace

import pytest

import generate_constitutions as gc
import health_db
import hypothesis_factors
import i18n
import task_agent

pytestmark = pytest.mark.unit
TODAY = date(2026, 3, 10)


def entry(last=20.0, prev=26.0, year=None, label="Показатель"):
    return {"label": label, "unit": "ед", "last": ("2026-03-05", last),
            "prev": ("2026-01-03", prev) if prev is not None else None,
            "year": ("2025-03-05", year) if year is not None else None}


CATALOG = {"L1": entry(), "L2": entry(label="CA 19-9")}


def item(**kw):
    base = {"kind": "do", "text": "Измеряй показатель утром раз в неделю", "why": "Свежих записей нет",
            "metric": "L1", "deadline": "2026-03-20", "treatment": False}
    return {**base, **kw}


ASK = item(kind="ask", text="Нужно ли что-то менять?", deadline=None)


@pytest.mark.parametrize("bad", [
    item(kind="know"), item(why=""), item(text=None), item(metric="L9"), item(metric=None),
    item(treatment=True), item(treatment=None), item(text="Держи вес не ниже 80"), item(why="Было 26,5"),
    item(text="Проверь sleep_total"), item(why="Сработал порог"), item(deadline=None),
    item(deadline="2026-03-01"), item(text="Измеряй " * 40), item(text="Нужно ли это? А это?"),
])
def test_unusable_item_is_rejected(bad):
    assert gc._brief_reject(bad, CATALOG, TODAY)


@pytest.mark.parametrize("good", [
    item(), ASK, {**ASK, "treatment": True}, item(text="Пересдай CA 19-9 и витамин B12"),
])
def test_usable_item_passes(good):
    assert gc._brief_reject(good, CATALOG, TODAY) is None


@pytest.mark.parametrize("e, text, ok", [
    (entry(20, 26), "Показатель снижается", True), (entry(27, 26), "Показатель снижается", False),
    (entry(27, 26), "Показатель растёт", True), (entry(20, 26), "Показатель растёт", False),
    (entry(27, 26, year=40), "Показатель снизился за год", True),
])
def test_direction_must_match_records(e, text, ok):
    assert (gc._brief_reject(item(why=text), {"L1": e}, TODAY) is None) is ok


@pytest.fixture
def world(db, monkeypatch):
    """Настоящая временная база, подставные модель, сводка и Telegram."""
    w = SimpleNamespace(answers=[], prompts=[], stop="end_turn", sent=[], faults=[], covered={}, factors={})
    with health_db.get_conn() as conn:
        for d, v in (("2025-03-01", 40.0), ("2026-01-03", 26.0), ("2026-03-05", 24.6)):
            conn.execute("INSERT INTO lab_results (date, source, test_name, value, unit) VALUES (?,?,?,?,?)",
                         (d, "doc:test", "Ferritin", v, "ng/mL"))
        conn.execute("INSERT INTO lab_results (date, source, test_name, value, unit) VALUES "
                     "('2026-03-06', 'instrument:x', 'isi_q2', 3, 'score')")

    def create(**kw):
        w.prompts.append(kw["messages"][0]["content"])
        text = w.answers.pop(0) if len(w.answers) > 1 else w.answers[0]
        return SimpleNamespace(stop_reason=w.stop, content=[SimpleNamespace(type="text", text=text)])

    monkeypatch.setattr(gc.llm_client, "guarded_client",
                        lambda *a, **k: SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(gc.hai_core, "get_model", lambda role: "m")
    monkeypatch.setattr(gc, "get_today", lambda: TODAY)
    monkeypatch.setattr(i18n, "lang_of", lambda profile=None: "ru")
    import patient_context
    monkeypatch.setattr(patient_context, "build_patient_brief", lambda: "сводка")
    monkeypatch.setattr(hypothesis_factors, "judge_factors", lambda texts: [
        {"factor": f, "status": s} for f, s in w.factors.items() if f in " ".join(texts.values())])
    monkeypatch.setattr(task_agent, "judge_task_duplicates", lambda new, known: w.covered if known else {})
    monkeypatch.setattr(gc, "_tg_notify", lambda t, kb=None, markdown=True: w.sent.append((t, kb)) or True)
    import notify
    monkeypatch.setattr(notify, "fault", lambda *a, **k: w.faults.append(a[0]))
    return w


def answer(*items):
    return json.dumps(list(items), ensure_ascii=False)


def ferritin_code():
    with health_db.get_conn() as conn:
        return next(k for k, e in gc._brief_catalog(conn).items() if e["label"] == "Ферритин")


def rows():
    with health_db.get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tasks ORDER BY id")]


def test_message_takes_numbers_from_db_and_saves_tasks(world):
    m = ferritin_code()
    world.answers = [answer({**ASK, "metric": m, "treatment": True}, item(metric=m))]
    assert gc._announce_update(["sleep"])
    (text, kb), tasks = world.sent[0], rows()
    assert "24,6 ng/mL (05.03.2026)" in text and "26 ng/mL (03.01.2026)" in text and "40 ng/mL (01.03.2025)" in text
    assert text.index("1. Измеряй") < text.index("Спросить у врача") < text.index("2. Нужно ли")
    assert "20.03.2026" in text and len(text) < 4000
    assert [(t["resolution_type"], t["deadline"], t["source"]) for t in tasks] == [
        ("self_managed", "2026-03-20", gc.BRIEF_SOURCE), ("needs_specialist", None, gc.BRIEF_SOURCE)]
    assert [[b["callback_data"] for b in r] for r in kb["inline_keyboard"]] == [
        [f"act:td:{t['id']}", f"act:tx:{t['id']}"] for t in tasks]


def test_questionnaire_scores_are_not_offered(world):
    with health_db.get_conn() as conn:
        assert not any("isi" in e["label"].lower() for e in gc._brief_catalog(conn).values())


def test_nothing_to_do_is_one_line(world):
    world.answers = ["[]"]
    gc._announce_update(["sleep"])
    assert world.sent == [(i18n.t("constitutions.notice.updated", domains="Сон"), None)] and not rows()


@pytest.mark.parametrize("stop, raw", [("max_tokens", "[]"), ("end_turn", "не список")])
def test_broken_answer_never_says_nothing_to_do(world, stop, raw):
    world.stop, world.answers = stop, [raw]
    gc._announce_update(["sleep"])
    assert world.sent == [(i18n.t("constitutions.notice.updated_only", domains="Сон"), None)]
    assert "ничего не нужно" not in world.sent[0][0] and world.faults and not rows()


def test_rejected_item_gets_one_correction(world):
    m = ferritin_code()
    world.answers = [answer(item(metric=m, text="Держи не ниже 30")), answer(item(metric=m))]
    items, _ = gc._brief_items(["sleep"])
    assert len(items) == 1 and len(world.prompts) == 2 and "модель написала число" in world.prompts[1]


def test_repeat_of_open_task_is_dropped(world):
    m = ferritin_code()
    health_db.save_task("gp_weekly", "action", "Спросить о ферритине")
    world.covered = {"0": {"verdict": "covered", "ids": [1], "reason": ""}}
    world.answers = [answer(item(metric=m), {**ASK, "metric": m})]
    items, _ = gc._brief_items(["sleep"])
    assert [it["kind"] for it in items] == ["ask"]


def test_no_more_than_limit(world):
    m = ferritin_code()
    world.answers = [answer(*[item(metric=m)] * 6)]
    assert len(gc._brief_items(["sleep"])[0]) == gc.BRIEF_MAX_ITEMS


def test_preview_sends_and_saves_nothing(world, capsys):
    world.answers = [answer(item(metric=ferritin_code()))]
    gc._announce_update(["sleep"], preview=True)
    assert not world.sent and not rows() and "Измеряй" in capsys.readouterr().out


@pytest.mark.parametrize("status, shown", [("known", True), ("unknown", False), ("contradicted", False)])
def test_guessed_habit_does_not_reach_person(world, status, shown):
    """Совет изменить привычку, о которой записей нет, отсеивается; настоящий пункт рядом остаётся."""
    m = ferritin_code()
    world.factors = {"яркий свет": status}
    world.answers = [answer({**ASK, "metric": m}, item(metric=m, text="Выключай яркий свет за час до сна"))]
    assert gc._announce_update(["sleep"])
    text = world.sent[0][0]
    assert ("яркий свет" in text) is shown and "Нужно ли что-то менять?" in text
    assert any("в данных о человеке этого нет: яркий свет" in p for p in world.prompts) is not shown
    assert hypothesis_factors.RULE in world.prompts[0]


def test_factor_judge_failure_is_not_nothing_to_do(world, monkeypatch):
    def broken(texts):
        raise hypothesis_factors.JudgeError("нет ответа")
    monkeypatch.setattr(hypothesis_factors, "judge_factors", broken)
    world.answers = [answer(item(metric=ferritin_code()))]
    gc._announce_update(["sleep"])
    assert world.sent[0][0] == i18n.t("constitutions.notice.updated_only",
                                      domains=i18n.t("dashboard.constitution.title.sleep")) and world.faults
