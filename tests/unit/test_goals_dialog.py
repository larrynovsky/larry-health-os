"""Разговор о целях (handlers/goals): настоящие кнопки и база, Telegram и модель подменены. Данные выдуманы."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import goal_trials as gt
import health_db
import i18n
from bot import actions
from handlers import goals
from tests.unit.test_goal_trials import PROPOSAL, _active, _live, world  # noqa: F401

pytestmark = pytest.mark.unit


@pytest.fixture
def chat(world, monkeypatch):  # noqa: F811
    import bot.filters
    monkeypatch.setattr(bot.filters, "owner_chat_id", lambda: 7)
    monkeypatch.setattr(goals, "_busy", asyncio.Lock())
    with health_db.get_conn() as c:
        c.execute("INSERT INTO system_config(key,value_num,category,source) VALUES ('goals.enabled',1,'goals','t')")
    sent, faults, asked = [], [], []

    async def send(bot, chat_id, text, parse_mode=None, reply_markup=None):
        sent.append((text, reply_markup))

    async def reply(text, reply_markup=None):
        sent.append((text, reply_markup))

    async def send_message(chat_id, text, reply_markup=None):
        sent.append((text, reply_markup))
        return SimpleNamespace(message_id=900 + len(sent))
    monkeypatch.setattr(goals, "send_long", send)
    monkeypatch.setattr(goals.notify, "fault", lambda tech, **kw: faults.append(tech))

    def goal(gid):
        asked.append(("goal", gid))
        return gt.save_goal_proposal(gid, dict(metric="sleep_total", sign=1, target=430.0, label="сон", why="x",
                                               evidence=["строка"], now=360.0), "вход")

    def trial(gid):
        asked.append(("trial", gid))
        return gt.save_trial(gid, dict(PROPOSAL), "вход")
    monkeypatch.setattr(goals.goal_proposals, "propose_goal", goal)
    monkeypatch.setattr(goals.goal_proposals, "propose_trial", trial)
    tg = SimpleNamespace(send_message=send_message)
    message = SimpleNamespace(chat_id=7, message_id=50, reply_text=reply, get_bot=lambda: tg, reply_markup=None,
                              reply_to_message=None)
    tasks = []
    context = SimpleNamespace(args=[], bot=tg, user_data={}, application=SimpleNamespace(create_task=tasks.append))

    async def settle(coro):
        await coro
        while tasks:
            await tasks.pop(0)

    def press(data):
        query = SimpleNamespace(data=data, message=message, answer=AsyncMock(), edit_message_reply_markup=AsyncMock())
        update = SimpleNamespace(effective_chat=SimpleNamespace(id=7), callback_query=query)
        asyncio.run(settle(actions.handle_callback(update, context)))

    def command(*words):
        context.args = list(words)
        asyncio.run(settle(goals.cmd_goal(SimpleNamespace(message=message), context)))

    def answer(text):
        """Реплай на последний вопрос бота."""
        msg = SimpleNamespace(**{**vars(message), "text": text,
                                 "reply_to_message": SimpleNamespace(message_id=900 + len(sent))})
        asyncio.run(settle(actions.handle_reply(msg, context)))
    return SimpleNamespace(sent=sent, faults=faults, asked=asked, press=press, command=command, answer=answer, tg=tg,
                           run=lambda: asyncio.run(goals.run(tg, 7)))


def _buttons(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


def _press(chat, verb):
    """Нажать кнопку из последнего сообщения, где она есть."""
    for _, markup in reversed(chat.sent):
        for data in _buttons(markup):
            if data.split(":")[1] == verb:
                chat.press(data)
                return
    raise AssertionError(f"кнопки {verb} человеку не показали")


def test_от_желания_до_начала_пробы(chat):
    chat.command("хочу", "спать", "дольше")
    assert "хочу спать дольше" in chat.sent[-1][0] and "7 ч 10 мин" in chat.sent[-1][0]
    _press(chat, "gy")
    assert "Прогулка вечером" in chat.sent[-1][0]
    _press(chat, "gt")
    trial, = gt.trials(gt.goals()[0]["id"])
    assert trial["status"] == "running"
    count = len(chat.sent)
    _press(chat, "gt")                                             # второе нажатие
    assert chat.sent[-1][0] == i18n.t("common.error.button_outdated") and len(chat.sent) == count + 1
    chat.run()
    assert len(chat.sent) == count + 1 and chat.asked == [("goal", 1), ("trial", 1)]


def test_сообщение_не_теряется_и_не_повторяется(chat, monkeypatch):
    _active()
    good = goals.send_long

    async def down(*a, **kw):
        raise OSError("telegram")
    monkeypatch.setattr(goals, "send_long", down)
    chat.run()
    assert chat.sent == [] and len(chat.faults) == 1 and len(gt.unsent()) == 1
    monkeypatch.setattr(goals, "send_long", good)
    chat.run()
    chat.run()
    assert len(chat.sent) == 1 and gt.unsent() == []               # карточка цели устарела: цель уже принята


def test_проба_через_врача(chat):
    _, tid = _active(needs_doctor=True)
    chat.run()
    assert _buttons(chat.sent[-1][1])[0].split(":")[1] == "gd"
    assert not any(b.split(":")[1] == "gt" for b in _buttons(chat.sent[-1][1]))
    chat.press(f"act:gt:{tid}")                                    # подделанное «Начать»
    assert gt.get_trial(tid)["status"] == "proposed"
    _press(chat, "gd")
    _press(chat, "gt")
    assert gt.get_trial(tid)["status"] == "running"


def test_другой_вариант_спрашивает_почему(chat):
    gid, tid = _active()
    chat.run()
    _press(chat, "gv")
    assert gt.get_trial(tid)["status"] == "proposed"               # пока не ответили — ничего не меняем
    chat.answer("вечером занят")
    assert gt.get_trial(tid)["comment"] == "вечером занят" and chat.asked == [("trial", gid)]


def test_не_хочу_и_вернуться(chat):
    gid, _ = _active()
    chat.run()
    _press(chat, "gx")
    chat.run()
    assert gt.get_goal(gid)["status"] == "paused" and chat.asked == []
    _press(chat, "gr")
    assert chat.asked == [("trial", gid)]


def test_остановить_ставит_на_паузу(chat):
    gid, tid = _active()
    chat.run()
    _press(chat, "gt")
    _press(chat, "gs")
    assert gt.get_trial(tid)["status"] == "stopped" and gt.get_goal(gid)["status"] == "paused"


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_весь_путь_на_двух_языках(chat, db, world, monkeypatch, lang):  # noqa: F811
    monkeypatch.setattr(i18n, "lang_of", lambda profile=None: lang)
    _, tid = _active()
    chat.run()
    _press(chat, "gt")
    _live(db, world, 14, 7.5)
    chat.run()
    assert not any(c.isdigit() for c in chat.sent[-1][0].replace("14", ""))   # цифр до итога нет
    _press(chat, "gcm")
    _live(db, world, 14, 6.0)
    chat.run()
    texts = [t for t, _ in chat.sent]
    result = next(t for t in texts if ("7 ч 30 мин" if lang == "ru" else "7 h 30 min") in t)
    assert ("помогло" if lang == "ru" else "it helped") in result
    assert not any("goals." in t or "{" in t for t in texts)
    _press(chat, "gk")
    assert len(health_db.get_active_protocols()) == 1


def test_сбой_предложения_говорится_один_раз_и_вызов_не_крутится(chat, monkeypatch):
    def broken(gid):
        chat.asked.append(gid)
        raise goals.goal_proposals.ProposalRejected("x")
    monkeypatch.setattr(goals.goal_proposals, "propose_goal", broken)
    chat.command("хочу", "спать")
    chat.run()
    assert len(chat.asked) == 1 and len(chat.faults) == 1
    assert chat.sent[-1][0] == i18n.t("goals.message.proposal_failed")


def test_одна_цель_за_раз(chat):
    _active()
    chat.command("хочу", "ещё")
    assert len(gt.goals()) == 1 and "хочу спать дольше" in chat.sent[-1][0]


def test_статус_на_каждом_шаге(chat, db, world):  # noqa: F811
    chat.command()
    assert chat.sent[-1][0] == i18n.t("goals.reply.none")
    _press(chat, "gn")
    chat.answer("хочу бодрое утро")
    assert gt.goals()[0]["wish"] == "хочу бодрое утро"
    _press(chat, "gz")
    gid, tid = _active()
    chat.command()
    assert "Прогулка вечером" in chat.sent[-1][0]
    gt.start_trial(tid)
    _live(db, world, 2, 7.0)
    chat.command()
    assert "2 из 14" in chat.sent[-1][0]
    gt.stop(tid)
    gt.move_goal(gid, "pause")
    chat.command()
    assert "gr" in {b.split(":")[1] for b in _buttons(chat.sent[-1][1])}
    _press(chat, "gz")
    assert gt.goals() == []


def test_выключено_ничего_не_делает(chat, db):
    db.execute("DELETE FROM system_config WHERE key='goals.enabled'")
    chat.command("хочу", "спать")
    chat.run()
    assert gt.goals() == [] and chat.sent == [(i18n.t("goals.reply.off"), None)]
    gt.create_goal("осталась с тех пор, как было включено")
    _active()
    chat.run()
    assert chat.asked == [] and len(chat.sent) == 1


def test_мало_ночей_до_пробы_кнопка_остаётся(chat, db, world):  # noqa: F811
    _active()
    chat.run()
    db.execute("DELETE FROM daily_metrics WHERE date > ?", (str(world.day - timedelta(days=35)),))
    _press(chat, "gt")
    assert chat.sent[-1][0] == i18n.t("goals.reply.not_enough_nights")
    assert _buttons(chat.sent[-1][1])[0].split(":")[1] == "gt"
