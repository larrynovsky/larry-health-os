"""Результат словом доходит до каждого читателя анализов, а не превращается в «—» или None.

Анализ с ответом словом лежал в каноне верно (value пусто, value_text='negative'),
а пакет пере-оценки гипотез печатал «—», и консилиум просил пересдать сданный анализ.
Значения выдуманы.
"""
from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

NAME = "Fecal_Occult_Blood"


@pytest.fixture
def canon(db, clock):
    clock.set("2031-05-20")
    import health_db
    with health_db.get_conn() as c:
        c.execute("INSERT INTO lab_results(date, source, test_name, value_text, specimen) "
                  "VALUES ('2031-05-10', 'doc:synthetic.jpg', ?, 'negative', 'stool')", (NAME,))
        c.commit()
    return db


def _line(text: str) -> str:
    return next(ln for ln in text.splitlines() if NAME in ln)


def test_hypothesis_eval_package(canon):
    import hypothesis_consilium_eval as h
    assert "отрицательно" in _line(h._build_eval_data_package({"observation": "x"}))


def test_consult_prep_blocks(canon):
    import consult_prep
    assert "отрицательно" in _line(consult_prep._build_labs_block("2031-05-01"))
    assert "отрицательно" in _line(consult_prep._build_labs_for_hyp(60))


def test_monthly_cold_start_panel(canon):
    import monthly_consilium
    text = monthly_consilium._build_consilium_input(date(2031, 5, 20), 30)
    assert "отрицательно" in _line(text)


def test_mcp_lab_results(canon, monkeypatch):
    import labs_db
    import mcp_tools
    monkeypatch.setattr(labs_db, "get_lab_trend_by_component",
                        lambda name, n: {"points": [], "issues": ["unmapped"], "unresolved": []})
    text, err = mcp_tools.call("lab_results", {"test_name": NAME, "days": 365})
    assert not err and "отрицательно" in text and not text.startswith("нет данных")


def test_labs_command(canon):
    from handlers import reports
    said = []

    async def reply(text=None, *a, **kw):
        said.append(text)

    asyncio.run(reports.cmd_labs(SimpleNamespace(message=SimpleNamespace(reply_text=reply)), None))
    assert "отрицательно" in _line(said[-1].replace("\\", "")), said


def test_result_by_word_counts_as_arrived(canon):
    import labs_db
    assert labs_db.latest_result_by_specimen()[NAME] == {"stool": "2031-05-10"}
