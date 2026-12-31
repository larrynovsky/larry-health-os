"""Задачи из отчёта GP: сводка помечает отправленными все, кроме опросников (Марвин 29.12, BERR-261229-1).

27.12 опросник (type=assessment, source=gp_weekly) получил sent_at от сводки без кнопок, и outbox опросов
(deliver_unsent_assessment_tasks) его уже не доставил: начать опрос было нельзя."""
from __future__ import annotations

import asyncio
import sys
import types
from unittest.mock import AsyncMock

import pytest

pytestmark = pytest.mark.unit


def test_assessment_from_report_left_for_outbox(monkeypatch):
    import bot.helpers as h
    tasks = [{"id": 1, "type": "question"}, {"id": 2, "type": "assessment"}, {"id": None, "type": "action"}]
    monkeypatch.setattr(h.ta, "process_gp_report", lambda *a: (tasks, "сводка"))
    marked = []
    monkeypatch.setattr(h.db, "mark_task_sent", lambda tid, *a, **k: marked.append(tid))
    monkeypatch.setitem(sys.modules, "handlers.tasks",
                        types.SimpleNamespace(task_keyboard=lambda *a, **k: None))
    monkeypatch.setitem(sys.modules, "bot.utils", types.SimpleNamespace(send_long=AsyncMock()))
    monkeypatch.setattr(h.ta, "summary_tasks", lambda t: t, raising=False)
    asyncio.run(h._send_tasks_from_report(object(), 1, "отчёт", "weekly", "2031-01-01"))
    assert marked == [1], marked
