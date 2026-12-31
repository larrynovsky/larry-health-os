"""CBCR: судья отсутствия на каждом варианте и «не уведомлять ложь» — night_repair 6145d168, 25.11.

Прожито 22.11: survivorship_curator сохранил и отправил гипотезу «магний не сдавался», хотя
строка Magnesium в каноне есть (выдуманные даты ниже). Критик-модель канона не видит, а
последний, принудительный вариант не судился вовсе.
"""
from __future__ import annotations

import pytest

import cbcr_hypothesis as ch
import hai_hypotheses as hh

pytestmark = pytest.mark.unit

HIT = [{"test": "Magnesium", "last_date": "2031-05-30"}]


def _run(monkeypatch, verdicts, lies):
    """verdicts — ответы критика по попыткам; lies — лжёт ли каждый сгенерированный вариант."""
    gens = iter(lies)
    crits = iter(verdicts)
    monkeypatch.setattr(ch, "generate_hypothesis",
                        lambda obs: {"lie": next(gens), "provenance": {}})
    monkeypatch.setattr(ch, "critique_hypothesis",
                        lambda h, observation=None: {"verdict": next(crits)})
    monkeypatch.setattr(ch, "_absence_hits", lambda h: HIT if h["lie"] else [])
    return ch.generate_hypothesis_with_critique({"summary": "x"})


def test_ложь_проваливает_попытку_даже_при_pass_критика(monkeypatch):
    hyp = _run(monkeypatch, ["pass", "pass"], [True, False])
    assert hyp["lie"] is False and len(hyp["critique_history"]) == 2
    issues = hyp["critique_history"][0]["critique"]["critical_issues"]
    assert any("Magnesium" in i for i in issues)
    assert "absence_claims_blocked" not in hyp


def test_финальный_вариант_судится_и_помечается(monkeypatch):
    hyp = _run(monkeypatch, ["pass", "pass"], [True, True, True])
    assert hyp["resolution_type"] == "needs_specialist"
    assert hyp["absence_claims_blocked"] == HIT


def test_честный_финальный_вариант_не_помечается(monkeypatch):
    hyp = _run(monkeypatch, ["regenerate", "regenerate"], [False, False, False])
    assert hyp["resolution_type"] == "needs_specialist"
    assert "absence_claims_blocked" not in hyp


def test_помеченная_гипотеза_не_уходит_человеку(monkeypatch):
    sent = []
    monkeypatch.setattr(hh, "_notify_specialist", lambda text, reply_markup=None: sent.append(text))
    hh.notify_patient_view(1, {"one_line_statement": "x", "absence_claims_blocked": HIT})
    assert sent == []
    hh.notify_patient_view(2, {"one_line_statement": "x"})
    assert len(sent) == 1


def test_поправка_в_истории_сама_не_читается_как_отсутствие():
    import gp_context as gc
    text = " ".join(ch._absence_issues(HIT))
    assert gc.absent_claims_contradicted(text, {"Magnesium": "2031-05-30"}, window_days=180) == []


def test_замечания_критика_доходят_до_повторного_запроса(monkeypatch):
    """29.12.2026: замечания клались в observation, а в текст запроса не попадали."""
    prompts = []
    monkeypatch.setattr(ch, "generate_hypothesis",
                        lambda obs: prompts.append(ch._build_user_prompt(obs)) or {"provenance": {}})
    crits = iter([{"verdict": "regenerate", "critical_issues": ["нет альтернатив"],
                   "regenerate_feedback": "добавь три объяснения"}, {"verdict": "pass"}])
    monkeypatch.setattr(ch, "critique_hypothesis", lambda h, observation=None: next(crits))
    monkeypatch.setattr(ch, "_absence_hits", lambda h: [])
    ch.generate_hypothesis_with_critique({"summary": "x"})
    assert "Замечания" not in prompts[0]
    assert "нет альтернатив" in prompts[1] and "добавь три объяснения" in prompts[1]
