"""tasks_db.py — доменный модуль tasks. Вынесен из health_db.py (Поток C, strangler-фасад)."""
from __future__ import annotations

import logging


log = logging.getLogger(__name__)

ASSISTANT_FACT_SOURCE = "assistant_fact:"


def save_task(source: str, type_: str, content: str,
              priority: str = "medium", deadline: str = None,
              source_date: str = None, reason: str = None,
              fingerprint: str = None,
              resolution_type: str = "self_managed",
              judge_verdict: str = None, judge_reason: str = None,
              origin: str = None,
              max_per_source: int | None = None,
              guard_verdicts: list[dict] | None = None) -> int | None:
    """
    Сохраняет задачу в базу.
    Если fingerprint задан и открытая задача с таким fingerprint уже есть — пропускает.
    Для source=assistant_fact:* дедупликация включает закрытые вопросы.
    max_per_source ограничивает число задач этого source во всех статусах; проверка
    и INSERT сериализованы SQLite BEGIN IMMEDIATE. Аннотация давности лабораторий
    пропускается для assistant_fact: текст чужого утверждения нельзя дополнять.
    Возвращает id новой задачи или None если пропущена как дубликат/по лимиту.

    ДВА СЛОЯ, И ИХ НЕЛЬЗЯ ПУТАТЬ (15.09, BL-JUDGE-VERDICT-UNRECORDED-1):
      `reason`        — ПУБЛИКАЦИЯ: рендерится человеку в Telegram курсивом
                        (`task_agent.format_tasks_message`).
      `judge_verdict` / `judge_reason` — ДАННЫЕ: чем машина обосновала себе, что
                        этот вопрос вообще стоит задавать. Человеку не показывается.
    Замер, ради которого разведено: у всех 23 вопросов из памяти в `reason` лежала
    одна константа, а собственная причина судьи — была в руках и терялась.

    guard_verdicts — отдельные теневые оценки пар, не адресация вопроса.
    Записываются в task_guard_journal в транзакции задачи; сбой журнала не теряет задачу.
    None — вызывающий сторожа не звал: сверку без модели делает audit_task_pairs. Пустой список —
    звал, пар нет (или сторож выключен либо упал, об этом он сказал сам).

    Совет сдать анализ получает дату последней сдачи (gp_context.annotate_lab_recency, 27.09):
    человек читает задачу, а не отчёт, и дата нужна ему здесь.
    """
    import gp_context as _gc  # лениво: gp_context импортирует health_db, а тот — этот модуль
    if not source.startswith(ASSISTANT_FACT_SOURCE):
        content = _gc.annotate_lab_recency(content)
    with _hdb.get_conn() as conn:
        if max_per_source is not None:
            if isinstance(max_per_source, bool) or not isinstance(max_per_source, int) or max_per_source < 0:
                raise ValueError("invalid max_per_source")
            # Serialize count + insert, including answered/dismissed questions.
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT COUNT(*) FROM tasks WHERE source=?", (source,)).fetchone()[0] >= max_per_source:
                return None
        # Дедупликация по fingerprint
        if fingerprint:
            existing = conn.execute(
                "SELECT id FROM tasks WHERE fingerprint=?" +
                ("" if source.startswith(ASSISTANT_FACT_SOURCE) else " AND status='open'"),
                (fingerprint,)
            ).fetchone()
            if existing:
                log.info(f"Task skipped (duplicate fingerprint '{fingerprint}'): {content[:50]}")
                return None

        # Поля суждения дописываем ТОЛЬКО когда судья был. Жёсткий INSERT со
        # всеми колонками сразу — первая редакция этой правки — ронял всех, у
        # кого схема без них: три соседних теста и `assessment_scheduler` в бою
        # («table tasks has no column named judge_verdict»). Задача без судьи —
        # норма, а не особый случай: вердикт выносят только вопросам.
        поля = ["source", "source_date", "type", "priority", "content",
                "reason", "fingerprint", "deadline", "resolution_type"]
        значения = [source, source_date, type_, priority, content,
                    reason, fingerprint, deadline, resolution_type]
        # Происхождение: всё, что пишет save_task, — автоматические производители, то есть
        # «система», если вызывающий не доказал иное (ревью 07.11, находка 9). Колонки может не
        # быть у старой схемы (тестовые фикстуры) — тогда поле не пишется.
        if origin is None and "origin" in {c[1] for c in conn.execute("PRAGMA table_info(tasks)")}:
            origin = "system"
        for имя, значение in (("judge_verdict", judge_verdict),
                              ("judge_reason", judge_reason),
                              ("origin", origin)):
            if значение is not None:
                поля.append(имя)
                значения.append(значение)
        cur = conn.execute(
            f"INSERT INTO tasks ({', '.join(поля)}) "
            f"VALUES ({', '.join('?' * len(поля))})", значения)
        task_id = cur.lastrowid
        if guard_verdicts is None:
            audit_task_pairs(conn, task_id)
        elif guard_verdicts:
            _write_guard_audit(conn, lambda: _guard_rows(conn, task_id, guard_verdicts))
        return task_id


