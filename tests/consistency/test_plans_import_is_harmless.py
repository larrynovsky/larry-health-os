"""Импорт файла из plans/ с контрактом ничего не делает: check_contracts.py импортирует их все подряд.

01.01.2027 импорт скрипта мутаций запустил сами мутации и оставил в рабочей копии испорченную строку.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ACTS = (ast.For, ast.While, ast.With, ast.Try, ast.Assert)


def _acts(source: str) -> list[int]:
    """Строки верхнего уровня, которые работают при импорте. sys.path.insert безвреден."""
    return [n.lineno for n in ast.parse(source).body if isinstance(n, ACTS)
            or isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
            and not ast.unparse(n.value.func).startswith("sys.path.")]


def test_contracted_plans_do_nothing_on_import():
    files = [ROOT / "plans" / f"{c.stem}.py" for c in (ROOT / "contracts" / "plans").glob("*.json")]
    files = [f for f in files if f.exists()]
    assert len(files) > 20, "сторож никого не видит"
    bad = {f.name: a for f in files if (a := _acts(f.read_text(encoding="utf-8")))}
    assert not bad, f"работают при импорте, спрячь под if __name__ == '__main__': {bad}"


@pytest.mark.parametrize("code, acts", [("for x in []:\n    pass", True), ("main()", True), ("assert f()", True),
                                        ("import sys\nsys.path.insert(0, 'a')\nA = 1", False),
                                        ("if __name__ == '__main__':\n    main()", False)])
def test_judge_knows_the_difference(code, acts):
    assert bool(_acts(code)) is acts
