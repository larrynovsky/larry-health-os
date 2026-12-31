"""Путь консилиума под судьёй отсутствия (BERR-261228-1, 28.12): гипотеза сказала «анализ давно
не измерялся» при свежих строках, путь сохранял текст без судьи. Даты и анализ ниже выдуманы."""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.unit

HIT = [{"test": "FT4", "last_date": "2031-12-19"}]
_HYP = {"theme": "щитовидная", "consensus": {"count": 3},
        "patient_view": {"noticed": "TSH у нижней границы", "might_mean": "дрейф",
                         "possible_causes": [{"cause": "c", "how_to_check": "FT4 не измерялся"}], "do_now": "-"}}


def _save(hits):
    import monthly_consilium as mc
    with patch("hypothesis_semantic_check.check", return_value=(False, None, "")), \
         patch("hai_hypotheses.save_hypothesis", return_value=11), \
         patch("cbcr_hypothesis._absence_hits", return_value=hits), \
         patch.object(mc.db, "save_cbcr_payload") as saved:
        assert mc._save_consilium_hypothesis(dict(_HYP)) == 11
    return json.loads(saved.call_args.kwargs["payload_json"])


def test_ложь_об_отсутствии_помечается_при_сохранении():
    assert _save(HIT)["absence_claims_blocked"] == HIT
    assert "absence_claims_blocked" not in _save([])


def _notify(payload, hits):
    import monthly_consilium as mc
    with patch("cbcr_hypothesis._absence_hits", return_value=hits), \
         patch("hai_hypotheses._notify_specialist") as sent, \
         patch("hai_hypotheses.notice_keyboard", return_value=None):
        mc.notify_consilium_hypothesis(869, payload)
    return sent.called


def test_уведомление_не_уходит_с_ложью_даже_без_пометки():
    """Пометка из старого сохранения отсутствует (до 28.12) — судья в момент отправки всё равно держит."""
    assert _notify(dict(_HYP), HIT) is False
    assert _notify({**_HYP, "absence_claims_blocked": HIT}, []) is False
    assert _notify(dict(_HYP), []) is True
