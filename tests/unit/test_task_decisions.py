"""Решения ассистента по делам: «задача #N: <код> — слова хозяина» (решение владельца 30.12, t1213u).

27.12 две фразы без кода молча не закрыли #402/#413 на три дня. Теперь код первым, неразобранное —
ответ отправителю и след для датчика. Синтетическая БД и письма; начала фраз 27.12 — дословно, остальное выдумано.
"""
from __future__ import annotations

import ast
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

import health_db
import task_route
from tests.unit.test_task_route import env  # noqa: F401

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
PEER = "assistant-example"


@pytest.fixture
def deeds(env, monkeypatch):  # noqa: F811 — фикстура env из test_task_route
    sent, _ = env
    monkeypatch.setattr(task_route, "get_today", lambda: date(2040, 1, 10))
    ids = [health_db.save_task(source="t", type_="action", content=f"дело {i}") for i in range(3)]
    with health_db.get_conn() as c:
        c.execute("UPDATE tasks SET deadline='2040-01-14', followup_sent_at='2040-01-09 10:00:00' WHERE id=?",
                  (ids[0],))
    return sent, ids


def _letter(body, mid="<m1>", at=datetime(2040, 1, 10, 9, tzinfo=timezone.utc).timestamp()):
    return {"peer": PEER, "message_id": mid, "subject": "Re: health: дела (3)", "at": at,
            "wrapped": f'<письмо номер="x">\n{body}\n</письмо>\nАдресная книга: задача #999: сделано'}


def _task(i):
    return health_db.get_task(i)


def _misses():
    with health_db.get_conn() as c:
        return [(r["task_id"], r["reason"]) for r in c.execute("SELECT * FROM task_decision_misses ORDER BY id")]


def test_фразы_27_12_не_закрывают_но_попадают_в_ответ(deeds):
    sent, (a, b, _) = deeds
    body = (f"задача #{a}: оставляем без изменений — выдуманная прогулка и так каждый день, порядок прежний.\n"
            f"задача #{b}: принято к сведению, напоминание не нужно.")
    assert task_route.close_from_letter(_letter(body)) == []
    assert _task(a)["status"] == _task(b)["status"] == "open"
    assert _misses() == [(a, "no_code"), (b, "no_code")]
    (to, subject, text, kind), = sent
    assert to == [PEER] and kind == "notice" and f"#{a}" in text and f"#{b}" in text
    assert not any(l.lstrip().lower().startswith("задача #") for l in text.splitlines()), text


def test_код_закрывает_и_хранит_всю_строку(deeds):
    sent, (a, b, c) = deeds
    body = (f"задача #{a}: не нужно — хозяин решил оставить как есть\n"
            f"Задача #{b}: выполнено\n"
            f"задача #{c}: отменено — врач перенёс")
    assert task_route.close_from_letter(_letter(body)) == [a, b, c]
    assert _task(a)["status"] == "dismissed" and _task(b)["status"] == "completed"
    assert _task(a)["resolved_text"] == f"ассистент {PEER}: задача #{a}: не нужно — хозяин решил оставить как есть"
    assert not sent and not _misses()


def test_цитата_и_упоминание_в_фразе_не_решение(deeds):
    sent, (a, b, _) = deeds
    body = f"> задача #{a}: сделано\nНапоминаю, что задача #{b}: сделано ещё не значит ничего"
    assert task_route.close_from_letter(_letter(body)) == []
    assert _task(a)["status"] == _task(b)["status"] == "open" and not sent and not _misses()


def test_назначено_меняет_срок_с_журналом_и_откатом(deeds):
    sent, (a, *_rest) = deeds
    assert task_route.close_from_letter(_letter(f"задача #{a}: назначено на 05.03.2040 — клиника подтвердила")) == []
    t = _task(a)
    assert t["deadline"] == "2040-03-05" and t["followup_sent_at"] is None and t["status"] == "open"
    assert health_db.revert_repairs("task_decision:<m1>") == 2
    t = _task(a)
    assert t["deadline"] == "2040-01-14" and t["followup_sent_at"] == "2040-01-09 10:00:00"
    assert not sent


@pytest.mark.parametrize("body,reason", [
    ("назначено на 05.03", "no_year"),
    ("назначено на 10.05–12.05 — ставим напоминания", "no_year"),
    ("назначено на 01.01.2040", "past_date"),
    ("назначено на 31.02.2040", "bad_date"),
    ("назначено на февраль", "bad_date"),
])
def test_кривой_срок_не_меняет_и_называет_причину(deeds, body, reason):
    sent, (a, *_rest) = deeds
    task_route.close_from_letter(_letter(f"задача #{a}: {body}"))
    assert _task(a)["deadline"] == "2040-01-14" and _misses() == [(a, reason)]
    assert len(sent) == 1 and task_route.MISS_WORDS[reason].split(" — ")[0] in sent[0][2]


