"""proposals_db.py — доменный модуль proposals. Вынесен из health_db.py (Поток C, strangler-фасад)."""
from __future__ import annotations

import json
import i18n
import os
import logging
from datetime import date, timedelta
from pathlib import Path

from _time_inject import get_today

log = logging.getLogger(__name__)


def get_pending_proposals() -> list[dict]:
    """Возвращает все неподтверждённые пропозалы."""
    with _hdb.get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM problem_list_proposals
            WHERE status='pending'
            ORDER BY created_at DESC
        """).fetchall()
    return [dict(r) for r in rows]


# Ритм outbox предложений (job бота). Один дом: его читают регистрация job'а и датчик
# недоставки — порог датчика производный от ритма, своего числа у датчика нет.
DELIVERY_EVERY_S = 300


def get_undelivered_proposals() -> list[dict]:
    """Ждущие решения человека и ещё не доставленные ему (delivered_at IS NULL), старые первыми."""
    with _hdb.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM problem_list_proposals WHERE status='pending' AND delivered_at IS NULL "
            "ORDER BY created_at, id").fetchall()
    return [dict(r) for r in rows]


def stuck_undelivered_proposals() -> tuple[int, list[int]]:
    """(ждут и не доставлены всего, id застрявших дольше двух ритмов outbox).

    Чистое ядро датчика integrity_tests.check_proposals_delivered (сам integrity_tests
    импортировать нельзя — импорт исполняет весь ночной монитор). Порог производный от
    DELIVERY_EVERY_S: один пропущенный запуск плюс запас на рестарт бота."""
    limit_days = 2 * DELIVERY_EVERY_S / 86400
    with _hdb.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, julianday('now') - julianday(created_at) AS age "
            "FROM problem_list_proposals WHERE status='pending' AND delivered_at IS NULL"
        ).fetchall()
    return len(rows), [r["id"] for r in rows if (r["age"] or 0) > limit_days]


def mark_proposal_delivered(proposal_id: int, tg_message_id: int | None) -> None:
    """Квитанция доставки — ставится ПОСЛЕ успешной отправки (отказ оставляет в outbox)."""
    with _hdb.get_conn() as conn:
        conn.execute("UPDATE problem_list_proposals SET delivered_at=datetime('now'), "
                     "tg_message_id=? WHERE id=?", (tg_message_id, proposal_id))


_FIELD_LABELS = {"notes": "proposals.field.notes", "description": "proposals.field.description", "watch_trigger": "proposals.field.watch_trigger",
                 "watch_deadline": "proposals.field.watch_deadline", "status": "proposals.field.status", "priority": "proposals.field.priority"}


def _clip(v, n: int = 400) -> str:
    t = " ".join(str(v if v is not None else "—").split())
    return t if len(t) <= n else t[:n - 1] + "…"


def _documents_against(conn, text: str) -> list:
    """[(дата, имя)] документов медкарты, отвечающих на «нет / не зафиксировано» в тексте."""
    import gp_context
    import profile_reconciler
    if not text.strip():
        return []
    cols = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
    if not {"effective_date", "notes"} <= cols:
        return []          # медкарты нет (свежая установка) — отвечать нечем
    att = "attachments" if "attachments" in cols else "NULL"
    docs = []
    for r in conn.execute(f"SELECT effective_date, notes, {att} FROM events"):
        name = profile_reconciler.document_name(r[1], r[2])
        if name:
            docs.append((r[0], name))
    return sorted(gp_context.documents_answering_absence(text, docs), reverse=True)  # свежие первыми


def format_proposal_card(prop: dict) -> str:
    """Текст карточки предложения — ПРОСТОЙ текст, без разметки. Один дом для outbox и /report.

    Разметки нет намеренно (2026-09-23): первая живая доставка отбилась у всех 14 карточек
    «Can't parse entities» — в тексте модели бывают «_», «*», «`».

    Правка существующей проблемы называет проблему по названию, поле — по-русски,
    и показывает «сейчас» ИЗ БАЗЫ, а не old_value модели. Независимо выдуманный
    пример формы: «Демо-карточка; описание; сейчас: черновик → предложено: уточнить».
    Одного идентификатора и обрезанного текста недостаточно для различения правки
    и нового предложения."""
    import json as _j
    from _fmt_helpers import fmt_label
    rep = prop.get("repeats") or 1
    rep_s = i18n.t("proposals.repeat", count=rep) if rep > 1 else ""
    changes = _j.loads(prop["proposed"])
    if isinstance(changes, dict):
        changes = [changes]
    # Предложение куратора литературы — не правка списка, а статья к обсуждению: своя шапка
    # и свой текст (01.10: карточка такого типа выходила пустой — «предложение ничего не изменит»,
    # суть/обоснование/статья не печатались вовсе, а «Применить» список не меняет).
    lit = bool(changes) and all(c.get("action") == "literature_review_required" for c in changes)
    head = "proposals.lit.heading" if lit else "proposals.heading"
    lines = [i18n.t(head, source=prop['source'], repeat=rep_s), ""]
    with _hdb.get_conn() as conn:
        for ch in changes:
            action = ch.get("action", "")
            pid = ch.get("problem_id", "?")
            row = conn.execute("SELECT * FROM problem_list WHERE problem_id=?", (pid,)).fetchone()
            row = dict(row) if row else None
            if action == "literature_review_required":
                if row:
                    lines.append(i18n.t("proposals.lit.about", title=_clip(row.get("title"), 90)))
                lines.append(i18n.t("proposals.lit.summary", summary=_clip(ch.get("summary"), 400)))
                if ch.get("rationale"):
                    lines.append(i18n.t("proposals.reason", reason=_clip(ch["rationale"], 300)))
                if ch.get("source_title") or ch.get("source_pmid"):
                    lines.append(i18n.t("proposals.lit.source", title=_clip(ch.get("source_title"), 150),
                                        pmid=ch.get("source_pmid") or "—"))
                continue
            if action == "add":
                import problems_db as _pdb
                nv = _pdb._add_fields(ch)
                lines.append(i18n.t("proposals.new", title=nv.get('title') or _clip(nv.get('description'), 140) or ''))
                _plain = nv.get("plain_summary")
                if _plain:
                    lines.append(i18n.t("proposals.plain", summary=_clip(_plain, 300)))
            elif row is None:
                lines.append(i18n.t("proposals.missing", problem_id=pid, action=action,
                                    old=_clip(ch.get('old_value'), 120), new=_clip(ch.get('new_value'), 200)))
            else:
                closed = i18n.t("proposals.closed") if row.get("status") == "resolved" else ""
                lines.append(f"📝 «{_clip(row.get('title'), 90)}»{closed}")
                if action == "resolve":
                    lines.append(i18n.t("proposals.resolve"))
                else:
                    fld = ch.get("field") or ("status" if action == "update_status" else "")
                    lines.append(i18n.t("proposals.change",
                                        field=i18n.t(_FIELD_LABELS[fld]) if fld in _FIELD_LABELS else (fld or action)))
                    current = fmt_label(row.get(fld), "problems.status") if fld == "status" else _clip(row.get(fld))
                    lines.append(i18n.t("proposals.current", value=current))
                    whole = i18n.t("proposals.replace_all") if fld in ("notes", "description", "watch_trigger") else ""
                    proposed = fmt_label(ch.get('new_value'), "problems.status") if fld == "status" else _clip(ch.get('new_value'))
                    lines.append(i18n.t("proposals.proposed", whole=whole, value=proposed))
            if ch.get("reason"):
                lines.append(i18n.t("proposals.reason", reason=_clip(ch['reason'], 300)))
            # Утверждение «документа нет», на которое медкарта отвечает документом, — человек
            # видит доказательство до решения (нить treatment-tails, 04.10.2026).
            claim = f"{ch.get('new_value') or ''}\n{ch.get('reason') or ''}"
            found = _documents_against(conn, claim)
            if found:
                lines.append(i18n.t("proposals.docs_exist",
                                    docs="; ".join(f"{n} ({d})" for d, n in found[:3])))
    if lit:
        lines += ["", i18n.t("proposals.lit.buttons")]
    return "\n".join(lines)


def _plains_before_write(proposal_id: int) -> dict:
    """{номер правки: простой текст} для добавлений без plain_summary — ДО транзакции записи.

    Предложения, сохранённые до 27.09, простого текста не несут; одобренные позже ложились в
    медкарту без него (замер 03.10: проблема партнёра, одобренная 02.10 из предложения 09.08,
    человек видел код проблемы). Модель зовётся вне транзакции: пока она думает, база не
    держит блокировку записи. Неудача — None, пропуск увидит check_problem_plain_summary."""
    import json as _j
    import problems_db as _pdb
    with _hdb.get_conn() as conn:
        row = conn.execute("SELECT source, proposed FROM problem_list_proposals WHERE id=?",
                           (proposal_id,)).fetchone()
    if not row:
        return {}
    out = {}
    for i, ch in enumerate(_j.loads(row["proposed"])):
        if ch.get("action") != "add":
            continue
        src = _pdb._add_fields(ch)
        if not (src.get("plain_summary") or "").strip():
            out[i] = _pdb._plain_for_add(ch, row["source"])
    return out


def apply_proposal(proposal_id: int) -> int:
    """
    Применяет пропозал: вносит изменения в problem_list.
    Возвращает количество применённых изменений.
    """
    import json as _j
    from datetime import datetime as _dt

    plains = _plains_before_write(proposal_id)
    with _hdb.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM problem_list_proposals WHERE id=?", (proposal_id,)
        ).fetchone()
        if not row:
            return 0

        changes = _j.loads(dict(row)["proposed"])
        applied = 0
        now = str(get_today())

        for i, ch in enumerate(changes):
            action = ch.get("action")

            if action == "update_status":
                conn.execute(
                    "UPDATE problem_list SET status=?, last_updated=? WHERE problem_id=?",
                    (ch["new_value"], now, ch["problem_id"])
                )
                applied += 1

            elif action == "update_field":
                field = ch.get("field")
                # Whitelist безопасных полей
                allowed = {"status", "priority", "watch_trigger",
                           "watch_deadline", "notes", "description",
                           "review_date"}
                if field in allowed:
                    val = ch["new_value"]
                    if field == "review_date" and isinstance(val, int):
                        # GP передал кол-во дней — вычисляем абсолютную дату
                        from datetime import timedelta as _td2
                        val = str(get_today() + _td2(days=val))
                    conn.execute(
                        f"UPDATE problem_list SET {field}=?, last_updated=? "
                        "WHERE problem_id=?",
                        (val, now, ch["problem_id"])
                    )
                    applied += 1

            elif action == "add":
                # GP может положить поля либо напрямую в ch, либо в ch["new_value"]
                import problems_db as _pdb
                _src = _pdb._add_fields(ch)   # new_value (словарь или строка) — единый дом слияния
                # Дубль записи (2026-09-01): не только тот же problem_id (id придумывает модель —
                # P007/<состояние>_<год>/new_<аналит>_gap за одну и ту же проблему), но и
                # живая проблема с тем же условием clinical_kb / заголовком.
                import problems_db as _pdb
                dup = _pdb.existing_problem_for(ch, conn)
                # problem_id придумывает модель и переиспользует (один id у двух разных проблем):
                # занятый id — не дубль ПРОБЛЕМЫ, а коллизия имени → свой slug из заголовка.
                _pid = _src.get("problem_id") or _src.get("id") or ""
                # NOT NULL problem_id/title/status (карточка report:05cd86): id мог прийти ключом
                # "id", заголовка и статуса модель может не дать вовсе или дать null.
                if not _src.get("title"):
                    # Описание ПЕРЕНОСИТСЯ в заголовок, а не копируется: дубль судится по
                    # title+description сохранённой строки, и копия дала бы ключ «описание описание»,
                    # не равный ключу того же предложения при повторе.
                    _d = str(_src.get("description") or "").strip()
                    _src["title"], _src["description"] = ((_d[:120], _d if len(_d) > 120 else None)
                                                          if _d else (_pid or "problem", None))
                _src["status"] = _src.get("status") or "active_monitoring"
                # Повтор ТОГО ЖЕ предложения (двойное «одобрить»): без текста ключа дубля нет,
                # а id занят этой же строкой — не коллизия имени, а уже применённая запись.
                if not dup and _pid:
                    dup = conn.execute("SELECT problem_id FROM problem_list WHERE problem_id=? "
                                       "AND source=?", (_pid, f"proposal:{proposal_id}")).fetchone()
                _taken = conn.execute("SELECT 1 FROM problem_list WHERE problem_id=?", (_pid,)).fetchone()
                if not dup and (not _pid or _taken):
                    import re as _re
                    _base = _re.sub(r"[^a-zа-яё0-9]+", "_", str(_src.get("title") or "problem").lower())[:50].strip("_") or "problem"
                    _pid, _k = _base, 2
                    while conn.execute("SELECT 1 FROM problem_list WHERE problem_id=?", (_pid,)).fetchone():
                        _pid, _k = f"{_base}_{_k}", _k + 1
                _src["problem_id"] = _pid
                exists = dup
                if not exists:
                    from datetime import timedelta as _td3
                    _rd = _src.get("review_date")
                    _rid = _src.get("review_in_days")
                    if _rid and not _rd:
                        _rd = str(get_today() + _td3(days=_rid))
                    conn.execute("""
                        INSERT INTO problem_list
                        (problem_id, title, description, status, priority,
                         domain, first_seen, last_updated, watch_trigger,
                         watch_deadline, notes, review_date, plain_summary, source)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """, (
                        _src.get("problem_id"), _src.get("title"),
                        _src.get("description"), _src.get("status", "active_monitoring"),
                        _src.get("priority", 3), _src.get("domain", "other"),
                        now, now,
                        _src.get("watch_trigger"), _src.get("watch_deadline"),
                        _src.get("reason", ""), _rd, _src.get("plain_summary") or plains.get(i),
                        f"proposal:{proposal_id}",
                    ))
                    applied += 1

            elif action == "resolve":
                conn.execute(
                    "UPDATE problem_list SET status='resolved', last_updated=? "
                    "WHERE problem_id=?",
                    (now, ch["problem_id"])
                )
                applied += 1

        conn.execute(
            "UPDATE problem_list_proposals SET status='approved', reviewed_at=datetime('now') "
            "WHERE id=?",
            (proposal_id,)
        )
        return applied


def reject_proposal(proposal_id: int, note: str = None):
    """Отклоняет пропозал без изменений в problem_list."""
    with _hdb.get_conn() as conn:
        conn.execute(
            "UPDATE problem_list_proposals "
            "SET status='rejected', reviewed_at=datetime('now'), review_note=? "
            "WHERE id=?",
            (note, proposal_id)
        )


# Source-aware пороги expiry (2026-07-06): literature_curator — низкоставочные
# advisory-предложения, релевантность статьи протухает быстрее → короче срок.
# Остальные источники — общий default (параметр days).
SOURCE_EXPIRY_DAYS = {"literature_curator": 30}


def expire_aged_proposals(days: int = 60) -> int:
    """Lifecycle: pending старше порога → 'expired'. Возврат — сколько истекло.

    Системный дренаж очереди (2026-07-04): досушивает то, что supersede-at-generation
    не ловит (literature-advisory с problem_id=null, заброшенные). Порог — source-aware
    (SOURCE_EXPIRY_DAYS, иначе days): literature релевантность протухает быстрее.
    Обратимо (статус, запись цела). Запускается в survivorship-пайплайне.
    """
    with _hdb.get_conn() as conn:
        # Возраст — от ПОСЛЕДНЕГО предложения (2026-09-01): то, что предлагают восьмую неделю,
        # не «устарело»; created_at — для строк до миграции.
        rows = conn.execute(
            "SELECT id, source, julianday('now') - julianday(COALESCE(last_proposed_at, created_at)) AS age "
            "FROM problem_list_proposals WHERE status='pending' AND source != 'allergy_stated'"  # молчание ≠ снята
        ).fetchall()
        expired = 0
        for r in rows:
            threshold = SOURCE_EXPIRY_DAYS.get(r["source"], days)
            if r["age"] is not None and r["age"] > threshold:
                conn.execute(
                    "UPDATE problem_list_proposals "
                    "SET status='expired', reviewed_at=datetime('now'), review_note=? "
                    "WHERE id=?",
                    (f'авто-expiry: >{threshold}д без реакции (lifecycle)', r["id"]),
                )
                expired += 1
        return expired


# health_db — В КОНЦЕ модуля (BL-TEST-COLLECT-ALONE-1, 2026-09-24): он ре-экспортирует функции
# этого модуля, и импорт наверху давал цикл, если модуль импортировали первым (28 из 29 доменных
# модулей). Имя _hdb нужно только внутри функций — к их вызову health_db уже загружен.
import health_db as _hdb  # noqa: E402
