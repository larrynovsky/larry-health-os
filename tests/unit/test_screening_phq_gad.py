"""PHQ-9 и GAD-7 (решение владельца 27.12): официальный русский текст Pfizer, ежемесячно; PHQ-9 п.9 ≥1 —
сразу сообщение человеку (on_answer) и отметка врачу (status_at_raw → status 'high' → ⚠️ в отчёте к визиту)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCREENING = Path(__file__).resolve().parents[2] / "methodology" / "instruments" / "screening"


def _load(name):
    return json.loads((SCREENING / f"{name}.json").read_text(encoding="utf-8"))


def test_catalog_shape_official_text_and_scoring():
    phq, gad = _load("phq9"), _load("gad7")
    assert [len(phq["items"]), len(gad["items"])] == [9, 7]
    for ins, n in ((phq, 9), (gad, 7)):
        assert ins["response_scale"]["min"] == 0 and ins["response_scale"]["max"] == 3
        assert ins["validation_status"] == "official_translation_ru" and "sha256" in ins["source"]
        total = next(s for s in ins["subscales"] if s["id"] == "total")
        assert total["items"] == [f"q{i}" for i in range(1, n + 1)]
        assert all(i["text"].strip() for i in ins["items"])
    assert "причинить себе" in phq["items"][8]["text"]
    assert phq["items"][8]["on_answer"]["min"] == 1
    assert not any("on_answer" in i for i in phq["items"][:8] + gad["items"])


def test_item9_reply_only_when_nonzero():
    import assessment_dialog as ad
    q9 = _load("phq9")["items"][8]
    assert ad._on_answer(q9, 0) == ""
    msg = ad._on_answer(q9, 1)
    assert "врач" in msg and "визит" in msg
    assert ad._on_answer(q9, 3) == msg
    assert ad._on_answer(_load("gad7")["items"][0], 3) == ""


def test_item9_flag_reaches_lab_results_and_score_text(db, tmp_path, monkeypatch):
    """Путь от ответа до записи, которую видит отчёт к визиту: импорт файла сессии → строка phq9_selfharm 'high'."""
    import assessment_importer as ai
    cat = tmp_path / "instruments"
    cat.mkdir()
    shutil.copy(SCREENING / "phq9.json", cat / "phq9.json")
    monkeypatch.setattr(ai, "INSTRUMENTS_DIR", cat)
    for day, q9 in (("2026-12-01", 0), ("2026-12-27", 1)):
        answers = {f"q{i}": 1 for i in range(1, 9)} | {"q9": q9}
        p = tmp_path / f"s{day}.json"
        p.write_text(json.dumps({"instrument_id": "phq9", "assessment_date": day, "raw_responses": answers}))
        assert ai.import_file(p) is True
    rows = {(r["date"], r["test_name"]): r["status"] for r in db.fetchall(
        "SELECT date, test_name, status FROM lab_results WHERE source='instrument:phq9'")}
    assert rows[("2026-12-01", "phq9_selfharm")] is None
    assert rows[("2026-12-27", "phq9_selfharm")] == "high"
    assert rows[("2026-12-27", "phq9_total")] is None
    text = ai.describe_scores("phq9", {"total": 9 / 27 * 100, "selfharm": 100 / 3})
    assert "9 из 27" in text and "лёгкая" in text and "пункт 9" in text
    assert "пункт 9" not in ai.describe_scores("phq9", {"total": 8 / 27 * 100, "selfharm": 0.0})
