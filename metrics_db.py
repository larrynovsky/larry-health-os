"""metrics_db.py — доменный модуль metrics. Вынесен из health_db.py (Поток C, strangler-фасад)."""
from __future__ import annotations

import json
import sqlite3 as _sqlite3
import os
import logging
from datetime import date, timedelta
from pathlib import Path

from _time_inject import get_today

log = logging.getLogger(__name__)


# Durations are hours, efficiency is a percentage; missing measurements remain None.
_SLEEP_COLUMNS = {
    "totalSleep": "sleep_total", "deep": "sleep_deep", "rem": "sleep_rem",
    "core": "sleep_core", "awake": "sleep_awake", "inBed": "sleep_inbed",
    "sleepStart": "sleep_start", "sleepEnd": "sleep_end", "sleep_score": "sleep_score",
}


def get_day(day_str: str) -> dict:
    with _hdb.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM daily_metrics WHERE date=?", (day_str,)
        ).fetchone()
    if not row:
        return {}
    raw = json.loads(row["raw"]) if row["raw"] else {}
    # Flat-колонки как fallback: добавляем если их нет в raw JSON.
    # Это нужно потому что Oura пишет steps/calories/distance в flat-колонки
    # но не в raw JSON (не входят в OURA_RAW_KEYS). Apple Health заполняет
    # raw только когда HAE-файл обработан — что бывает не каждый день.
    # Использование is not None: steps=0 тоже валидное значение.
    _row = dict(row)  # dict() защищает от IndexError на старых схемах без новых колонок

    # steps: flat-колонка ВСЕГДА авторитетна (Oura primary по дизайну).
    # Apple Health может писать своё значение steps в raw через APPLE_RAW_KEYS,
    # но оно всегда меньше и ненадёжнее Oura. Flat-колонка защищена COALESCE
    # при Oura-апсерте, поэтому там всегда правильное значение.
    if _row.get("steps") is not None:
        raw["steps"] = _row["steps"]

    # Остальные fitness-метрики: fallback только если raw не имеет ключа
    # (Apple заполняет их в raw, Oura в flat — не конфликтуют)
    for key in ("active_kcal", "distance_km", "exercise_min", "cycling_km"):
        if key not in raw and _row.get(key) is not None:
            raw[key] = _row[key]

    # ВСР: flat-колонка как fallback. Footgun-фикс 2026-07-02 (был PIN-VERDICT:bug
    # в test_metrics_characterization): раньше flat-only hrv (raw без ключа 'hrv')
    # тихо не попадала в get_day — потребитель (_build_gp_context/lifestyle) мог
    # не увидеть ВСР, записанную плоско. Оборачиваем в raw-совместимую форму
    # {avg,unit,source}, т.к. потребители читают (day.get("hrv") or {}).get("avg");
    # голое число сломало бы .get. raw-hrv (Oura) приоритетна — fallback только
    # когда ключа нет. source='flat' помечает происхождение.
    if "hrv" not in raw and _row.get("hrv") is not None:
        raw["hrv"] = {"avg": _row["hrv"], "unit": "ms", "source": "flat"}

    # Остальные vitals — тот же footgun-класс (обзор 2026-07-02, follow-up #3):
    # flat-колонка невидима, если raw без ключа. Fallback в форме, которую ждут
    # потребители (проверено по gp_context/gp_agent/lifestyle/checkin). По данным
    # 0 flat-only записей — защита по построению. Имена flat-колонок ≠ raw-ключам.
    if "resting_heart_rate" not in raw and _row.get("resting_hr") is not None:
        raw["resting_heart_rate"] = {"value": _row["resting_hr"],
                                     "unit": "count/min", "source": "flat"}
    if "readiness_score" not in raw and _row.get("readiness") is not None:
        raw["readiness_score"] = _row["readiness"]   # потребитель ждёт голое число
    if "spo2" not in raw and _row.get("spo2_avg") is not None:
        raw["spo2"] = {"avg": _row["spo2_avg"], "unit": "%", "source": "flat"}

    apple_sleep = (raw.get("apple_health") or {}).get("sleep")
    if not raw.get("sleep") and isinstance(apple_sleep, dict):
        raw["sleep"] = dict(apple_sleep)
    if not raw.get("sleep") and _row.get("sleep_total") is not None:
        raw["sleep"] = {key: _row.get(col) for key, col in _SLEEP_COLUMNS.items()}
        # Audited 2026-11-08: get_day outputs are read models, never written to daily JSON/metrics.
        raw["sleep"]["contributors"] = {"efficiency": _row.get("sleep_efficiency")}
        apple = raw.get("apple_health") or {}
        raw["sleep"]["source"] = (
            "AppleHealth" if apple.get("sleep_total") == _row["sleep_total"] else "flat"
        )
    from hae_snapshot_policy import PROTECTED, restore_provisional, trusted_for_day
    raw.update(restore_provisional(raw))
    pending = sorted(
        key for key in PROTECTED
        if not trusted_for_day(raw.get("_hae_quality"), key, day_str, get_today())
    )
    if (raw.get("sleep") or {}).get("_source") == "AutoSleepDirect" and isinstance(raw.get("apple_health"), dict):
        raw["apple_health"] = {k:v for k,v in raw["apple_health"].items() if not k.startswith("sleep")}
    # Bounded selected-source evidence is available before reasoning, not only
    # appended after generation. Histories and arbitrary raw fields stay private.
    raw.pop("sleep_source_estimates", None)
    raw.pop("_sleep_estimates_unavailable", None)
    if (raw.get("sleep") or {}).get("_source") == "AutoSleepDirect":
        try:
            evidence = _autosleep_snapshot_from_raw(raw, day_str)
            if evidence:
                raw["sleep_source_estimates"] = evidence
        except (ValueError, TypeError) as exc:
            log.error("autosleep reasoning evidence unavailable type=%s", type(exc).__name__)
            raw["_sleep_estimates_unavailable"] = True
    raw.pop("autosleep_history", None)
    raw.pop("autosleep", None)
    raw.pop("_hae_unverified", None)
    raw.pop("_hae_receipts", None)
    if pending:
        raw["_hae_pending_fields"] = pending
    return raw


def get_window(end: date, days: int) -> list[dict]:
    rows = []
    for i in range(1, days + 1):
        d = end - timedelta(days=i)
        with _hdb.get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM daily_metrics WHERE date=?", (str(d),)
            ).fetchone()
        if row:
            rows.append(dict(row))
        else:
            rows.append({"date": str(d)})
    return rows