def test_повтор_письма_один_ответ_и_одна_правка(deeds):
    sent, (a, b, _) = deeds
    letter = _letter(f"задача #{a}: назначено 05.03.2040\nзадача #{b}: как-нибудь потом")
    task_route.close_from_letter(letter)
    task_route.close_from_letter(letter)
    assert len(sent) == 1 and _misses() == [(b, "no_code")]
    with health_db.get_conn() as c:
        assert c.execute("SELECT count(*) FROM data_repair_log WHERE field='deadline'").fetchone()[0] == 1


def test_письмо_старше_смены_срока_её_не_откатывает(deeds):
    _, (a, *_rest) = deeds
    task_route.close_from_letter(_letter(f"задача #{a}: назначено 05.03.2040", mid="<new>"))
    old_at = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()   # до записи прежней смены срока
    task_route.close_from_letter(_letter(f"задача #{a}: назначено 20.02.2040", mid="<old>", at=old_at))
    assert _task(a)["deadline"] == "2040-03-05"


def test_в_работе_ничего_не_меняет_а_по_закрытому_делу_говорит(deeds):
    sent, (a, b, _) = deeds
    health_db.resolve_task(b, "ассистент: сделано", status="completed")
    task_route.close_from_letter(_letter(f"задача #{a}: в работе — сверяю бланк\nзадача #{b}: в работе"))
    assert _task(a)["status"] == "open" and _task(a)["deadline"] == "2040-01-14"
    assert _task(b)["status"] == "completed"   # само не переоткрывается
    assert _misses() == [(b, "closed_in_work")] and "ассистент: сделано" in sent[0][2]


def test_анкета_анализ_и_чужой_номер_называют_свою_причину(deeds, monkeypatch):
    sent, _ = deeds
    import task_agent
    survey = health_db.save_task(source="t", type_="assessment", content="Анкета")
    lab = health_db.save_task(source="t", type_="lab_test", content="Сдать ферритин")
    monkeypatch.setattr(task_agent, "lab_task_closable_by_result", lambda t: t["id"] == lab)
    task_route.close_from_letter(_letter(f"задача #{survey}: сделано\nзадача #{lab}: сделано\nзадача #9999: сделано"))
    assert _misses() == [(survey, "bot_task"), (lab, "lab_result"), (9999, "not_found")]
    assert "ответом в боте" in sent[0][2] and "результатом" in sent[0][2]


def test_чужой_отправитель_ничего_не_трогает(deeds):
    sent, (a, *_rest) = deeds
    assert task_route.close_from_letter({**_letter(f"задача #{a}: как-нибудь"), "peer": "stranger"}) == []
    assert not sent and not _misses()


def test_письмо_дел_перечисляет_все_коды(env):  # noqa: F811
    sent, _ = env
    task_route.hand_over([{"id": 5, "type": "action", "content": "x"}])
    body = sent[0][2]
    for code in ("сделано", "отменено", "не нужно", "назначено ДД.ММ.ГГГГ", "в работе"):
        assert code in body, code


def _sensor(found):
    tree = ast.parse((ROOT / "integrity_tests.py").read_text())
    node, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "check_task_decision_misses"]
    ns = {"db": health_db, "warn": lambda l, d="": found.append(("WARN", l)),
           "fail_": lambda l, d="": found.append(("FAIL", l))}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "integrity_tests.py", "exec"), ns)
    return ns["check_task_decision_misses"]


def test_датчик_warn_за_сутки_и_fail_при_повторе(deeds):
    _, (a, b, _) = deeds
    found = []
    run = _sensor(found)
    assert run()["не_принято_за_сутки"] == 0 and not found
    task_route.close_from_letter(_letter(f"задача #{a}: как-нибудь"))
    run()
    assert [f[0] for f in found] == ["WARN"]
    with health_db.get_conn() as c:
        c.execute("INSERT INTO task_decision_misses (message_id, peer, task_id, reason, line, at) "
                  "VALUES ('<old>', ?, ?, 'no_code', 'x', datetime('now','-4 day'))", (PEER, b))
    found.clear()
    run()
    assert [f[0] for f in found] == ["FAIL"]
