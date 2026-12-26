"""Датчик затора промоута: чистая логика integrity_tests.promotion_backlog.

Проверяется, что возраст ожидающих строк считается верно,
а неизвестный возраст не выглядит
как нулевой (иначе датчик молчал бы именно тогда, когда данные битые).

RST: позитив раздельно по каждой ветке + границы, которые счастливый прогон
на живом каноне не покажет.
"""
from __future__ import annotations

from datetime import date

import pytest

import integrity_tests as it

pytestmark = pytest.mark.unit

TODAY = date(2026, 7, 29)


def test_empty_staging_is_not_a_backlog():
    assert it.promotion_backlog([], [], TODAY) == (0, None, None)


def test_row_already_in_canon_does_not_wait():
    canon = [("2026-07-17", "HGB")]
    staging = [("2026-07-17", "HGB", "2026-06-30 06:12:38")]
    assert it.promotion_backlog(canon, staging, TODAY) == (0, None, None)


def test_row_absent_from_canon_waits_and_ages():
    staging = [("2026-07-17", "HGB", "2026-06-30 06:12:38")]
    n, oldest, age = it.promotion_backlog([], staging, TODAY)
    assert (n, oldest) == (1, "2026-06-30")
    assert age == 29


def test_oldest_wins_not_newest():
    """Возраст затора — по самой СТАРОЙ строке. Взять свежую значило бы
    отчитаться о заторе как о вчерашнем."""
    staging = [("2026-07-17", "HGB", "2026-07-28 10:00:00"),
               ("2026-07-17", "WBC", "2026-06-30 06:12:38")]
    n, oldest, age = it.promotion_backlog([], staging, TODAY)
    assert (n, oldest, age) == (2, "2026-06-30", 29)


def test_name_matching_goes_through_canon_normalisation():
    """Канон и staging пишут имя по-разному; сравнение обязано идти через
    lab_canon.normalize, иначе датчик объявит затором уже промоученное."""
    canon = [("2026-07-17", "  hgb ")]
    staging = [("2026-07-17", "HGB", "2026-06-30 06:12:38")]
    assert it.promotion_backlog(canon, staging, TODAY)[0] == 0


def test_broken_timestamp_reports_unknown_age_not_zero():
    """Ключевая ветка: битый created_at даёт возраст None, а НЕ 0.
    Ноль означал бы «затора нет» — датчик замолчал бы ровно на тех данных,
    из-за которых его и заводили."""
    staging = [("2026-07-17", "HGB", "не дата")]
    n, oldest, age = it.promotion_backlog([], staging, TODAY)
    assert n == 1
    assert age is None


def test_threshold_constant_is_wired_and_sane():
    """Порог существует между ежедневной обработкой и месяцем молчания."""
    assert 1 <= it.PROMOTION_BACKLOG_DAYS <= 14


# ── night_repair 6697f4d6 (25.11): придержанное гейтом и спорное — не затор ──
# Выдуманные строки; форма — та, что отдают lab_promote.prepare/split_groups.

def _row(date_, name, cname=None, specimen="blood", created="2031-07-01"):
    return {"date": date_, "canonical_name": name, "_cname": cname or name,
            "_specimen": specimen, "created_at": created}


def test_held_by_gate_is_named_not_counted_as_backlog():
    blocked = [(_row("2031-07-01", "Her2"), "no-unit"), (_row("2031-07-01", "CEP17"), "no-unit")]
    backlog, held, n_conf = it.split_backlog([], [], blocked, [])
    assert backlog == [] and n_conf == 0
    assert sorted(n for n, _d in held["no-unit"]) == ["CEP17", "Her2"]


def test_accepted_canon_is_subtracted_from_held_and_backlog():
    blocked = [(_row("2031-07-01", "LDL"), "no-unit")]
    kept = [_row("2031-07-02", "HDL")]
    canon = [("2031-07-01", "LDL"), ("2031-07-02", "HDL")]
    assert it.split_backlog(canon, kept, blocked, []) == ([], {}, 0)


def test_conflict_group_members_are_separated_from_backlog():
    kept = [_row("2031-07-03", "Ferritin"), _row("2031-07-03", "Ferritin"),
            _row("2031-07-04", "Iron", created="2031-07-04")]
    conflicts = [{"date": "2031-07-03", "canonical": "Ferritin", "specimen": "blood"}]
    backlog, held, n_conf = it.split_backlog([], kept, [], conflicts)
    assert n_conf == 2 and held == {}
    assert backlog == [("2031-07-04", "Iron", "2031-07-04")]


def test_reason_with_detail_is_grouped_by_its_head():
    blocked = [(_row("2031-07-05", "X"), "unknown-qualitative:что-то (словарь и правило: docs/...)")]
    _b, held, _n = it.split_backlog([], [], blocked, [])
    assert list(held) == ["unknown-qualitative:что-то"]