def get_stats(days: int = 30, end: date = None) -> dict:
    """Агрегированная статистика за период."""
    if end is None:
        end = get_today() - timedelta(days=1)
    start = end - timedelta(days=days)
    with _hdb.get_conn() as conn:
        row = conn.execute("""
            WITH observations AS (
                SELECT *,
                    json_extract(CASE WHEN json_valid(raw) THEN raw END, '$._hae_quality.sleep.state') AS sleep_coverage,
                    json_extract(CASE WHEN json_valid(raw) THEN raw END, '$._hae_quality.steps.state') AS steps_coverage
                FROM daily_metrics
                WHERE date BETWEEN ? AND ?
            )
            SELECT
                ROUND(AVG(sleep_total),2) as avg_sleep,
                ROUND(AVG(sleep_deep),2)  as avg_deep,
                ROUND(AVG(sleep_rem),2)   as avg_rem,
                ROUND(AVG(sleep_score),1) as avg_sleep_score,
                ROUND(AVG(hrv),1)         as avg_hrv,
                ROUND(MIN(hrv),1)         as min_hrv,
                ROUND(MAX(hrv),1)         as max_hrv,
                ROUND(AVG(resting_hr),1)  as avg_rhr,
                ROUND(AVG(readiness),1)   as avg_readiness,
                ROUND(AVG(CASE WHEN steps_coverage IS NULL OR steps_coverage = 'complete_day' THEN steps END))         as avg_steps,
                ROUND(AVG(spo2_avg),1)    as avg_spo2,
                ROUND(AVG(weight),1)      as avg_weight,
                ROUND(AVG(bp_systolic),1) as avg_bp_systolic,
                ROUND(AVG(bp_diastolic),1) as avg_bp_diastolic,
                COUNT(*)                  as n_days
            FROM observations
            WHERE sleep_total IS NOT NULL
              AND (sleep_coverage IS NULL OR sleep_coverage = 'complete_day')
        """, (str(start), str(end))).fetchone()
    # Пустое среднее — ключа НЕТ, а не None: читатели пишут `.get('avg_hrv', '—')`, а default
    # dict.get не ловит None-значение — в промпты агентов уезжало «None / None» (замер 24.09:
    # gp_context, wellally, checkin_agent, lifestyle_agents, handlers/meta). Скобочного доступа
    # к ключам нет ни у одного читателя (grep 24.09), поэтому чинится здесь, в точке генерации.
    return {k: v for k, v in dict(row).items() if v is not None} if row else {}


def get_metric_percentiles(baseline_days: int = 90) -> dict:
    """
    Возвращает перцентильный ранг вчерашних ключевых метрик
    относительно последних baseline_days дней.

    Результат:
        {metric: {value, percentile, p25, p75, mean, n}}
    percentile: 0-100, где 100 = лучшее значение (для stress_high_min инвертировано).
    Если данных < 14 дней — метрика пропускается.
    """
    from datetime import date as _date, timedelta as _td
    import statistics as _st

    METRICS = [
        "bp_systolic",
        "bp_diastolic",
        "resilience_daytime_pct",
        "resilience_sleep_pct",
        "resilience_stress_pct",
        "recovery_high_min",
        "stress_high_min",
        "hrv",
        "resting_hr",
        "readiness",
        "activity_score",
        "steps",
        "sleep_score",
        "sleep_rem",
        "sleep_deep",
        "sleep_efficiency",
    ]
    # Для этих метрик "больше = хуже", поэтому percentile инвертируем
    # resting_hr: высокая ЧСС покоя = признак стресса/воспаления
    INVERTED = {"stress_high_min", "resting_hr", "bp_systolic", "bp_diastolic"}

    today     = get_today()
    yesterday = today - _td(days=1)
    since     = today - _td(days=baseline_days + 1)

    with _hdb.get_conn() as conn:
        cols = ", ".join(METRICS)
        rows = conn.execute(
            f"SELECT date, {cols} FROM daily_metrics "
            f"WHERE date >= ? AND date <= ? ORDER BY date",
            (str(since), str(yesterday))
        ).fetchall()

    if not rows:
        return {}

    rows = [dict(r) for r in rows]
    yesterday_str = str(yesterday)

    # Вчерашние значения
    today_row = next((r for r in rows if r["date"] == yesterday_str), None)
    if today_row is None:
        return {}

    result = {}
    for m in METRICS:
        val = today_row.get(m)
        if val is None:
            continue
        try:
            val = float(val)
        except (TypeError, ValueError):
            continue

        # Исторические значения (включая вчера, для percentile rank)
        history = []
        for r in rows:
            v = r.get(m)
            if v is not None:
                try:
                    history.append(float(v))
                except (TypeError, ValueError):
                    pass

        if len(history) < 14:
            continue

        history_sorted = sorted(history)
        n = len(history_sorted)
        rank = sum(1 for x in history_sorted if x <= val) / n * 100

        if m in INVERTED:
            rank = 100 - rank  # инвертируем: низкий стресс = высокий percentile

        p25 = history_sorted[int(n * 0.25)]
        p75 = history_sorted[int(n * 0.75)]
        mean = _st.mean(history)

        result[m] = {
            "value":      round(val, 1),
            "percentile": round(rank, 1),
            "p25":        round(p25, 1),
            "p75":        round(p75, 1),
            "mean":       round(mean, 1),
            "n":          n,
        }

    return result


# Ключи дня Apple Health, которые доезжают до базы: в raw (APPLE_RAW_KEYS) или в
# raw["apple_health"] через fallback-биометрику (APPLE_BIO_INPUTS). Модульный уровень с 26.09 —
# второй читатель hae_checker.judge_payload судит «разобрано» по ним: ключ, который разборщик
# кладёт, но база не хранит, — такая же потеря, как неразобранный.
APPLE_RAW_KEYS = frozenset({
    "steps", "active_kcal", "total_kcal", "distance_km", "activity_score",
    "weight_kg", "vo2_max", "bp_systolic", "bp_diastolic",
    # максимум за день — только в raw, не колонкой: колонка вошла бы в семью сигналов
    # (сторож v8) и потребовала ре-объявления; тревоге нужен пик, поиску связей — нет
    "bp_systolic_max", "bp_diastolic_max",
    # Module 2 (2026-06-01)
    "exercise_min", "cycling_km", "walking_speed_avg",
    # RMSSD — отдельная мера, не hrv (SDNN); только raw (07.10)
    "hrv_rmssd_avg",
    "walking_step_length_avg", "walking_asymmetry_avg", "stand_min", "met_avg",
    # Эти поля импортёра сохраняются в raw. Отсутствие отдельных колонок
    # не должно приводить к потере полей; семья сигналов при этом не меняется.
    "heart_rate", "walking_hr", "daylight_min", "flights", "mindful_min", "basal_kcal",
    "walking_double_support_avg",
    "cardio_recovery_bpm", "six_min_walk_m", "stair_speed_up_ms", "stair_speed_down_ms",
    "body_fat_pct", "bmi",
})
# Колонки, которые Apple Health только ДОЛИВАЕТ (COALESCE): у них есть другой писатель —
# import_fitdays (CSV тех же весов, та же семантика «утро»). Решение владельца 26.09 (вопрос 5, А):
# кто первым записал день, тот и прав; два пути не спорят за одно значение.
APPLE_FILL_ONLY = frozenset({"body_fat_pct", "bmi"})
APPLE_BIO_INPUTS = frozenset({"hrv", "resting_heart_rate", "sleep", "spo2", "respiratory_rate"})
_APPLE_BP_KEYS = ("bp_systolic", "bp_diastolic", "bp_systolic_max", "bp_diastolic_max")


