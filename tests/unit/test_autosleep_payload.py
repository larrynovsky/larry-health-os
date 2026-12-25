from datetime import datetime
import pytest
from autosleep_payload import parse_snapshot

NOW=datetime.fromisoformat('2026-02-12T11:00:00+03:00')
def payload():
 return dict(schema='larry.autosleep.v1',timezone='Europe/Moscow',captured_at='2026-02-12T10:30:00+03:00',time_asleep={'Сон':'7,25','Начать':'Чт, 12.02.26, 12:30 AM','До':'Чт, 12.02.26, 08:30 AM'},sleep_rings={'Сон':'7,25','Глубокий':'2,10','Качеств.':'6,50'})
def test_localized_snapshot():
 s=parse_snapshot(payload(),received_at=NOW,fallback_timezone='Europe/Moscow')
 assert s.day=='2026-02-12' and s.hours==7.25
 assert s.start=='2026-02-12T00:30:00+03:00'
 assert s.estimates=={'autosleep_deep_hours':2.1,'autosleep_quality_hours':6.5}
 assert 'rem' not in s.to_dict()
@pytest.mark.parametrize('value',['NaN','Infinity','-1','99',True,None])
def test_bad_duration(value):
 p=payload();p['time_asleep']['Сон']=value
 with pytest.raises(ValueError):parse_snapshot(p,received_at=NOW,fallback_timezone='Europe/Moscow')
@pytest.mark.parametrize('key,value',[('captured_at','2026-02-15T10:30:00+03:00'),('captured_at','2026-02-08T10:30:00+03:00'),('captured_at','2026-02-12T07:00:00+03:00')])
def test_invalid_capture_time(key,value):
 p=payload();p[key]=value
 with pytest.raises(ValueError):parse_snapshot(p,received_at=NOW,fallback_timezone='Europe/Moscow')
def test_mixed_snapshots_rejected():
 p=payload();p['sleep_rings']['Сон']='6,0'
 with pytest.raises(ValueError):parse_snapshot(p,received_at=NOW,fallback_timezone='Europe/Moscow')
def test_semantic_duplicate_has_same_id():
 p=payload();s=parse_snapshot(p,received_at=NOW,fallback_timezone='Europe/Moscow')
 p['captured_at']='2026-02-12T10:40:00+03:00'
 assert parse_snapshot(p,received_at=NOW,fallback_timezone='Europe/Moscow').snapshot_id==s.snapshot_id


def test_time_zone_uses_local_wake_day_even_after_travel():
    sample = dict(
        schema="larry.autosleep.v1", timezone="Africa/Casablanca",
        captured_at="2026-02-12T08:30:00+02:00",
        time_asleep={
            "Start": "2026-02-11T18:55:00+01:00",
            "Until": "2026-02-11T23:25:00+01:00",
            "Sleep": "4.25",
        },
    )
    received = datetime.fromisoformat("2026-02-12T07:00:00+00:00")
    session = parse_snapshot(sample, received_at=received, fallback_timezone="Pacific/Auckland")
    assert session.day == "2026-02-11"
    assert session.timezone == "Africa/Casablanca"
    assert session.end == "2026-02-11T23:25:00+01:00"
    sample["time_asleep"]["Until"] = "2026-02-12T00:25:00+02:00"
    with pytest.raises(ValueError, match="timezone_mismatch"):
        parse_snapshot(sample, received_at=received, fallback_timezone="Pacific/Auckland")


def test_invalid_declared_zone_cannot_fall_back():
    sample = payload()
    sample["timezone"] = "Not/A_Zone"
    with pytest.raises(ValueError, match="invalid_sleep_timezone"):
        parse_snapshot(sample, received_at=NOW, fallback_timezone="Europe/Moscow")


@pytest.mark.parametrize("session", [None, {}, {"Сон": "0,0"}])
def test_no_sleep_acknowledgment_has_no_night(session):
    sample = payload()
    sample["time_asleep"] = session
    sample.pop("sleep_rings")
    assert parse_snapshot(sample, received_at=NOW) is None


@pytest.mark.parametrize("field,value", [("REM", "1,25"), ("rem_hours", "0")])
def test_explicit_rem_is_converted_without_inference(field, value):
    from autosleep_payload import format_report_estimates

    sample = payload()
    sample["sleep_rings"][field] = value
    session = parse_snapshot(sample, received_at=NOW)
    assert session.estimates["autosleep_rem_hours"] == float(value.replace(",", "."))
    report = format_report_estimates(dict(session.to_dict(), source="AutoSleepDirect"), day=session.day)
    assert "REM (Sleep Stages через AutoSleep)" in report
    assert ("1 ч 15 мин" if field == "REM" else "0 мин") in report


def test_rem_duration_cannot_exceed_sleep_duration():
    sample = payload()
    sample["sleep_rings"]["rem_hours"] = "8"
    with pytest.raises(ValueError, match="inconsistent_estimate"):
        parse_snapshot(sample, received_at=NOW)


def test_russian_rem_duration_is_distinct_from_ring_progress():
    sample = payload()
    rings = sample["sleep_rings"]
    rings["БДГ%"] = "75"
    assert "autosleep_rem_hours" not in parse_snapshot(sample, received_at=NOW).estimates
    rings["БДГ"] = "1,20"
    assert parse_snapshot(sample, received_at=NOW).estimates["autosleep_rem_hours"] == 1.2
    rings["REM"] = "1,00"
    with pytest.raises(ValueError, match="missing_or_ambiguous_field"):
        parse_snapshot(sample, received_at=NOW)
