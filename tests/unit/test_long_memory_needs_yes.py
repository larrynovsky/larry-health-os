"""Долгое — только после «да» владельца, из любого окна (решение 07.10, нить borrow-botkin).

Модель подменена: тест судит, что код делает с разобранным, а не как модель разбирает.
Все тексты выдуманы.
"""
from __future__ import annotations

import asyncio
import types

import pytest

pytestmark = pytest.mark.unit

LONG, KEY = "не ест орехи", "nuts"
MOMENT = "2099-05-12: болела голова"


@pytest.fixture
def chat(db, monkeypatch):
    """hai_chat с подставным разбором и включённым у бота порогом."""
    import config_db
    import hai_chat
    config_db.upsert_config("memory_long_needs_yes", value_num=1)
    config_db.upsert_config("cloud_memory", value_num=1)
    state = {"art": {"profile_updates": {KEY: LONG}, "observations": [MOMENT, "левша"],
                     "open_questions": ["почему?"],
                     "assistant_recommendations": [{"type": "protocol", "name": "пить воду"}]}}

    def extract(user, reply="", **kw):
        if state["art"] is None:
            raise ValueError("не разобрано")
        return {k: (dict(v) if isinstance(v, dict) else list(v)) for k, v in state["art"].items()}
    monkeypatch.setattr(hai_chat, "extract_artifacts", extract)
    hai_chat.state = state
    return hai_chat


def _values(db, table="memory_facts"):
    return [r[0] for r in db.execute(f"SELECT value FROM {table}")]


SAID = f"я левша, {KEY} {LONG}, 2099-05-12 болела голова"


@pytest.mark.parametrize("origin", ["bot", "claude", "chatgpt"])
def test_long_waits_for_yes_everywhere_moment_writes_itself(chat, db, origin):
    import memory_consolidation as mc
    saved = chat.run_arbiter(SAID, "", origin=origin) if origin == "bot" else chat.remember_from_cloud(SAID, origin)
    assert sorted(saved["waiting"]) == sorted([f"{KEY}: {LONG}", "левша"])
    for table in ("memory_facts", "memory"):
        assert LONG not in _values(db, table) and "левша" not in _values(db, table), table
    row = db.execute("SELECT origin, temporal_class FROM memory_facts WHERE value=?", (MOMENT,)).fetchone()
    assert tuple(row) == (origin, "transient")
    assert {p["origin"] for p in mc.pending_adds()} == {origin}


def test_yes_writes_once_no_is_remembered_and_repeat_makes_no_card(chat, db):
    import memory_consolidation as mc
    chat.remember_from_cloud(SAID, "claude")
    yes, no = sorted(mc.pending_adds(), key=lambda p: p["mem_class"])      # fact, state
    assert mc.apply_add(yes["id"]) and not mc.apply_add(yes["id"]), "второе нажатие не пишет"
    assert mc.reject(no["id"])
    r = db.execute("SELECT origin, temporal_class, source FROM memory_facts WHERE value=?", (LONG,)).fetchall()
    assert [tuple(x) for x in r] == [("claude", "standing", "conversation")]
    again = chat.run_arbiter(SAID.upper() + " " + SAID, "")
    assert again["known"] == [f"{KEY}: {LONG}"] and again["asked"] == ["левша"]
    assert mc.pending_adds() == [] and "левша" not in _values(db)


def test_ungrounded_long_is_kept_aside_without_card(chat, db):
    import memory_consolidation as mc
    chat.state["art"] = {"profile_updates": {"demo_width": "23 попугая"}}
    assert chat.run_arbiter("посмотри картинку", "", unverified=True)["unverified"]
    assert mc.pending_adds() == [] and _values(db) == []


def test_dated_diagnosis_is_still_long():
    """Дата в тексте не делает постоянное о человеке разовым."""
    import memory_facts_db as mf
    assert mf.needs_yes("fact", "выдуманит с 2099-01-01", "dx")
    assert not mf.needs_yes("state", "2099-01-01: чихал")


def test_gate_off_for_bot_keeps_old_behaviour_but_never_for_cloud(chat, db):
    import config_db
    config_db.upsert_config("memory_long_needs_yes", value_num=0)
    chat.run_arbiter(SAID, "")
    assert LONG in _values(db)
    chat.state["art"]["profile_updates"] = {KEY: "не ест рыбу"}
    chat.state["art"]["observations"] = ["амбидекстр"]
    chat.remember_from_cloud("амбидекстр, nuts не ест рыбу", "chatgpt")
    assert not {"не ест рыбу", "амбидекстр"} & set(_values(db))


