"""Synthetic coverage tests; no files, providers or transport."""
from datetime import date
import pytest
from hae_snapshot_policy import ExportContext, describe_day, merge_day, trusted_for_day

DAY='2026-02-11'
def meta(stamp='2026-02-12T09:00:00+00:00',packet='a',state='complete_day'):
 return dict(state=state,received_at=stamp,packet_id=packet*64,source='AppleHealth',period='default',aggregation='day')
def incoming(value, quality=None):
 return {'steps':value,'_hae_export':{'steps':quality or meta()}}
def test_partial_cannot_replace_full():
 full=merge_day({},incoming(3210),DAY)
 assert merge_day(full,incoming(111,dict(state='partial')),DAY)['steps']==3210
 assert full['steps']==3210

def test_overlap_not_summed_and_retry_does_not_rollback():
 first=incoming(3210)
 second=incoming(3000,meta('2026-02-12T10:00:00+00:00','b'))
 merged=merge_day(merge_day({},first,DAY),second,DAY)
 assert merged['steps']==3000  # corrected complete snapshots may be lower
 assert merge_day(merged,first,DAY)['steps']==3000
 assert merge_day(merged,second,DAY)['steps']==3000

def test_provisional_observation_stays_visible_and_retains_prior():
 merged=merge_day({'steps':3456},incoming(111,dict(state='partial')),DAY)
 assert merged['steps']==111
 assert merged['_hae_unverified']['steps']==dict(previous=3456,latest=111)
 assert not trusted_for_day(merged['_hae_quality'],'steps',DAY,date(2026,2,12))

@pytest.mark.parametrize('period,aggregation,shape',[
 ('sinceLastSync','day',True),('unknown','day',True),('default','hour',True),('default','day',False)])
def test_partial_shapes(period,aggregation,shape):
 c=ExportContext(period,aggregation,'2026-02-12T09:00:00+00:00',date(2026,2,12),'a'*64)
 q=describe_day(DAY,{'steps':3210},{'steps':dict(count=1,midnight=shape,unit_ok=True)},c,DAY)
 assert q['steps']['state']=='partial'

def test_calendar_day_and_prefix_and_sleep_query_start():
 c=ExportContext('default','day','2026-02-12T09:00:00+00:00',date(2026,2,12),'a'*64)
 shape={k:dict(count=1,midnight=True,unit_ok=True) for k in ('steps','sleep')}
 yesterday=describe_day(DAY,{'steps':3210,'sleep':{'totalSleep':7}},shape,c,DAY)
 today=describe_day('2026-02-12',{'steps':100,'sleep':{'totalSleep':7}},shape,c,DAY)
 assert yesterday['steps']['state']=='complete_day'
 assert yesterday['sleep']['state']=='partial'
 assert today['steps']['state']=='day_to_date'
 assert today['sleep']['state']=='complete_day'
 assert not trusted_for_day(today,'steps','2026-02-12',date(2026,2,13))

def test_no_laundering_through_json_replay():
 bad=merge_day({},incoming(111,dict(state='partial')),DAY)
 restored=merge_day({},bad,DAY)
 assert restored['steps']==111
 assert not trusted_for_day(restored['_hae_quality'],'steps',DAY,date(2026,2,12))


def test_primary_oura_preserved():
 old={'sleep':{'totalSleep':8,'source':'Oura'},'steps':4000}
 new={'sleep':{'totalSleep':5,'_source':'AppleHealth'},'steps':100,'_hae_export':{'sleep':meta(),'steps':meta()}}
 result=merge_day(old,new,DAY)
 assert result['sleep']['totalSleep']==8 and result['steps']==4000

def test_notice_distinguishes_missing_from_low():
 from hae_snapshot_policy import report_quality_notice
 note=report_quality_notice({'_hae_pending_fields':['sleep']},{'_hae_pending_fields':['steps']})
 assert 'неполный экспорт' in note and 'нельзя оценивать' in note
 assert report_quality_notice({}, {})==''


def test_calendar_header_does_not_validate_unrelated_old_dates():
 c=ExportContext('default','day','2026-02-12T09:00:00+00:00',date(2026,2,12),'a'*64)
 q=describe_day('2026-01-01',{'steps':3210},{'steps':dict(count=1,midnight=True,unit_ok=True)},c,'2026-01-01')
 assert q['steps']['state']=='partial'


