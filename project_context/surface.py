"""project_context.surface — поверхность ВСЕХ сайдкар-контрактов совпадает с кодом (решение владельца 31.12).

dispgate (K1) сверяет поверхность только при рождении модуля. Дальше код и контракт расходились
молча: 31.12 у 37 из 144 контрактов health_scripts публичные функции модуля не были объявлены
(функции добавляли, контракт не трогали). Эта проверка гоняется в наборе тестов каждого проекта,
который пользуется движком, и судит каждый контракт при каждом прогоне, в обе стороны:
  - объявлено, но в модуле нет (имя не определено и не импортировано на верхнем уровне);
  - публичная функция модуля (модульная функция без `_`, та же граница, что у K1) не объявлена.
Запись в `public` — имя («judge») или строка вызова («judge(x) -> [причины]», «mirror.main(argv)»):
берётся имя перед первой скобкой. Строки команд («--selftest», «keeper.py tick | stale») — не имена,
не судятся. Контракты не на Python-модуль (.sh, «a.py + b.py») не судятся и перечисляются отдельно.

ГРАНИЦА: сверяются ИМЕНА. Делает ли функция обещанное, судят тесты из поля oracle.
"""
import ast
import os
import re

from project_context import indexer
from project_context.dispgate import _module_publics   # одна граница «публичного» с K1

_CALL = re.compile(r"([^\W\d]\w*)\s*\(")
_NAME = re.compile(r"[^\W\d]\w*")   # имена в Python бывают и кириллицей


def declared_name(entry):
    """Имя из записи `public`; None — запись не имя (строка команды)."""
    if not isinstance(entry, str):
        return None
    e = entry.strip()
    if _NAME.fullmatch(e):
        return e
    m = _CALL.search(e)
    return m[1] if m and not e.startswith("-") else None


def _defined(nodes):
    out = set()
    for n in nodes:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, ast.Assign):
            out |= {x.id for t in n.targets for x in ast.walk(t) if isinstance(x, ast.Name)}
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            out.add(n.target.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            out |= {(a.asname or a.name).split(".")[0] for a in n.names}
    return out


def _top_names(tree):
    """Имена верхнего уровня, включая условные (`if`/`try` на верхнем уровне: «try: from x import y»)."""
    out = _defined(tree.body)
    for n in tree.body:
        if isinstance(n, (ast.If, ast.Try)):
            out |= _defined(c for c in ast.walk(n) if c is not n)
    return out


def _module_file(root, key):
    """Файл модуля по ключу контракта; ("skip", причина) — не Python-модуль; None — модуля нет."""
    k = key.strip()
    if " " in k or (os.path.splitext(k)[1] not in ("", ".py")):
        return ("skip", "не один Python-модуль")
    base = k[:-3] if k.endswith(".py") else k
    for cand in (base + ".py", os.path.join(base, "__init__.py")):
        if os.path.isfile(os.path.join(root, cand)):
            return cand
    # Ключ без промежуточного каталога («case_method/case» при файле case_method/method/case.py):
    # единственный файл с этим именем под каталогом ключа. Не единственный — модуль не найден.
    top, name = os.path.dirname(base), os.path.basename(base) + ".py"
    hits = [os.path.relpath(os.path.join(dp, name), root) for dp, dirs, files in os.walk(os.path.join(root, top))
            if name in files and not any(p in dp for p in ("/.git", "__pycache__", "/tests", "/node_modules"))]
    return hits[0] if len(hits) == 1 else None


def surface_drift(root="."):
    """-> (расхождения [(ключ, нет_в_модуле, не_объявлено)], не судились [(ключ, причина)], битые сайдкары)."""
    sidecars, bad = indexer.contract_sidecars(root)
    drift, skipped = [], []
    for key, sc in sorted(sidecars.items()):
        f = _module_file(root, key)
        if isinstance(f, tuple):
            skipped.append((key, f[1]))
            continue
        if f is None:
            drift.append((key, ["<модуля нет>"], []))
            continue
        tree = ast.parse(open(os.path.join(root, f), encoding="utf-8").read())
        names = [declared_name(x) for x in (sc.get("public") or [])]
        declared = {n for n in names if n}
        missing = sorted(declared - _top_names(tree))
        undeclared = sorted(_module_publics(tree) - declared)
        if missing or undeclared:
            drift.append((key, missing, undeclared))
    return drift, skipped, bad


def surface_report(root="."):
    """Текст для человека и код выхода: 0 — всё сходится, 1 — расхождения или битые сайдкары."""
    drift, skipped, bad = surface_drift(root)
    lines = [f"{k}: в модуле нет {m}" if m else "" for k, m, _ in drift if m] + \
            [f"{k}: не объявлено в контракте {u}" for k, _, u in drift if u] + \
            [f"битый сайдкар: {b}" for b in bad]
    lines += [f"не судится: {k} ({why})" for k, why in skipped]
    ok = not drift and not bad
    lines.append(f"контракты: расхождений {len(drift)}, битых {len(bad)}, не судились {len(skipped)}")
    return ("\n".join(lines), 0 if ok else 1)
