"""Owner decisions 21.11: synthetic values only (значения выдуманы).

Execute sensor functions/registrations from AST, not the import-time night run.
The actual check/warn and JSON result expression are retained: delivery is an oracle.
"""
import ast
import json
import sqlite3
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.unit
TODAY = date(2040, 6, 1)
NOW = datetime(2040, 6, 1, 12)
PAIRS = [tuple(p.split('×')) for p in '''sleep_awake×sleep_core sleep_awake×sleep_end
sleep_awake×sleep_start sleep_core×sleep_end sleep_deep×sleep_core sleep_deep×sleep_end
sleep_efficiency×sleep_awake sleep_efficiency×sleep_core sleep_rem×sleep_core
sleep_rem×sleep_start sleep_start×sleep_end sleep_total×sleep_awake sleep_total×sleep_start
spo2_avg×breathing_disturbance weight×total_kcal sleep_core×resilience_sleep_pct
sleep_efficiency×resilience_sleep_pct sleep_inbed×resilience_sleep_pct
sleep_rem×resilience_sleep_pct sleep_total×resilience_sleep_pct'''.split()]


@pytest.fixture
def conn(db):
    import health_db
    health_db._migrate_tasks()
    health_db._migrate_patient_profile_and_config()
    with health_db.get_conn() as c:
        yield c


def _sensors(conn):
    tree = ast.parse((ROOT / 'integrity_tests.py').read_text())
    names = {'check', 'warn', 'check_vendor_formula_drift', 'check_task_guard_blindness'}
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ns = dict(date=date, timedelta=timedelta, json=json, get_today=lambda: TODAY,
              get_utcnow=lambda: NOW, db=SimpleNamespace(get_conn=lambda: nullcontext(conn)),
              PASS=0, FAIL=0, WARN=0, _warnings=[], _failures=[], _critical=[],
              _code_failures=[], _sensor_of={}, _sensor_results={}, _current_sensor='', MACHINE_SCOPE=False,
              JSON_OUTPUT=True)
    exec(compile(ast.Module(body=funcs, type_ignores=[]), 'integrity_tests.py', 'exec'), ns)
    ns['_tree'] = tree
    return ns


def _night(ns):
    # Execute real registrations and the JSON writer's result expression.
    names = {'check_vendor_formula_drift', 'check_task_guard_blindness'}
    nodes = [n for n in ns['_tree'].body if isinstance(n, ast.Expr)
             and isinstance(n.value, ast.Call) and getattr(n.value.func, 'id', '') == 'check'
             and len(n.value.args) > 1 and getattr(n.value.args[1], 'id', '') in names]
    for n in nodes:
        exec(compile(ast.Module(body=[n], type_ignores=[]), 'integrity_tests.py', 'exec'), ns)
    output = next(n for n in ast.walk(ns['_tree']) if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == 'output' for t in n.targets))
    ns.update(elapsed=0, time=SimpleNamespace(), today=TODAY)
    ns['db'].DB_PATH = 'synthetic.db'
    exec(compile(ast.Module(body=[output], type_ignores=[]), 'integrity_tests.py', 'exec'), ns)
    return json.loads(json.dumps(ns['output']))


def _task(conn, source='synthetic_writer', when=None):
    return conn.execute("INSERT INTO tasks(source,type,content,created_at) VALUES (?, 'action', ?, ?)",
                        (source, 'PRIVATE_SYNTHETIC_TASK', (when or NOW).isoformat())).lastrowid


def _journal(conn, reason, verdict='unjudged', judge='jev', when=None, source='audited_writer'):
    old = _task(conn, 'historical', NOW - timedelta(days=20))
    new = _task(conn, source)
    conn.execute('INSERT INTO task_guard_journal '
                 '(new_task_id,open_task_id,evaluated_at,verdict,judge,reason) VALUES (?,?,?,?,?,?)',
                 (new, old, (when or NOW).replace(tzinfo=timezone.utc).isoformat(), verdict, judge, reason))


