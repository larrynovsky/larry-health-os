"""handlers/goals.py — разговор о целях и пробах: /goal, карточки, кнопки, ежедневный ход.

Решений не принимает: предлагает goal_proposals, считает и двигает goal_trials, решает человек.
Сообщения идут из исходящих goal_messages: отметка после отправки, поэтому сбой Telegram или
перезапуск бота ничего не теряет и не повторяет.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

import goal_proposals
import goal_trials as gt
import goal_view
import i18n
import notify
from bot import actions
from bot.utils import send_long

log = logging.getLogger(__name__)
_busy = asyncio.Lock()          # проход джоба и нажатие кнопки не зовут модель за одним и тем же дважды


def _day(text: str) -> str:
    return date.fromisoformat(text[:10]).strftime("%d.%m")


def _b(key: str, verb: str, target):
    return actions.button(i18n.t(f"goals.button.{key}"), verb, target)


def _goal_card(goal: dict):
    p = goal["proposal"]
    text = i18n.t("goals.card.goal", wish=goal["wish"], label=p["label"], now=goal_view.metric_words(goal["metric"], p["now"]),
                  target=goal_view.metric_words(goal["metric"], goal["target"]), why=p["why"],
                  evidence="\n".join(f"• {e}" for e in p["evidence"]))
    return text, actions.keyboard([_b("goal_yes", "gy", goal["id"]), _b("goal_other", "go", goal["id"])],
                                  [_b("close", "gz", goal["id"])])


def _trial_card(goal: dict, trial: dict):
    p, tid = trial["proposal"], trial["id"]
    if p["articles"]:
        found = "\n".join(f"• {a['title']} ({a['year']}), https://pubmed.ncbi.nlm.nih.gov/{a['pmid']}/"
                          for a in p["articles"])
    else:
        found = i18n.t("goals.card.no_articles" if p["pubmed_answered"] else "goals.card.pubmed_silent")
    lines = [
        i18n.t("goals.card.trial", title=p["title"], behavior=p["behavior"], frequency=p["frequency"], why=p["why"],
               evidence="\n".join(f"• {e}" for e in p["evidence"]), articles=found),
        i18n.t("goals.card.duration", nights=trial["nights"], why=p["duration_why"]),
        i18n.t("goals.card.lag", nights=trial["lag_nights"]) if trial["lag_nights"] else "",
        i18n.t("goals.card.back", back=p["back"]) if trial["with_return"] else i18n.t("goals.card.no_back"),
        i18n.t("goals.card.success", label=goal["proposal"]["label"], size=goal_view.size(goal["metric"], p["threshold"])),
        i18n.t("goals.card.watch", watch=p["watch"]),
        i18n.t("goals.card.safety", note=p["safety"]["note"]),
        i18n.t("goals.card.doctor_first") if trial["needs_doctor"] else ""]
    first = _b("ask_doctor", "gd", tid) if trial["needs_doctor"] else _b("start", "gt", tid)
    return "\n\n".join(x for x in lines if x), actions.keyboard([first], [_b("other", "gv", tid), _b("no", "gx", tid)])


def _compliance(tid: int):
    return [_b(a, f"gc{a[0]}", tid) for a in gt.COMPLIANCE]


def _result(goal: dict, trial: dict):
    return "\n\n".join(goal_view.result_lines(goal, trial)), (
        actions.keyboard([_b("keep", "gk", trial["id"])]) if trial["verdict"] == "helped" else None)


def render_message(message: dict):
    """(текст, клавиатура) сообщения из очереди; None — событие устарело, слать нечего."""
    goal = gt.get_goal(message["goal_id"])
    trial = gt.get_trial(message["trial_id"]) if message["trial_id"] else None
    kind = message["kind"]
    if kind == "goal_card":
        return _goal_card(goal) if goal["status"] == "proposed" else None
    if kind == "trial_card":
        return _trial_card(goal, trial) if trial["status"] == "proposed" else None
    if kind == "result":
        return _result(goal, trial)
    title = trial["proposal"]["title"]
    if kind == "returning":
        return (i18n.t("goals.message.returning", title=title, back=trial["proposal"]["back"], nights=trial["nights"]),
                actions.keyboard(_compliance(trial["id"])))
    if kind == "ask":
        return i18n.t("goals.message.ask", title=title), actions.keyboard(_compliance(trial["id"]))
    if kind == "worse":
        return ((i18n.t("goals.message.worse", title=title), actions.keyboard([_b("stop", "gs", trial["id"])]))
                if trial["status"] == "running" else None)
    if kind == "stalled":
        return i18n.t("goals.message.stalled", title=title), None
    if kind == "paused":
        return i18n.t("goals.message.paused"), actions.keyboard([_b("resume", "gr", goal["id"])])
    if kind == "reached":
        return i18n.t("goals.message.reached", wish=goal["wish"], label=goal["proposal"]["label"],
                      target=goal_view.metric_words(goal["metric"], goal["target"])), actions.keyboard([_b("new", "gn", 0)])
    raise ValueError(f"неизвестное сообщение {kind!r}")


async def deliver_messages(bot, chat_id: int) -> None:
    for message in await asyncio.to_thread(gt.unsent):
        try:
            ready = await asyncio.to_thread(render_message, message)
            if ready:
                await send_long(bot, chat_id, ready[0], parse_mode=None, reply_markup=ready[1])
        except Exception as exc:   # silent-ok: громко в notify.fault, повтор на следующем проходе
            notify.fault(f"goals: message {message['id']} not sent ({type(exc).__name__})", person_key=None)
            continue
        await asyncio.to_thread(gt.mark_sent, message["id"])


async def run(bot, chat_id: int) -> None:
    """Один проход: двинуть пробы, предложить недостающее, доставить сообщения."""
    if _busy.locked() or not gt.enabled():
        return                                    # идущий проход сам доставит; следующий — через пять минут
    async with _busy:
        await asyncio.to_thread(gt.advance_trials)
        await deliver_messages(bot, chat_id)
        due = await asyncio.to_thread(gt.due_proposals)
        for goal_id, what in due:
            propose = goal_proposals.propose_goal if what == "goal" else goal_proposals.propose_trial
            try:
                await asyncio.to_thread(propose, goal_id)
            except Exception as exc:   # silent-ok: громко в notify.fault; повтор через goals.retry_hours
                await asyncio.to_thread(gt.defer_proposal, goal_id)
                notify.fault(f"goals: {what} proposal for goal {goal_id} failed ({type(exc).__name__}: {exc})",
                             person_key=None)
                await bot.send_message(chat_id=chat_id, text=i18n.t("goals.message.proposal_failed"))
        if due:
            await deliver_messages(bot, chat_id)


async def _go_on(message, context, key: str) -> None:
    """Ответить сразу, а думать в фоне: предложение — минуты работы модели, бот не должен молчать."""
    await message.reply_text(i18n.t(key))
    context.application.create_task(run(message.get_bot(), message.chat_id))


async def _new_goal(message, context, wish: str) -> None:
    current = await asyncio.to_thread(gt.goals)
    if current:                                   # одна цель за раз: две пробы сразу не различить
        await message.reply_text(i18n.t("goals.reply.one_at_a_time", wish=current[0]["wish"]),
                                 reply_markup=actions.keyboard([_b("close", "gz", current[0]["id"])]))
        return
    await asyncio.to_thread(gt.create_goal, wish)
    await _go_on(message, context, "goals.reply.looking")


async def cmd_goal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/goal <желание> — новая цель; без слов — что сейчас идёт."""
    message = update.message
    if not gt.enabled():
        await message.reply_text(i18n.t("goals.reply.off"))
        return
    wish = " ".join(context.args or []).strip()
    current = await asyncio.to_thread(gt.goals)
    if wish:
        await _new_goal(message, context, wish)
        return
    if not current:
        await message.reply_text(i18n.t("goals.reply.none"), reply_markup=actions.keyboard([_b("new", "gn", 0)]))
        return
    goal = current[0]
    trial = await asyncio.to_thread(gt.open_trial, goal["id"])
    if goal["status"] == "proposed":
        text, markup = _goal_card(goal)
    elif trial and trial["status"] == "proposed":
        text, markup = _trial_card(goal, trial)
    else:
        text, rows = i18n.t("goals.reply.goal", wish=goal["wish"]), []
        if trial and trial["status"] in ("running", "returning"):
            text += "\n\n" + i18n.t(f"goals.reply.{trial['status']}", title=trial["proposal"]["title"],
                                    done=await asyncio.to_thread(gt.progress, trial), nights=trial["nights"],
                                    since=_day(trial["phase_from"]))
            rows.append([_b("stop", "gs", trial["id"])])
        elif trial and trial["status"] == "doctor":
            text += "\n\n" + i18n.t("goals.reply.doctor_waiting", title=trial["proposal"]["title"])
            rows.append([_b("doctor_yes", "gt", trial["id"]), _b("doctor_no", "gv", trial["id"])])
        elif trial:
            text += "\n\n" + i18n.t("goals.message.ask", title=trial["proposal"]["title"])
            rows.append(_compliance(trial["id"]))
        elif goal["status"] == "paused":
            text += "\n\n" + i18n.t("goals.reply.paused")
            rows.append([_b("resume", "gr", goal["id"])])
        else:
            text += "\n\n" + i18n.t("goals.reply.thinking")
        markup = actions.keyboard(*rows, [_b("close", "gz", goal["id"])])
    await send_long(message.get_bot(), message.chat_id, text, parse_mode=None, reply_markup=markup)


