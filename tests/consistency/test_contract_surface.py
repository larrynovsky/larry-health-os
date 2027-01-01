"""Поверхность каждого сайдкар-контракта совпадает с кодом — при каждом прогоне, не только при рождении
модуля (решение владельца 31.12). Тот же движок судит соседние проекты их тестами.

31.12 расходились 37 контрактов из 144: функции добавляли, контракт не трогали (например,
calendar_client.travel_absence_line, gp_context.judge_absence_claims). Синтетика — в tmp, вымышлена.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from project_context import surface

pytestmark = pytest.mark.consistency
ROOT = Path(__file__).resolve().parents[2]


def test_все_контракты_репозитория_сходятся_с_кодом():
    text, code = surface.surface_report(str(ROOT))
    assert code == 0, text


def _repo(tmp_path, files, contracts):
    for rel, src in files.items():
        p = tmp_path / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(src)
    for rel, sc in contracts.items():
        p = tmp_path / "contracts" / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(json.dumps(sc))
    return str(tmp_path)


SRC = "import os\nfrom x import y as z\ntry:\n    from q import w\nexcept ImportError:\n    w = None\nK = 1\n" \
      "def a(): pass\ndef b(): pass\ndef _p(): pass\nclass C: pass\n"


def test_обе_стороны_расхождения_и_формы_записей(tmp_path):
    root = _repo(tmp_path, {"m.py": SRC, "pkg/inner/n.py": "def run(): pass\n", "s.sh": "echo\n"},
                 {"m.json": {"module": "m", "public": ["a", "b(x) -> [причины]", "K", "C", "z", "w", "--selftest", "m.py tick | stale"]},
                  "gone.json": {"module": "gone", "public": ["a"]},
                  "less.json": {"module": "m", "public": ["a"]},
                  "pkg/n.json": {"module": "pkg/n", "public": ["mirror.run(argv)", "nope"]},
                  "s.json": {"module": "s.sh", "public": ["x"]}})
    drift, skipped, bad = surface.surface_drift(root)
    got = {k: (m, u) for k, m, u in drift}
    assert "gone" in got and got["gone"][0] == ["<модуля нет>"]
    assert got["pkg/n"] == (["nope"], [])                  # ключ без промежуточного каталога найден, «nope» нет
    assert skipped == [("s.sh", "не один Python-модуль")] and not bad
    # «m» объявлен двумя сайдкарами по одному ключу — ридер держит один; оба исхода видны по отдельности:
    full = surface.surface_drift(_repo(tmp_path / "2", {"m.py": SRC}, {"m.json": {"module": "m", "public": [
        "a", "b(x) -> [причины]", "K", "C", "z", "w", "--selftest", "m.py tick | stale"]}}))[0]
    assert full == []                                        # приватное, классы, импорты, команды — не шум
    short = surface.surface_drift(_repo(tmp_path / "3", {"m.py": SRC}, {"m.json": {"module": "m", "public": ["a"]}}))[0]
    assert short == [("m", [], ["b"])]                        # публичная функция не объявлена
    assert surface.surface_report(_repo(tmp_path / "4", {"m.py": SRC}, {"m.json": {"module": "m", "public": ["a", "b"]}}))[1] == 0
    assert surface.surface_report(root)[1] == 1


def test_битый_сайдкар_краснеет(tmp_path):
    (tmp_path / "contracts").mkdir(); (tmp_path / "contracts/x.json").write_text("{")
    text, code = surface.surface_report(str(tmp_path))
    assert code == 1 and "битый сайдкар" in text
