from datetime import datetime
import pytest
from autosleep_payload import parse_snapshot

NOW=datetime.fromisoformat('2026-02-12T11:00:00+03:00')
def payload():
 return dict(schema='larry.autosleep.v1',timezone='Europe/Moscow',captured_at='2026-02-12T10:30:00+03:00',time_asleep={'Сон':'7,25','Начать':'Чт, 12.02.26, 12:30 AM','До':'Чт, 12.02.26, 08:30 AM'},sleep_rings={'Сон':'7,25','Глубокий':'2,10','Качеств.':'6,50'})
def test_localized_snapshot():
 s=parse_snapshot(payload(),received_at=NOW,expected_timezone='Europe/Moscow')
 assert s.day=='2026-02-12' and s.hours==7.25
 assert s.start=='2026-02-12T00:30:00+03:00'
 assert s.estimates=={'autosleep_deep_hours':2.1,'autosleep_quality_hours':6.5}
 assert 'rem' not in s.to_dict()
@pytest.mark.parametrize('value',['NaN','Infinity','-1','99',True,None])
def test_bad_duration(value):
 p=payload();p['time_asleep']['Сон']=value
 with pytest.raises(ValueError):parse_snapshot(p,received_at=NOW,expected_timezone='Europe/Moscow')
@pytest.mark.parametrize('key,value',[('timezone','Europe/Berlin'),('captured_at','2026-02-15T10:30:00+03:00'),('captured_at','2026-02-08T10:30:00+03:00'),('captured_at','2026-02-12T07:00:00+03:00')])
def test_wrong_zone_or_freshness(key,value):
 p=payload();p[key]=value
 with pytest.raises(ValueError):parse_snapshot(p,received_at=NOW,expected_timezone='Europe/Moscow')
def test_mixed_snapshots_rejected():
 p=payload();p['sleep_rings']['Сон']='6,0'
 with pytest.raises(ValueError):parse_snapshot(p,received_at=NOW,expected_timezone='Europe/Moscow')
def test_semantic_duplicate_has_same_id():
 p=payload();s=parse_snapshot(p,received_at=NOW,expected_timezone='Europe/Moscow')
 p['captured_at']='2026-02-12T10:40:00+03:00'
 assert parse_snapshot(p,received_at=NOW,expected_timezone='Europe/Moscow').snapshot_id==s.snapshot_id