def _bp_owned_by_withings(conn) -> bool:
    """Есть хоть один замер Withings — дневное давление его (import_withings), не «Здоровья»."""
    try:
        return conn.execute("SELECT 1 FROM bp_readings LIMIT 1").fetchone() is not None
    except _sqlite3.OperationalError:            # таблицы ещё нет — Withings не было никогда
        return False


def _hae_snapshot_updates(raw, row, data, incoming, apple_bio):
    """Apply snapshot decisions inside the caller-owned SQLite transaction."""
    from copy import deepcopy
    from hae_snapshot_policy import ACTIVITY, PROTECTED, is_apple_sleep, merge_day, has_other_primary
    if not any(k in data or k in raw for k in ("_hae_export", "_hae_quality")):
        return {}
    view = deepcopy(raw)
    old_apple = view.get("apple_health") or {}
    if not view.get("sleep"):
        if isinstance(old_apple.get("sleep"), dict):
            view["sleep"] = deepcopy(old_apple["sleep"])
        elif old_apple.get("sleep_total") is not None:
            view["sleep"] = {key: row.get(col) for key, col in _SLEEP_COLUMNS.items()}
            view["sleep"].update(source="AppleHealth", _source="AppleHealth")
        elif row.get("sleep_total") is not None:
            view["_preserve_sleep"] = True
    preserve = []
    for key, col in ACTIVITY.items():
        if col and row.get(col) is not None:
            known_apple = (raw.get("_hae_quality") or {}).get(key, {}).get("source") == "AppleHealth"
            if not known_apple:
                preserve.append(key)
                view[key] = row[col]
    view["_preserve_activity"] = preserve
    decision = merge_day(view, data, row["date"])
    updates = {}
    for key in PROTECTED:
        if key not in data and key not in (data.get("_hae_quality") or {}):
            continue
        incoming.pop(key, None)
        if key == "sleep":
            if has_other_primary(view, key):
                for col in _SLEEP_COLUMNS.values():
                    apple_bio.pop(col, None)
                apple_bio.pop("sleep_source", None)
                apple_bio.pop("sleep", None)
                continue
            for col in _SLEEP_COLUMNS.values():
                apple_bio.pop(col, None)
            apple_bio.pop("sleep_source", None)
            apple_bio.pop("sleep", None)
            block = decision.get("sleep") or {}
            if is_apple_sleep(raw.get("sleep")):
                raw.pop("sleep", None)
            if block:
                apple_bio["sleep"] = deepcopy(block)
                apple_bio["sleep_source"] = block.get("source", "AppleHealth")
                apple_bio.update({col: block.get(k) for k, col in _SLEEP_COLUMNS.items() if block.get(k) is not None})
            if block:
                complete = decision.get("_hae_quality", {}).get(key, {}).get("state") == "complete_day"
                updates.update({
                    col: block.get(field) for field, col in _SLEEP_COLUMNS.items()
                    if complete or block.get(field) is not None
                })
        else:
            if has_other_primary(view, key):
                continue
            if key in decision:
                incoming[key] = decision[key]
                if col := ACTIVITY[key]:
                    updates[col] = decision[key]
    for key in ("_hae_quality", "_hae_unverified", "_hae_receipts"):
        if key in decision:
            raw[key] = decision[key]
    return updates


