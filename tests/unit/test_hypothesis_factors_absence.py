"""Переписанный hypothesis_factors текст гипотезы судится судьёй отсутствия заново (29.12): 28.12 переписи двух гипотез
сохранили «анализ не измерялся» без пометки, ночной датчик дал FAIL и heartbeat встал. Анализ и даты выдуманы."""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.unit

HIT = [{"test": "FT4", "last_date": "2031-12-19"}]


def _apply(hits, cbcr=None):
    import hypothesis_factors as hf
    cbcr = cbcr or {"patient_view": {"might_mean": "старое"}}
    row = {"payload": cbcr, "structural_score": 3, "confidence_level": "medium",
           "generated_by": "monthly_consilium", "model": "m"}
    draft = {"id": 7, "payload": {"observation": "o"}}
    with patch("cbcr_hypothesis._absence_hits", return_value=hits), \
         patch.object(hf.db, "save_cbcr_payload") as saved:
        hf._apply(draft, row, {"cbcr.patient_view.might_mean": "старое"},
                  {"cbcr.patient_view.might_mean": "FT4 не измерялся"})
    return json.loads(saved.call_args.kwargs["payload_json"])


def test_переписанная_ложь_помечается():
    assert _apply(HIT)["absence_claims_blocked"] == HIT


def test_исправленный_текст_снимает_прежнюю_пометку():
    out = _apply([], {"patient_view": {"might_mean": "старое"}, "absence_claims_blocked": HIT})
    assert "absence_claims_blocked" not in out
