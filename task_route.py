"""Задачи health — ассистенту хозяина вместо напоминаний iPhone (решение владельца 07.11.2026).

Маршрут — настройка тенанта system_config `tasks.route`:
  reminders — по умолчанию: публичная установка, у человека ассистента нет;
  assistant — дела письмом ассистенту из agent_mail.assistant (адрес — данные установки).
Анкеты и вопросы при любом маршруте идут в бот: на них отвечают там. Если человек не
ответил за `tasks.nudge_after_days` дней, ассистенту уходит ОДНА просьба напомнить
(отметка tasks.followup_sent_at ставится до письма: потерянное напоминание ничего не
ломает, повторное — спам; слова владельца 05.11).
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone

import agent_mail
import agent_reply
import config_db
import health_db
import task_agent
from _time_inject import get_now, get_today

ROUTES = ("reminders", "assistant")
BOT_TYPES = frozenset({"question", "assessment"})
PER_LETTER = 8   # дел в одном письме: тело письма ограничено 8000 знаков


def route() -> str:
    value = config_db.get_config("tasks.route", "reminders")
    if value not in ROUTES:
        raise ValueError(f"tasks.route: {value!r} — ожидается одно из {ROUTES}")
    return value


def _assistant() -> str:
    peers = sorted(agent_reply.allowed_peers())
    if not peers:
        raise ValueError("tasks.route=assistant, но agent_mail.assistant пуст")
    return peers[0]


ORIGIN_WORDS = {"doctor": "назначение врача (по документу)",
                "system": "предложение системы, не врача — решение за хозяином",
                "owner": "сам хозяин"}


def _one_line(text) -> str:
    """Текст задачи — в одну строку: перевод строки в нём мог бы изобразить служебную строку
    письма («Кто предложил: …»; ревью 07.11, находка 8)."""
    return " ".join(str(text or "").split())


def _item(t: dict) -> str:
    lines = [f"Задача #{t['id']}: {_one_line(t['content'])}"]
    if t.get("reason"):
        lines.append(f"Зачем: {_one_line(t['reason'])}")
    if t.get("deadline"):
        lines.append(f"Срок: {t['deadline']}")
    # Происхождение (п.2, 07.11): ассистент принял предложение системы за назначение врача.
    who = ORIGIN_WORDS.get(t.get("origin") or "")
    if who:
        lines.append(f"Кто предложил: {who}")
    return "\n".join(lines)


def hand_over(tasks: list[dict]) -> int:
    """Дела (не анкеты и не вопросы) — письмом ассистенту. Возвращает, сколько передано."""
    todo = [t for t in tasks if t.get("type") not in BOT_TYPES and t.get("id")]
    peer = _assistant() if todo else None
    for i in range(0, len(todo), PER_LETTER):
        part = todo[i:i + PER_LETTER]
        body = ("Новые дела по здоровью от health — вместо напоминаний в телефоне. Помоги их сделать: "
                "запиши, найди время, напомни, договорись — как сочтёшь нужным.\n\n"
                + "\n\n".join(_item(t) for t in part)
                + "\n\n" + DECISION_HELP + " Решение — за тобой вместе с хозяином.")
        agent_mail.send([peer], f"health: дела ({len(part)})", body, kind="task",
                        task_ids=[t["id"] for t in part])
    return len(todo)


def nudge() -> int:
    """Анкеты и вопросы без ответа дольше tasks.nudge_after_days — одна просьба ассистенту."""
    if route() != "assistant":
        return 0
    days = config_db.get_config("tasks.nudge_after_days", 2)
    if isinstance(days, bool) or not isinstance(days, (int, float)) or days < 1:
        raise ValueError("tasks.nudge_after_days: ожидается число дней ≥ 1")
    before = (get_now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    rows = health_db.get_unanswered_bot_tasks(before)
    if not rows:
        return 0
    peer = _assistant()
    health_db.mark_followup_sent([r["id"] for r in rows])
    kinds = {"assessment": "анкета", "question": "вопрос"}
    body = ("Хозяин не ответил в боте health:\n\n"
            + "\n".join(f"— {kinds[r['type']]} (задача #{r['id']}, пришла {str(r['sent_at'])[:10]}): "
                        f"{r['content'].splitlines()[0]}" for r in rows)
            + "\n\nНапомни ему, когда будет уместно. Ответ — в боте health, в том сообщении.")
    agent_mail.send([peer], f"health: напомни ответить ({len(rows)})", body, kind="nudge")
    return len(rows)


# Решение по делу — строка «задача #N: <код> — <слова хозяина как есть>» (решение владельца 30.12,
# t1213u). Код стоит первым, смысл свободной фразы health не угадывает: 27.12 «оставляем без
# изменений» и «принято к сведению, напоминание не нужно» молча не закрыли #402/#413 на три дня.
# Неразобранная строка — не тишина: один ответ отправителю и след в task_decision_misses (датчик).
DECISION_HELP = ("Ответь на это письмо строкой на каждое дело: «задача #N: <код> — слова хозяина». "
                 "Коды: сделано, отменено, не нужно, назначено ДД.ММ.ГГГГ (новый срок), в работе.")
_LINE = re.compile(r"^\s*задач[аи]\s*#\d", re.I)
_SEGMENT = re.compile(r"задач[аи]\s*#(\d+)\s*[:—–-]?\s*(.*?)(?=(?:[.;,]\s*)?задач[аи]\s*#\d+\s*[:—–-]|$)", re.I)
_END = r"(?=$|[\s.,;:!—–-])"
_CODE = re.compile(r"(сделано|выполнено|отменено|не нужно|в работе)" + _END, re.I)
_SET = re.compile(r"назначено(?:\s+на)?\s+(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?" + _END, re.I)
_BODY = re.compile(r"<письмо[^>]*>\n?(.*?)</письмо>", re.S)
MISS_WORDS = {
    "no_code": "нет кода решения в начале — дело осталось как было",
    "no_year": "в дате нет года — срок не изменён, нужна дата ДД.ММ.ГГГГ",
    "bad_date": "дата не читается — срок не изменён",
    "past_date": "дата не в будущем — срок не изменён",
    "not_open": "дело уже закрыто — срок не меняется",
    "not_found": "такого дела нет",
    "bot_task": "это анкета или вопрос — закрывается ответом в боте health",
    "lab_result": "анализ закрывается результатом в базе, а не словом; если он не нужен — код «не нужно»",
    "closed_in_work": "дело уже закрыто ({at}: «{text}»); если работа не кончена — попроси хозяина переоткрыть",
}


def decision_lines(wrapped: str) -> list[tuple[int, str]]:
    """(номер дела, всё после «задача #N:») — только из строк, которые НАЧИНАЮТСЯ с «задача #»:
    цитата («> задача #…») и упоминание внутри фразы решением не считаются."""
    m = _BODY.search(wrapped or "")
    body = m.group(1) if m else (wrapped or "")
    out = []
    for line in body.splitlines():
        if _LINE.match(line):
            out += [(int(n), rest.strip()) for n, rest in _SEGMENT.findall(line.strip())]
    return out


def _deadline_change(conn, task: dict, new: str, letter: dict) -> str | None:
    """Новый срок открытого дела с журналом; None — применено или нечего менять, иначе причина."""
    if task.get("status") != "open":
        return "not_open"
    if new <= str(get_today()):
        return "past_date"
    if task.get("deadline") == new:
        return None
    last = conn.execute("SELECT max(repaired_at) FROM data_repair_log WHERE home='sqlite:tasks' "
                        "AND entity=? AND field='deadline' AND reverted_at IS NULL",
                        (str(task["id"]),)).fetchone()[0]
    at = letter.get("at")
    if last and isinstance(at, (int, float)) and datetime.fromtimestamp(at, timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S") <= last:
        return None   # письмо старше последней смены срока (цитата, повтор) — новый срок не откатываем
    run = f"task_decision:{letter.get('message_id') or letter.get('key') or '?'}"
    why = f"ассистент {letter['peer']}: назначено {new}"
    conn.execute("UPDATE tasks SET deadline=?, followup_sent_at=NULL WHERE id=? AND status='open'",
                 (new, task["id"]))
    health_db.log_repair(conn, run_id=run, home="sqlite:tasks", entity=str(task["id"]), field="deadline",
                         old_value=task.get("deadline"), new_value=new, reason=why)
    if task.get("followup_sent_at"):   # иначе перенесённое дело больше никогда не напомнит о себе
        health_db.log_repair(conn, run_id=run, home="sqlite:tasks", entity=str(task["id"]),
                             field="followup_sent_at", old_value=task["followup_sent_at"],
                             new_value=None, reason=why)
    return None


def _decide(num: int, rest: str, letter: dict, closed: list[int]) -> str | None:
    """Одна строка решения → действие; возвращает причину отказа или None."""
    task = health_db.get_task(num)
    if not task:
        return "not_found"
    if task.get("type") in BOT_TYPES:
        return "bot_task"
    m = _SET.match(rest)
    if m:
        d, mo, y = m.groups()
        if not y:
            return "no_year"
        try:
            new = date(int(y), int(mo), int(d)).isoformat()
        except ValueError:
            return "bad_date"
        with health_db.get_conn() as conn:
            return _deadline_change(conn, task, new, letter)
    m = _CODE.match(rest)
    if not m:
        return "bad_date" if re.match(r"назначено", rest, re.I) else "no_code"
    word = m.group(1).lower()
    if word == "в работе":
        return "closed_in_work" if task.get("status") != "open" else None
    if task.get("status") != "open":
        return None   # повтор решения по закрытому делу — не ошибка
    status = "completed" if word in ("сделано", "выполнено") else "dismissed"
    # Анализ закрывается результатом, не словом (п.4); отмену хозяина через ассистента — принимаем.
    if status == "completed" and task_agent.lab_task_closable_by_result(task):
        return "lab_result"
    if health_db.resolve_task(num, f"ассистент {letter['peer']}: задача #{num}: {rest}", status=status):
        closed.append(num)
    return None


def close_from_letter(letter: dict) -> list[int]:
    """Строки решений в письме ассистента хозяина → закрытие дела, новый срок или «в работе».
    Возвращает закрытые номера. Неразобранные строки — в task_decision_misses и ОДИН ответ
    отправителю на письмо (kind=notice, без строк «задача #», чтобы цитата не вернулась решением)."""
    if letter.get("peer") not in agent_reply.allowed_peers():
        return []
    closed, misses = [], []
    for num, rest in decision_lines(letter.get("wrapped") or ""):
        why = _decide(num, rest, letter, closed)
        if why:
            misses.append((num, why, rest))
    mid = letter.get("message_id") or letter.get("key")
    if misses and mid:
        new = 0
        with health_db.get_conn() as conn:
            for num, why, rest in misses:
                new += conn.execute("INSERT OR IGNORE INTO task_decision_misses (message_id, peer, task_id, "
                                    "reason, line) VALUES (?,?,?,?,?)",
                                    (mid, letter["peer"], num, why, rest[:300])).rowcount
        if new:   # повтор того же письма второго ответа не даёт
            agent_mail.send([letter["peer"]], _reply_subject(letter), _miss_body(misses), kind="notice",
                            reply_to=letter.get("message_id"))
    return closed


def _reply_subject(letter: dict) -> str:
    subject = letter.get("subject") or "health: дела"
    return (subject if subject.lower().startswith("re:") else f"Re: {subject}")[:200]


def _miss_body(misses: list[tuple[int, str, str]]) -> str:
    lines = []
    for num, why, _rest in misses:
        text = MISS_WORDS[why]
        if why == "closed_in_work":
            t = health_db.get_task(num) or {}
            text = text.format(at=str(t.get("resolved_at") or "?")[:10],
                               text=_one_line(t.get("resolved_text") or "?")[:120])
        lines.append(f"— #{num}: {text}")
    return ("Часть строк этого письма health не принял:\n\n" + "\n".join(lines)
            + "\n\n" + DECISION_HELP)


def overdue_assistant_tasks() -> list[dict]:
    """Open handed-over deeds past deadline/grace or the no-deadline waiting period.

    Deadline is an ISO calendar date, evaluated after its end in UTC plus full
    grace days. No-deadline age uses the first request's UTC timestamp.
    """
    if route() != "assistant":
        return []
    grace = config_db.get_config("tasks.assistant_overdue_grace_days", 2)
    waiting = config_db.get_config("tasks.assistant_no_deadline_days", 14)
    for key, value, minimum in (("tasks.assistant_overdue_grace_days", grace, 0),
                                ("tasks.assistant_no_deadline_days", waiting, 1)):
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < minimum or value != int(value)):
            raise ValueError(f"{key}: expected whole days >= {minimum}")
    now = get_now(timezone.utc)
    result = []
    for task_id, handed_at in agent_mail.task_handover_times().items():
        task = health_db.get_task(task_id)
        if (not task or task["status"] != "open" or task["type"] in BOT_TYPES
                or task.get("followup_sent_at")):
            continue
        deadline = task.get("deadline")
        if deadline:
            due = (now.date() - date.fromisoformat(deadline)).days > grace
        else:
            due = now.timestamp() - handed_at > waiting * 86400
        if due:
            result.append(task)
    return result
