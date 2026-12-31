"""Датчик «ответы модели обрезаны по лимиту» (27.12): судит рабочие вызовы, а не наличие замера."""
from __future__ import annotations

import json

import pytest

import integrity_tests as it

pytestmark = pytest.mark.unit


def _run(monkeypatch, tmp_path, rows):
    import api_spend_log
    f = tmp_path / "spend.log"
    f.write_text("".join(json.dumps(r) + "\n" for r in rows) + "{недописано", encoding="utf-8")
    monkeypatch.setattr(api_spend_log, "LOG_PATH", f)
    said = []
    monkeypatch.setattr(it, "warn", lambda label, detail="": said.append(detail))
    return it.check_answers_cut_by_limit(), said


def _row(stop="max_tokens", days=1, agent="m.task"):
    from datetime import timedelta
    return {"ts": (it.get_utcnow() - timedelta(days=days)).isoformat(timespec="seconds"),
            "agent": agent, "model": "claude-x", "stop": stop}


def test_repeated_cut_is_named_with_its_share(monkeypatch, tmp_path):
    r, said = _run(monkeypatch, tmp_path, [_row(), _row(), _row("end_turn")])
    assert r["cut"] == 1 and "m.task (claude-x): 2 из 3" in said[0]


@pytest.mark.parametrize("rows", [
    [_row(), _row("end_turn")],                              # один обрезанный
    [_row(days=9), _row(days=9)],                            # старше недели
    [_row(agent="model_health_check._ping")] * 3,            # проба живости
])
def test_quiet_otherwise(monkeypatch, tmp_path, rows):
    r, said = _run(monkeypatch, tmp_path, rows)
    assert r["cut"] == 0 and not said