def _guard_rows(conn, task_id: int, verdicts: list[dict]) -> None:
    conn.executemany(
        "INSERT INTO task_guard_journal "
        "(new_task_id, open_task_id, evaluated_at, verdict, confidence, judge, reason) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(task_id, v["open_task_id"], v["evaluated_at"], v["verdict"],
          v["confidence"], v["judge"], v["reason"]) for v in verdicts])


def _write_guard_audit(conn, write) -> None:
    """Optional shadow audit must not prevent the task INSERT. A savepoint keeps successful
    audit rows atomic with the task and rolls back partial audits."""
    import sqlite3
    conn.execute("SAVEPOINT task_guard_audit")
    try:
        write()
    except sqlite3.Error:
        conn.execute("ROLLBACK TO task_guard_audit")
        log.warning("task_guard: audit storage failed; task retained")
        try:
            import notify
            notify.fault("task_guard: audit storage failed; task retained", person_key=None)
        except Exception:  # optional reporting cannot lose the task
            log.warning("task_guard: audit fault reporting unavailable")
    finally:
        conn.execute("RELEASE task_guard_audit")


def audit_task_pairs(conn, task_id: int) -> None:
    """Сверка новой задачи с открытыми БЕЗ модели и сети, в транзакции вставки: для писателей, которые
    не зовут task_guard.audit_new_task (31.12: четыре источника жили без журнала). Правило то же —
    lab_task_pairs; пара без находки пишется unjudged/det_only: не судили, а не «проверено, новая».
    Режим tasks.guard_mode=off отключает и её. Соединение и транзакция — вызывающего."""
    import config_db
    from _time_inject import get_now
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_guard_journal'").fetchone():
        log.warning("task_guard: журнала нет, миграция _migrate_tasks не прошла")
        return

    def write():
        if config_db.get_config("tasks.guard_mode", "shadow", conn=conn) == "off":
            return
        cur = conn.execute("SELECT id, type, status, content, deadline FROM tasks "
                           "WHERE status='open' OR id=?", (task_id,))
        cols = [c[0] for c in cur.description]
        rows = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
        new, at = rows.pop(task_id), get_now().isoformat()
        out = []
        for other in rows.values():
            found = lab_task_pairs([new, other])
            verdict = ("contradicts" if found[0]["kind"] == "contradiction" else "duplicate") if found else "unjudged"
            out.append({"open_task_id": other["id"], "evaluated_at": at, "verdict": verdict,
                        "confidence": 1.0 if found else None, "judge": "det",
                        "reason": "shared_analyte_deadline" if found else "det_only"})
        _guard_rows(conn, task_id, out)
    _write_guard_audit(conn, write)