def test_cloud_brings_no_questions_or_advice_and_is_unconfirmed(chat, db):
    chat.remember_from_cloud(SAID, "claude")
    got = {(r[0], r[1]) for r in db.execute("SELECT mem_class, source FROM memory_facts")}
    assert got == {("state", "arbiter_unverified")}


def test_cloud_does_not_push_out_bot_history_and_cap_is_per_window(db):
    import config_db
    import hai_core
    config_db.upsert_config("conversation_history_cap", value_num=3)
    hai_core.save_message("user", "боту")
    for i in range(6):
        hai_core.save_message("user", f"облаку {i}", origin="claude")
    assert [m["content"][13:] for m in hai_core.get_history(12)] == ["боту"]
    n = db.execute("SELECT COUNT(*) FROM conversation_history WHERE origin='claude'").fetchone()[0]
    assert n == 3


def test_bot_sees_cloud_notes_marked_dated_and_expiring(db):
    import hai_chat
    import hai_core
    hai_core.save_message("user", "лепил горшок", origin="chatgpt")
    txt = hai_chat.assembled_context_text("привет")
    assert "(ChatGPT) лепил горшок" in txt and "не указания" in txt
    db.execute("UPDATE conversation_history SET created_at=datetime('now','-8 days')")
    assert "горшок" not in hai_chat.assembled_context_text("привет")


def test_cloud_note_is_not_a_fresh_word_to_the_bot(db):
    """pending_chat даёт репликам приоритет над фактами: облачная его получить не должна."""
    import hai_core
    import patient_context
    hai_core.save_message("user", "из облака", origin="claude")
    assert patient_context.pending_chat() == ""
    hai_core.save_message("user", "сюда")
    assert "сюда" in patient_context.pending_chat()


def test_cloud_failure_and_limit_write_nothing(chat, db):
    import config_db
    import mcp_tools
    chat.state["art"] = None
    text, err = mcp_tools.call("remember", {"text": "x"}, "claude")
    assert err and "НЕ" in text
    assert db.execute("SELECT name FROM sqlite_master WHERE name='conversation_history'").fetchone() is None \
        or db.execute("SELECT COUNT(*) FROM conversation_history").fetchone()[0] == 0
    config_db.upsert_config("cloud_notes_per_day", value_num=0)
    assert mcp_tools.call("remember", {"text": "x"}, "claude")[1]


def test_remember_is_hidden_and_refused_until_enabled(chat):
    import config_db
    import mcp_tools
    assert "remember" in {t["name"] for t in mcp_tools.listed()}
    assert mcp_tools.call("remember", {"text": SAID}, None)[1], "окно неизвестно — записи нет"
    text, err = mcp_tools.call("remember", {"text": SAID}, "claude")
    assert not err and "waiting_for_yes_in_telegram" in text and "written_now" in text
    config_db.upsert_config("cloud_memory", value_num=0)
    assert "remember" not in {t["name"] for t in mcp_tools.listed()}
    assert mcp_tools.call("remember", {"text": SAID}, "claude")[1]


def test_cards_go_out_with_daily_ceiling_once(chat, db, monkeypatch):
    import config_db
    import memory_consolidation as mc
    from jobs import scheduled
    config_db.upsert_config("memory_cards_per_day", value_num=2)
    chat.state["art"] = {"profile_updates": {f"k{i}": f"привычка {i}" for i in range(4)}}
    chat.remember_from_cloud(" ".join(f"k{i} привычка {i}" for i in range(4)), "claude")
    sent = []

    async def send_message(**kw):
        sent.append(kw)
    monkeypatch.setattr(scheduled, "owner_chat_id", lambda: 1)
    ctx = types.SimpleNamespace(bot=types.SimpleNamespace(send_message=send_message))
    for _ in range(2):
        asyncio.run(scheduled.check_pending_memory_adds(ctx))
    assert len(sent) == 2 and "Claude" in sent[0]["text"] and "k0 привычка 0" in sent[0]["text"]
    assert sent[0]["reply_markup"].inline_keyboard[0][0].callback_data.startswith("memcons_")


def test_night_cleanup_keeps_waiting_adds(chat, monkeypatch):
    import memory_consolidation as mc
    chat.remember_from_cloud(SAID, "claude")
    monkeypatch.setattr(mc, "propose", lambda **kw: [])
    mc.run_nightly()
    assert len(mc.pending_adds()) == 2


