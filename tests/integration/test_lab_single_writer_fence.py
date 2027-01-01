"""Инвариант единственного писателя канона lab_results (BL-LAB-CANON-1).

Primary-Based Protocol (Таненбаум §7.5): канон принадлежит vision-пайплайну
(lab_backfill→lab_promote, source=doc:). Старый biochemical-JSON writer заглушён,
иначе он воскрешает мусор (потеря точки + дубли _2/_594) при каждом прогоне —
ровно инцидент 2026-07-04 05:30, когда 315 строк мусора легли поверх чистого канона.

Два уровня:
- фенс: import_biochemical_json не пишет lab_results (escape-hatch не открывает);
- СЦЕНАРНЫЙ: чистый канон → старый путь → канон не тронут (ловит 05:30).
Датчик check_lab_single_writer удалён 07.10: строку без класса источника теперь отбивает
триггер канона, сценарий — в tests/unit/test_canon_provenance.py.
"""
import json

import pytest


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("HEALTH_DATA_DIR", str(tmp_path / "health"))
    monkeypatch.setenv("ALLOW_WRITE_NONPRIMARY", "1")
    monkeypatch.delenv("HEALTH_ALLOW_BIOCHEMICAL_LABWRITE", raising=False)
    (tmp_path / "health" / "data").mkdir(parents=True)
    import health_db
    monkeypatch.setattr(health_db, "DB_PATH", tmp_path / "health" / "data" / "health.db")
    health_db.init_db()
    with health_db.get_conn() as c:
        # created_at — паритет с боевой схемой по колонкам (сторож дрейфа фикстуры
        # сравнивает список ТАБЛИЦ, колонок не видит).
        c.execute("""CREATE TABLE IF NOT EXISTS lab_results(
            id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, source TEXT,
            test_name TEXT, value REAL, value_text TEXT, unit TEXT,
            ref_low REAL, ref_high REAL, status TEXT,
            created_at TEXT DEFAULT (datetime('now')))""")
        c.commit()
    return health_db


def _canon_count(db):
    with db.get_conn() as c:
        return c.execute("SELECT COUNT(*) FROM lab_results").fetchone()[0]


def _bio_file(tmp_path, date, results):
    d = tmp_path / "health" / "data" / "biochemical" / date[:7]
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{date}_CBC_chemistry.json"
    f.write_text(json.dumps({"date": date, "results": results}), encoding="utf-8")
    return f


# ── фенс на единственной точке вставки ──

def test_fence_hard_blocks_biochemical_write(db, tmp_path):
    # ЖЁСТКИЙ БЛОК (design-принцип #1: без escape-hatch — хатч был бы вектором
    # воскрешения). Ре-импорт лаб-данных только через lab_backfill→lab_promote.
    f = _bio_file(tmp_path, "2001-02-03", {"RDW": {"value": 125.0}})  # decimal-loss мусор
    with pytest.raises(RuntimeError, match="РЕТАЙРНУТ|lab_promote"):
        db.import_biochemical_json(str(f))
    assert _canon_count(db) == 0        # канон не тронут


def test_no_env_hatch_reopens_writer(db, tmp_path, monkeypatch):
    # никакой env-переменной не должно снова открывать старый путь (в т.ч. если
    # глобальный env её выставит, как HEALTH_MULTITENANT)
    monkeypatch.setenv("HEALTH_ALLOW_BIOCHEMICAL_LABWRITE", "1")
    f = _bio_file(tmp_path, "2001-02-03", {"RDW": {"value": 12.5}})
    with pytest.raises(RuntimeError):
        db.import_biochemical_json(str(f))
    assert _canon_count(db) == 0


# ── СЦЕНАРНЫЙ: воспроизводит инцидент 05:30 ──

def test_old_path_cannot_resurrect_garbage(db, tmp_path):
    # чистый канон = только vision-пайплайн (source=doc:)
    with db.get_conn() as c:
        c.execute("INSERT INTO lab_results(date,source,test_name,value) "
                  "VALUES('2001-02-03','doc:lab 03.02.01.pdf','RDW',12.5)")
        c.commit()
    # старый путь шёл по biochemical/ (полный дублей-мусора) и импортировал каждый файл.
    # Обход каталога (import_all_biochemical) удалён 2027-01-01: за фенсом он мог только
    # писать по предупреждению на файл. Сценарий бьёт в единственную точку вставки.
    # Даты и значения выдуманы.
    garbage = [
        _bio_file(tmp_path, "2001-02-03", {"RDW": {"value": 125.0}, "RBC": {"value": 0.0}}),
        _bio_file(tmp_path, "2001-03-04", {"MCH": {"value": 271.0}}),
    ]
    for f in garbage:
        with pytest.raises(RuntimeError, match="РЕТАЙРНУТ|lab_promote"):
            db.import_biochemical_json(str(f))   # фенс: ничего не импортировано
    # канон нетронут: одна чистая doc:-строка, мусор не воскрес
    with db.get_conn() as c:
        rows = c.execute("SELECT source,value FROM lab_results").fetchall()
    assert len(rows) == 1
    assert rows[0]["source"].startswith("doc:")
    assert rows[0]["value"] == 12.5
