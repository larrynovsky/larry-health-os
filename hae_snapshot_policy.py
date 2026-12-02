"""Pure coverage policy for HAE daily snapshots; no database, transport or model access.

Hourly/since-sync aggregates cannot be reconstructed by adding overlapping packets.
A declared calendar-range daily aggregate wins over provisional observations.
Raw observations remain in the existing archive; this module classifies derived views.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
import math
from pathlib import Path
import re

_SETTINGS = Path(__file__).resolve().parent / 'methodology' / 'sleep_evidence.yaml'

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


@lru_cache(maxsize=1)
def evidence_settings() -> dict:
    """Owner-approved evidence bounds (S2/S3, 02.12); the only file this module reads."""
    import yaml
    data = yaml.safe_load(_SETTINGS.read_text(encoding='utf-8')) or {}
    session = data.get('complete_sleep_session') or {}
    bounds = {k: float(session[k]) for k in
              ('coverage_tolerance_hours', 'min_in_bed_hours', 'max_in_bed_hours')}
    min_n = int(data['hrv_history_min_n'])
    if (not all(math.isfinite(v) and v >= 0 for v in bounds.values())
            or bounds['min_in_bed_hours'] >= bounds['max_in_bed_hours'] or min_n < 1):
        raise ValueError('sleep_evidence.yaml: invalid bounds')
    return {'complete_sleep_session': bounds, 'hrv_history_min_n': min_n}


def _hae_time(value):
    return datetime.strptime(str(value), '%Y-%m-%d %H:%M:%S %z')


def complete_sleep_session(value, received_at) -> bool:
    """A whole night, not a fragment: asleep + awake covers the in-bed window.

    Since Last Sync packets carry later fragments of the same night with the same
    in-bed window; their asleep + awake falls short of in-bed. Naps are shorter than
    the minimum in-bed window and never complete a night.
    """
    if not isinstance(value, dict):
        return False
    bounds = evidence_settings()['complete_sleep_session']
    try:
        in_bed, asleep, awake = (float(value[k]) for k in ('inBed', 'totalSleep', 'awake'))
        start, end = _hae_time(value['inBedStart']), _hae_time(value['inBedEnd'])
        received = datetime.fromisoformat(received_at)
        if received.utcoffset() is None:
            return False
    except (KeyError, TypeError, ValueError):
        return False
    if not all(math.isfinite(v) and v >= 0 for v in (in_bed, asleep, awake)):
        return False
    tolerance = bounds['coverage_tolerance_hours']
    window = (end - start).total_seconds() / 3600
    return (bounds['min_in_bed_hours'] <= in_bed <= bounds['max_in_bed_hours']
            and abs(window - in_bed) <= tolerance
            and abs(asleep + awake - in_bed) <= tolerance
            and end <= received)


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
        single_day = (shape.get('count') == 1 and shape.get('midnight') is True
                      and shape.get('unit_ok') is True)
        value = summary[key]
        numeric = value.get('totalSleep') if key == 'sleep' and isinstance(value, dict) else value
        valid = isinstance(numeric, (int, float)) and not isinstance(numeric, bool) and math.isfinite(numeric) and numeric >= 0
        state, reason = 'partial', 'range_or_aggregation_not_full'
        if not valid or shape.get('unit_ok') is False:
            reason = 'invalid_units_or_value'
        elif not single_day:
            reason = 'ambiguous_daily_shape'
        elif key == 'sleep' and complete_sleep_session(value, context.received_at):
            state, reason = 'complete_day', 'complete_sleep_session'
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
        session = meta.get('state') == 'complete_day' and meta.get('reason') == 'complete_sleep_session'
        return (stamp.utcoffset() is not None and
                bool(re.fullmatch('[a-f0-9]{64}', meta['packet_id'])) and
                meta.get('source') == 'AppleHealth' and
                (session or (meta.get('period') in _FULL_PERIODS and meta.get('aggregation') == 'day')))
    except (KeyError, TypeError, ValueError):
        return False


def _received(meta):
    try:
        stamp = datetime.fromisoformat(meta.get('received_at', ''))
        return stamp if stamp.utcoffset() is not None else None
    except (TypeError, ValueError):
        return None


def _valid_value(key, value):
    if key == 'sleep':
        value = value.get('totalSleep') if isinstance(value, dict) else None
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


def restore_provisional(day: dict) -> dict:
    """Recover previously hidden Apple observations on read or on the next import."""
    values = {}
    for key, observations in (day.get('_hae_unverified') or {}).items():
        if key not in PROTECTED or key in day or not isinstance(observations, dict):
            continue
        meta = (day.get('_hae_quality') or {}).get(key) or {}
        if meta.get('state') != 'partial' or has_other_primary(day, key):
            continue
        for name in ('previous', 'latest'):
            if name == 'latest' and meta.get('reason') in {'invalid_value', 'invalid_units_or_value'}:
                continue
            if _valid_value(key, observations.get(name)):
                values[key] = deepcopy(observations[name])
                break
    return values


def merge_day(existing: dict, incoming: dict, day: str) -> dict:
    """Keep the best snapshot for each quantity without summing overlapping packets.

    Complete snapshots take precedence. Before one arrives, keep the newest valid
    observation, tagged provisional. Unmarked domain writes retain compatibility
    until a day has coverage metadata.
    """
    out = restore_provisional(existing)
    out.update({k: deepcopy(existing[k]) for k in PROTECTED if k in existing})
    quality = deepcopy(existing.get('_hae_quality') or {})
    pending = deepcopy(existing.get('_hae_unverified') or {})
    receipts = deepcopy(existing.get('_hae_receipts') or {})
    meta = incoming.get('_hae_export')
    if meta is None and '_hae_quality' in incoming:
        meta = incoming['_hae_quality']  # canonical archive replay, not HTTP input
    if not isinstance(meta, dict) and not quality:
        out.update({k: deepcopy(incoming[k]) for k in PROTECTED if incoming.get(k) is not None})
        return out

    for key in PROTECTED & incoming.keys():
        if has_other_primary(existing, key):
            continue
        current = quality.get(key) or {}
        candidate = (meta or {}).get(key) or {'state': 'partial', 'reason': 'coverage_unknown'}
        value = incoming[key]
        if not _valid_value(key, value) or candidate.get('reason') == 'invalid_units_or_value':
            continue
        good = _valid_coverage(candidate)
        current_good = _valid_coverage(current) and key in out
        current_complete = current_good and current['state'] == 'complete_day'
        candidate_complete = good and candidate['state'] == 'complete_day'
        if current_complete and not candidate_complete:
            continue
        if current_good and not good:
            continue

        stamp, previous_stamp = _received(candidate), _received(current)
        if not candidate_complete or current_complete:
            if previous_stamp is not None and (stamp is None or stamp < previous_stamp):
                continue

        receipt = None
        if stamp is not None and re.fullmatch('[a-f0-9]{64}', str(candidate.get('packet_id', ''))):
            receipt = ':'.join(str(candidate.get(name, '')) for name in ('packet_id', 'period', 'aggregation'))
            receipt = f'{receipt}:{key}'
            if receipt in receipts:
                continue
        if not good and key == 'sleep' and isinstance(out.get(key), dict):
            # Keep a coherent prior observation if the fragment lacks stages.
            # Combining totals and stages from different windows would misstate the night.
            stage_keys = ('deep', 'rem', 'core', 'awake')
            old_has_more = any(out[key].get(k) is not None and value.get(k) is None for k in stage_keys)
            if old_has_more:
                continue
        if not good:
            candidate = {**candidate, 'state': 'partial', 'source': 'AppleHealth'}
            unverified = pending.setdefault(key, {})
            if key in out:
                unverified['previous'] = deepcopy(out[key])
            unverified['latest'] = deepcopy(value)
        if receipt is not None:
            receipts[receipt] = candidate['received_at']
        out[key] = deepcopy(value)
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
            'доступные значения предварительные. '
            'По ним нельзя оценивать недосып или низкую активность.')
