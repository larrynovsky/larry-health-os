"""Pure validation of source-labelled AutoSleep Shortcuts snapshots, not sleep stages."""
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import hashlib
import json
import math
import re


ESTIMATE_FIELDS = {
    'autosleep_deep_hours': ('Deep', 'Глубокий'),
    'autosleep_quality_hours': ('Quality', 'Качеств.'),
    'autosleep_rem_hours': ('rem_hours', 'REM', 'БДГ'),
}

@dataclass(frozen=True)
class AutoSleepSession:
    day: str
    start: str
    end: str
    hours: float
    captured_at: str
    timezone: str
    estimates: dict
    snapshot_id: str

    def to_dict(self):
        return asdict(self)


def _number(value):
    if isinstance(value, bool):
        raise ValueError('invalid_number')
    try:
        result = float(str(value).replace(',', '.').strip())
    except (ValueError, TypeError):
        raise ValueError('invalid_number') from None
    if not math.isfinite(result) or result < 0:
        raise ValueError('invalid_number')
    return result


def _field(data, *names):
    found = [data[k] for k in names if k in data]
    if len(found) != 1:
        raise ValueError('missing_or_ambiguous_field')
    return found[0]


def _date(value, zone, *, capture=False):
    if not isinstance(value, str):
        raise ValueError('invalid_date')
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.utcoffset() is None:
            raise ValueError('timezone_required')
    except ValueError:
        # Actual Russian Shortcuts output uses localized weekday + numeric date + AM/PM.
        match = re.fullmatch(r'[^,]+,\s*(\d{2}\.\d{2}\.\d{2,4}),\s*(\d{1,2}:\d{2})\s*(AM|PM)', value)
        if not match:
            raise ValueError('invalid_date_or_timezone') from None
        day, clock, period = match.groups()
        hour, minute = map(int, clock.split(':'))
        if not 1 <= hour <= 12 or not 0 <= minute < 60:
            raise ValueError('invalid_time')
        parts = list(map(int, day.split('.')))
        if parts[2] < 100:
            parts[2] += 2000
        result = datetime(parts[2], parts[1], parts[0], hour % 12 + (12 if period == 'PM' else 0), minute, tzinfo=zone)
        # Reject ambiguous/nonexistent local wall times; no guessed DST fold.
        if result.replace(fold=0).utcoffset() != result.replace(fold=1).utcoffset():
            raise ValueError('ambiguous_local_time')
        if result.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != result.replace(tzinfo=None):
            raise ValueError('nonexistent_local_time')
        return result
    if capture:
        return result
    if result.utcoffset() != result.astimezone(zone).utcoffset():
        raise ValueError('timezone_mismatch')
    return result.astimezone(zone)


def parse_snapshot(payload: dict, *, received_at: datetime, fallback_timezone: str | None = None) -> AutoSleepSession | None:
    """Validate locale numbers, actual session date, freshness and optional estimates.

    Engineering tolerances: 5 min phone-clock skew, 2 day upload freshness (HAE parity),
    0.01 h rounding per two-decimal Shortcuts output. No clinical thresholds.
    """
    if not isinstance(payload, dict) or payload.get('schema') != 'larry.autosleep.v1':
        raise ValueError('unsupported_schema')
    zone_name = payload.get('timezone')
    if zone_name is None or zone_name == '':
        zone_name = fallback_timezone
    if not isinstance(zone_name, str):
        raise ValueError('invalid_sleep_timezone')
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError('invalid_sleep_timezone') from None

    if received_at.utcoffset() is None:
        raise ValueError('server_clock_timezone_required')
    # Capture can happen after travelling. Its offset identifies an instant, while
    # the sleep zone controls both session boundaries and the local wake-up date.
    captured = _date(payload.get('captured_at'), zone, capture=True).astimezone(timezone.utc)
    received = received_at.astimezone(timezone.utc)
    if captured > received + timedelta(minutes=5) or received - captured > timedelta(days=2):
        raise ValueError('future_or_stale_snapshot')

    data = payload.get('time_asleep')
    if data is None or data == {}:
        return None
    if not isinstance(data, dict):
        raise ValueError('time_asleep_dictionary_required')
    hours = _number(_field(data, 'Sleep', 'Сон'))
    if hours == 0:
        return None
    start = _date(_field(data, 'Start', 'Начать'), zone)
    end = _date(_field(data, 'Until', 'До'), zone)
    end_instant = end.astimezone(timezone.utc)
    elapsed = (end_instant - start.astimezone(timezone.utc)).total_seconds() / 3600
    if not 0 < elapsed <= 24 or hours > elapsed + 0.01:
        raise ValueError('inconsistent_session_duration')
    if end_instant > captured or received - end_instant > timedelta(days=2):
        raise ValueError('future_or_stale_snapshot')
    estimates = {}
    rings = payload.get('sleep_rings')
    if rings is not None:
        if not isinstance(rings, dict):
            raise ValueError('sleep_rings_dictionary_required')
        if abs(_number(_field(rings, 'Sleep', 'Сон')) - hours) > 0.011:
            raise ValueError('different_sleep_snapshots')
        for key, names in ESTIMATE_FIELDS.items():
            if any(k in rings for k in names):
                value = _number(_field(rings, *names))
                if value > hours + 0.01:
                    raise ValueError('inconsistent_estimate')
                estimates[key] = value
    canonical = dict(day=str(end.date()),start=start.isoformat(),end=end.isoformat(),hours=hours,
                     timezone=zone.key,estimates=estimates)
    snapshot_id = hashlib.sha256(json.dumps(canonical,sort_keys=True).encode()).hexdigest()
    return AutoSleepSession(**canonical,captured_at=captured.isoformat(),snapshot_id=snapshot_id)


def format_report_estimates(snapshot: dict | None, *, day: str) -> str:
    """Render source-labelled app estimates, without clinical interpretation or I/O."""
    from decimal import Decimal, ROUND_HALF_UP
    if not snapshot or snapshot.get('source') != 'AutoSleepDirect' or snapshot.get('day') != day:
        return ''
    total = snapshot.get('hours')
    if not isinstance(total, (int,float)) or isinstance(total,bool) or not math.isfinite(total) or total <= 0:
        return ''
    parts = []
    estimates = snapshot.get('estimates') or {}
    if not isinstance(estimates,dict):
        return ''
    labels = {
        'autosleep_deep_hours': 'глубокий сон',
        'autosleep_quality_hours': 'качественный сон',
        'autosleep_rem_hours': 'REM (Sleep Stages через AutoSleep)',
    }
    for key, label in labels.items():
        value = estimates.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        if not math.isfinite(value) or not 0 <= value <= total + 0.01:
            continue
        minutes = int((Decimal(str(value)) * 60).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
        if value > 0 and minutes == 0:
            duration = '<1 мин'
        elif minutes >= 60:
            duration = f'{minutes // 60} ч {minutes % 60:02d} мин'
        else:
            duration = f'{minutes} мин'
        parts.append(f"{label} — {'≈' if minutes else ''}{duration}")
    if not parts:
        return ''
    rem_is_present = any(part.startswith(labels['autosleep_rem_hours']) for part in parts)
    suffix = ('. REM — оценка Apple Sleep Stages, переданная через AutoSleep.' if rem_is_present else
              '. Это собственные оценки приложения, не стадии Apple Watch.')
    return 'Оценки AutoSleep: ' + '; '.join(parts) + suffix