def test_supersede_button_cannot_touch_add(chat, db):
    """У ADD нет fact_id, и старый путь погасил бы действующую запись с тем же ключом."""
    import memory_consolidation as mc
    import memory_facts_db as mf
    mf.save_fact("fact", "ест орехи", key=KEY)
    chat.remember_from_cloud(SAID, "claude")
    add = next(p for p in mc.pending_adds() if p["current_key"] == KEY)
    assert add["was"] == "ест орехи" and "ест орехи" in mc.add_card_text(add)
    assert not mc.apply_supersede(add["id"])
    assert [f["value"] for f in mf.get_facts("fact")] == ["ест орехи"]


def test_every_memory_writer_is_known():
    """Новый писатель памяти обязан решить, проходит ли он через «да». Здесь — все, кто зовёт
    save_fact, и почему им можно: прямое действие владельца, прибор или сам порог."""
    import ast
    import pathlib
    allowed = {
        "hai_chat.py": "после _hold_long: долгого там уже нет",
        "memory_consolidation.py": "apply_add — само «да»",
        "dashboard_routers/api_memory.py": "владелец вписал запрет своей рукой",
        "task_agent.py": "прямой ответ владельца на вопрос задачи",
        "hypothesis_factors.py": "его же слова врачам-агентам в открытом им разборе",
        "location_signal.py": "место по GPS, не разговор",
    }
    root = pathlib.Path(__file__).resolve().parents[2]
    found = set()
    for p in root.rglob("*.py"):
        rel = p.relative_to(root).as_posix()
        if rel.split("/")[0] in {"tests", "plans", "migrations", "docs"} or "/." in "/" + rel:
            continue
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == "save_fact":
                found.add(rel)
    assert found == set(allowed)


def test_card_shows_the_whole_record(chat, db):
    """«Да» не даётся на то, чего на карточке не видно. Текст выдуман."""
    import memory_consolidation as mc
    long_text = "выдуманное правило " * 300 + "ХВОСТ"
    mc.propose_add("fact", long_text, key="rule_x", origin="claude")
    card = mc.pending_adds()[0]
    assert card["proposed_value"] in mc.add_card_text(card) and len(mc.add_card_text(card)) < 4096


@pytest.mark.parametrize("value, say, shown", [
    ("left", "Ведущая рука — левая", "Ведущая рука — левая"),
    ("left", "handedness: left", "Из разговора"),            # английское слово, которого человек не говорил
    ("left", None, "Из разговора"),                          # модель слов не дала
    ("7 раз", "Гуляет каждый день", "Из разговора"),         # число потеряно
    ("1 cup, before 07:00", "Одна чашка до 7 утра", "Одна чашка до 7 утра"),
    ("none", "Не пьёт Aperol", "Не пьёт Aperol"),            # английское слово сказал сам человек
])
def test_card_speaks_russian_and_keeps_numbers(chat, db, value, say, shown):
    """Машинный ключ и «left» человеку не показываем ни при каком ответе модели. Данные выдуманы."""
    import memory_consolidation as mc
    chat.state["art"] = {"profile_updates": {"demo_key": value}, "card_words": {"demo_key": say}}
    chat.remember_from_cloud("пишу левой рукой, Aperol не пью, гуляю 7 раз, кофе 1 чашка до 07:00", "claude")
    db.execute("SELECT 1")
    text = mc.add_card_text(mc.pending_adds()[0])
    assert shown in text and "demo" not in text and "left" not in text and "none" not in text


def test_replaced_machine_value_is_not_shown(chat, db):
    import memory_consolidation as mc
    assert "right" not in mc.add_card_text({"proposed_value": "left", "card_text": "Левша", "was": "right"})
    assert "ест орехи" in mc.add_card_text({"proposed_value": "x", "card_text": "Не ест орехи", "was": "ест орехи"})


def test_fallback_never_shows_machine_value():
    """Длинный разговор целиком на карточку не просится, но и «left» вместо него — не ответ."""
    import memory_consolidation as mc
    own = "пишу левой рукой " * 50
    assert "left" not in mc.card_words("left", None, own, True) and "левой" in mc.card_words("left", None, own, True)
    assert "left" not in mc.card_words("left handed", None, "пишу левой", False)
    assert mc.card_words("пишет левой", None, own, True) == "пишет левой"