def _history(conn, noise=0.05, recent_noise=2.0, days=393):
    rng = np.random.default_rng(203)
    for age in range(1, days + 1):
        x = rng.normal()
        y = x + rng.normal() * (recent_noise if age <= 28 else noise)
        conn.execute('INSERT INTO daily_metrics(date,sleep_core,sleep_efficiency,sleep_inbed,'
                     'sleep_rem,sleep_total,resilience_sleep_pct) VALUES (?,?,?,?,?,?,?)',
                     ((TODAY-timedelta(days=age)).isoformat(), x, x, x, x, x, y))


def test_twenty_pairs_cannot_enter_passset_or_quarantine(conn):
    import longitudinal_analysis as L
    import quarantine_db as Q
    frame = pd.DataFrame([dict(metric_a=a, metric_b=b, gate_pass=True, a_lever=True)
                          for a, b in PAIRS])
    members = L._passset_members(frame, {'stratified': {'lagged': [
        dict(predictor=a, target=b, lag_days=1) for a, b in PAIRS]}})
    diff = L._flicker_diff({}, members)
    entered = [dict(pair=p, family=f) for f, d in diff.items() for p in d['entered']]
    L._quarantined_pairs(conn=conn, entered=entered)
    assert Q.quarantine_rows(None, conn=conn) == [], 'a removed structural pair reached quarantine'
    assert members == {'D': [], 'A': [], 'q_lag': []}


def test_current_epoch_human_verdicts_survive_redeclaration(conn):
    import longitudinal_analysis as L
    import quarantine_db as Q
    # Frozen pre-change epoch, independently stated: deriving fixture epoch from
    # current code would make an accidental epoch bump invisible.
    prior = 'signal_family_v7'
    for i, status in enumerate(['admitted'] * 19 + ['rejected'] * 20):
        pair = f'synthetic_a{i}×synthetic_b{i}'
        Q.queue_quarantine([dict(pair=pair, family='D')], method_epoch=prior, conn=conn)
        Q.resolve_quarantine(pair, status, 'synthetic human decision', method_epoch=prior, conn=conn)
    before = Q.quarantine_decisions(prior, conn=conn)
    entered = [dict(pair=p, family='D') for p in before]
    after = L._quarantined_pairs(conn=conn, entered=entered)
    assert after == before
    assert list(after.values()).count('admitted') == 19
    assert list(after.values()).count('rejected') == 20
    assert not Q.pending_quarantine_pairs(Q.method_epoch(), conn=conn)


def test_vendor_history_drives_threshold_and_warn_delivery(conn):
    ns = _sensors(conn)
    _history(conn)
    strong = _night(ns)
    pairs = strong['sensor_results']['vendor_formula']
    assert len(pairs) == 5 and all(r['status'] == 'warn' for r in pairs.values())
    assert len(strong['warnings']) == 5
    assert all('пересмотри пару' in detail for _, detail in strong['warnings'])
    conn.execute('DELETE FROM daily_metrics')
    _history(conn, noise=6.0)  # identical recent observations, different history
    night = _night(_sensors(conn))
    weak = night['sensor_results']['vendor_formula']
    # 05.12 (вариант 5): история без связи — пара не судится, а не «ok»: ослабевать нечему.
    assert all(r['status'] == 'not_monitorable' for r in weak.values())
    assert not any(l.startswith('связь по формуле прибора ослабла') for l, _ in night['warnings'])
    for key in pairs:
        assert weak[key]['recent_strength'] == pairs[key]['recent_strength']
        assert weak[key]['threshold'] < pairs[key]['threshold']
        assert weak[key]['linked_share'] < pairs[key]['linked_share']


def test_vendor_warn_carries_strength_threshold_and_recent_window(conn):
    # Night card 2026-11-27 had only the pair name: no r, no threshold, no period.
    _history(conn)
    out = _night(_sensors(conn))
    key = 'resilience_sleep_pct×sleep_core'
    res = out['sensor_results']['vendor_formula'][key]
    label, detail = next((l, d) for l, d in out['warnings'] if l.endswith(key))
    assert f"{res['recent_strength']:.2f}" in detail and f"{res['threshold']:.2f}" in detail
    assert f"{(TODAY - timedelta(days=28)).isoformat()}…{(TODAY - timedelta(days=1)).isoformat()}" in detail
    # Review 29.11: «last ok window end» does not date the break and is gone, not renamed.
    assert 'last_ok_window_end' not in res and 'закончилось' not in detail


