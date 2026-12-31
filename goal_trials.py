"""goal_trials.py — цели и пробы: жизнь пробы, счёт итога, исходящие сообщения.

# INTENT: goal_trials — замысел и инварианты в subsystem_intent.yaml.

Человек называет желание («хочу хороший сон»), бот выбирает показатель, цель и одну пробу
(goal_proposals), а здесь — всё, что делает код: ряды показателя без ночей в поездках, порог из
собственных колебаний человека, переходы состояний и итог. Модели и Telegram тут нет.

Почему порог и возврат: сон гуляет сам. На ночах владельца (замер 30.12.2026) сравнение «до/во время»
ложно говорит «помогло» примерно в 11% случаев, с возвратом к прежнему — примерно в 2%.

Состояния цели: new → proposed → active ↔ paused → reached | closed.
Состояния пробы: proposed → (doctor) → running → (returning) → answering → done;
выходы: declined, stopped, stalled. Переход и сообщение о нём пишутся одной транзакцией.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from statistics import mean
from zoneinfo import ZoneInfo

import config_db
import health_db
import region_pack
from _time_inject import get_now, get_today

_HOURS = ("sleep_total", "sleep_deep", "sleep_rem", "sleep_core", "sleep_awake", "sleep_inbed")
_CLOCK = ("wake_time", "bed_time")          # минуты местного времени от полудня накануне
_OPEN = ("proposed", "doctor", "running", "returning", "answering")
COMPLIANCE = ("most", "half", "rarely")


class NotEnoughData(ValueError):
    """Ночей не хватает, чтобы отличить пользу от обычных колебаний."""


def goal_setting(key: str) -> float:
    value = config_db.get_config(f"goals.{key}")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"goals.{key}: ожидается положительное число")
    return float(value)


def enabled() -> bool:
    return bool(config_db.get_config("goals.enabled", 0))


# ── Ряды ──────────────────────────────────────────────────────────────────

def metrics() -> list[str]:
    import prediction_core
    with health_db.get_conn() as conn:
        return list(_CLOCK) + prediction_core.daily_metrics(conn)


def _stamp(text) -> datetime | None:
    raw = str(text or "").strip().replace("Z", "+00:00")
    if len(raw) > 6 and raw[-6] == " ":                     # «2024-05-02 17:42:22 +0300»
        raw = raw[:-6] + raw[-5:-2] + ":" + raw[-2:]
    try:
        out = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return out if out.tzinfo else None


def series(metric: str, start: date | None = None, end: date | None = None) -> list[tuple[date, float]]:
    """Ряд показателя по домашним дням. Ночь в чужом поясе и goals.settle_nights ночей после неё
    выброшены: смена пояса меняет сон сильнее любой пробы. Поездка в своём поясе не видна.
    Для сна выброшены нули вместо пропусков и дневной сон (дата пробуждения не та)."""
    if metric not in metrics():
        raise ValueError(f"показателя {metric!r} нет")
    end = end or get_today()
    start = start or end - timedelta(days=int(goal_setting("history_days")))
    settle = int(goal_setting("settle_nights"))
    column = {"wake_time": "sleep_end", "bed_time": "sleep_start"}.get(metric, metric)
    with health_db.get_conn() as conn:
        rows = conn.execute(
            f"SELECT date, {column} AS v, sleep_total, sleep_start, sleep_end FROM daily_metrics "
            "WHERE date>=? AND date<=? ORDER BY date",
            (str(start - timedelta(days=settle)), str(end))).fetchall()
    zone = region_pack.value("timezone")
    home = ZoneInfo(zone) if zone else None
    sleepy = metric in _CLOCK or metric.startswith("sleep_")
    out, away = [], None
    for r in rows:
        day = date.fromisoformat(str(r["date"])[:10])
        stamps = [s for s in (_stamp(r["sleep_start"]), _stamp(r["sleep_end"])) if s]
        if home and any(s.utcoffset() != s.astimezone(home).utcoffset() for s in stamps):
            away = day
        if day < start or (away and (day - away).days <= settle) or r["v"] is None:
            continue
        if sleepy:
            woke = _stamp(r["sleep_end"])
            if not r["sleep_total"] or (woke and woke.date() != day):
                continue
        if metric in _CLOCK:
            at = _stamp(r["v"])
            if at is None:
                continue
            noon = datetime.combine(day - timedelta(days=1), datetime.min.time()) + timedelta(hours=12)
            value = (at.replace(tzinfo=None) - noon).total_seconds() / 60
        else:
            value = float(r["v"]) * (60 if metric in _HOURS else 1)
        out.append((day, value))
    return out


def is_minutes(metric: str) -> bool:
    return metric in _HOURS or metric in _CLOCK


def is_clock(metric: str) -> bool:
    return metric in _CLOCK


def clock(value: float) -> str:
    m = int(round(value + 12 * 60)) % (24 * 60)
    return f"{m // 60}:{m % 60:02d}"


def threshold(metric: str, sign: int, nights: int, lag: int = 0, with_return: bool = True) -> float:
    """Сдвиг, который без всякой пробы случался бы не чаще goals.max_false_share.

    Прикладываем форму пробы (до, привыкание, проба, привыкание, возврат) ко всей истории человека
    и берём границу верхних случаев. Проб в эти дни не было, поэтому это чистый шум."""
    values = [v for _, v in series(metric)]
    run = [0.0]
    for v in values:
        run.append(run[-1] + v)

    def avg(i):
        return (run[i + nights] - run[i]) / nights
    step = nights + lag
    span = nights + step * (2 if with_return else 1)
    gains = []
    for i in range(len(values) - span + 1):
        a, b = avg(i), avg(i + step)
        gain = sign * (b - a)
        gains.append(min(gain, sign * (b - avg(i + 2 * step))) if with_return else gain)
    if len(gains) < goal_setting("min_windows"):
        raise NotEnoughData(f"{metric}: {len(gains)} отрезков истории")
    gains.sort()
    return max(gains[math.ceil((1 - goal_setting("max_false_share")) * len(gains)) - 1], 1e-9)


# ── Запись ────────────────────────────────────────────────────────────────

def _now() -> str:
    return get_now().strftime("%Y-%m-%dT%H:%M:%S")


def _say(conn, goal_id: int, trial_id: int, kind: str) -> None:
    conn.execute("INSERT OR IGNORE INTO goal_messages(goal_id, trial_id, kind, created_at) VALUES (?,?,?,?)",
                 (goal_id, trial_id, kind, _now()))


def _row(table: str, row_id: int) -> dict | None:
    with health_db.get_conn() as conn:
        r = conn.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
    if r is None:
        return None
    out = dict(r)
    out["proposal"] = json.loads(out["proposal"] or "{}")
    return out


def get_goal(goal_id: int) -> dict | None:
    return _row("goals", goal_id)


def get_trial(trial_id: int) -> dict | None:
    return _row("goal_trials", trial_id)


def goals(statuses: tuple = ("new", "proposed", "active", "paused")) -> list[dict]:
    with health_db.get_conn() as conn:
        ids = [r["id"] for r in conn.execute(
            f"SELECT id FROM goals WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY id", statuses)]
    return [get_goal(i) for i in ids]


def trials(goal_id: int) -> list[dict]:
    with health_db.get_conn() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM goal_trials WHERE goal_id=? ORDER BY id", (goal_id,))]
    return [get_trial(i) for i in ids]


def open_trial(goal_id: int) -> dict | None:
    return next((t for t in trials(goal_id) if t["status"] in _OPEN), None)


def create_goal(wish: str) -> int:
    wish = str(wish or "").strip()
    if not wish:
        raise ValueError("пустое желание")
    with health_db.get_conn() as conn:
        return conn.execute("INSERT INTO goals(wish, status, created_at) VALUES (?,'new',?)",
                            (wish, _now())).lastrowid


def save_goal_proposal(goal_id: int, proposal: dict, model_input: str) -> bool:
    """Предложение цели ждёт слова человека; вход модели хранится рядом — его можно перечитать."""
    with health_db.get_conn() as conn:
        done = conn.execute(
            "UPDATE goals SET status='proposed', metric=?, sign=?, target=?, proposal=?, model_input=?, "
            "fails=0, next_try_at=NULL WHERE id=? AND status='new'",
            (proposal["metric"], proposal["sign"], proposal["target"],
             json.dumps(proposal, ensure_ascii=False), model_input, goal_id)).rowcount
        if done:
            conn.execute("DELETE FROM goal_messages WHERE goal_id=? AND trial_id=0 AND kind='goal_card'", (goal_id,))
            _say(conn, goal_id, 0, "goal_card")
    return bool(done)


_GOAL_MOVES = {"accept": (("proposed",), "active"), "again": (("proposed",), "new"),
               "pause": (("active",), "paused"), "resume": (("paused",), "active"),
               "close": (("new", "proposed", "active", "paused", "reached"), "closed")}


def move_goal(goal_id: int, move: str, comment: str | None = None) -> bool:
    """Слово человека о цели. comment (для again) уходит в следующее предложение."""
    allowed, to = _GOAL_MOVES[move]
    with health_db.get_conn() as conn:
        done = conn.execute(
            f"UPDATE goals SET status=?, next_try_at=NULL, comment=COALESCE(?, comment) "
            f"WHERE id=? AND status IN ({','.join('?' * len(allowed))})", (to, comment, goal_id, *allowed)).rowcount
        if done and move == "close":
            conn.execute(f"UPDATE goal_trials SET status='stopped', ended_at=? WHERE goal_id=? AND status IN "
                         f"({','.join('?' * len(_OPEN))})", (_now(), goal_id, *_OPEN))
    _sync_protocols()
    return bool(done)


def save_trial(goal_id: int, proposal: dict, model_input: str) -> int | None:
    """Проба ждёт слова человека. None — цель уже не ждёт пробу (вторая открытая невозможна)."""
    with health_db.get_conn() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO goal_trials(goal_id, status, proposal, model_input, nights, lag_nights, "
            "with_return, needs_doctor, created_at) SELECT id,'proposed',?,?,?,?,?,?,? FROM goals "
            "WHERE id=? AND status='active'",
            (json.dumps(proposal, ensure_ascii=False), model_input, proposal["nights"], proposal["lag_nights"],
             int(proposal["reversible"]), int(proposal["needs_doctor"]), _now(), goal_id))
        if not cur.rowcount:
            return None
        trial_id = cur.lastrowid
        conn.execute("UPDATE goals SET fails=0, next_try_at=NULL WHERE id=?", (goal_id,))
        _say(conn, goal_id, trial_id, "trial_card")
    return trial_id


def ask_doctor(trial_id: int) -> bool:
    with health_db.get_conn() as conn:
        return bool(conn.execute("UPDATE goal_trials SET status='doctor' WHERE id=? AND status='proposed' "
                                 "AND needs_doctor=1", (trial_id,)).rowcount)


def start_trial(trial_id: int) -> dict:
    """Начать сегодня вечером: первая ночь пробы — завтрашняя дата. Порог и «до» фиксируются сейчас
    и потом не двигаются. Пробе, которой нужен врач, путь только через ask_doctor.
    NotEnoughData — домашних ночей «до» пока мало."""
    trial = get_trial(trial_id)
    goal = get_goal(trial["goal_id"]) if trial else None
    if not trial or goal["status"] != "active" \
            or trial["status"] != ("doctor" if trial["needs_doctor"] else "proposed"):
        return {}
    n, today = trial["nights"], get_today()
    before = series(goal["metric"], today - timedelta(days=3 * n), today)[-n:]
    if len(before) < n:
        raise NotEnoughData(f"{len(before)} ночей из {n}")
    limit = threshold(goal["metric"], goal["sign"], n, trial["lag_nights"], bool(trial["with_return"]))
    with health_db.get_conn() as conn:
        done = conn.execute(
            "UPDATE goal_trials SET status='running', started_on=?, phase_from=?, threshold=?, before_mean=?, "
            "before_from=?, before_to=? WHERE id=? AND status=?",
            (str(today), str(today), limit, mean(v for _, v in before), str(before[0][0]), str(before[-1][0]),
             trial_id, trial["status"])).rowcount
    _sync_protocols()
    return get_trial(trial_id) if done else {}


def decline(trial_id: int, comment: str = "", pause: bool = False) -> bool:
    """«Другой вариант»; pause — «не хочу»: бот замолкает сразу. После goals.max_declines отказов
    подряд он замолкает и сам. Позвать снова — resume."""
    with health_db.get_conn() as conn:
        r = conn.execute("SELECT goal_id FROM goal_trials WHERE id=? AND status IN ('proposed','doctor')",
                         (trial_id,)).fetchone()
        if r is None:
            return False
        conn.execute("UPDATE goal_trials SET status='declined', comment=?, ended_at=? WHERE id=?",
                     (comment, _now(), trial_id))
        if pause:
            conn.execute("UPDATE goals SET status='paused' WHERE id=? AND status='active'", (r["goal_id"],))
            return True
        last = [x["status"] for x in conn.execute(
            "SELECT status FROM goal_trials WHERE goal_id=? AND created_at > COALESCE("
            "(SELECT resumed_at FROM goals WHERE id=?),'') ORDER BY id DESC LIMIT ?",
            (r["goal_id"], r["goal_id"], int(goal_setting("max_declines"))))]
        if len(last) >= goal_setting("max_declines") and set(last) == {"declined"}:
            conn.execute("UPDATE goals SET status='paused' WHERE id=? AND status='active'", (r["goal_id"],))
            _say(conn, r["goal_id"], trial_id, "paused")
    return True


def resume(goal_id: int) -> bool:
    """Человек снова зовёт: счёт отказов начинается заново."""
    if not move_goal(goal_id, "resume"):
        return False
    with health_db.get_conn() as conn:
        conn.execute("UPDATE goals SET resumed_at=? WHERE id=?", (_now(), goal_id))
    return True


def stop(trial_id: int) -> bool:
    with health_db.get_conn() as conn:
        done = conn.execute("UPDATE goal_trials SET status='stopped', ended_at=? WHERE id=? AND status IN "
                            "('running','returning','answering')", (_now(), trial_id)).rowcount
    _sync_protocols()
    return bool(done)


def answer_compliance(trial_id: int, answer: str) -> bool:
    if answer not in COMPLIANCE:
        raise ValueError(answer)
    with health_db.get_conn() as conn:
        return bool(conn.execute("UPDATE goal_trials SET compliance=? WHERE id=? AND status IN "
                                 "('returning','answering')", (answer, trial_id)).rowcount)


def keep(trial_id: int) -> int | None:
    """Помогло и человек оставляет перемену насовсем — обычный протокол. Второй раз не заводится."""
    trial = get_trial(trial_id)
    if not trial or trial["verdict"] != "helped":
        return None
    with health_db.get_conn() as conn:
        if not conn.execute("UPDATE goal_trials SET kept=1 WHERE id=? AND kept=0", (trial_id,)).rowcount:
            return None
    p = trial["proposal"]
    return health_db.save_protocol(dict(title=p["title"], behavior=p["behavior"], rationale=p["why"],
                                        frequency=p["frequency"], review_in_days=int(goal_setting("keep_review_days"))))


def _sync_protocols() -> None:
    """Пока проба идёт, у неё есть обычный протокол: его видят дашборд, консилиум и ассистент.
    Сверка, а не шаг перехода: сбой между двумя записями чинит следующий проход."""
    with health_db.get_conn() as conn:
        born = [r["id"] for r in conn.execute(
            "SELECT id FROM goal_trials WHERE status='running' AND protocol_id IS NULL")]
        gone = [r["protocol_id"] for r in conn.execute(
            "SELECT t.protocol_id FROM goal_trials t JOIN protocols p ON p.id=t.protocol_id "
            "WHERE t.status<>'running' AND p.status='active'")]
    for trial_id in born:
        t = get_trial(trial_id)
        p, days = t["proposal"], 2 * (t["nights"] + t["lag_nights"])
        pid = health_db.save_protocol(dict(title=p["title"], behavior=p["behavior"], rationale=p["why"],
                                           frequency=p["frequency"], review_in_days=days))
        with health_db.get_conn() as conn:
            conn.execute("UPDATE goal_trials SET protocol_id=? WHERE id=?", (pid, trial_id))
    for protocol_id in gone:
        health_db.retire_protocol(protocol_id, "проба закончена (goal_trials)")


# ── Ход пробы ─────────────────────────────────────────────────────────────

def trial_verdict(sign: int, limit: float, before: float, during: float, after: float | None,
            compliance: str | None) -> str:
    """helped | worse | no | unclear. «Слабый сдвиг в нужную сторону» — unclear, а не no: прибавку,
    сравнимую с порогом, правило видит меньше чем в половине случаев (замер 30.12)."""
    gain = sign * (during - before)
    if gain <= -limit:
        return "worse"
    if compliance != "most":
        return "unclear"
    if gain <= 0:
        return "no"
    held = gain if after is None else min(gain, sign * (during - after))
    return "helped" if held >= limit else "unclear"


def _phase(metric: str, trial: dict) -> list[float]:
    """Засчитанные ночи отрезка: после phase_from и после ночей на привыкание."""
    began = date.fromisoformat(trial["phase_from"])
    nights = [v for d, v in series(metric, began + timedelta(days=1), max(get_today(), began + timedelta(days=1)))]
    return nights[trial["lag_nights"]:][:trial["nights"]]


def progress(trial: dict) -> int:
    """Сколько ночей текущего отрезка засчитано. Самих цифр до итога не показываем."""
    return len(_phase(get_goal(trial["goal_id"])["metric"], trial))


def _step(trial: dict) -> bool:
    """Один переход пробы; True — состояние сменилось."""
    goal, today = get_goal(trial["goal_id"]), get_today()
    tid, gid, status = trial["id"], trial["goal_id"], trial["status"]
    if status == "answering":
        waited = (today - date.fromisoformat(trial["phase_from"])).days
        if trial["compliance"] is None and waited < goal_setting("answer_wait_days"):
            return False
        result = trial_verdict(goal["sign"], trial["threshold"], trial["before_mean"], trial["during_mean"],
                         trial["after_mean"], trial["compliance"])
        if result in ("helped", "no") and other_changes(trial):
            result = "unclear"                    # перемен было две — приписать сдвиг пробе нечем
        last = [v for _, v in series(goal["metric"], today - timedelta(days=60), today)][-trial["nights"]:]
        reached = result == "helped" and last and goal["sign"] * (mean(last) - goal["target"]) >= 0
        with health_db.get_conn() as conn:
            if not conn.execute("UPDATE goal_trials SET status='done', verdict=?, ended_at=? WHERE id=? AND "
                                "status='answering'", (result, _now(), tid)).rowcount:
                return False
            _say(conn, gid, tid, "result")
            if reached:
                conn.execute("UPDATE goals SET status='reached' WHERE id=? AND status='active'", (gid,))
                _say(conn, gid, tid, "reached")
        return True
    counted, n = _phase(goal["metric"], trial), trial["nights"]
    if len(counted) >= n:
        to, column, kind = (("returning", "during_mean", "returning") if status == "running" and trial["with_return"]
                            else ("answering", "during_mean" if status == "running" else "after_mean", "ask"))
        with health_db.get_conn() as conn:
            if not conn.execute(f"UPDATE goal_trials SET status=?, {column}=?, phase_from=? WHERE id=? AND status=?",
                                (to, mean(counted), str(today), tid, status)).rowcount:
                return False
            if kind == "returning" or trial["compliance"] is None and not trial["with_return"]:
                _say(conn, gid, tid, kind)
        return True
    if (today - date.fromisoformat(trial["phase_from"])).days > 2 * (n + trial["lag_nights"]) + goal_setting("stall_days"):
        with health_db.get_conn() as conn:
            if conn.execute("UPDATE goal_trials SET status='stalled', ended_at=? WHERE id=? AND status=?",
                            (_now(), tid, status)).rowcount:
                _say(conn, gid, tid, "stalled")
        return True
    if status == "running" and len(counted) >= goal_setting("worse_min_nights") \
            and goal["sign"] * (mean(counted) - trial["before_mean"]) <= -trial["threshold"]:
        with health_db.get_conn() as conn:
            _say(conn, gid, tid, "worse")
    return False


def advance_trials() -> int:
    """Проход бота: двигает идущие пробы, чинит протоколы. Возвращает число переходов."""
    moved = 0
    for goal in goals(("active", "paused")):
        trial = open_trial(goal["id"])
        while trial and trial["status"] in ("running", "returning", "answering") and _step(trial):
            moved += 1
            trial = open_trial(goal["id"])
    _sync_protocols()
    return moved


def other_changes(trial: dict) -> list[str]:
    """Протоколы, начатые или снятые за время пробы, — вторая перемена, о которой итог обязан сказать."""
    with health_db.get_conn() as conn:
        return [r["title"] for r in conn.execute(
            "SELECT title FROM protocols WHERE id<>? AND (substr(created_at,1,10) BETWEEN ? AND ? "
            "OR substr(retired_at,1,10) BETWEEN ? AND ?)",
            (trial["protocol_id"] or 0, *(trial["started_on"], (trial["ended_at"] or _now())[:10]) * 2))]


# ── Очередь предложений и сообщений ───────────────────────────────────────

def due_proposals() -> list[tuple[int, str]]:
    """[(goal_id, 'goal'|'trial')] — где бот должен предложить сам и не отложено после сбоя."""
    now = _now()
    out = []
    for g in goals(("new", "active")):
        if (g["next_try_at"] or "") <= now and (g["status"] == "new" or open_trial(g["id"]) is None):
            out.append((g["id"], "goal" if g["status"] == "new" else "trial"))
    return out


def defer_proposal(goal_id: int) -> int:
    """Предложения не вышло: следующая попытка через goals.retry_hours, потом вдвое позже каждый раз —
    платный вызов не крутится. Вход тот же, поэтому и ответ, скорее всего, тот же."""
    with health_db.get_conn() as conn:
        fails = conn.execute("SELECT fails FROM goals WHERE id=?", (goal_id,)).fetchone()["fails"]
        later = (get_now() + timedelta(hours=goal_setting("retry_hours") * 2 ** min(fails, 6))).strftime("%Y-%m-%dT%H:%M:%S")
        conn.execute("UPDATE goals SET fails=fails+1, next_try_at=? WHERE id=?", (later, goal_id))
        return conn.execute("SELECT fails FROM goals WHERE id=?", (goal_id,)).fetchone()["fails"]


def unsent() -> list[dict]:
    with health_db.get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM goal_messages WHERE sent_at IS NULL ORDER BY id")]


def mark_sent(message_id: int) -> None:
    with health_db.get_conn() as conn:
        conn.execute("UPDATE goal_messages SET sent_at=? WHERE id=? AND sent_at IS NULL", (_now(), message_id))


def stuck_trials() -> list[str]:
    """Для ночного датчика: сообщение не ушло, предложение не выходит, ход пробы стоит."""
    old = (get_now() - timedelta(hours=goal_setting("stuck_hours"))).strftime("%Y-%m-%dT%H:%M:%S")
    out = [f"сообщение {m['id']} ({m['kind']}) не ушло с {m['created_at']}" for m in unsent()
           if m["created_at"] < old]
    out += [f"цель {g['id']}: предложение не вышло {g['fails']} раз подряд"
            for g in goals(("new", "active")) if g["fails"] >= 2]
    yesterday = get_today() - timedelta(days=1)
    for g in goals(("active", "paused")):
        t = open_trial(g["id"])
        if t and t["status"] in ("running", "returning"):
            began = date.fromisoformat(t["phase_from"])
            done = [d for d, _ in series(g["metric"], began + timedelta(days=1), max(yesterday, began))]
            if len(done) >= t["nights"] + t["lag_nights"]:
                out.append(f"проба {t['id']}: ночи набраны, а отрезок не закрыт")
    return out
