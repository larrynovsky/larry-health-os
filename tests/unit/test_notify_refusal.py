"""Отказ Telegram пишется с причиной; резервный /fail идёт в свою проверку (решения владельца 07.12).

Что краснеет, если вернуть старое:
- отказ снова молчит → test_refusal_logs_code_and_description, test_curl_failure_logs_rc;
- токен попадает в журнал → test_token_never_reaches_journal;
- /fail снова бьёт в dead-man при настроенной своей проверке → test_fallback_uses_own_check;
- без своей проверки /fail теряется или молчит о смешении → test_fallback_without_own_check_is_noted.
Данные выдуманы.
"""
from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace

import importlib.util

import pytest

import notify as _notify

# Автофикстура conftest._no_real_telegram глушит _telegram/_healthcheck_fail модуля notify.
# Здесь нужен НАСТОЯЩИЙ код этих функций, поэтому берём отдельную копию модуля; сеть отрезана
# подменой subprocess.run в фикстуре ниже — настоящий curl не зовётся ни разу.
_spec = importlib.util.spec_from_file_location("notify_under_test", _notify.__file__)
n = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(n)

pytestmark = pytest.mark.unit
TOKEN = "123456:FAKE-token-for-test"


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "telegram_token").write_text(TOKEN)
    (tmp_path / "telegram_chat_id").write_text("42")
    (tmp_path / "healthcheck_url").write_text("https://hc.example/deadman")
    faults, calls = [], []
    monkeypatch.setattr(n, "fault", lambda tech, person_key=None, **kw: faults.append(tech))
    monkeypatch.setitem(sys.modules, "screen_trace", types.SimpleNamespace(note=lambda m: None))

    def fake_run(stdout=b"", rc=0, stderr=b""):
        def run(args, **kw):
            calls.append(args)
            return SimpleNamespace(stdout=stdout, returncode=rc, stderr=stderr)
        monkeypatch.setattr(n.subprocess, "run", run)
    return tmp_path, faults, calls, fake_run


def test_success_is_quiet(env):
    d, faults, _, fake = env
    fake(json.dumps({"ok": True, "result": {"message_id": 7}}).encode() + b"\n200")
    assert n._telegram("hi", d) is True and faults == []


def test_refusal_logs_code_and_description(env):
    d, faults, _, fake = env
    fake(json.dumps({"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}).encode()
         + b"\n400")
    assert n._telegram("hi", d) is False
    assert len(faults) == 1 and "HTTP 400" in faults[0] and "chat not found" in faults[0]


def test_curl_failure_logs_rc(env):
    d, faults, _, fake = env
    fake(b"\n000", rc=6, stderr=b"curl: (6) Could not resolve host: api.telegram.org")
    assert n._telegram("hi", d) is False
    assert "rc=6" in faults[0] and "resolve host" in faults[0]


def test_token_never_reaches_journal(env):
    d, faults, _, fake = env
    fake(b"", rc=7, stderr=f"curl: (7) Failed to connect to https://api.telegram.org/bot{TOKEN}/sendMessage".encode())
    n._telegram("hi", d)
    assert faults and TOKEN not in faults[0] and "<token>" in faults[0]


def test_fallback_uses_own_check(env):
    d, faults, calls, fake = env
    (d / "healthcheck_fallback_url").write_text("https://hc.example/fallback")
    fake(b"OK")
    assert n._healthcheck_fail("сводка", d) is True
    assert calls[-1][-1] == "https://hc.example/fallback/fail" and faults == []


def test_fallback_without_own_check_is_noted(env):
    d, faults, calls, fake = env
    fake(b"OK")
    assert n._healthcheck_fail("сводка", d) is True
    assert calls[-1][-1] == "https://hc.example/deadman/fail"
    assert any("healthcheck_fallback_url" in f for f in faults)