def test_vendor_warn_period_follows_configured_window_not_a_constant(conn, monkeypatch):
    # Review 29.11: the old test could not tell the real window from «today minus 28».
    import signal_family as sf
    monkeypatch.setitem(sf.VENDOR_FORMULA_MONITOR, 'window_days', 21)
    _history(conn)
    out = _night(_sensors(conn))
    details = [d for _, d in out['warnings'] if 'ниже порога' in d]
    assert details, out['sensor_results']['vendor_formula']
    period = f"{(TODAY - timedelta(days=21)).isoformat()}…{(TODAY - timedelta(days=1)).isoformat()}"
    assert all(period in d and 'окон по 21 дн.' in d for d in details), details[0]
    assert not any((TODAY - timedelta(days=28)).isoformat() in d for d in details)


def test_vendor_warn_labels_are_distinct_per_pair(conn):
    # Review 29.11: five pairs shared one label, so cards collapsed and details overwrote.
    _history(conn)
    labels = [l for l, _ in _night(_sensors(conn))['warnings'] if l.startswith('связь по формуле прибора ослабла')]
    assert len(labels) == 5 and len(set(labels)) == 5, labels


@pytest.mark.parametrize('kind', ['sparse', 'constant', 'stale', 'stable', 'negative'])
def test_vendor_no_alarm_without_evidence_of_weakening(conn, kind):
    _history(conn, recent_noise=0.05, days=10 if kind == 'sparse' else 393)
    if kind == 'constant':
        conn.execute('UPDATE daily_metrics SET resilience_sleep_pct=1')
    if kind == 'stale':
        conn.execute('DELETE FROM daily_metrics WHERE date >= ?', ((TODAY-timedelta(days=28)).isoformat(),))
    if kind in ('stable', 'negative'):
        conn.execute('UPDATE daily_metrics SET resilience_sleep_pct=sleep_core * ?',
                     (-1 if kind == 'negative' else 1,))
    out = _night(_sensors(conn))
    assert out['warnings'] == [] and out['failures'] == []
    expected = 'ok' if kind in ('stable', 'negative') else 'insufficient_data'
    assert all(r['status'] == expected for r in out['sensor_results']['vendor_formula'].values())


def test_task_blindness_counts_model_denominator_sources_and_delivery(conn):
    for reason in ('breaker_open', 'budget', 'http_error', 'provider_unavailable'):
        _journal(conn, reason)
    for _ in range(10):
        _journal(conn, 'shared_analyte_deadline', verdict='duplicate', judge='det')
    _journal(conn, 'jev-latest', verdict='new')
    _journal(conn, 'http_error', when=NOW-timedelta(days=8))
    _task(conn, 'bypass_alpha')
    _task(conn, 'bypass_beta')
    _task(conn, 'old_writer', NOW-timedelta(days=8))
    _task(conn, 'future_writer', NOW+timedelta(seconds=1))
    out = _night(_sensors(conn))
    stats = out['sensor_results']['task_guard']
    assert stats['model_pairs'] == 5 and stats['pairs'] == 15
    assert stats['model_unjudged_share'] == 0.8
    assert stats['unjudged'] == dict.fromkeys(('breaker_open', 'budget', 'http_error', 'provider_unavailable'), 1)
    assert stats['unjudged_share_by_reason']['budget'] == 1/15
    warnings = json.dumps(out['warnings'], ensure_ascii=False)
    assert 'модельные пары без оценки' in warnings
    assert 'bypass_alpha' in warnings and 'bypass_beta' in warnings
    assert 'old_writer' not in warnings and 'future_writer' not in warnings
    assert 'PRIVATE_SYNTHETIC_TASK' not in json.dumps(out)
    assert set(out['sensor_of'].values()) == {'check_task_guard_blindness'}
    from triage_agent import classify_warnings
    assert len(classify_warnings(out['warnings'])) >= 2


def test_task_threshold_is_tenant_setting_and_migration_preserves_it(conn):
    import health_db
    import config_db
    assert config_db.get_config('tasks.guard_unjudged_warn_share', conn=conn) == 0.5
    _journal(conn, 'budget')
    _journal(conn, 'jev-latest', verdict='new')
    assert not _night(_sensors(conn))['warnings']  # equality is not greater
    config_db.upsert_config('tasks.guard_unjudged_warn_share', value_num=0.4, conn=conn)
    conn.commit()
    health_db._migrate_patient_profile_and_config()
    assert config_db.get_config('tasks.guard_unjudged_warn_share', conn=conn) == 0.4
    assert any('модельные' in label for label, _ in _night(_sensors(conn))['warnings'])
    config_db.upsert_config('tasks.guard_unjudged_warn_share', value_num=0.9, conn=conn)
    assert not _night(_sensors(conn))['warnings']