def _request_text(content: str) -> str:
    """Просьба без хвоста «Источник/Почему» кураторов и без давности сдачи: аналит, названный в причине,
    сдавать не просят. 31.12: инсулин в пояснении к статье дал ложное противоречие двух задач.
    Формат хвоста — один дом, ключи i18n *.task.content."""
    import i18n
    from gp_context import strip_lab_recency   # один дом формата хвоста (ключ i18n gp.task.lab_recency)
    body = strip_lab_recency(content)
    for lang in i18n.LANGS:                    # задача могла родиться при другой локали тенанта
        for key in ("literature.task.content", "survivorship.task.content"):
            tail = i18n.t(key, lang=lang, summary="\x00", title="\x01", year="\x01", pmid="\x01",
                          reason="\x01").split("\x00")[1].split("\x01")[0]
            body = body.split(tail)[0]
    return body


def resolve_task(task_id: int, resolved_text: str = None,
                 status: str = "completed") -> bool:
    """Закрывает ОТКРЫТУЮ (или отложенную) задачу. True — закрыта; False — такой нет
    или она уже закрыта.

    До 28.09 возвращал True всегда и перезаписывал уже закрытую задачу: «/dismiss 999»
    отвечал «отклонена» на несуществующий номер, повторное нажатие кнопки меняло
    итог задачи (холодное чтение сообщений 28.09)."""
    with _hdb.get_conn() as conn:
        cur = conn.execute("""
            UPDATE tasks SET status=?, resolved_at=datetime('now'), resolved_text=?
            WHERE id=? AND status IN ('open', 'snoozed')
        """, (status, resolved_text, task_id))
    return cur.rowcount > 0


def lab_task_pairs(tasks: list[dict]) -> list[dict]:
    """Find shared analytes in open/snoozed lab tasks from ONE tenant snapshot.

    Required fields: id (unique integer), type, status, content; deadline is an
    ISO date or absent (None/empty). No IO, writes or clinical judgment. Return
    one {task_ids: [int, int], analyte: str, kind: duplicate|contradiction} per
    pair/analyte, ordered by ids then analyte. One missing deadline differs
    from a specified deadline. Callers validate the task snapshot at entry.
    Recency annotations and curators' source/reason tails are not requests (_request_text).
    """
    from itertools import combinations
    from lab_canon import analytes_mentioned

    indexed = []
    for task in sorted(tasks, key=lambda task: task["id"]):
        if task["type"] != "lab_test" or task["status"] not in {"open", "snoozed"}:
            continue
        indexed.append((task, analytes_mentioned(_request_text(task["content"]))))
    findings = []
    for (left, left_names), (right, right_names) in combinations(indexed, 2):
        for analyte in sorted(left_names & right_names):
            findings.append({
                "task_ids": [left["id"], right["id"]], "analyte": analyte,
                "kind": "duplicate" if (left.get("deadline") or None) ==
                (right.get("deadline") or None) else "contradiction",
            })
    return findings


