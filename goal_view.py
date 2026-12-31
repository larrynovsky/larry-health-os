"""goal_view.py — цели и пробы словами: числа с единицами, итог, данные страницы /goals.

Один дом формулировок для карточек бота (handlers/goals) и дашборда. Ничего не пишет и не решает.
Пока проба идёт, средних не отдаёт: ожидание, увидевшее цифру, само меняет сон и ответ о соблюдении.
"""
from __future__ import annotations

from datetime import date, timedelta

import goal_trials as gt
import i18n
from _time_inject import get_today

_CURRENT = ("new", "proposed", "active", "paused")


def metric_words(metric: str, number: float) -> str:
    if gt.is_clock(metric):
        return gt.clock(number)
    if gt.is_minutes(metric):
        hours, minutes = divmod(round(number), 60)
        return i18n.t("goals.unit.hours", hours=hours, minutes=minutes)
    return f"{number:.1f}"


def shift(metric: str, number: float) -> str:
    return i18n.t("goals.unit.minutes", value=f"{number:+.0f}") if gt.is_minutes(metric) else f"{number:+.1f}"


def size(metric: str, number: float) -> str:
    return shift(metric, abs(number)).lstrip("+")


def result_lines(goal: dict, trial: dict) -> list[str]:
    """Итог законченной пробы: слово, числа и всё, что ослабляет уверенность."""
    m = goal["metric"]
    lines = [i18n.t(f"goals.result.{trial['verdict']}", title=trial["proposal"]["title"]),
             i18n.t("goals.result.numbers", label=goal["proposal"]["label"], before=metric_words(m, trial["before_mean"]),
                    during=metric_words(m, trial["during_mean"]),
                    shift=shift(m, trial["during_mean"] - trial["before_mean"]),
                    limit=size(m, trial["threshold"]))]
    if trial["after_mean"] is not None:
        lines.append(i18n.t("goals.result.after", after=metric_words(m, trial["after_mean"])))
    if not trial["with_return"]:
        lines.append(i18n.t("goals.result.no_return"))
    if trial["compliance"] != "most":
        lines.append(i18n.t(f"goals.result.compliance_{trial['compliance'] or 'unknown'}"))
    if others := gt.other_changes(trial):
        lines.append(i18n.t("goals.result.other_changes", titles="; ".join(others)))
    return lines


def earliest_end(trial: dict, done: int) -> date:
    """Раньше этого дня итога не будет: все оставшиеся ночи дома и с данными. Поездка отодвигает."""
    n, lag = trial["nights"], trial["lag_nights"]
    end = max(date.fromisoformat(trial["phase_from"]) + timedelta(days=lag + n), get_today() + timedelta(days=n - done))
    if trial["status"] == "running" and trial["with_return"]:
        end += timedelta(days=lag + n)
    return end


def _trial(goal: dict, trial: dict) -> dict:
    p = trial["proposal"]
    out = dict(id=trial["id"], status=trial["status"], title=p["title"], behavior=p["behavior"],
               frequency=p["frequency"], why=p["why"], evidence=p["evidence"], articles=p["articles"],
               watch=p["watch"], nights=trial["nights"], lag_nights=trial["lag_nights"],
               with_return=bool(trial["with_return"]), started_on=trial["started_on"], ended_at=trial["ended_at"],
               verdict=trial["verdict"], kept=bool(trial["kept"]),
               success=size(goal["metric"], trial["threshold"] or p["threshold"]), result=[], done=None, end=None)
    if trial["status"] in ("running", "returning"):
        out["done"] = gt.progress(trial)
        out["end"] = str(earliest_end(trial, out["done"]))
    elif trial["status"] == "done":
        out["result"] = result_lines(goal, trial)[1:]          # первое слово итога — на ярлыке
    return out


def _goal(goal: dict) -> dict:
    p = goal["proposal"] if goal["status"] != "new" else {}     # «поправить» — прежнее предложение уже отвергнуто
    trials = [_trial(goal, t) for t in gt.trials(goal["id"])]
    now = [t for t in trials if t["status"] in ("proposed", "doctor", "running", "returning", "answering")]
    return dict(id=goal["id"], wish=goal["wish"], status=goal["status"], created_at=goal["created_at"],
                label=p.get("label"), why=p.get("why"), evidence=p.get("evidence", []),
                target=metric_words(goal["metric"], goal["target"]) if p else None,
                start=metric_words(goal["metric"], p["now"]) if p else None,
                current=now[0] if now else None, past=[t for t in trials if t not in now])


def goals_page() -> dict:
    """Всё для /goals: включено ли, цели в работе и закрытые, у каждой — идущая и прошлые пробы."""
    goals = [_goal(g) for g in gt.goals(_CURRENT + ("reached", "closed"))]
    return dict(enabled=gt.enabled(), current=[g for g in goals if g["status"] in _CURRENT],
                past=[g for g in goals if g["status"] not in _CURRENT])