# ── Кнопки ────────────────────────────────────────────────────────────────

async def _outdated(message) -> None:
    await message.reply_text(i18n.t("common.error.button_outdated"))


@actions.action("gn")
async def goal_new(query, context, target):
    await actions.ask(query.message.get_bot(), query.message.chat_id, i18n.t("goals.ask.wish"), "gn", target)


@actions.on_reply("gn")
async def goal_wish(message, context, target, text):
    await _new_goal(message, context, text)


@actions.action("gy")
async def goal_yes(query, context, target):
    if await asyncio.to_thread(gt.move_goal, int(target), "accept"):
        await _go_on(query.message, context, "goals.reply.goal_accepted")
    else:
        await _outdated(query.message)


@actions.action("go")
async def goal_other(query, context, target):
    await actions.ask(query.message.get_bot(), query.message.chat_id, i18n.t("goals.ask.goal_comment"), "go", target)


@actions.on_reply("go")
async def goal_comment(message, context, target, text):
    if await asyncio.to_thread(gt.move_goal, int(target), "again", text):
        await _go_on(message, context, "goals.reply.looking")
    else:
        await _outdated(message)


@actions.action("gz")
async def goal_close(query, context, target):
    if await asyncio.to_thread(gt.move_goal, int(target), "close"):
        await query.message.reply_text(i18n.t("goals.reply.closed"))
    else:
        await _outdated(query.message)