def upsert_metrics_from_json(day_str: str, data: dict, source: str = "Oura"):
    """W5K-B (2026-05-14): per-source ownership.

    Пишет в daily_metrics только колонки, принадлежащие `source`.
    None никогда не пишется. Чужие колонки не трогаются.

    source ownership:
      Oura → sleep_*, hrv, resting_hr, readiness*, spo2_avg, breathing_disturbance,
             stress_*, recovery_high_min, resilience_*
      AppleHealth → steps, active_kcal, total_kcal, distance_km, activity_score,
                    weight, vo2max, bp_systolic, bp_diastolic

    Раньше: INSERT ... ON CONFLICT DO UPDATE всех 35 колонок включая None.
    Это затирало Apple Health значения Oura None-ами. См. #171.
    """
    if source not in ("Oura", "AppleHealth"):
        raise ValueError(f"Unknown source: {source!r}. Expected 'Oura' or 'AppleHealth'.")

    sleep    = data.get("sleep") or {}
    hrv      = data.get("hrv") or {}
    rhr      = data.get("resting_heart_rate") or {}
    spo2     = data.get("spo2") or {}
    sleep_c  = sleep.get("contributors") or {}
    stress   = data.get("stress") or {}
    resil    = data.get("resilience") or {}
    resil_c  = resil.get("contributors") or {}

    def _min(secs):
        return round(secs / 60) if secs else None

    if source == "Oura":
        candidates = {
            "sleep_total":              sleep.get("totalSleep"),
            "sleep_deep":               sleep.get("deep"),
            "sleep_rem":                sleep.get("rem"),
            "sleep_score":              sleep.get("sleep_score"),
            "sleep_inbed":              sleep.get("inBed"),
            "sleep_awake":              sleep.get("awake"),
            "sleep_core":               sleep.get("core"),
            "sleep_start":              sleep.get("sleepStart"),
            "sleep_end":                sleep.get("sleepEnd"),
            "sleep_efficiency":         sleep_c.get("efficiency"),
            "hrv":                      hrv.get("avg") if isinstance(hrv, dict) else None,
            "resting_hr":               rhr.get("value") if isinstance(rhr, dict) else None,
            "readiness":                data.get("readiness_score"),
            "readiness_hrv_balance":    data.get("hrv_balance"),
            "readiness_body_temp":      data.get("body_temperature"),
            "readiness_recovery_idx":   data.get("recovery_index"),
            "temp_deviation":           data.get("temperature_deviation"),
            "temp_trend_deviation":     data.get("temperature_trend_deviation"),
            "spo2_avg":                 spo2.get("avg") if isinstance(spo2, dict) else None,
            "breathing_disturbance":    data.get("breathing_disturbance"),
            "stress_summary":           stress.get("day_summary"),
            "stress_high_min":          _min(stress.get("stress_high")),
            "recovery_high_min":        _min(stress.get("recovery_high")),
            "resilience_level":         resil.get("level"),
            "resilience_sleep_pct":     resil_c.get("sleep_recovery"),
            "resilience_daytime_pct":   resil_c.get("daytime_recovery"),
            "resilience_stress_pct":    resil_c.get("stress"),
            # Fitness берём из Oura; наличие поля в HAE CSV зависит от входного файла.
            "steps":                    data.get("steps"),
            "active_kcal":              data.get("active_kcal"),
            "total_kcal":               data.get("total_kcal"),
            "distance_km":              data.get("distance_km"),
            "activity_score":           data.get("activity_score"),
        }
    else:  # AppleHealth — owned columns + Module 2 extended metrics
        vo2 = data.get("vo2_max")
        vo2_value = vo2.get("value") if isinstance(vo2, dict) else vo2
        candidates = {
            # Owned: Apple-only (manual entry / external device)
            "weight":                   data.get("weight_kg") or data.get("weight"),
            "vo2max":                   vo2_value,
            "bp_systolic":              data.get("bp_systolic"),
            "bp_diastolic":             data.get("bp_diastolic"),
            # Module 2: activity & gait (2026-06-01)
            "exercise_min":             data.get("exercise_min"),
            "cycling_km":               data.get("cycling_km"),
            "walking_speed_avg":        data.get("walking_speed_avg"),
            "walking_step_length_avg":  data.get("walking_step_length_avg"),
            "walking_asymmetry_avg":    data.get("walking_asymmetry_avg"),
            "stand_min":                data.get("stand_min"),
            "met_avg":                  data.get("met_avg"),
            # 26.09 (решение владельца, вариант Б) — выносливость/подвижность
            "cardio_recovery_bpm":      data.get("cardio_recovery_bpm"),
            "six_min_walk_m":           data.get("six_min_walk_m"),
            "stair_speed_up_ms":        data.get("stair_speed_up_ms"),
            "stair_speed_down_ms":      data.get("stair_speed_down_ms"),
        }

    values = {k: v for k, v in candidates.items() if v is not None}

    # W5K #177: merge raw — Oura и AppleHealth владеют разными ключами
    # внутри nested JSON. Не overwrite, а merge с existing raw.
    OURA_RAW_KEYS = {
        "sleep", "hrv", "resting_heart_rate", "spo2", "stress", "resilience",
        "readiness_score", "hrv_balance", "body_temperature", "recovery_index",
        "breathing_disturbance", "activity",
    }
    owned = OURA_RAW_KEYS if source == "Oura" else APPLE_RAW_KEYS
    incoming = {k: data[k] for k in owned if k in data and data[k] is not None}

    # ── Variant B (2026-06-01): Apple Health как fallback для биометрики ─────
    # Когда Oura мертва, Apple Health может дать HRV, sleep, resting_hr.
    # Vitals доливаются через COALESCE; сон обновляет свои поля только без Oura-блока.
    # Данные сохраняются в raw["apple_health"] для маркировки источника в GP-промпте.
    apple_bio: dict = {}
    if source == "AppleHealth":
        hrv_d   = data.get("hrv")
        rhr_d   = data.get("resting_heart_rate")
        sleep_d = data.get("sleep")
        spo2_d  = data.get("spo2")
        resp_d  = data.get("respiratory_rate")

        if isinstance(hrv_d, dict) and hrv_d.get("avg"):
            apple_bio["hrv"]         = hrv_d["avg"]
        if isinstance(rhr_d, dict) and rhr_d.get("value"):
            apple_bio["resting_hr"]  = rhr_d["value"]
        if isinstance(sleep_d, dict):
            apple_bio.update({col: sleep_d[key] for key, col in _SLEEP_COLUMNS.items()
                              if sleep_d.get(key) is not None})
            if sleep_d.get("source"):
                apple_bio["sleep_source"] = sleep_d["source"]
        if isinstance(spo2_d, dict) and spo2_d.get("avg"):
            apple_bio["spo2_avg"]    = spo2_d["avg"]
        if isinstance(resp_d, dict) and resp_d.get("avg"):
            apple_bio["respiratory_rate"] = resp_d["avg"]
        if apple_bio.get("hrv") or apple_bio.get("sleep_total"):
            apple_bio["_source"] = "AppleHealth"  # маркер для GP-промпта

    # Ранний выход — ПОСЛЕ сбора apple_bio (BL-HAE-OWNER-1 (г), 27.09): день, где Apple Health
    # прислал только биометрику-fallback (скажем, одну частоту дыхания), раньше уходил сюда
    # с пустыми values/incoming и терялся молча.
    if not values and not incoming and not apple_bio:
        return

    with _hdb.get_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO daily_metrics(date) VALUES (?)", (day_str,))

        # Merge raw
        row = conn.execute("SELECT * FROM daily_metrics WHERE date=?", (day_str,)).fetchone()
        existing_raw = {}
        if row and row["raw"]:
            try:
                existing_raw = json.loads(row["raw"])
                if not isinstance(existing_raw, dict):
                    existing_raw = {}
            except json.JSONDecodeError:
                existing_raw = {}
        guarded_apple = source == "AppleHealth" or "_hae_export" in data or "_hae_quality" in data
        if not guarded_apple and isinstance(existing_raw.get("_hae_quality"), dict):
            from hae_snapshot_policy import PROTECTED
            for key in PROTECTED & data.keys():
                if data[key] is not None:
                    existing_raw["_hae_quality"].pop(key, None)
        snapshot_updates = (_hae_snapshot_updates(existing_raw, dict(row), data, incoming, apple_bio)
                            if guarded_apple else {})
        # Записываем Apple Health биометрику под отдельным ключом
        if apple_bio:
            existing_raw["apple_health"] = {**(existing_raw.get("apple_health") or {}), **apple_bio}
        # Давление: у кого подключён Withings, хозяин дневного давления — он (решение владельца
        # 06.10; пишет import_withings). «Здоровье» хранит удалённые в Withings замеры и подмешивало
        # их в среднее дня (живой случай, 06.10). Значения «Здоровья» не теряются — уходят свидетелем.
        if source == "AppleHealth" and _bp_owned_by_withings(conn):
            witness = {k: incoming.pop(k) for k in _APPLE_BP_KEYS if k in incoming}
            for k in ("bp_systolic", "bp_diastolic"):
                values.pop(k, None)
            if witness:
                existing_raw["apple_health_bp"] = witness
        existing_raw.update(incoming)
        values["raw"] = json.dumps(existing_raw, ensure_ascii=False)

        # Variant B fallback: Apple биометрика → flat-колонки через COALESCE.
        # COALESCE(col, ?) сохраняет Oura-значение если оно есть, иначе пишет Apple.
        # Guard: не перезаписываем Oura данные.
        if apple_bio and source == "AppleHealth":
            fallback_map = {
                "hrv":         apple_bio.get("hrv"),
                "resting_hr":  apple_bio.get("resting_hr"),
                "sleep_total": apple_bio.get("sleep_total"),
                "sleep_deep":  apple_bio.get("sleep_deep"),
                "sleep_score": apple_bio.get("sleep_score"),
                "spo2_avg":    apple_bio.get("spo2_avg"),
            }
            fb_values = {k: v for k, v in fallback_map.items() if v is not None}
        else:
            fb_values = {}
        if source == "AppleHealth":
            fb_values.update({k: data[k] for k in APPLE_FILL_ONLY if data.get(k) is not None})
        if fb_values:
            fb_clause = ", ".join(f"{k} = COALESCE({k}, ?)" for k in fb_values)
            conn.execute(
                f"UPDATE daily_metrics SET {fb_clause} WHERE date = ?",
                list(fb_values.values()) + [day_str]
            )

        # Apple may replace its own partial night, never an Oura sleep block.
        if source == "AppleHealth" and not existing_raw.get("sleep"):
            sleep_values = {col: apple_bio[col] for col in _SLEEP_COLUMNS.values()
                            if col in apple_bio}
            values.update(sleep_values)

        values.update(snapshot_updates)
        set_clause = ", ".join(f"{k} = ?" for k in values)
        params = list(values.values()) + [day_str]
        conn.execute(f"UPDATE daily_metrics SET {set_clause} WHERE date = ?", params)



