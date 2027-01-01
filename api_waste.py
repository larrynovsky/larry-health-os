"""Сколько денег на моделях за неделю ушло впустую (решение владельца 29.12.2026: не экономить,
а видеть ошибки, которые съедают лишнее).

Судит журнал расходов (api_spend_log), не меняя его. Вызов считается потерянным один раз, по
первой подходящей причине:
  failed — прогон, частью которого он был, сорвался (event run_failed);
  cut    — ответ оборван по лимиту длины;
  repeat — тот же вопрос той же модели уже получил целый ответ за последние REPEAT_DAYS дней;
           для вопроса о списке (поле items) — ответ уже был о КАЖДОМ его элементе.

Граница: видны только эти три причины. Ответ, который пришёл целым, но дальше никуда не попал
вне отмеченных прогонов, здесь не виден; пачка, где есть хоть один новый элемент, потерей не
считается, даже если остальные уже спрашивали; строки до 29.12.2026 отпечатка не имеют, и повторы
среди них не считаются. Подробно по задачам: python3.11 api_waste.py
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import datetime, timedelta

import api_spend_log
import i18n
from _time_inject import get_utcnow

log = logging.getLogger(__name__)

WINDOW_DAYS = 7
# Меньше недели: ночной разбор законно судит неизменную находку заново раз в 7 дней.
REPEAT_DAYS = 6
# Один и тот же вопрос задаётся намеренно: допуск и проба живости меряют саму модель,
# разбор прогноза берёт два независимых прочтения и сверяет их.
DELIBERATE = ("llm_admission.", "model_health_check.", "hypothesis_verdict.structure")
# Ответ в несколько токенов — «да/нет» и проба живости: остановка по лимиту там штатная.
TINY_LIMIT = 16


def _records(since: str) -> list[dict]:
    out = []
    for path in api_spend_log.log_paths():
        if not path.exists():
            log.info("api_waste: журнала %s нет", path)
            continue
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:   # строка, которую сейчас дописывает соседний процесс
                continue
            if isinstance(rec, dict) and str(rec.get("ts")) >= since:
                out.append(rec)
    return sorted(out, key=lambda r: r["ts"])


def _cut(rec: dict) -> bool:
    return rec.get("stop") == "max_tokens" and (rec.get("answer_limit") or TINY_LIMIT + 1) > TINY_LIMIT


def week(now: "datetime | None" = None) -> dict:
    """{total, waste, by_cause: {failed, cut, repeat}, by_task: {(задача, причина): [вызовов, $]},
    unpriced} за последние WINDOW_DAYS дней, USD."""
    now = now or get_utcnow()
    start = (now - timedelta(days=WINDOW_DAYS)).isoformat(timespec="seconds")
    # Старше окна — только чтобы узнать повтор, чей первый вопрос был на прошлой неделе.
    records = _records((now - timedelta(days=WINDOW_DAYS + REPEAT_DAYS)).isoformat(timespec="seconds"))
    failed_runs = {r["run"] for r in records if r.get("event") == "run_failed"}
    answered: dict[str, datetime] = {}
    by_cause = {"failed": 0.0, "cut": 0.0, "repeat": 0.0}
    by_task: dict = defaultdict(lambda: [0, 0.0])
    total, unpriced = 0.0, 0
    for r in records:
        if r.get("event") or r.get("cache_hit"):
            continue
        asked = r.get("items") or [r["fp"]] if r.get("fp") else []
        task, at = str(r.get("agent")), datetime.fromisoformat(r["ts"])
        deliberate = task.startswith(DELIBERATE)
        cause = None
        if r.get("run") in failed_runs:
            cause = "failed"
        elif not deliberate and _cut(r):
            cause = "cut"
        elif not deliberate and asked and all(
                k in answered and at - answered[k] < timedelta(days=REPEAT_DAYS) for k in asked):
            cause = "repeat"
        if cause is None:
            answered.update(dict.fromkeys(asked, at))
        if r["ts"] < start:
            continue
        cost = api_spend_log.cost_usd(r.get("model"), int(r.get("tokens_in") or 0), int(r.get("tokens_out") or 0))
        if cost is None:
            unpriced += str(r.get("model")).startswith("claude-")
            continue
        total += cost
        if cause:
            by_cause[cause] += cost
            by_task[(task, cause)][0] += 1
            by_task[(task, cause)][1] += cost
    return {"total": total, "waste": sum(by_cause.values()), "by_cause": by_cause,
            "by_task": dict(by_task), "unpriced": unpriced}


def weekly_line(now: "datetime | None" = None) -> "str | None":
    """Строка понедельничной сводки; None — за неделю моделей не звали."""
    w = week(now)
    if not w["total"] and not w["unpriced"]:
        return None
    if round(w["waste"], 2):
        text = i18n.t("owner.weekly.waste", waste=f"{w['waste']:.2f}", total=f"{w['total']:.2f}",
                      **{k: f"{v:.2f}" for k, v in w["by_cause"].items()})
    else:
        text = i18n.t("owner.weekly.waste_none", total=f"{w['total']:.2f}")
    if w["unpriced"]:
        text += i18n.t("owner.weekly.waste_unpriced", count=w["unpriced"])
    return text


if __name__ == "__main__":
    result = week()
    print(f"всего ${result['total']:.2f}, впустую ${result['waste']:.2f}, без цены {result['unpriced']}")
    for (task, cause), (n, usd) in sorted(result["by_task"].items(), key=lambda x: -x[1][1]):
        print(f"  ${usd:.2f}  {cause:<7} {n:>4}  {task}")