@actions.action("gr")
async def goal_resume(query, context, target):
    if await asyncio.to_thread(gt.resume, int(target)):
        await _go_on(query.message, context, "goals.reply.looking")
    else:
        await _outdated(query.message)


@actions.action("gt")
async def trial_start(query, context, target):
    try:
        trial = await asyncio.to_thread(gt.start_trial, int(target))
    except gt.NotEnoughData:
        await query.message.reply_text(i18n.t("goals.reply.not_enough_nights"),
                                       reply_markup=actions.keyboard([_b("start", "gt", target)]))
        return
    if not trial:
        await _outdated(query.message)
        return
    await query.message.reply_text(
        i18n.t("goals.reply.started", behavior=trial["proposal"]["behavior"], nights=trial["nights"]),
        reply_markup=actions.keyboard([_b("stop", "gs", trial["id"])]))


@actions.action("gd")
async def trial_doctor(query, context, target):
    if not await asyncio.to_thread(gt.ask_doctor, int(target)):
        await _outdated(query.message)
        return
    p = (await asyncio.to_thread(gt.get_trial, int(target)))["proposal"]
    await send_long(query.message.get_bot(), query.message.chat_id,
                    i18n.t("goals.message.doctor", title=p["title"], behavior=p["behavior"],
                           frequency=p["frequency"], note=p["safety"]["note"]), parse_mode=None,
                    reply_markup=actions.keyboard([_b("doctor_yes", "gt", target), _b("doctor_no", "gv", target)]))


@actions.action("gv")
async def trial_other(query, context, target):
    await actions.ask(query.message.get_bot(), query.message.chat_id, i18n.t("goals.ask.trial_comment"), "gv", target)


@actions.on_reply("gv")
async def trial_comment(message, context, target, text):
    if not await asyncio.to_thread(gt.decline, int(target), text):
        await _outdated(message)
        return
    await _go_on(message, context, "goals.reply.noted")


@actions.action("gx")
async def trial_no(query, context, target):
    """«Не хочу» — бот замолкает, пока не позовут; «Другой вариант» — предлагает дальше."""
    trial = await asyncio.to_thread(gt.get_trial, int(target))
    if not trial or not await asyncio.to_thread(gt.decline, int(target), pause=True):
        await _outdated(query.message)
        return
    await query.message.reply_text(i18n.t("goals.reply.no"),
                                   reply_markup=actions.keyboard([_b("resume", "gr", trial["goal_id"])]))


@actions.action("gs")
async def trial_stop(query, context, target):
    trial = await asyncio.to_thread(gt.get_trial, int(target))
    if not trial or not await asyncio.to_thread(gt.stop, int(target)):
        await _outdated(query.message)
        return
    await asyncio.to_thread(gt.move_goal, trial["goal_id"], "pause")
    await query.message.reply_text(i18n.t("goals.reply.stopped", back=trial["proposal"]["back"]),
                                   reply_markup=actions.keyboard([_b("resume", "gr", trial["goal_id"])]))


@actions.action("gk")
async def trial_keep(query, context, target):
    protocol_id = await asyncio.to_thread(gt.keep, int(target))
    if protocol_id is None:
        await _outdated(query.message)
        return
    await query.message.reply_text(i18n.t("goals.reply.kept", protocol_id=protocol_id))


async def _answered(query, context, target, answer):
    if await asyncio.to_thread(gt.answer_compliance, int(target), answer):
        await _go_on(query.message, context, "goals.reply.answer_saved")
    else:
        await _outdated(query.message)


@actions.action("gcm")
async def compliance_most(query, context, target):
    await _answered(query, context, target, "most")


@actions.action("gch")
async def compliance_half(query, context, target):
    await _answered(query, context, target, "half")


@actions.action("gcr")
async def compliance_rarely(query, context, target):
    await _answered(query, context, target, "rarely")


def register(app, owner_filter):
    app.add_handler(CommandHandler("goal", cmd_goal, filters=owner_filter))