def upsert_autosleep_session(payload, *, received_at, fallback_timezone):
    """Own the direct-source mutation and its audit in one SQLite transaction.

    AutoSleep replaces Apple-derived sleep only. Oura is an independent primary.
    AutoSleep estimates are retained as source metadata, never Apple sleep stages.
    """
    from autosleep_payload import parse_snapshot
    from hae_snapshot_policy import is_apple_sleep
    from datetime import datetime
    session = parse_snapshot(payload, received_at=received_at, fallback_timezone=fallback_timezone)
    if session is None:
        return dict(ok=True, status="no_sleep", canonical_updated=False)
    with _hdb.get_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO daily_metrics(date) VALUES (?)", (session.day,))
        row = conn.execute("SELECT * FROM daily_metrics WHERE date=?", (session.day,)).fetchone()
        raw = json.loads(row["raw"]) if row["raw"] else {}
        old = raw.get("autosleep") or {}
        primary = raw.get("sleep") or {}
        if primary and primary.get('_source') != 'AutoSleepDirect' and not is_apple_sleep(primary):
            raise ValueError('independent_primary_sleep_conflict')
        if not primary and row['sleep_total'] is not None:
            apple = raw.get('apple_health') or {}
            if apple.get('sleep_total') != row['sleep_total']:
                raise ValueError('independent_primary_sleep_conflict')
        status = dict(ok=True, day=session.day, snapshot_id=session.snapshot_id)
        if old.get('snapshot_id') == session.snapshot_id:
            return dict(status, canonical_updated=False, duplicate=True)
        if old and datetime.fromisoformat(old['captured_at']) >= datetime.fromisoformat(session.captured_at):
            raise ValueError('older_or_ambiguous_revision')
        if old:
            raw.setdefault('autosleep_history', []).append(old)
        raw['autosleep'] = session.to_dict()
        raw['autosleep']['source'] = 'AutoSleepDirect'
        raw['autosleep']['received_at'] = received_at.isoformat()
        # Keep the previous derived sleep witness for provenance when changing source.
        if primary and primary.get('_source') != 'AutoSleepDirect':
            raw.setdefault('autosleep_history', []).append({'previous_sleep':primary})
        raw['sleep'] = dict(totalSleep=session.hours, sleepStart=session.start,
                            sleepEnd=session.end, source='AutoSleep', _source='AutoSleepDirect',
                            deep=None, rem=None, core=None, awake=None, inBed=None)
        (raw.get('_hae_quality') or {}).pop('sleep', None)
        # Retire every source-specific stage/score: never combine Apple stages with AutoSleep totals.
        updates = {col:None for col in _SLEEP_COLUMNS.values()}
        updates.update(sleep_total=session.hours,sleep_start=session.start,sleep_end=session.end,
                       sleep_efficiency=None,raw=json.dumps(raw,ensure_ascii=False))
        conn.execute('UPDATE daily_metrics SET '+','.join(k+'=?' for k in updates)+' WHERE date=?',
                     list(updates.values())+[session.day])
        return dict(status, canonical_updated=True, duplicate=False)


def get_autosleep_report_snapshot(day_str: str) -> dict | None:
    """Read a coherent estimate snapshot only for the currently selected direct source.

    Return a bounded public read model; no historical snapshots or unrelated raw data.
    Storage/invalid-JSON failures propagate to the optional report boundary.
    """
    with _hdb.get_conn() as conn:
        row = conn.execute('SELECT raw FROM daily_metrics WHERE date=?',(day_str,)).fetchone()
    if not row or not row['raw']:
        return None
    return _autosleep_snapshot_from_raw(json.loads(row['raw']), day_str)


def _autosleep_snapshot_from_raw(raw, day_str):
    """One validation policy for the public snapshot query and daily read model."""
    if not isinstance(raw,dict):
        raise ValueError('invalid_autosleep_report_row')
    sleep = raw.get('sleep') or {}
    snapshot = raw.get('autosleep') or {}
    if not isinstance(sleep,dict) or not isinstance(snapshot,dict):
        raise ValueError('invalid_autosleep_report_row')
    if sleep.get('_source') != 'AutoSleepDirect':
        return None
    if (snapshot.get('day') != day_str or not snapshot.get('snapshot_id') or
        snapshot.get('hours') != sleep.get('totalSleep') or snapshot.get('start') != sleep.get('sleepStart') or
        snapshot.get('end') != sleep.get('sleepEnd')):
        raise ValueError('inconsistent_autosleep_report_snapshot')
    estimates = snapshot.get('estimates') or {}
    if not isinstance(estimates,dict):
        raise ValueError('invalid_autosleep_estimates')
    from autosleep_payload import ESTIMATE_FIELDS
    return dict(day=day_str,source='AutoSleepDirect',snapshot_id=snapshot['snapshot_id'],
                hours=snapshot['hours'],estimates={k:estimates[k] for k in
                ESTIMATE_FIELDS if k in estimates})