def test_direct_sleep_source_does_not_claim_activity():
 old={'sleep':{'totalSleep':8,'source':'AutoSleep','_source':'AutoSleepDirect'},
      'steps':10,'_hae_quality':{'steps':meta(state='day_to_date')}}
 full=incoming(3210,meta('2026-02-12T11:00:00+00:00','c'))
 merged=merge_day(old,full,DAY)
 assert merged['steps']==3210
 assert merged['_hae_quality']['steps']['state']=='complete_day'
 assert old['steps']==10
 assert merged['sleep']==old['sleep']  # direct sleep is retained, not rewritten
 assert merge_day(merged,full,DAY)==merged
 assert merge_day(merged,incoming(111,dict(state='partial')),DAY)['steps']==3210
 corrected=incoming(3000,meta('2026-02-12T12:00:00+00:00','d'))
 assert merge_day(merged,corrected,DAY)['steps']==3000


def test_explicit_other_activity_owner_still_wins_with_direct_sleep():
 old={'sleep':{'totalSleep':8,'_source':'AutoSleepDirect'},'steps':4000,
      '_preserve_activity':['steps']}
 assert merge_day(old,incoming(100),DAY)['steps']==4000


# S2 (owner decision 02.12): a whole night is recognised by the session itself, not by
# the export period. Fragments of the same night share the in-bed window but their
# asleep + awake falls short of it. Values are synthetic, shaped like the measured archive.
SINCE = ExportContext('sinceLastSync', 'not_daily', '2026-02-11T09:00:00+00:00', date(2026, 2, 11), 'c'*64)
SLEEP_SHAPE = {'sleep': dict(count=1, midnight=True, unit_ok=True)}


def night(asleep, awake, in_bed=9.0, start='2026-02-10 22:00:00 +0000', end='2026-02-11 07:00:00 +0000'):
 return {'totalSleep': asleep, 'awake': awake, 'inBed': in_bed, 'inBedStart': start, 'inBedEnd': end,
         'sleepStart': start, 'source': 'Apple Watch'}


@pytest.mark.parametrize('block,expected', [
 (night(6.5, 2.5), 'complete_day'),                      # whole night
 (night(6.6, 2.6), 'complete_day'),                      # within 15 min tolerance
 (night(4.0, 1.3), 'partial'),                           # later fragment of the same night
 (night(1.2, 0.3, 1.5, end='2026-02-10 23:30:00 +0000'), 'partial'),   # nap
 (night(6.5, 2.5, end='2026-02-11 10:00:00 +0000'), 'partial'),        # window disagrees with in-bed
 (night(15.0, 2.0, 17.0, end='2026-02-11 15:00:00 +0000'), 'partial'), # recording failure, not a night
 ({'totalSleep': 6.5}, 'partial'),                       # no session fields
])
def test_complete_sleep_session_by_session_not_period(block, expected):
 assert describe_day(DAY, {'sleep': block}, SLEEP_SHAPE, SINCE, DAY)['sleep']['state'] == expected


def test_session_not_finished_before_receipt_is_partial():
 early = ExportContext('sinceLastSync', 'not_daily', '2026-02-11T06:00:00+00:00', date(2026, 2, 11), 'c'*64)
 assert describe_day(DAY, {'sleep': night(6.5, 2.5)}, SLEEP_SHAPE, early, DAY)['sleep']['state'] == 'partial'


def test_fragment_never_replaces_whole_night_in_either_order():
 def packet(block, stamp, letter):
  ctx = ExportContext('sinceLastSync', 'not_daily', stamp, date(2026, 2, 11), letter*64)
  return {'sleep': block, '_hae_export': describe_day(DAY, {'sleep': block}, SLEEP_SHAPE, ctx, DAY)}
 whole = packet(night(6.5, 2.5), '2026-02-11T09:00:00+00:00', 'd')
 fragment = packet(night(0.6, 0.1), '2026-02-11T15:00:00+00:00', 'e')
 for order in ((whole, fragment), (fragment, whole)):
  merged = merge_day(merge_day({}, order[0], DAY), order[1], DAY)
  assert merged['sleep']['totalSleep'] == 6.5
  assert trusted_for_day(merged['_hae_quality'], 'sleep', DAY, date(2026, 2, 12))
