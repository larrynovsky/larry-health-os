"""Pure coverage policy for HAE daily snapshots; no database, transport or model access.

Hourly/since-sync aggregates cannot be reconstructed by adding overlapping packets.
Only a declared calendar-range, daily aggregate may replace a canonical daily total.
Raw observations remain in the existing archive; this module classifies derived views.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import math
import re

ACTIVITY = {
    'steps': 'steps', 'active_kcal': 'active_kcal', 'total_kcal': 'total_kcal',
    'distance_km': 'distance_km', 'exercise_min': 'exercise_min',
    'cycling_km': 'cycling_km', 'stand_min': 'stand_min', 'flights': None,
    'daylight_min': None, 'mindful_min': None, 'basal_kcal': None,
}
PROTECTED = frozenset(ACTIVITY) | {'sleep'}
INPUT_METRICS = {
    'step_count': ('steps', 'count'), 'active_energy': ('active_kcal', 'kcal'),
    'basal_energy_burned': ('basal_kcal', 'kcal'),
    'walking_running_distance': ('distance_km', 'km'),
    'apple_exercise_time': ('exercise_min', 'min'),
    'cycling_distance': ('cycling_km', 'km'), 'apple_stand_time': ('stand_min', 'min'),
    'flights_climbed': ('flights', 'count'), 'time_in_daylight': ('daylight_min', 'min'),
    'mindful_minutes': ('mindful_min', 'min'), 'sleep_analysis': ('sleep', 'hr'),
}
_FULL_PERIODS = {'default', 'today', 'yesterday', 'previous7days'}


def _token(value):
    return re.sub('[^a-z0-9]', '', str(value or '').casefold())


def normalise_period(value):
    token = _token(value)
    return token if token in _FULL_PERIODS | {'sincelastsync'} else 'unknown'


def normalise_aggregation(value):
    return 'day' if _token(value) in {'day', 'days', 'daily'} else 'not_daily'


@dataclass(frozen=True)
class ExportContext:
    period: str
    aggregation: str
    received_at: str
    reference_day: date
    packet_id: str


def describe_day(day: str, summary: dict, shapes: dict, context: ExportContext,
                 first_day: str) -> dict:
    """Return validated per-metric coverage, never infer fullness from a large value."""
    period, aggregation = _token(context.period), _token(context.aggregation)
    daily = aggregation in {'day', 'days', 'daily'}
    declared = period in _FULL_PERIODS
    target = date.fromisoformat(day)
    start = context.reference_day - timedelta(days=7 if period == 'previous7days' else 1)
    if period == 'today':
        start = context.reference_day
    end = context.reference_day - timedelta(days=1) if period in {"yesterday", "previous7days"} else context.reference_day
    result = {}
    for key in PROTECTED & summary.keys():
        shape = shapes.get(key) or {}
        single_day = shape.get('count') == 1 and shape.get('midnight') is True and shape.get('unit_ok') is True
        value = summary[key]
        numeric = value.get('totalSleep') if key == 'sleep' and isinstance(value, dict) else value
        valid = isinstance(numeric, (int, float)) and not isinstance(numeric, bool) and math.isfinite(numeric) and numeric >= 0
        state, reason = 'partial', 'range_or_aggregation_not_full'
        if not single_day or not valid:
            reason = 'ambiguous_daily_shape_or_units'
        elif declared and daily and start <= target <= end:
            if key == 'sleep':
                # First query day may clip a night beginning before midnight.
                if target > start and period != 'today':
                    state, reason = 'complete_day', 'calendar_range_daily'
                else:
                    reason = 'night_may_cross_query_start'
            else:
                state = 'complete_day' if target < context.reference_day else 'day_to_date'
                reason = 'calendar_range_daily'
        result[key] = {'state': state, 'reason': reason, 'received_at': context.received_at,
                       'packet_id': context.packet_id, 'period': period,
                       'aggregation': aggregation, 'source': 'AppleHealth'}
    return result


def is_apple_sleep(block):
    if not isinstance(block, dict):
        return False
    if block.get('_source') == 'AutoSleepDirect':
        return False
    source = _token(block.get('source'))
    return (block.get('_source') == 'AppleHealth' or 'applewatch' in source or
            'autosleep' in source or source in {'applehealth', 'applehealthkit'})


def has_other_primary(existing, key):
    block = existing.get('sleep')
    other_sleep = isinstance(block, dict) and bool(block) and not is_apple_sleep(block)
    if key == 'sleep':
        return other_sleep or existing.get('_preserve_sleep') is True
    # AutoSleepDirect owns sleep only; it cannot freeze Apple activity snapshots.
    # Keep the legacy independent-provider guard for other sleep integrations.
    independent_activity = other_sleep and block.get('_source') != 'AutoSleepDirect'
    return key in existing.get('_preserve_activity', ()) or (
        (existing.get('source') == 'Oura' or independent_activity) and key in existing)


def _valid_coverage(meta):
    if not isinstance(meta, dict) or meta.get('state') not in {'complete_day', 'day_to_date'}:
        return False
    try:
        stamp = datetime.fromisoformat(meta['received_at'])
        return (stamp.utcoffset() is not None and
                bool(re.fullmatch('[a-f0-9]{64}', meta['packet_id'])) and
                meta.get('source') == 'AppleHealth' and
                meta.get('period') in _FULL_PERIODS and meta.get('aggregation') == 'day')
    except (KeyError, TypeError, ValueError):
        return False


def merge_day(existing: dict, incoming: dict, day: str) -> dict:
    """Merge only protected quantities + quality metadata; inputs are never mutated.

    No metadata is legacy compatibility for explicit domain callers. Real parsers always
    attach metadata. Once a day is guarded, unmarked imports cannot bypass its guard.
    """
    out = {k: deepcopy(existing[k]) for k in PROTECTED if k in existing}
    quality = deepcopy(existing.get('_hae_quality') or {})
    pending = deepcopy(existing.get('_hae_unverified') or {})
    receipts = deepcopy(existing.get('_hae_receipts') or {})
    meta = incoming.get('_hae_export')
    if meta is None and '_hae_quality' in incoming:
        meta = incoming['_hae_quality']  # replay of our canonical JSON archive, not HTTP input
    guarded = isinstance(meta, dict) or bool(quality)
    if not guarded:
        out.update({k: deepcopy(incoming[k]) for k in PROTECTED if k in incoming and incoming[k] is not None})
        return out
    for key in PROTECTED & incoming.keys():
        if has_other_primary(existing, key):
            continue
        current = quality.get(key) or {}
        candidate = (meta or {}).get(key) or {'state': 'partial', 'reason': 'coverage_unknown'}
        numeric = incoming[key].get('totalSleep') if key == 'sleep' and isinstance(incoming[key], dict) else incoming[key]
        value_ok = isinstance(numeric, (int, float)) and not isinstance(numeric, bool) and math.isfinite(numeric) and numeric >= 0
        good = _valid_coverage(candidate) and value_ok
        if not value_ok:
            candidate = {'state': 'partial', 'reason': 'invalid_value'}
        current_good = _valid_coverage(current)
        receipt = str(candidate.get('packet_id', '')) + ':' + str(candidate.get('period', '')) + ':' + str(candidate.get('aggregation', '')) + ':' + key
        if good and (receipt in receipts or (current_good and datetime.fromisoformat(candidate['received_at']) < datetime.fromisoformat(current['received_at']))):
            continue
        if good:
            out[key] = deepcopy(incoming[key])
            quality[key] = deepcopy(candidate)
            receipts[receipt] = candidate['received_at']
        elif not current_good:
            if key in out:
                pending.setdefault(key, {})['previous'] = deepcopy(out[key])
            pending.setdefault(key, {})['latest'] = deepcopy(incoming[key])
            out.pop(key, None)
            quality[key] = deepcopy(candidate)
    out['_hae_quality'] = quality
    out['_hae_unverified'] = pending
    out['_hae_receipts'] = receipts
    return out


def trusted_for_day(quality, key, day, reference_day):
    meta = (quality or {}).get(key)
    if meta is None:
        return True  # non-HAE/legacy observations are outside this transition
    return _valid_coverage(meta) and (meta['state'] == 'complete_day' or day == str(reference_day))


def report_quality_notice(sleep_day: dict, activity_day: dict) -> str:
    """User-visible availability, independent of model interpretation."""
    labels = []
    if 'sleep' in sleep_day.get('_hae_pending_fields', ()):
        labels.append('сон за последнюю ночь')
    if 'steps' in activity_day.get('_hae_pending_fields', ()):
        labels.append('шаги за вчера')
    if not labels:
        return ''
    return ('ℹ️ ' + ', '.join(labels).capitalize() +
            ': получен неполный экспорт Health Auto Export. Итог пока не подтверждён; '
            'по этим данным нельзя оценивать недосып или низкую активность. '
            'Нужна полная выгрузка за календарные дни.')