from dataclasses import dataclass as _dataclass


@_dataclass(frozen=True)
class AutoSleepSourceStatus:
    latest_day: str
    valid_days: int
    snapshot_valid: bool
    has_estimates: bool


def get_autosleep_source_status(conn, *, today: date) -> AutoSleepSourceStatus | None:
    """Read-only dashboard status from this tenant connection; no secret reads.

    An accepted selected direct source opts into AutoSleep presentation. A more
    recent explicit Oura primary retains the legacy Oura card. Apple fallback
    does not erase the fact of an existing direct integration. Future days are
    excluded. This is input availability, not clinical or delivery readiness.
    """
    columns = {row[1] for row in conn.execute('PRAGMA table_info(daily_metrics)')}
    if not {'date','raw','sleep_total','sleep_start','sleep_end'} <= columns:
        return None
    if not conn.execute("SELECT 1 FROM daily_metrics WHERE date<=? AND raw LIKE '%AutoSleepDirect%' LIMIT 1", (str(today),)).fetchone():
        return None
    from autosleep_payload import format_report_estimates
    latest_day = None
    latest_valid = False
    latest_estimates = False
    valid_days = 0
    for day, text, total, start, end in conn.execute(
            'SELECT date,raw,sleep_total,sleep_start,sleep_end FROM daily_metrics '
            'WHERE date<=? AND raw IS NOT NULL ORDER BY date DESC', (str(today),)):
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise ValueError('invalid_sleep_source_row')
        sleep = raw.get('sleep') or {}
        if str(sleep.get('source','')).casefold() == 'oura':
            break
        if sleep.get('_source') != 'AutoSleepDirect':
            continue
        is_latest = latest_day is None
        if is_latest:
            latest_day = day
        try:
            snapshot = _autosleep_snapshot_from_raw(raw, day)
            if not snapshot or (snapshot['hours'],sleep.get('sleepStart'),sleep.get('sleepEnd')) != (total,start,end):
                raise ValueError('inconsistent_flat_sleep_snapshot')
        except (ValueError, TypeError) as exc:
            log.error('autosleep dashboard snapshot invalid type=%s',type(exc).__name__)
            continue
        valid_days += 1
        if is_latest:
            latest_valid = True
            latest_estimates = bool(format_report_estimates(snapshot,day=day))
    if latest_day is None:
        return None
    return AutoSleepSourceStatus(latest_day,valid_days,latest_valid,latest_estimates)


def get_autosleep_analysis_basis(day: str, *, conn=None) -> dict | None:
    """One SQL snapshot of bounded AutoSleep history and dated previous-day HRV.

    No model access or writes. Days before the target form descriptive 7/30-day
    baselines, each estimate has its own denominator; no source mixing/thresholds.
    """
    target = date.fromisoformat(day)
    if conn is None:
        with _hdb.get_conn() as owned:
            return get_autosleep_analysis_basis(day,conn=owned)
    rows = conn.execute('SELECT date,raw,sleep_total,sleep_start,sleep_end,hrv,resting_hr '
                        'FROM daily_metrics WHERE date BETWEEN ? AND ? ORDER BY date',
                        (str(target-timedelta(days=30)),day)).fetchall()
    by_day={row[0]:row for row in rows}
    current=by_day.get(day)
    if current is None:
        return None
    raw=json.loads(current[1] or '{}')
    snapshot=_autosleep_snapshot_from_raw(raw,day)
    if snapshot is None:
        return None
    if (snapshot['hours'],raw['sleep'].get('sleepStart'),raw['sleep'].get('sleepEnd')) != tuple(current[2:5]):
        raise ValueError('inconsistent_analysis_sleep')
    import math
    def safe_estimates(item):
        for value in item['estimates'].values():
            if not isinstance(value,(int,float)) or isinstance(value,bool) or not math.isfinite(value) or value<0 or value>item['hours']+0.01:
                raise ValueError('invalid_analysis_estimate')
    safe_estimates(snapshot)
    history=[]
    for row in rows:
        if row[0]==day:
            continue
        try:
            hraw=json.loads(row[1] or '{}')
            h=_autosleep_snapshot_from_raw(hraw,row[0])
            if h is not None and (h['hours'],hraw['sleep'].get('sleepStart'),hraw['sleep'].get('sleepEnd'))==tuple(row[2:5]):
                safe_estimates(h)
                history.append(h)
        except (ValueError,TypeError) as exc:
            log.error('autosleep history unavailable type=%s',type(exc).__name__)
    from autosleep_payload import ESTIMATE_FIELDS
    baseline={}
    for window in (7,30):
        selected=[h for h in history if target-timedelta(days=window)<=date.fromisoformat(h['day'])<target]
        values={}
        for key in ('hours', *ESTIMATE_FIELDS):
            nums=[h.get('hours') if key=='hours' else h['estimates'].get(key) for h in selected]
            nums=[v for v in nums if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and v>=0]
            values[key]={'n':len(nums),'mean_hours':round(sum(nums)/len(nums),4) if nums else None}
        baseline[str(window)+'d']=values
    hrv_day = str(target - timedelta(days=1))
    prior = by_day.get(hrv_day)

    def hrv_observation(row):
        raw_day = json.loads(row[1] or '{}')
        hrv = raw_day.get('hrv')
        if hrv is None:
            hrv = (raw_day.get('apple_health') or {}).get('hrv')
            if hrv is not None:
                hrv = {'avg': hrv, 'unit': 'ms', 'source': 'AppleHealth'}
            elif row[5] is not None:
                hrv = {'avg': row[5], 'unit': 'ms', 'source': 'flat'}
        return bounded(hrv, 'avg')

    # Explicit allowlists: never expose arbitrary raw annotations to the model.
    def bounded(value, numeric):
        if not isinstance(value,dict):
            return None
        number=value.get(numeric)
        if not isinstance(number,(int,float)) or isinstance(number,bool) or not math.isfinite(number) or number<=0:
            return None
        expected_unit='ms' if numeric=='avg' else 'count/min'
        if value.get('unit') not in ({'ms'} if numeric=='avg' else {'count/min','bpm'}):
            return None
        allowed_sources={'Oura','AppleHealth','Apple Watch','flat'}
        return {numeric:number,'unit':expected_unit,
                'source':value.get('source') if value.get('source') in allowed_sources else 'other'}
    hrv = hrv_observation(prior) if prior is not None else None
    resting_hr = None
    if prior is not None:
        prior_raw = json.loads(prior[1] or '{}')
        resting_hr = prior_raw.get('resting_heart_rate')
        if resting_hr is None and prior[6] is not None:
            resting_hr = {'value': prior[6], 'unit': 'count/min', 'source': 'flat'}

    previous_hrv = []
    if hrv is not None and hrv['source'] not in {'flat', 'other'}:
        for row in rows:
            if row[0] >= hrv_day:
                break
            try:
                observation = hrv_observation(row)
            except (ValueError, TypeError) as exc:
                log.error('autosleep HRV history unavailable type=%s', type(exc).__name__)
                continue
            if observation and observation['source'] == hrv['source']:
                previous_hrv.append(observation['avg'])

    from hae_snapshot_policy import evidence_settings
    min_n = evidence_settings()['hrv_history_min_n']
    hrv_history = {'n': len(previous_hrv), 'min_n': min_n,
                   'sufficient': len(previous_hrv) >= min_n}
    if hrv_history['sufficient']:
        hrv_history.update(min_ms=min(previous_hrv), max_ms=max(previous_hrv))
    return dict(day=day, source='AutoSleepDirect', snapshot_id=snapshot['snapshot_id'],
                sleep_hours=snapshot['hours'], estimates=snapshot['estimates'],
                descriptive_baseline=baseline, hrv_day=hrv_day, hrv=hrv,
                personal_hrv_history=hrv_history, resting_hr=bounded(resting_hr, 'value'))