@pytest.mark.parametrize('reason', ['not_configured', 'empty_key'])
def test_task_all_unconfigured_is_loud(conn, reason):
    _journal(conn, reason)
    _journal(conn, 'det_only', judge='det')      # сверка без модели не прячет ненастроенную модель
    out = _night(_sensors(conn))
    assert any('все пары без настройки' in label for label, _ in out['warnings'])
    assert not any('модельные пары' in label for label, _ in out['warnings'])


def test_trace_of_a_task_not_created_is_not_a_writer_without_journal(conn):
    _task(conn, 'skipped_duplicate')
    conn.execute("UPDATE tasks SET status='duplicate' WHERE source='skipped_duplicate'")
    assert not any('источники' in label for label, _ in _night(_sensors(conn))['warnings'])


def test_empty_tenant_is_quiet_and_not_another_tenant(conn):
    out = _night(_sensors(conn))
    assert out['warnings'] == []
    assert out['sensor_results']['task_guard']['new_tasks'] == 0
    assert out['sensor_results']['task_guard']['model_unjudged_share'] is None


def test_storage_failure_is_not_empty_success(conn):
    conn.execute('DROP TABLE task_guard_journal')
    out = _night(_sensors(conn))
    assert out['failures'] and out['sensor_results']['task_guard'] is None


@pytest.mark.parametrize('value', [-0.1, 1.1, 'invalid'])
def test_invalid_guard_threshold_is_visible_and_uses_single_seed(conn, value):
    import config_db
    config_db.upsert_config('tasks.guard_unjudged_warn_share', conn=conn,
                            **({'value_text': value} if isinstance(value, str) else {'value_num': value}))
    _journal(conn, 'budget')
    out = _night(_sensors(conn))
    assert out['sensor_results']['task_guard']['warn_share'] == 0.5
    assert any('неверный порог' in label for label, _ in out['warnings'])
    assert any('модельные пары' in label for label, _ in out['warnings'])


def test_connections_do_not_share_tenant_journal_or_settings(conn):
    import config_db
    conn.commit()
    other = sqlite3.connect(':memory:')
    other.row_factory = sqlite3.Row
    conn.backup(other)
    try:
        _journal(conn, 'budget')
        config_db.upsert_config('tasks.guard_unjudged_warn_share', value_num=0.1, conn=conn)
        own = _night(_sensors(conn))
        second = _night(_sensors(other))
        assert own['sensor_results']['task_guard']['pairs'] == 1
        assert own['sensor_results']['task_guard']['warn_share'] == 0.1
        assert second['sensor_results']['task_guard']['pairs'] == 0
        assert second['sensor_results']['task_guard']['warn_share'] == 0.5
        assert second['warnings'] == []
    finally:
        other.close()


def test_local_journal_and_utc_tasks_share_real_seven_day_window(conn, monkeypatch):
    import time
    _journal(conn, 'budget')
    # Actual writer uses naive get_now(); emulate a UTC+3 host. All values invented.
    local_stamp = NOW + timedelta(hours=3, minutes=-30)
    conn.execute('UPDATE task_guard_journal SET evaluated_at=?', (local_stamp.isoformat(),))
    try:
        with monkeypatch.context() as patch:
            patch.setenv('TZ', 'Etc/GMT-3')
            time.tzset()
            stats = _night(_sensors(conn))['sensor_results']['task_guard']
            assert stats['pairs'] == 1 and stats['model_unjudged_share'] == 1
            conn.execute('UPDATE task_guard_journal SET evaluated_at=?',
                         ((local_stamp-timedelta(days=7)).isoformat(),))
            assert _night(_sensors(conn))['sensor_results']['task_guard']['pairs'] == 0
    finally:
        time.tzset()


# ── Входной экзамен пары (решение владельца 05.12, вариант 5) ───────────────────────────────