def get_open_tasks(limit: int = 20) -> list:
    """Возвращает незакрытые задачи, отсортированные по приоритету."""
    priority_order = "CASE priority WHEN 'critical' THEN 1 WHEN 'high' THEN 2 WHEN 'medium' THEN 3 ELSE 4 END"
    with _hdb.get_conn() as conn:
        rows = conn.execute(f"""
            SELECT * FROM tasks
            WHERE status='open'
            ORDER BY {priority_order}, created_at DESC
            LIMIT ?
        """, (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_overdue_tasks(days_old: int = 7) -> list:
    """Задачи которые открыты дольше N дней без ответа."""
    with _hdb.get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM tasks
            WHERE status='open'
              AND julianday('now') - julianday(created_at) > ?
            ORDER BY priority DESC, created_at ASC
        """, (days_old,)).fetchall()
    return [dict(r) for r in rows]


def get_unsent_tasks(type_: str) -> list:
    """Outbox задач одного типа: открытые, с sent_at IS NULL, старшие первыми.

    Обобщение get_unsent_assessment_tasks (2026-09-12, нить question-answer-channel):
    у вопросов та же болезнь, что была у опросников — производитель (GP-агент) и
    отправитель (бот) живут в разных процессах, и без метки отправки задача либо
    не доставляется вовсе, либо доставляется повторно. Метка ставится ПО ID, не по
    MAX(created_at): отказ отправки одной задачи не двигает границу остальным.
    """
    with _hdb.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status='open' AND type=? "
            "AND sent_at IS NULL ORDER BY created_at, id",
            (type_,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_questions_needing_delivery() -> list:
    """Открытые вопросы, на которые НЕКУДА ответить: нет обратного адреса.

    Признак — `tg_message_id IS NULL`, а не `sent_at IS NULL`. Разница не
    косметическая: вопросы, созданные до 2026-09-12, помечены отправленными
    (их «доставляли» ремайндером), и по критерию sent_at они навсегда остались
    бы немыми — задача открыта, человек её видит, ответить не может. Замер в
    день переключения: у владельца так висел #192, у партнёра — все шесть.

    sent_at остаётся квитанцией ВРЕМЕНИ последней отправки (по ней считает
    дроссель), tg_message_id — квитанцией АДРЕСА. Путать их значит считать
    доставленным то, что доехало другим каналом."""
    with _hdb.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status='open' AND type='question' "
            "AND tg_message_id IS NULL ORDER BY created_at, id"
        ).fetchall()
    return [dict(r) for r in rows]


def get_open_questions() -> list:
    """ВСЕ открытые вопросы, доставленные и нет — множество, против которого
    проверяется дубль (нить question-tails, 2026-09-12).

    Отдельно от `get_questions_needing_delivery`: тот отвечает на вопрос доставки
    («кому некуда ответить»), этот — на вопрос повтора («о чём уже спрошено»).
    Свести их в одну функцию значило бы, что доставленный вопрос перестал быть
    поводом не задавать второй такой же — а он ровно поэтому и задан."""
    with _hdb.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status='open' AND type='question' "
            "ORDER BY created_at, id"
        ).fetchall()
    return [dict(r) for r in rows]


def get_tasks_known_to_person(dismissed_window_days: int | None = None) -> list:
    """Задачи, которые человек уже держит в голове: открытые, отложенные и — если окно
    названо — СНЯТЫЕ им за последние `dismissed_window_days` дней (нить task-dedup, 02.10).

    Снятые — сведение для модели, которая пишет человеку (оценка гипотез, сообщение
    конституций). Судья повторов их не получает с 01.01.2027: снятое «чисткой дублей»
    глушило просьбу врача, когда открытой задачи уже не было (task_agent.HELD_STATUSES).

    Выполненные (`completed`) сюда не входят сознательно: сданный анализ и новая
    просьба врача о нём — новый цикл, а не повтор."""
    with _hdb.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, type, status, content FROM tasks "
            "WHERE status IN ('open', 'snoozed') "
            "   OR (status='dismissed' AND julianday('now') - julianday(resolved_at) <= ?) "
            "ORDER BY created_at, id", (dismissed_window_days,)
        ).fetchall()
    return [dict(r) for r in rows]


def record_duplicate_skip(source: str, type_: str, content: str, source_date: str,
                          fingerprint: str | None, covered_ids: list[int],
                          judge_reason: str) -> int:
    """След того, что судья повторов НЕ создал задачу: строка со статусом 'duplicate'.

    Зачем в базе, а не в логе (нить task-dedup-tails, 04.10). Приёмка первого живого обзора
    не смогла проверить судью у владельца: отчёт пересобрали вне процесса бота, и единственный
    след — строка лога — не остался нигде. Пропуск, которого не видно, неотличим от «экстрактор
    не выделил задачу», а потеря просьбы врача — молчание, которое снаружи не видно.

    Статус 'duplicate' не видит человек: бот, дашборд и напоминания читают open/snoozed/answered
    (перепись 14 читателей tasks, 04.10). В множество «уже известно человеку» строка тоже не
    входит (get_tasks_known_to_person), так что след не порождает новых пропусков."""
    with _hdb.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO tasks (source, source_date, type, content, status, resolved_at, "
            "resolved_text, fingerprint, judge_verdict, judge_reason) "
            "VALUES (?, ?, ?, ?, 'duplicate', datetime('now'), ?, ?, 'covered', ?)",
            (source, source_date, type_, content,
             "повтор: уже есть " + ", ".join(f"#{i}" for i in covered_ids),
             fingerprint, judge_reason))
        return cur.lastrowid


def get_task_by_tg_message(tg_message_id: int) -> dict | None:
    """Открытая задача, к сообщению которой прилетел реплай, либо снятый или отложенный вопрос.

    Снятый — потому что 30.12 два вопроса сняли, пока человек отвечал, и оба ответа ушли в чат
    репликами ни о чём. На отвеченный вопрос реплай — уже разговор, а не ответ.

    Тот же образец, что pending_field_reviews.tg_message_id: привязка ответа к
    предмету — по квитанции доставки, а не по догадке о теме текста."""
    with _hdb.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM tasks WHERE tg_message_id=? AND (status='open' OR (type='question' "
            "AND status IN ('dismissed', 'snoozed') AND source NOT LIKE ?)) ORDER BY status='open' DESC, id DESC",
            (tg_message_id, ASSISTANT_FACT_SOURCE + "%")
        ).fetchone()
    return dict(row) if row else None


def reopen_question(task_id: int) -> bool:
    """Вернуть снятый или отложенный вопрос в открытые, чтобы принять на него ответ. Подтверждения фактов ассистента
    не возвращаются: там «нет» уже решение."""
    with _hdb.get_conn() as conn:
        return conn.execute(
            "UPDATE tasks SET status='open', resolved_at=NULL, resolved_text=NULL WHERE id=? AND type='question' "
            "AND status IN ('dismissed', 'snoozed') AND source NOT LIKE ?",
            (task_id, ASSISTANT_FACT_SOURCE + "%")).rowcount > 0


def get_unsent_assessment_tasks() -> list:
    """Outbox опросников: открытые задачи type='assessment' с sent_at IS NULL.

    Планировщик (launchd 03:30, без бота) создаёт задачу; outbox должен
    доставить клавиатуру build_assessment_task_keyboard для заполнения.
    Закрытие задачи через дашборд само по себе не создаёт оценку в lab_results.
    Читатель — job бота (jobs.scheduled.deliver_unsent_assessment_tasks), тот же
    образец, что outbox заключений: метка по id, не по MAX.

    2026-09-12: тело переехало в get_unsent_tasks(type_) — имя осталось, потому что
    у него живые вызывающие; второго запроса под тем же смыслом заводить нельзя."""
    return get_unsent_tasks("assessment")


def wake_snoozed_assessment_tasks(today) -> int:
    """Отложенный опросник, чей срок настал, снова ложится в outbox: status='open', sent_at=NULL.

    До 28.09 «+3д / +7д» ставили status='snoozed' и новый deadline — и на этом всё:
    outbox берёт только open с sent_at IS NULL, планировщик считает snoozed живой задачей
    и нового не заводит. Отложенный опросник не возвращался никогда (холодное чтение
    сообщений 28.09). Дашборд уже считал «snoozed с прошедшим сроком» за открытую
    (dashboard_routers/views.py) — здесь то же правило для бота.
    today — дата в поясе тенанта (get_today), не date('now') SQLite в UTC.
    Возвращает число разбуженных задач."""
    with _hdb.get_conn() as conn:
        cur = conn.execute(
            "UPDATE tasks SET status='open', sent_at=NULL "
            "WHERE type='assessment' AND status='snoozed' AND deadline IS NOT NULL AND deadline <= ?",
            (str(today),)
        )
        return cur.rowcount


def mark_task_sent(task_id: int, tg_message_id: int | None = None):
    """Помечает что задача отправлена в Telegram.

    tg_message_id — квитанция доставки (telegram_bot::delivery_receipt_not_proxy):
    к этому сообщению прилетит реплай с ответом, по нему же ответ находит свою
    задачу. Без него у вопроса нет обратного адреса."""
    with _hdb.get_conn() as conn:
        if tg_message_id is None:
            conn.execute(
                "UPDATE tasks SET sent_at=datetime('now') WHERE id=?",
                (task_id,)
            )
        else:
            conn.execute(
                "UPDATE tasks SET sent_at=datetime('now'), tg_message_id=? WHERE id=?",
                (tg_message_id, task_id)
            )


def get_unanswered_bot_tasks(sent_before: str) -> list:
    """Открытые анкеты и вопросы, отправленные в бот раньше sent_before (UTC, формат SQLite),
    о которых ассистента ещё не просили напомнить (followup_sent_at IS NULL). 07.11.2026."""
    with _hdb.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status='open' AND type IN ('assessment','question') "
            "AND sent_at IS NOT NULL AND sent_at < ? AND followup_sent_at IS NULL "
            "ORDER BY sent_at, id", (sent_before,)).fetchall()
    return [dict(r) for r in rows]


def mark_followup_sent(task_ids: list[int]) -> None:
    """Одна follow-up доставка: просьба ассистенту для вопросов/анкет,
    квитанция запасной Telegram-сводки для дел (task_route, 07.11.2026)."""
    with _hdb.get_conn() as conn:
        conn.executemany("UPDATE tasks SET followup_sent_at=datetime('now') WHERE id=?",
                         [(int(i),) for i in task_ids])


def get_task(task_id: int) -> dict | None:
    """Одна задача по id (07.11: закрытие дела по письму ассистента)."""
    with _hdb.get_conn() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (int(task_id),)).fetchone()
    return dict(row) if row else None



def guard_coverage(*, conn, start: str, end: str) -> dict:
    """Read-only guard snapshot for one tenant, inclusive UTC time bounds.

    Caller owns the connection/transaction. Journal counts use evaluated_at;
    naive journal timestamps are writer-host local (task_guard.get_now), while
    explicit offsets are honored. tasks.created_at and query bounds are UTC.
    writer coverage uses tasks.created_at and new_task_id (not open_task_id).
    Sources are reported only when NONE of their new tasks has any journal row.
    status='duplicate' rows are traces of a task NOT created (record_duplicate_skip): excluded.
    First tasks with no open peers can legitimately appear here: review, not proof
    of a bypass. No task content/reason is read or returned. Storage errors propagate.
    """
    rows = conn.execute("""
        SELECT judge, verdict, reason, count(*) AS n FROM task_guard_journal
        WHERE (CASE WHEN substr(evaluated_at, 11) GLOB '*[+-]*' OR substr(evaluated_at, -1) = 'Z'
                    THEN julianday(evaluated_at)
                    ELSE julianday(evaluated_at, 'utc') END)
              BETWEEN julianday(?) AND julianday(?)
        GROUP BY judge, verdict, reason
    """, (start, end)).fetchall()
    total = sum(r[3] for r in rows)
    unjudged = {}
    for _, verdict, reason, n in rows:
        if verdict == 'unjudged':
            unjudged[reason] = unjudged.get(reason, 0) + n
    model_pairs = sum(r[3] for r in rows if r[0] == 'jev')
    unavailable = sum(r[3] for r in rows if r[0] == 'jev' and r[1] == 'unjudged'
                      and r[2] in {'breaker_open', 'budget', 'http_error', 'provider_unavailable'})
    sources = conn.execute("""
        SELECT t.source, count(*) AS n,
               sum(EXISTS(SELECT 1 FROM task_guard_journal j WHERE j.new_task_id=t.id)) AS audited
        FROM tasks t WHERE t.status <> 'duplicate' AND julianday(t.created_at) BETWEEN julianday(?) AND julianday(?)
        GROUP BY t.source ORDER BY t.source
    """, (start, end)).fetchall()
    return {"pairs": total, "model_pairs": model_pairs, "unjudged": unjudged,
            "unjudged_share_by_reason": {k: n / total for k, n in unjudged.items()},
            "model_unjudged_share": unavailable / model_pairs if model_pairs else None,
            "new_tasks": sum(r[1] for r in sources),
            "sources_without_journal": [r[0] for r in sources if not r[2]]}

# health_db — В КОНЦЕ модуля (BL-TEST-COLLECT-ALONE-1, 2026-09-24): он ре-экспортирует функции
# этого модуля, и импорт наверху давал цикл, если модуль импортировали первым (28 из 29 доменных
# модулей). Имя _hdb нужно только внутри функций — к их вызову health_db уже загружен.
import health_db as _hdb  # noqa: E402