def build_context(target: date) -> dict:
    """
    Собирает компактный контекст (~2000 токенов) для генерации отчёта.
    """
    stats_7  = get_stats(7, target)
    stats_30 = get_stats(30, target)
    yesterday = get_day(str(target))
    checkins  = _hdb.get_recent_checkins(3)
    exps      = _hdb.get_active_experiments()

    return {
        "date": str(target),
        "yesterday": yesterday,
        "stats_7d":  stats_7,
        "stats_30d": stats_30,
        "recent_checkins": checkins,
        "active_experiments": exps,
    }


# ── Все показатели для врачей (BL-DATA-PARITY-1, решение владельца 24.09) ─────
# Единственный дом подписей колонок daily_metrics и единственный рендер «всё, что
# собрано». Список колонок берётся из самой таблицы (PRAGMA), не из литерала: новая
# колонка без подписи краснит tests/unit/test_all_metrics_block.py, а не пропадает
# молча, как пропадали 20 колонок до 24.09 (у каждого врача был свой ручной список).
METRIC_LABELS: dict[str, tuple[str, str]] = {
    "sleep_total": ("Сон всего", "ч"),
    "sleep_deep": ("Глубокий сон", "ч"),
    "sleep_rem": ("REM-сон", "ч"),
    "sleep_core": ("Лёгкий (core) сон", "ч"),
    "sleep_awake": ("Бодрствование ночью", "ч"),
    "sleep_inbed": ("Время в постели", "ч"),
    "sleep_efficiency": ("Эффективность сна", "%"),
    "sleep_score": ("Оценка сна Oura", "баллы"),
    "sleep_start": ("Отход ко сну", "время"),
    "sleep_end": ("Подъём", "время"),
    "hrv": ("ВСР ночью", "мс"),
    "resting_hr": ("Пульс покоя", "уд/мин"),
    "readiness": ("Готовность Oura", "баллы"),
    "readiness_hrv_balance": ("Готовность: баланс ВСР", "баллы"),
    "readiness_body_temp": ("Готовность: температура тела", "баллы"),
    "temp_deviation": ("Отклонение температуры ночью от личной нормы", "°C"),
    "temp_trend_deviation": ("Тренд отклонения температуры", "°C"),
    "readiness_recovery_idx": ("Готовность: индекс восстановления", "баллы"),
    "spo2_avg": ("SpO2 ночью", "%"),
    "breathing_disturbance": ("Индекс нарушений дыхания во сне", ""),
    "steps": ("Шаги", ""),
    "distance_km": ("Дистанция", "км"),
    "active_kcal": ("Активные ккал", "ккал"),
    "total_kcal": ("Все ккал за день", "ккал"),
    "activity_score": ("Оценка активности Oura", "баллы"),
    "exercise_min": ("Минуты упражнений", "мин"),
    "stand_min": ("Время стоя", "мин"),
    "met_avg": ("Средняя нагрузка", "MET"),
    "cycling_km": ("Велосипед", "км"),
    "walking_speed_avg": ("Скорость ходьбы", "км/ч"),
    "walking_step_length_avg": ("Длина шага", "см"),
    "walking_asymmetry_avg": ("Асимметрия ходьбы", "%"),
    "cardio_recovery_bpm": ("Восстановление пульса после нагрузки", "уд/мин"),
    "six_min_walk_m": ("Тест 6-минутной ходьбы", "м"),
    "stair_speed_up_ms": ("Скорость подъёма по лестнице", "м/с"),
    "stair_speed_down_ms": ("Скорость спуска по лестнице", "м/с"),
    "vo2max": ("VO2max", "мл/(кг·мин)"),
    "stress_high_min": ("Высокий стресс", "мин"),
    "recovery_high_min": ("Высокое восстановление", "мин"),
    "stress_summary": ("Итог дня по стрессу", ""),
    "resilience_level": ("Устойчивость к стрессу", ""),
    "resilience_sleep_pct": ("Устойчивость: вклад сна", "%"),
    "resilience_daytime_pct": ("Устойчивость: вклад дневного восстановления", "%"),
    "resilience_stress_pct": ("Устойчивость: вклад стресса", "%"),
    "weight": ("Вес", "кг"),
    "bmi": ("ИМТ", ""),
    "body_fat_pct": ("Жир", "%"),
    "skeletal_muscle_pct": ("Скелетные мышцы", "%"),
    "muscle_mass_kg": ("Мышечная масса", "кг"),
    "visceral_fat": ("Висцеральный жир", "уровень"),
    "body_water_pct": ("Вода в теле", "%"),
    "bone_mass_kg": ("Костная масса", "кг"),
    "protein_pct": ("Белок", "%"),
    "bmr_kcal": ("Базовый обмен", "ккал"),
    "bp_systolic": ("Давление верхнее", "мм рт. ст."),
    "bp_diastolic": ("Давление нижнее", "мм рт. ст."),
}
_NOT_METRICS = ("date", "raw")
_CLOCK_COLUMNS = ("sleep_start", "sleep_end")