def _pairs_history(conn, strong_cols=(), days=393, episode=None, recent_break=False, seed=11):
    """Колонки из strong_cols связаны с resilience сильно, остальные — шум; episode=(от, до) в днях
    назад — шумный эпизод у сильных; recent_break — последние 28 дней сильные колонки рвут связь."""
    rng = np.random.default_rng(seed)
    cols = ('sleep_core', 'sleep_efficiency', 'sleep_inbed', 'sleep_rem', 'sleep_total')
    for age in range(1, days + 1):
        y = rng.normal()
        noisy = (episode and episode[0] <= age <= episode[1]) or (recent_break and age <= 28)
        vals = [(y + rng.normal() * 0.05) if c in strong_cols and not noisy else rng.normal() for c in cols]
        conn.execute('INSERT INTO daily_metrics(date,sleep_core,sleep_efficiency,sleep_inbed,'
                     'sleep_rem,sleep_total,resilience_sleep_pct) VALUES (?,?,?,?,?,?,?)',
                     ((TODAY-timedelta(days=age)).isoformat(), *vals, y))


def test_weak_pairs_are_not_judged_and_the_monitor_says_it_judges_nothing(conn):
    _pairs_history(conn)
    out = _night(_sensors(conn))
    res = out['sensor_results']['vendor_formula']
    assert {r['status'] for r in res.values()} == {'not_monitorable'}
    assert all(r['linked_share'] < 0.75 and r['history_median_strength'] is not None for r in res.values())
    labels = [l for l, _ in out['warnings']]
    assert labels == ['монитор формулы вендора ничего не судит'], labels
    detail = out['warnings'][0][1]
    assert all(k in detail for k in res), 'строка называет каждую пару с числами'
    import finding_identity as fi
    assert fi.class_of_warning(labels[0], detail) == 'standing', 'состояние, а не карточка ремонта'


def test_strong_pair_with_a_noisy_episode_still_passes_the_exam(conn):
    """Контрпример ревью 05.12: сильная связь с шумным эпизодом в истории. По нижнему квантилю её
    легко принять за слабую; экзамен по доле обязан пустить её под суд."""
    _pairs_history(conn, strong_cols=('sleep_core',), episode=(180, 240))
    out = _night(_sensors(conn))
    core = out['sensor_results']['vendor_formula']['resilience_sleep_pct×sleep_core']
    assert core['status'] in ('ok', 'warn') and core['linked_share'] >= 0.75, core
    assert 'монитор формулы вендора ничего не судит' not in [l for l, _ in out['warnings']], \
        'одна пара судится — монитор не пуст'


def test_strong_pair_breaking_now_warns(conn):
    """Чувствительность цела: сильная история, разрыв в последнем окне — WARN, как до экзамена."""
    _pairs_history(conn, strong_cols=('sleep_core',), recent_break=True)
    out = _night(_sensors(conn))
    core = out['sensor_results']['vendor_formula']['resilience_sleep_pct×sleep_core']
    assert core['status'] == 'warn', core
    assert 'связь по формуле прибора ослабла: resilience_sleep_pct×sleep_core' in [l for l, _ in out['warnings']]


def test_strong_pair_without_break_stays_ok(conn):
    _pairs_history(conn, strong_cols=('sleep_core', 'sleep_total'))
    res = _night(_sensors(conn))['sensor_results']['vendor_formula']
    assert res['resilience_sleep_pct×sleep_core']['status'] == 'ok'
    assert res['resilience_sleep_pct×sleep_rem']['status'] == 'not_monitorable'


def test_exam_verdict_does_not_flicker_within_a_week(conn):
    """Контр-тест: экзамен на недельной сетке — в пределах недели доля значимых окон одна и та же,
    хотя «сегодня» сдвигается каждую ночь."""
    _pairs_history(conn, strong_cols=('sleep_core',), episode=(100, 200))
    ns = _sensors(conn)
    monday = TODAY - timedelta(days=TODAY.weekday())
    shares = {ns['check_vendor_formula_drift'](conn, monday + timedelta(days=k))
              ['resilience_sleep_pct×sleep_core']['linked_share'] for k in range(0, 7)
              if monday + timedelta(days=k) <= TODAY + timedelta(days=6)}
    assert len(shares) == 1, shares