def temp_missing_runs(has_temp_by_night: list[bool]) -> tuple[int, int]:
    """Чистая. Ночи СО СНОМ по возрастанию даты: True — градусы температуры пришли.
    Возвращает (текущая серия ночей без градусов в конце ряда, самая длинная серия до неё).
    Сторож (решение владельца 12.11): тревога, когда текущая серия длиннее всего, что бывало
    в окне, — граница из своего ряда, не литерал (замер 12.11: у владельца 4 таких ночи за год,
    самая длинная серия — 2)."""
    runs, cur = [], 0
    for has in has_temp_by_night:
        if has:
            if cur:
                runs.append(cur)
            cur = 0
        else:
            cur += 1
    return cur, max(runs, default=0)


def metric_columns(conn=None) -> list[str]:
    """Колонки daily_metrics, которые являются показателями (всё, кроме date и raw)."""
    def _cols(c):
        return [r[1] for r in c.execute("PRAGMA table_info(daily_metrics)")
                if r[1] not in _NOT_METRICS]
    if conn is not None:
        return _cols(conn)
    with _hdb.get_conn() as c:
        return _cols(c)


def _clock_minutes(v) -> int | None:
    """'2030-01-15T23:10:00+02:00' / '2030-01-15 23:10:00 +0200' → минуты от полудня.
    От полудня, а не от полуночи: отход ко сну 23:50 и 00:20 должны усредняться рядом."""
    import re
    m = re.search(r"[T ](\d{2}):(\d{2})", str(v))
    if not m:
        return None
    return (int(m.group(1)) * 60 + int(m.group(2)) - 720) % 1440


def _fmt_clock(m: float) -> str:
    m = (round(m) + 720) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def _fmt_num(v: float) -> str:
    if abs(v) >= 100:
        return f"{v:.0f}"
    s = f"{v:.1f}" if abs(v) >= 10 else f"{v:.2f}"
    return s.rstrip("0").rstrip(".")


def render_all_metrics(days: int = 30, end: date | None = None) -> str:
    """Блок «все собранные показатели» для любого врачебного контекста.

    Каждая колонка daily_metrics, по которой в окне есть хоть одно значение:
    последнее значение и дата, среднее за 7 дней и за всё окно, число дней с данными.
    Пустые колонки не печатаются — у каждого тенанта ровно то, что реально пришло.
    Пустая строка, если в окне нет ничего (вызывающий блок пропускает).
    """
    from collections import Counter
    if end is None:
        end = get_today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    week = str(end - timedelta(days=6))
    with _hdb.get_conn() as conn:
        cols = metric_columns(conn)
        rows = conn.execute(
            f"SELECT date, {', '.join(cols)} FROM daily_metrics "
            "WHERE date BETWEEN ? AND ? ORDER BY date", (str(start), str(end))
        ).fetchall()
    lines = []
    for i, col in enumerate(cols, start=1):
        pts = [(r[0], r[i]) for r in rows if r[i] is not None and r[i] != ""]
        label, unit = METRIC_LABELS.get(col, (col, ""))
        name = f"{label}, {unit}" if unit and col not in _CLOCK_COLUMNS else label
        if col in _CLOCK_COLUMNS:
            pts = [(d, _clock_minutes(v)) for d, v in pts]
            pts = [(d, m) for d, m in pts if m is not None]
            fmt = _fmt_clock
        elif pts and isinstance(pts[-1][1], str):
            common = Counter(v for _, v in pts).most_common(1)[0][0]
            d = pts[-1][0]
            lines.append(f"  {name}: {pts[-1][1]} ({d[8:10]}.{d[5:7]}) · чаще всего: {common}"
                         f" · дней {len(pts)}/{days}")
            continue
        else:
            pts = [(d, float(v)) for d, v in pts if isinstance(v, (int, float))]
            fmt = _fmt_num
        if not pts:
            continue
        d, last = pts[-1]
        w = [v for dd, v in pts if dd >= week]
        avg7 = f" · ср. 7д {fmt(sum(w) / len(w))}" if w else ""
        lines.append(f"  {name}: {fmt(last)} ({d[8:10]}.{d[5:7]}){avg7}"
                     f" · ср. {days}д {fmt(sum(v for _, v in pts) / len(pts))}"
                     f" · дней {len(pts)}/{days}")
    if not lines:
        return ""
    head = (f"ВСЕ СОБРАННЫЕ ПОКАЗАТЕЛИ ({start:%d.%m}–{end:%d.%m}, последнее · среднее · дней с"
            " данными). Справочно: комментируй только то, что важно для вопроса или заметно"
            " отклоняется от обычного для этого человека.")
    return head + "\n" + "\n".join(lines)


# Провенанс колонок: какой источник пишет колонку, которую пишет ТОЛЬКО он (системный факт
# импортёров, не клиническое число). Источник «есть», если за окно у него есть хоть одна строка.
# Читатель — пакет специалистов («Источники данных»). Ручное поле medical.devices
# может быть пустым при наличии измерений; наличие источника выводится из данных.
# Свежесть прибора: последний день старше N дней — источник замолчал (conit C1, TESTING_CONTRACTS).
# Дом числа здесь, рядом с провенансом источников: его читают ночной датчик (integrity_tests,
# DATA_FRESHNESS_DAYS) и главная дашборда (getting_started). Перенесено 02.10.2026 из
# integrity_tests, импорт которого исполняет весь монитор и поэтому недоступен читателям.
SOURCE_STALE_DAYS = 2

SOURCE_SIGNATURE: dict[str, tuple[str, ...]] = {
    "Oura": ("readiness", "sleep_score", "readiness_hrv_balance"),
    "Apple Health": ("exercise_min", "stand_min", "walking_speed_avg", "met_avg", "vo2max"),
    "весы (состав тела)": ("body_fat_pct", "muscle_mass_kg", "bmr_kcal"),
}


def data_sources(days: int = 30, end: date | None = None) -> list[str]:
    """Источники, от которых за окно реально пришли данные (по колонкам-подписям)."""
    if end is None:
        end = get_today()
    start = end - timedelta(days=days)
    with _hdb.get_conn() as conn:
        cols = set(metric_columns(conn))
        out = []
        for name, sig in SOURCE_SIGNATURE.items():
            present = [c for c in sig if c in cols]
            if not present:
                continue
            cond = " OR ".join(f"{c} IS NOT NULL" for c in present)
            n = conn.execute(f"SELECT COUNT(*) FROM daily_metrics WHERE date BETWEEN ? AND ? "
                             f"AND ({cond})", (str(start), str(end))).fetchone()[0]
            if n:
                out.append(name)
    return out


# health_db — В КОНЦЕ модуля (BL-TEST-COLLECT-ALONE-1, 2026-09-24): он ре-экспортирует функции
# этого модуля, и импорт наверху давал цикл, если модуль импортировали первым (28 из 29 доменных
# модулей). Имя _hdb нужно только внутри функций — к их вызову health_db уже загружен.
import health_db as _hdb  # noqa: E402
