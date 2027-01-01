import llm_client
#!/usr/bin/env python3.11
"""
Task Agent — извлекает задачи из GP отчётов и контролирует их выполнение.

Логика:
1. После GP weekly/monthly: парсит текст, извлекает задачи (вопросы, анализы, действия)
2. Сохраняет в таблицу tasks с приоритетами и дедлайнами
3. Форматирует для Telegram: отдельным сообщением после отчёта
4. Follow-up: в воскресенье показывает незакрытые задачи старше 7 дней

Типы задач:
- question:  GP задал вопрос, ждёт ответа от пациента
- lab_test:  нужно сдать анализ
- action:    действие пациента (записаться, купить, проверить)
- followup:  GP хочет знать результат через N дней
"""

# INTENT: patient_answer_channel — канал «вопрос → ответ»: система спрашивает человека
# и слышит ответ (замысел и инварианты: project_intent patient_answer_channel).

import json
import re
import hai_core
import i18n
from _fmt_helpers import fmt_count
import logging
import sys as _sys
from datetime import date, timedelta
from pathlib import Path

_sys.path.insert(0, str(Path(__file__).parent))
from _time_inject import get_today

import anthropic

log = logging.getLogger(__name__)

# ── Промпт для извлечения задач ───────────────────────────────────────────────

TASK_EXTRACTOR_PROMPT = """Ты читаешь медицинский отчёт GP и извлекаешь конкретные задачи.

Верни ТОЛЬКО валидный JSON-массив, без markdown, без комментариев.

Формат каждой задачи:
{
  "type": "question|lab_test|action|followup",
  "priority": "critical|high|medium|low",
  "content": "конкретная формулировка задачи (для пациента, не для врача)",
  "deadline": "YYYY-MM-DD или null",
  "reason": "клиническое обоснование (1 фраза): зачем это нужно именно сейчас",
  "fingerprint": "канонический ключ для дедупликации",
  "resolution_type": "self_managed|needs_specialist",
  "early_reason": "только для lab_test: почему сдать РАНЬШЕ планового срока, или null"
}

Правила fingerprint:
- Должен однозначно идентифицировать суть задачи, не её формулировку
- Формат: "тип:суть" — например:
    "lab:CEA,CA19.9"       — сдать онкомаркеры
    "lab:B12,Folate"       — сдать B12 и фолат
    "lab:CBC"              — общий анализ крови
    "lab:ALT,AST,Creatinine"
    "question:event_2025-03-20"  — вопрос о конкретном событии
    "action:BP_week"       — измерить давление в течение недели
    "action:doctor_visit"  — запись к врачу
- Если два отчёта требуют одно и то же — fingerprint должен совпасть
- НЕ включай дату в fingerprint если задача не привязана к конкретному событию

Правила:
- question: если GP задал вопрос пациенту, перефразируй как задачу ("Ответить: ...")
- lab_test: если упомянуто что нужно сдать анализ
- action: любое конкретное действие
- followup: если GP хочет обратную связь через N дней
- НЕ включай абстрактные советы ("продолжать режим", "следить за самочувствием")
- НЕ включай визиты, которые уже запланированы (проверяй таблицу consultations)
- deadline: если в тексте есть "к [дата]", "через N дней", "в апреле" — вычисли дату
- для lab_test срок по плановому расписанию анализов система поставит сама; твой deadline
  останется, только если отчёт велит сдать РАНЬШЕ плана — тогда early_reason обязателен
  (одна фраза: клиническая причина). Без причины early_reason = null
- resolution_type: "needs_specialist" если задача требует рецепта, назначения специалиста,
  исключения рецидива, или действия лицензированного врача; иначе "self_managed"
- Если задач нет — верни пустой массив []

Отвечай ТОЛЬКО JSON-массивом."""


def deadline_from_schedule(t: dict) -> dict:
    """Срок задачи на анализ ставит расписание, а не модель (план доделок п.1, 07.11.2026).

    Замер 07.11: из 74 пар «аналит задачи ↔ его срок» с расписанием совпали 15 —
    модель высчитывала дату из прозы отчёта, и задачи противоречили друг другу и
    письмам ассистенту. Теперь срок = ближайший плановый срок среди упомянутых
    аналитов (один забор — одна дата), не раньше сегодняшнего дня. Раньше плана —
    только с названной причиной (early_reason); тогда дата модели остаётся, а причина
    и плановый срок дописываются в reason, чтобы читатель видел, что это предложение
    системы. Аналитов с расписанием в тексте нет — дата модели остаётся с пометкой.
    """
    import labs_db
    import lab_canon
    today = get_today()
    try:
        due = labs_db.lab_due(lab_canon.analytes_mentioned(t["content"]), today)
    except Exception as e:  # noqa: BLE001 — задачу не теряем, но несверенный срок видно
        log.error(f"Срок задачи не сверен с расписанием ({e}): {t['content'][:60]}")
        due = {}
    reason = (t.get("reason") or "").strip()
    t["origin"] = "system"
    if not due:
        t["reason"] = (reason + " " + i18n.t("tasks.lab_deadline_unplanned")).strip()
        return t
    first = min(due.values(), key=lambda v: v["due"])
    planned = max(first["due"], today).isoformat()
    early = (t.get("early_reason") or "").strip()
    model = t.get("deadline")
    if early and model and model < planned:
        t["reason"] = (reason + " " + i18n.t("tasks.lab_deadline_early", reason=early, planned=planned)).strip()
        return t
    t["deadline"] = planned
    # Происхождение (п.2): «врач» — только если интервал КАЖДОГО аналита задачи из документа
    # врача; смешанная задача — система, а врачебная часть названа в reason (ревью 07.11, нах. 6).
    doctor = sorted(k for k, v in due.items() if labs_db.schedule_origin(v.get("source")) == "doctor")
    if doctor:
        t["reason"] = (reason + " " + i18n.t("tasks.lab_deadline_doctor", tests=", ".join(doctor))).strip()
        # «Врач» — если КАЖДЫЙ запрошенный аналит с врачебным сроком, а не каждый найденный срок:
        # ферритин без срока не становится назначением врача (повторное ревью 07.11, находка 3).
        asked = {lab_canon.normalize(n) for n in lab_canon.analytes_mentioned(t["content"])}
        if asked and asked <= set(doctor):
            t["origin"] = "doctor"
    return t


def _lab_ask(task: dict) -> set | None:
    """Канонические аналиты просьбы, если ВСЯ просьба распознана; иначе None.

    Текст без хвоста «последний раз сдано» (справка, не просьба). Если у задачи есть ключ
    отчёта `lab:A,B,…`, каждый его элемент обязан быть известным аналитом: «lab:CBC,Ferritin»
    с неизвестным CBC значит, что часть просьбы (панель словом) не распознана, и закрыть
    задачу одним ферритином нельзя (ревью 07.11, находка 3)."""
    import gp_context
    import lab_canon
    # Полнота просьбы проверяется только по ключу отчёта `lab:A,B`: по свободному тексту не
    # узнать, что «ОАК» — тоже анализ (повторное ревью 07.11, находка 2). Нет ключа — None.
    fp = task.get("fingerprint") or ""
    if not fp.startswith("lab:"):
        return None
    items = {lab_canon.normalize(x.strip()) for x in fp[4:].split(",") if x.strip()}
    if not items or any(x not in lab_canon.CANONICALS for x in items):
        return None
    names = {lab_canon.normalize(n) for n in
             lab_canon.analytes_mentioned(gp_context.strip_lab_recency(task.get("content") or ""))}
    return items | names


def _tenant_zone():
    """Пояс тенанта — последний, установленный штатным распознавателем пояса брифа
    (config schedule.active_tz, пишет jobs/scheduled._store_active_tz). Не пояс процесса:
    в контейнере он может быть любым (повторное ревью 07.11, находка 1). Нет — None."""
    from zoneinfo import ZoneInfo
    import config_db
    name = config_db.get_config("schedule.active_tz")
    try:
        if isinstance(name, str) and name:
            return ZoneInfo(name)
    except (KeyError, ValueError):
        pass
    # Громко, но не чаще раза в сутки: без пояса автозакрытие анализов стоит (ревью №3, 07.11).
    _report_no_zone(name)
    return None


def _report_no_zone(name) -> None:
    import health_db
    import notify
    from pathlib import Path
    from _time_inject import get_now
    try:
        state = Path(health_db.DB_PATH).parent / "lab_close_zone_fault.json"
        if notify.claim_repeat(f"no_zone:{name!r}", state, get_now().timestamp(), 24 * 3600):
            notify.fault(f"lab_task_evidence: пояс тенанта не установлен ({type(name).__name__}) — "
                         "задачи на анализы не закрываются результатом", person_key=None)
    except OSError as e:
        log.warning(f"lab_task_evidence: отметка о поясе не записана ({e})")


def _created_local_date(task: dict):
    """Дата создания задачи по местному времени ТЕНАНТА: created_at пишет SQLite в UTC
    (22:30 UTC 10-го — уже 11-е по местному времени; ревью 07.11). Пояс неизвестен — None."""
    from datetime import datetime, timezone
    raw, zone = task.get("created_at"), _tenant_zone()
    if not raw or zone is None:
        return None
    return datetime.fromisoformat(str(raw).replace(" ", "T")).replace(tzinfo=timezone.utc).astimezone(zone).date()


def lab_task_closable_by_result(task: dict) -> bool:
    """Закроется ли задача сама, когда придёт результат: lab_test, вся просьба распознана и
    известна дата создания. Такую задачу слово ассистента «сделано» не закрывает. Без даты
    создания — может (иначе её не закрыть ничем; ревью 07.11, находка 4)."""
    # Пояс тенанта сюда не входит: без него результат задачу пока не закрывает, но и слово
    # ассистента не должно (иначе пустой пояс открывал обход правила; ревью №3, 07.11).
    return task.get("type") == "lab_test" and _lab_ask(task) is not None and bool(task.get("created_at"))


def close_lab_tasks_by_results() -> list[int]:
    """Задача «сдать анализ» закрывается ПРИХОДОМ РЕЗУЛЬТАТА (план доделок п.4, 07.11.2026).

    Замер 07.11: задачи на анализы закрывались галочкой и словом «сделано» — #289 без единого
    результата, ферритин четыре раза. Закрытие — только когда по КАЖДОМУ аналиту просьбы есть
    результат, взятый ПОСЛЕ дня создания задачи (тот же день не считается: забор мог быть до
    задачи) и не позже сегодня. Аналит, у которого в истории больше одного материала (кровь и
    моча), автоматически не закрывается — какой материал просили, по тексту не установить (§16).
    Слово ассистента такую задачу не закрывает; ручное закрытие хозяином (/done, дашборд) —
    его решение и остаётся (ревью 07.11, находка 5: граница названа, не охраняется).
    """
    import health_db as db
    import labs_db
    today = get_today()
    # Отложенные тоже: ночной сторож пар читает open+snoozed (повторное ревью 07.11, находка 5).
    with db.get_conn() as conn:
        tasks = [dict(r) for r in conn.execute(
            "SELECT * FROM tasks WHERE type='lab_test' AND status IN ('open','snoozed')")]
    if not tasks:
        return []
    latest = labs_db.latest_result_by_specimen()
    closed = []
    for t in tasks:
        names, made = _lab_ask(t), _created_local_date(t)
        if not names or made is None:
            continue
        got = {}
        for n in names:
            by_spec = latest.get(n) or {}
            if len([c for c in by_spec if c is not None]) > 1:
                break                                   # кровь и моча в истории — неоднозначно
            d = max(by_spec.values(), default="")
            if not d or not (made.isoformat() < d <= today.isoformat()):
                break
            got[n] = d
        else:
            parts = ", ".join(f"{n} {got[n]}" for n in sorted(got))
            if db.resolve_task(t["id"], i18n.t("tasks.closed_by_result", parts=parts), "completed"):
                closed.append(t["id"])
    if closed:
        log.info(f"Задачи на анализы закрыты результатом: {closed}")
    return closed


def _notify_specialist(text: str):
    """Fire-and-forget Telegram при задаче needs_specialist."""
    import os, urllib.request, urllib.parse
    from pathlib import Path
    # per-tenant: секреты из единого источника
    from secrets_paths import secrets_dir
    secrets = secrets_dir()
    try:
        token   = (secrets / "telegram_token").read_text().strip()
        chat_id = (secrets / "telegram_chat_id").read_text().strip()
        url  = f"https://api.telegram.org/bot{token}/sendMessage"
        data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
        urllib.request.urlopen(url, data, timeout=8)
    except Exception as e:
        log.warning(f"_notify_specialist: {e}")


def _get_client():
    return llm_client.guarded_client()


PARSE_STATS_KEY = "llm_parse.stats"


def _parse_source() -> str:
    """Кто позвал разбор. СЫРОЙ факт, без классификации — судит читатель.

    Замер 13.09, ради которого это появилось: логи обоих ботов за сутки дали НОЛЬ
    поломок разбора при 12 продовых вызовах судьи, а счётчик за те же сутки — 20
    частичных и 8 полных отказов. Расходились не два механизма, а два населения:
    счётчик считал вместе бота и мои пробы на живом каноне. Датчик на таком счётчике
    краснел бы после каждой сессии разработки и научил бы листать триаж мимо ровно к
    тому дню, когда сломается настоящий разбор.

    Почему ПУТЬ, а не имя файла: путь внутри репозитория даёт читателю право спросить
    периметр («оснастка или рабочий код»), имя — нет. Классификация здесь НЕ делается
    сознательно: у неё один дом (project_context.dispgate), и второй в виде списка
    имён разъехался бы с ним молча.
    """
    import sys
    raw = sys.argv[0] or "-c"
    try:
        return str(Path(raw).resolve().relative_to(Path(__file__).resolve().parent))
    except (ValueError, OSError):
        return Path(raw).name or "-c"


def _note_parse_outcome(ok: bool, failed: bool = False) -> None:
    """Счётчик исходов разбора ответа модели за СЕГОДНЯ. Тихо, но не молча.

    Зачем вообще. 13.09 пообъектный salvage перестал терять партию из-за одного
    сломанного объекта — и на этом тихая деградация не кончилась, а стала тише:
    частичный разбор пишет log.warning, а логи никто не читает. Правило проекта на
    этот счёт прямое: на каждый тихий fallback — громкий датчик, иначе «детект есть,
    доставки нет».

    ЧТО считается провалом, а что нет. После починки частичный разбор теряет максимум
    поля одного элемента — это шум модели, не поломка системы, и краснеть на нём
    значит учить человека листать триаж мимо. Краснеть обязан ПОЛНЫЙ отказ: ноль
    объектов, исключение наружу, fail-closed, партия молчит. Поэтому счётчики
    раздельные, а порога у частичных нет — они просто ВИДНЫ числом.

    Счёт за сутки, а не накопленный: вчерашний урок про запас и поток. Смена даты
    обнуляет — так у датчика по построению не может быть монотонно растущего числа,
    которое однажды перевалит порог и будет краснеть вечно.

    ПО ИСТОЧНИКАМ, а не одним ведром (13.09, второй заход): в одном ведре смешивались
    бот и пробы разработчика на живом каноне, и датчик судил бы смесь. Разбивку кладём
    сырую — кто именно звал; «оснастка это или прод» решает читатель, у которого есть
    единственный дом периметра.

    Сам счётчик — best-effort: БД может быть недоступна (тесты, чужой процесс), и
    падать из-за статистики разбор не должен.
    """
    try:
        import config_db as cfg
        today = str(get_today())
        st = cfg.get_config(PARSE_STATS_KEY, default=None)
        if not isinstance(st, dict) or st.get("date") != today:
            st = {"date": today, "by": {}}
        # Плоские ok/partial/failed больше не пишем: два дома одного числа (итог и
        # разбивка) разъезжаются молча, и первым это заметил бы датчик, а не человек.
        st.pop("ok", None)
        st.pop("partial", None)
        st.pop("failed", None)
        by = st.setdefault("by", {})
        if not isinstance(by, dict):
            by = st["by"] = {}
        bucket = by.setdefault(_parse_source(), {"ok": 0, "partial": 0, "failed": 0})
        if failed:
            bucket["failed"] += 1
        elif ok:
            bucket["ok"] += 1
        else:
            bucket["partial"] += 1
        cfg.upsert_config(PARSE_STATS_KEY, value_json=st, category="llm",
                          source="task_agent._note_parse_outcome")
    except Exception as e:  # noqa: BLE001 — статистика не важнее разбора
        log.warning(f"_note_parse_outcome: счётчик не записан ({e})")


def _parse_tasks_json(raw: str) -> list:
    """Парсит JSON-список задач от LLM, устойчиво к обрезке и ```-обёртке.

    2026-07-05: при max_tokens ответ обрывался mid-string → json.loads падал
    'unterminated string', ВСЕ задачи терялись.
    2026-09-13: замер показал ВТОРОЙ способ сломаться — объект бьётся в СЕРЕДИНЕ,
    а массив закрывается нормально; приём «до последней }» такое не лечил. Salvage
    стал пообъектным и покрывает оба случая одним механизмом (подробности в теле).
    """
    raw = (raw or "").strip()
    if raw.startswith("```"):
        parts = raw.split("```")
        raw = parts[1] if len(parts) > 1 else raw
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip()
    try:
        out = json.loads(raw)
        _note_parse_outcome(ok=True)
        return out
    except json.JSONDecodeError:
        # Salvage ПООБЪЕКТНО, а не «до последнего }» (2026-09-13). Прежний приём
        # лечил ОБРЫВ на конце и был бессилен против сломанного объекта В СЕРЕДИНЕ:
        # замер 10 прогонов судьи дал 2 ответа, где модель закрывала объект до поля
        # "ru", а дальше шёл осиротевший «"ru": …}». Массив при этом кончался
        # нормальным «]», обрезка по последней «}» давала тот же невалидный текст,
        # и падал ВЕСЬ разбор — то есть 20% вызовов возвращали пустоту.
        #
        # Цена этой пустоты не равна нулю и не равна «повторим завтра»: в
        # extract_tasks_from_report пустой вердикт судьи понижает ВСЕ вопросы отчёта
        # в action, и это необратимо — задача создана, вопрос не задан никогда.
        # Ровно та тишина, против которой построена вся подсистема.
        #
        # Fail-closed сохранён, но переехал с ПАРТИИ на ЭЛЕМЕНТ: неразобранный
        # объект молчит сам за себя, разобранные соседи доезжают. Ноль объектов —
        # по-прежнему исключение наружу: это уже не «одна кривая строка», а
        # «ответ не о том», и молчать о таком нельзя.
        objs, buf, depth, in_str, esc = [], [], 0, False, False
        for ch in raw:
            if depth:
                buf.append(ch)
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                if not depth:
                    buf = ["{"]
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        objs.append(json.loads("".join(buf)))
                    except json.JSONDecodeError:
                        log.warning("_parse_tasks_json: объект не разобран, пропущен: "
                                    f"{''.join(buf)[:120]}")
                elif depth < 0:          # осиротевшая «}» от сломанного соседа
                    depth = 0
        if not objs:
            _note_parse_outcome(ok=False, failed=True)
            raise
        log.warning(f"_parse_tasks_json: ответ разобран частично — спасено {len(objs)} "
                    f"объект(ов); полный разбор не удался")
        _note_parse_outcome(ok=False)
        return objs


def _assessment_requested(content, instruments):
    """Conservative request match: catalogue names/ids, never clinical literals.

    Only explicit fill/repeat/take requests; ambiguity retains the original task.
    Normalize punctuation so an id with underscores matches its printed hyphens.
    """
    from assessment_importer import instrument_source_id
    def words(value):
        return " ".join(re.findall(r"[^\W_]+", value.casefold()))
    text = words(content)
    if not re.search(r"\b(?:заполн\w*|прой\w*|пройти|повтор\w*|перезаполн\w*|fill|complete|repeat|retake|take)\b", text):
        return None
    if re.search(r"\b(?:не|not|don t)\b", text):
        return None
    matches = []
    for ins in instruments:
        aliases = [ins["id"], instrument_source_id(ins["id"])]
        for key in ("name", "title", "title_ru", "name_ru", "aliases"):
            value = ins.get(key, [])
            aliases.extend(value.values() if isinstance(value, dict) else
                           value if isinstance(value, list) else [value])
        if any(isinstance(a, str) and words(a) and
               f" {words(a)} " in f" {text} " for a in aliases):
            matches.append(ins)
    if len(matches) > 1:
        log.warning("Assessment request is ambiguous; retaining text task")
    return matches[0] if len(matches) == 1 else None


def extract_tasks_from_report(report_text: str, source: str,
                               source_date: str = None, report_date: date = None) -> list[dict]:
    """
    Парсит GP отчёт, извлекает задачи, сохраняет в DB.
    Returns: список сохранённых задач с id.

    Public API: см. также alias `extract_tasks` ниже (для UC-G-01 unit-тестов).
    """
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    import health_db as db
    db.init_db()

    if report_date is None:
        report_date = get_today()
    if source_date is None:
        source_date = str(report_date)

    client = _get_client()
    try:
        response = client.messages.create(task="task_agent.extract_tasks_from_report",
            model=hai_core.get_model("haiku"),
            # 2026-07-05: было 800 → JSON задач обрезался mid-string. 2026-09-28: 2000 тоже мало —
            # замер на 21 реальном отчёте GP × 2 (42 вызова): 3 ответа упёрлись в 2000 и обрезались
            # (месячный 30.06 — в ОБОИХ прогонах, повтор не лечит), ещё два дошли до 1943 и 1976.
            # Хвост обрезанного ответа — потерянные задачи. Прогон тех же отчётов с потолком 4000:
            # 6/6 разобраны, самый длинный ответ 2730 токенов (недельный 01.08). Потолок 6000 —
            # двукратный запас к замеренному максимуму; платится только за реально выданные токены.
            max_tokens=6000,
            system=TASK_EXTRACTOR_PROMPT + hai_core.answer_language(),
            messages=[{
                "role": "user",
                "content": f"Дата отчёта: {report_date}\n\nОТЧЁТ:\n{report_text}"
            }],
        )
        if getattr(response, "stop_reason", None) == "max_tokens":
            log.warning("Task extractor: ответ упёрся в max_tokens — усечение, "
                        "включаю salvage неполного JSON")
        tasks_raw = _parse_tasks_json(llm_client.answer_text(response))
    except Exception as e:
        log.warning(f"Task extractor parse error: {e}")
        return []

    # Catalogue routing precedes semantic dedup: an old text reminder must not
    # suppress the executable questionnaire that replaces it (C-191).
    import assessment_scheduler
    for task in tasks_raw:
        task.pop("_assessment", None)  # internal routing evidence cannot come from the model
    try:
        catalogue = assessment_scheduler.load_instruments()
        applicable = None
        for task in tasks_raw:
            ins = _assessment_requested(task.get("content") or "", catalogue)
            if ins is not None:
                if applicable is None:
                    applicable = {item["id"] for item in
                                  assessment_scheduler.load_instruments(applicable_only=True)}
                if ins["id"] in applicable:
                    task["_assessment"] = ins
                    task["type"] = "assessment"
                else:
                    log.warning("Assessment %s is not applicable; retaining text task", ins["id"])
    except (OSError, ValueError) as exc:
        log.warning("Assessment catalogue unavailable; retaining text tasks: %s", exc)

    # Кто из кандидатов в question ДЕЙСТВИТЕЛЬНО адресован человеку — решает тот же
    # судья, что и на подъёме из памяти. Экстрактор ставил тип сам и путал действие
    # с вопросом: «согласовать с онкологом письменно» и «наблюдать за симптомами»
    # пришли как question, хотя закрываются делом, а не текстом (замер 2026-09-12).
    # Не прошедшее судью становится action — уедет ремайндером, как и должно.
    _q_cands = [{"id": str(i), "text": t.get("content") or ""}
                for i, t in enumerate(tasks_raw)
                if t.get("type") == "question" and t.get("content")]
    _verdicts = addressed_to_patient(_q_cands) if _q_cands else {}
    for i, t in enumerate(tasks_raw):
        if t.get("type") != "question":
            continue
        v = _verdicts.get(str(i))
        # Суждение едет вместе с задачей до записи (15.09). Вердикты лежат по
        # ИНДЕКСУ в `tasks_raw`, а сохраняющий цикл ниже идёт без индекса —
        # складывать их во второй словарь значило бы завести второй дом для
        # того же; кладём на саму задачу и там же читаем.
        t["_judge"] = v or {"verdict": "unparsed",
                            "reason": "судья не ответил (fail-closed)"}
        if not v or v["verdict"] not in ASKING_VERDICTS:
            reason = v["reason"] if v else "судья не ответил (fail-closed)"
            log.info(f"Тип понижен question→action ({reason}): "
                     f"{(t.get('content') or '')[:60]}")
            t["type"] = "action"
        elif v["verdict"] == "unsure" and v.get("ru"):
            # Сомнение разрешается содержательным вопросом, а не действием:
            # берём переформулировку судьи («появились ли высыпания?») вместо
            # исходной формулировки-действия («наблюдать за симптомами»).
            log.info(f"Сомнение → вопрос ({v['reason']}): "
                     f"{(t.get('content') or '')[:40]} → {v['ru'][:60]}")
            t["content"] = v["ru"]

    # Сверка с тем, что человек уже держит (нить task-dedup, 02.10). ПОСЛЕ судьи
    # адресации: он переписывает формулировки, и дубль рождается на его выходе
    # (тот же довод, что у duplicates_die_after_the_judge). Сбой сверки — пустой
    # словарь, и всё создаётся, как до неё.
    _dups = {}
    try:
        _known = db.get_tasks_known_to_person()
        _dups = judge_task_duplicates(
            [{"id": str(i), "type": t.get("type"), "text": t.get("content")}
             for i, t in enumerate(tasks_raw)
             if t.get("content") and t.get("type") in DEDUP_JUDGED_TYPES], _known)
    except Exception as e:  # noqa: BLE001 — сверка необязательна, задачи важнее
        log.warning(f"Сверка дублей не выполнена ({e}) — задачи создаются без неё")
    for i, t in enumerate(tasks_raw):
        d = _dups.get(str(i))
        if d and d["verdict"] == "covered":
            log.info(f"Задача не создана — уже есть #{', #'.join(map(str, d['ids']))} "
                     f"({d['reason']}): {(t.get('content') or '')[:60]}")
            try:
                db.record_duplicate_skip(source, t.get("type"), t.get("content"), source_date,
                                         t.get("fingerprint"), d["ids"], d["reason"])
            except Exception as e:  # noqa: BLE001 — след важен, но задачи важнее
                log.warning(f"След пропуска не записан ({e})")
                try:
                    import notify
                    notify.fault(f"task_agent.record_duplicate_skip: след пропуска не записан ({e})",
                                 person_key=None)
                except Exception as e2:  # noqa: BLE001
                    log.warning(f"Сбой следа не записан в журнал ({e2})")
            t["content"] = None

    import task_guard
    guard_batch = task_guard.start_batch()
    saved = []
    for t in tasks_raw:
        if not t.get("content"):
            continue
        try:
            if t.get("_assessment") is not None:
                assessment = assessment_scheduler.ensure_task(
                    t["_assessment"], source=source, source_date=source_date,
                    deadline=t.get("deadline"), reason=t.get("reason", ""),
                    priority=t.get("priority", "medium"))
                if assessment is not None:
                    saved.append(assessment)
                continue
            resolution_type = t.get("resolution_type", "self_managed")
            # Дедупликация save_task смотрит только на ОТКРЫТЫЕ задачи, поэтому
            # закрытый вопрос GP задаёт заново на следующей неделе. Срок годности
            # ответа решает ось памяти, а не календарь отчётов (нить
            # question-answer-channel, 2026-09-12).
            if t.get("type") == "question":
                ask, why = should_ask_again(t.get("fingerprint"))
                if not ask:
                    log.info(f"Вопрос не перезадаётся ({why}): {t['content'][:60]}")
                    continue
            # Происхождение ставит код, не модель: поле из ответа экстрактора отбрасывается
            # (ревью 07.11, находка 7 — модель могла объявить своё предложение назначением врача).
            t.pop("origin", None)
            if t.get("type") == "lab_test":
                t = deadline_from_schedule(t)
            # Сторож видит задачу уже со сроком из расписания и происхождением (п.3б после п.1–2).
            guard_verdicts = _shadow_task_guard({**t, "source": source}, guard_batch)
            task_id = db.save_task(
                guard_verdicts=guard_verdicts,
                source=source,
                type_=t.get("type", "action"),
                content=t["content"],
                priority=t.get("priority", "medium"),
                deadline=t.get("deadline"),
                source_date=source_date,
                reason=t.get("reason", ""),
                fingerprint=t.get("fingerprint"),
                resolution_type=resolution_type,
                # Понижённые question→action сохраняют суждение ТОЖЕ: иначе у
                # половины работы судьи (у той, где он сказал «нет») следа бы не
                # осталось, и «судья стал строже» опять было бы неотличимо от
                # «таких задач не приходило».
                judge_verdict=(t.get("_judge") or {}).get("verdict"),
                judge_reason=(t.get("_judge") or {}).get("reason"),
                origin=t.get("origin") or "system",   # отчёт GP — вывод системы, если не доказано иное
            )
            if task_id is None:
                log.info(f"Task skipped (duplicate): {t['content'][:60]}")
                continue
            if resolution_type == "needs_specialist":
                _notify_specialist(
                    i18n.t("tasks.specialist_required", content=t['content'][:200])
                )
            saved.append({
                "id": task_id,
                "type": t.get("type"),
                "priority": t.get("priority", "medium"),
                "content": t["content"],
                "deadline": t.get("deadline"),
                "reason": t.get("reason", ""),
                "fingerprint": t.get("fingerprint", ""),
                "resolution_type": resolution_type,
                "origin": t.get("origin") or "system",
            })
            log.info(f"Task saved #{task_id}: [{t.get('type')}] {t['content'][:60]}")
        except Exception as e:
            log.warning(f"Task save error: {e}")

    return saved


# Public API alias — extract_tasks (для UC-G-01 unit-тестов и внешних callers)
extract_tasks = extract_tasks_from_report


# ── Судья дублей: новая задача врача против того, что человек уже держит ──────────
#
# Нить task-dedup, 02.10. Ключ `fingerprint` придумывает экстрактор, и разные недели
# дают разные ключи одной просьбы: у партнёра 51 снятая задача — 51 разный ключ, и
# сверка по ключу не сработала ни разу. Точное совпадение набора аналитов склеило бы
# 2 из 29 «сдать анализ»: дубли тут не равные, а ВЛОЖЕННЫЕ (панель, потом её часть,
# потом часть плюс новый анализ). Поэтому сравнивает модель, как у гипотез
# (hypothesis_semantic_check), а правило решения строгое: не создаём только то, что
# ЦЕЛИКОМ уже есть. Лишняя задача стоит одной строки в списке; потерянная просьба
# врача — молчания, которое снаружи не видно.
#
# Покрывает только то, что человек ДЕРЖИТ: открытая или отложенная задача. До 01.01.2027
# покрывала и снятая за 90 дней (решение владельца 02.10), и снятое «чисткой дублей» глушило
# саму просьбу врача, когда открытой задачи на анализ уже не было (замер 01.01.2027). Правило сменил Claude по поручению владельца доделать работу; прямых
# слов владельца о самом правиле нет. Откат — вернуть "dismissed" в HELD_STATUSES и окно в
# вызов get_tasks_known_to_person.
HELD_STATUSES = ("open", "snoozed")

# Окно памяти о снятых: судья его не читает. Читают подсказки моделям (оценка гипотез,
# сообщение конституций), где снятое — сведение, а не отказ создать задачу.
# Число — данные (system_config), здесь только seed для пустой установки.
RECALL_KEY = "tasks.dismissed_recall_days"
RECALL_SEED_DAYS = 90

TASK_DEDUP_PROMPT = """Ты сверяешь НОВЫЕ задачи из отчёта врача с задачами, которые у человека УЖЕ есть
(открытые или отложенные).

Для каждой новой задачи:
1. Разложи её на отдельные просьбы: каждый анализ — отдельная просьба («сдать ALT, AST» —
   две), каждое действие — отдельная, каждый вопрос — отдельная.
2. Для каждой просьбы найди старые задачи, которые просят ТО ЖЕ САМОЕ. Смысл, а не слова:
   «сдать ферритин» = «Ferritin»; «измерять давление неделю» = «измерять АД 7 дней».
   Уточнение без новой сути («натощак», «при следующем визите», дата последней сдачи в
   скобках) просьбу не меняет. Панель целиком (общий анализ крови, общий анализ мочи,
   биохимия, липидограмма) и отдельный показатель — разные просьбы в обе стороны: старая
   задача на один показатель не покрывает новую на всю панель, даже если панель его включает.
   НЕ то же самое: другой анализ из той же панели; вопрос
   человеку и действие (спросить «было ли» ≠ сделать); просьба сообщить результат и само
   действие; другое время или другой порог в режиме. Нет такой старой — пустой список.

Сомневаешься — пустой список. Пропустить новую просьбу врача хуже, чем показать повтор.

Верни ТОЛЬКО JSON-массив, по объекту на КАЖДУЮ новую задачу:
[{"id": "<id новой>",
  "items": [{"request": "<просьба, коротко>", "in": [<номера старых, где она уже есть>]}]}]
Ничего, кроме JSON."""

# Роль модели и судимые типы — по замеру 02.10 на истории обоих людей (168 задач врача,
# разметка и арбитраж — отдельные агенты). haiku: 17 ложных «покрыто» на тенанта —
# отвергнут. sonnet: 50 из 51 повтора пойманы, но на действиях и вопросах 9 существенных
# просьб потеряны бы (действия и вопросы врача; примеры — в закрытой записке нити), на
# задачах-анализах — 1 спорная из 83 при 43 пойманных повторах. Решение владельца 02.10:
# судить только анализы. Действия и вопросы создаются как раньше.
DEDUP_MODEL_ROLE = "sonnet"
DEDUP_JUDGED_TYPES = {"lab_test"}


def dismissed_recall_days() -> int:
    """Окно памяти о снятых задачах в днях: из system_config; нет ключа → seed пишется."""
    import config_db
    v = config_db.get_config(RECALL_KEY)
    if v in (None, ""):
        config_db.upsert_config(RECALL_KEY, value_num=float(RECALL_SEED_DAYS), category="tasks",
                                source="task_agent.dismissed_recall_days")
        v = config_db.get_config(RECALL_KEY)
    return int(float(v))


def _dedup_verdicts_from_rows(raw: list, wanted: set, known_ids: set) -> dict:
    """Ответ модели → {id_новой: {verdict, ids, reason}}. Чистая функция — судится тестом.

    "covered" выносит КОД, а не модель: только если КАЖДАЯ просьба задачи нашлась в
    старой задаче, номер которой был во входе. Замер 02.10 на истории обоих людей: когда
    модель сама ставила «покрыто» и «поглощает», на 168 задачах вышло 7–12 ложных
    «покрыто» (новые анализы панели терялись) и 44 из 58 ложных «поглощает» (снятие
    старой унесло бы её собственные просьбы). Поэтому «поглощает» убран совсем, а
    «покрыто» требует улики на каждую просьбу.

    Ответ модели — недоверенный вход: просьба без номера, номер, которого не было во
    входе, пустой список просьб — всё это "new"."""
    out = {}
    for row in raw or []:
        if not isinstance(row, dict):
            continue
        rid = str(row.get("id"))
        if rid not in wanted:
            continue
        items = row.get("items") if isinstance(row.get("items"), list) else []
        ids, covered = [], bool(items)
        for it in items:
            found = []
            for x in (it.get("in") if isinstance(it, dict) else None) or []:
                try:
                    if int(x) in known_ids:
                        found.append(int(x))
                except (TypeError, ValueError):
                    continue
            covered = covered and bool(found)
            ids += [x for x in found if x not in ids]
        out[rid] = {"verdict": "covered" if covered else "new",
                    "ids": ids if covered else [],
                    "reason": "; ".join(str(it.get("request") or "") for it in items
                                        if isinstance(it, dict))[:300]}
    return out


def _dedup_once(new_items: list[dict], known: list[dict]) -> dict:
    """Один вызов судьи дублей; сбой → {} (вызывающий создаёт всё, как до судьи)."""
    listing = ["НОВЫЕ:"]
    listing += [f"{it['id']}: [{it.get('type') or '?'}] {it['text']}" for it in new_items]
    listing.append("\nУЖЕ ЕСТЬ:")
    listing += [f"#{k['id']} [{k.get('type') or '?'}] {k.get('content') or ''}" for k in known]
    try:
        response = _get_client().messages.create(task="task_agent._dedup_once",
            model=hai_core.get_model(DEDUP_MODEL_ROLE),
            max_tokens=8000,
            system=TASK_DEDUP_PROMPT + hai_core.answer_language(),
            messages=[{"role": "user", "content": "\n".join(listing)}],
        )
        if getattr(response, "stop_reason", None) == "max_tokens":
            log.warning("judge_task_duplicates: ответ упёрся в max_tokens — разбираю, что дошло")
        raw = _parse_tasks_json(llm_client.answer_text(response))
    except Exception as e:  # noqa: BLE001 — сбой судьи = старое поведение, не потеря задач
        log.warning(f"judge_task_duplicates: судья не отработал ({e})")
        return {}
    return _dedup_verdicts_from_rows(raw, {str(it["id"]) for it in new_items},
                                     {int(k["id"]) for k in known})


def _shadow_task_guard(task: dict, batch) -> list[dict]:
    """Optional audit boundary: no provider/config/snapshot failure can lose a task."""
    import task_guard
    try:
        return task_guard.audit_new_task(task, batch=batch)
    except Exception:  # optional subsystem boundary; never log payloads/exceptions
        log.warning("task_guard: evaluation unavailable; task retained without pair audit")
        task_guard.report_failure()
        return []


def judge_task_duplicates(new_items: list[dict], known: list[dict]) -> dict:
    """{id_новой: {verdict, ids, reason}} для каждой новой задачи, которую судья рассудил.

    Снятые и выполненные из `known` отбрасываются ЗДЕСЬ, у единственного дома правила:
    просьбу глушит только задача, которую человек держит (HELD_STATUSES).

    Отсутствие id в ответе значит «создать» — FAIL-OPEN, и это зеркало асимметрии цены:
    судья, который упал, не должен стоить человеку недели без задач от врача. Потерянные
    вердикты переспрашиваются один раз (тот же приём, что у судьи адресации, 28.09).
    Полный отказ — в журнал сбоев: тихий откат к старому поведению без датчика сделал бы
    дубли невидимо вернувшимися."""
    known = [k for k in known if k.get("status") in HELD_STATUSES]
    if not new_items or not known:
        return {}
    out = _dedup_once(new_items, known)
    missing = [it for it in new_items if str(it["id"]) not in out]
    if missing and len(missing) < len(new_items):
        out.update(_dedup_once(missing, known))
    elif missing:
        out = _dedup_once(new_items, known)
    if not out:
        try:
            import notify
            notify.fault("task_agent.judge_task_duplicates: судья дублей не ответил — "
                         f"{len(new_items)} задач создано без сверки", person_key=None)
        except Exception as e:  # noqa: BLE001 — журнал сбоев не важнее задач
            log.warning(f"judge_task_duplicates: сбой не записан в журнал ({e})")
    return out


def format_tasks_message(tasks: list[dict]) -> str:
    """Форматирует список задач для Telegram."""
    if not tasks:
        return ""

    ICONS = {
        "question":  "❓",
        "lab_test":  "🧪",
        "action":    "📋",
        "followup":  "🔔",
    }
    PRIORITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}

    sorted_tasks = sorted(tasks, key=lambda t: PRIORITY_ORDER.get(t.get("priority", "medium"), 2))

    lines = [i18n.t("tasks.report.heading")]
    for i, t in enumerate(sorted_tasks, 1):
        icon = ICONS.get(t.get("type", "action"), "📋")
        deadline = i18n.t("tasks.deadline", deadline=t['deadline']) if t.get("deadline") else ""
        reason = f"\n   _{t['reason']}_" if t.get("reason") else ""
        lines.append(f"{icon} *{i}.* {t['content']}{deadline}{reason}")

    return "\n".join(lines)


def _md_escape(s: str) -> str:
    """Экранирует спецсимволы Markdown v1 в динамическом тексте."""
    for ch in ['_', '*', '`', '[']:
        s = s.replace(ch, f'\\{ch}')
    return s


def format_open_tasks_message(tasks: list[dict]) -> str:
    """Форматирует список открытых задач (для weekly follow-up)."""
    if not tasks:
        return ""

    ICONS = {"question": "❓", "lab_test": "🧪", "action": "📋", "followup": "🔔"}
    lines = [i18n.t("tasks.open.heading")]
    for i, t in enumerate(tasks[:20], 1):
        icon = ICONS.get(t.get("type", "action"), "📋")
        age = (get_today() - date.fromisoformat(t["created_at"][:10])).days
        deadline = i18n.t("tasks.open.deadline", deadline=_md_escape(t['deadline'])) if t.get("deadline") else ""
        content = _md_escape(t.get("content") or "")
        lines.append(i18n.t("tasks.open.item", icon=icon, number=i, task_id=t['id'],
                            content=content, deadline=deadline, age=fmt_count(age, "days")))

    return "\n".join(lines)


def resolve_task_by_number(task_list: list[dict], number: int,
                           resolved_text: str = None) -> bool:
    """Закрывает задачу по порядковому номеру в списке."""
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    import health_db as db

    if not (1 <= number <= len(task_list)):
        return False
    task = task_list[number - 1]
    return db.resolve_task(task["id"], resolved_text, status="completed")


# ── Публичный API ─────────────────────────────────────────────────────────────

def process_gp_report(report_text: str, report_type: str = "gp_weekly",
                       report_date: date = None) -> tuple[list, str]:
    """
    Полный цикл: извлечь задачи → создать ремайндеры → форматировать краткое сообщение.
    Returns: (tasks_list, formatted_message)
    """
    tasks = extract_tasks_from_report(
        report_text=report_text,
        source=report_type,
        report_date=report_date or get_today(),
    )
    if not tasks:
        return tasks, ""

    # Создаём ремайндеры в macOS Reminders
    created = create_reminders_for_tasks(tasks)
    log.info(f"Created {created}/{len(tasks)} macOS reminders")

    # Краткое уведомление в Telegram (не дублируем весь список)
    message = _format_tasks_summary(tasks, created)
    return tasks, message


def summary_tasks(tasks):
    priority = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    return sorted(tasks, key=lambda task: priority.get(task.get("priority", "medium"), 2))[:19]


def _format_tasks_summary(tasks: list[dict], reminders_created: int) -> str:
    """Краткое сообщение о задачах: что куда уехало.

    Вопросы и опросники в Reminders не едут (REMINDER_TYPES_EXCLUDED) — они придут
    отдельными сообщениями бота, на которые можно ответить. Поэтому недостачу
    ремайндеров считаем только по тем задачам, которым ремайндер полагался:
    иначе каждое сообщение несло бы ложную тревогу «не удалось создать»."""
    if not tasks:
        return ""

    sorted_tasks = summary_tasks(tasks)

    import task_route
    heading = "tasks.summary.heading_assistant" if task_route.route() == "assistant" else "tasks.summary.heading"
    lines = [i18n.t(heading, count=len(tasks), reminders_created=reminders_created)]
    for number, t in enumerate(sorted_tasks, 1):
        icon = TYPE_EMOJI.get(t.get("type", "action"), "\U0001f4cb")
        deadline = i18n.t("tasks.deadline", deadline=t['deadline']) if t.get("deadline") else ""
        # Номер печатался только в подписи «/done <id>» — параметра, которого в
        # сообщении не было; чтобы им воспользоваться, приходилось звать /tasks.
        lines.append(f"{number}. {icon} [{t.get('id')}] {t['content'][:80]}{deadline}")

    expected = [t for t in tasks if t.get("type") not in REMINDER_TYPES_EXCLUDED]
    asked = [t for t in tasks if t.get("type") == "question"]
    if reminders_created < len(expected):
        lines.append(i18n.t("tasks.summary.missing_reminders", count=len(expected) - reminders_created))
    if asked:
        lines.append(i18n.t("tasks.summary.questions", count=len(asked)))
    return "\n".join(lines)


def get_weekly_followup() -> str:
    """
    Для weekly follow-up в воскресенье:
    возвращает сообщение с незакрытыми задачами старше 7 дней.
    """
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    import health_db as db

    overdue = db.get_overdue_tasks(days_old=7)
    if not overdue:
        return ""
    return format_open_tasks_message(overdue)


# ── macOS Reminders integration ───────────────────────────────────────────────

def _reminders_list() -> str:
    """Список Reminders текущего человека: «Health» у владельца, «Health (<имя>)» у других.
    Один дом имени — reminders_sync.reminders_list_name (читатель списка); писатель здесь
    зовёт его же, иначе задачи человека уходили бы в список владельца (28.09, этап Б).
    Импорт ленивый: reminders_sync при импорте настраивает свой лог (в боте — без эффекта,
    корневой логгер уже настроен)."""
    from reminders_sync import reminders_list_name
    return reminders_list_name()

PRIORITY_DAYS = {
    "critical": 1,
    "high":     3,
    "medium":   7,
    "low":      14,
}

TYPE_EMOJI = {
    "question":  "❓",
    "lab_test":  "🧪",
    "action":    "📋",
    "followup":  "🔔",
}


def create_macos_reminder(task: dict) -> bool:
    """
    Создаёт задачу в macOS Reminders (список Health).
    task: dict с полями type, priority, content, deadline, reason, id
    """
    import subprocess
    from datetime import datetime

    title_emoji = TYPE_EMOJI.get(task.get("type", "action"), "📋")
    title = f"{title_emoji} {task['content']}"

    # Дедлайн: из задачи или по умолчанию от приоритета
    if task.get("deadline"):
        try:
            dl = date.fromisoformat(task["deadline"])
        except Exception:
            dl = get_today() + timedelta(days=PRIORITY_DAYS.get(task.get("priority", "medium"), 7))
    else:
        dl = get_today() + timedelta(days=PRIORITY_DAYS.get(task.get("priority", "medium"), 7))

    notes = task.get("reason") or ""   # в базе поле бывает NULL: .get(key, "") вернул бы None
    if task.get("id"):
        notes += f"\n[task_id:{task['id']}]"

    # CalDAV (docker-install, этап 3): есть caldav.json у тенанта — туда, иначе AppleScript.
    import reminders_backend
    if reminders_backend.caldav_configured() and task.get("id"):
        from zoneinfo import ZoneInfo
        import location_signal
        try:
            reminders_backend.put_task(int(task["id"]), title, notes, dl, _reminders_list(),
                                     ZoneInfo(location_signal.tenant_timezone()))
            log.info(f"Reminder created (CalDAV): {title[:50]}")
            return True
        except Exception as e:  # noqa: BLE001 — сеть/сервер: громко, задача остаётся в боте
            log.warning(f"Reminder CalDAV error: {e}")
            return False

    from reminders_sync import native_allowed, NO_CHANNEL
    if not native_allowed():   # iCloud машины — оператора; чужие задачи туда не пишем (31.10)
        from secrets_paths import is_owner
        if is_owner():   # оператор без macOS и без CalDAV: напоминания не подключены, задача — в боте
            log.info("Reminders не подключены — напоминание не создаётся")
            return False
        import notify
        notify.fault(f"task_agent: напоминание #{task.get('id')} не создано — {NO_CHANNEL}", person_key=None)
        return False

    # Экранируем для AppleScript
    def esc(s):
        return s.replace("\\", "\\\\").replace('"', '\\"') if s else ""

    # Дата через компоненты — не зависит от системной локали. Час — тот же, что у CalDAV
    # (reminders.alarm_hour): до 31.10 здесь стояла полночь, и напоминание будило ночью.
    rl = esc(_reminders_list())
    at = reminders_backend.alarm_at()
    script = f'''
tell application "Reminders"
    if not (exists list "{rl}") then
        make new list with properties {{name:"{rl}"}}
    end if
    set r to make new reminder at end of reminders of list "{rl}"
    set name of r to "{esc(title)}"
    set body of r to "{esc(notes)}"
    set d to current date
    set year of d to {dl.year}
    set month of d to {dl.month}
    set day of d to {dl.day}
    set time of d to {at.hour * 3600 + at.minute * 60}
    set due date of r to d
    return "OK"
end tell'''

    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode == 0 and "OK" in result.stdout:
            log.info(f"Reminder created: {title[:50]}")
            return True
        else:
            log.warning(f"Reminder error: {result.stderr}")
            return False
    except Exception as e:
        log.warning(f"Reminder exception: {e}")
        return False


# Носитель задачи выбирается по тому, ЧЕМ на неё отвечают. Физическое действие
# закрывается фактом делания. Вопрос требует текста ответа; галочка его не несёт.
# Вопрос уходит в бот (jobs.scheduled.deliver_unsent_question_tasks).
REMINDER_TYPES_EXCLUDED = {"question", "assessment"}


def create_reminders_for_tasks(tasks: list[dict]) -> int:
    """Создаёт ремайндеры для списка задач. Возвращает количество созданных.

    Задачи, у которых ответ — текст, а не факт делания, ремайндера не получают:
    два носителя одного предмета разъезжаются (закрыл галочкой — ответа нет)."""
    import task_route
    if task_route.route() == "assistant":   # решение владельца 07.11: дела — ассистенту
        try:
            return task_route.hand_over(tasks)
        except (OSError, ValueError) as exc:
            import notify
            notify.fault(f"task_route: дела ассистенту не переданы ({type(exc).__name__}: {exc})",
                         person_key=None)
            return 0
    created = 0
    for task in tasks:
        if task.get("type") in REMINDER_TYPES_EXCLUDED:
            continue
        if create_macos_reminder(task):
            created += 1
    return created


# ── Ответ на вопрос: единственный писатель ────────────────────────────────────

def record_answer(task_id: int, answer_text: str,
                  source: str = "telegram_reply") -> bool:
    """Принять ответ на задачу-вопрос: закрыть задачу и доставить ответ потребителям.

    Как отвечает человек — docs/how-to/answer_a_question.md (вход для того, кто
    уткнулся в отказ закрытия: 409 дашборда и RAISE(ABORT) базы ведут сюда же).

    Единственная точка, через которую ответ входит в систему (doctor_in_loop:
    «ответ возвращается ВХОДОМ, а не оседает репликой в чате»). Primary ответа —
    tasks.resolved_text; в память едет ПРОИЗВОДНОЕ с провенансом task:<id>, не копия:
    сырой текст остаётся сырым (R3 плана — модель уже сочиняла даты химии, и
    переформулировать ответ пациента ей здесь нечего).

    Для source=assistant_fact:* только явное да/yes сохраняется тем же путём;
    нет/no → dismissed без памяти, иной ответ оставляет вопрос открытым.
    Ключ факта = fingerprint вопроса, поэтому повторный ответ вытесняет прежний
    (supersede-by-key), а не ложится рядом. Временной класс проставляет
    memory_facts_db структурно (class_from_structure), дефолт standing.
    """
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    import health_db as db

    text = (answer_text or "").strip()
    if not text:
        return False

    def find():
        return next((t for t in db.get_open_tasks(limit=1000) if t["id"] == task_id), None)
    # Вопрос могли снять, пока человек писал: его слова важнее снятия.
    task = find() or (find() if db.reopen_question(task_id) else None)
    if task is None:
        log.warning(f"record_answer: задача #{task_id} не найдена среди открытых")
        return False

    from tasks_db import ASSISTANT_FACT_SOURCE
    if (task.get("source") or "").startswith(ASSISTANT_FACT_SOURCE):
        import i18n
        answer = text.casefold().strip(" .!")
        if any(answer == i18n.t("tasks.assistant_fact.no", lang=lang) for lang in i18n.LANGS):
            return db.resolve_task(task_id, text, status="dismissed")
        if not any(answer == i18n.t("tasks.assistant_fact.yes", lang=lang) for lang in i18n.LANGS):
            return False  # ambiguous is not consent; keep the question open

    if not db.resolve_task(task_id, text, status="completed"):
        return False

    # Ремайндера у вопроса нет по построению, но задача другого типа могла прийти
    # тем же путём (/done с текстом) — тогда её ремайндер надо закрыть.
    if task.get("type") not in REMINDER_TYPES_EXCLUDED:
        try:
            complete_macos_reminder(task_id)
        except Exception as e:
            log.warning(f"record_answer: ремайндер #{task_id} не закрыт: {e}")

    try:
        import memory_facts_db as mf
        # Классифицируем ответ отдельно от вопроса. Независимо придуманный пример:
        # «Открыли учебный архив к сроку?» → «да, открыли». Срок в вопросе
        # не превращает подтверждённое событие в transient-факт.
        mf.save_fact(
            "fact",
            f"{task.get('content') or ''} → {text}",
            key=task.get("fingerprint") or f"task_{task_id}",
            confidence=1.0,                      # сказано человеком, не выведено
            source=f"task:{task_id}",
            temporal_class=mf.derive_temporal_class(text),
        )
    except Exception as e:
        # Громко: без записи в память ответ не доедет до консилиума, и это
        # ровно тот тихий обрыв, ради которого строился датчик сцепления.
        log.error(f"record_answer: ответ #{task_id} не попал в память: {e}",
                  exc_info=True)

    log.info(f"record_answer: #{task_id} закрыт ответом ({len(text)} симв., "
             f"канал {source})")
    return True


QUESTION_ADDRESSING_PROMPT = """Ты решаешь, что делать с формулировкой: спросить человека или нет.

СПРОСИТЬ (verdict "patient") — когда ответ знает ТОЛЬКО он и ответ этот слова:
что принимает и в какой дозе, что чувствует, что делал, о чём договорился с
врачом, когда что запланировано, состоялось ли назначенное.

НЕ СПРАШИВАТЬ (verdict "not_patient") — только когда это ТОЧНО не к человеку:
1. Вопрос к ДАННЫМ, которые система смотрит сама — значения анализов, метрики сна.
   Под формулировкой в квадратных скобках может стоять улика «в системе УЖЕ есть
   измерения: …». Она значит ровно одно: эти числа система прочитает сама, спрашивать
   их у человека не надо. Но улика НЕ делает вопрос автоматически ненужным: она про
   ЧИСЛА, а не про решения и самочувствие. «Какие значения ферритина были» при улике —
   not_patient. «Согласовали ли дозу железа с врачом», «стало ли легче после железа»
   при той же улике — patient: измерения есть, а договорённость и ощущение есть только
   у человека.
2. Вопрос к НАУКЕ или к самой системе — «как работает утилизация глюкозы при
   варианте PPARG», «будет ли дельта-сон устойчивым», «подтвердится ли гипотеза».
3. Чистое действие без неизвестного: «сдать липазу», «записаться к врачу» —
   человеку тут нечего сообщить, кроме факта делания.

СОМНЕВАЕШЬСЯ (verdict "unsure") — когда формулировка выглядит действием, но за ней
стоит неизвестное системе: актуально ли ещё, появились ли симптомы, состоялось ли,
изменилось ли решение. Тогда НАЧИНАЙ С ВОПРОСА: сформулируй содержательный первый
вопрос человеку и положи его в "ru". Пример: «Наблюдать за симптомами контакта с
герпесом» → «Появились ли высыпания после контакта?». Правило владельца
2026-09-12: при неуверенности сначала содержательный вопрос, а не молчание и не
слепое действие.

Верни ТОЛЬКО JSON-массив, по объекту на КАЖДЫЙ вход, в том же порядке:
[{"id": <id>, "verdict": "patient" | "unsure" | "not_patient",
  "reason": "<коротко, почему>",
  "ru": "<для patient и unsure: вопрос по-русски, одной фразой, человеку>"}]
Ничего, кроме JSON."""

# Вердикты, ведущие к вопросу человеку. «unsure» здесь по решению владельца
# (2026-09-12): неуверенность разрешается СОДЕРЖАТЕЛЬНЫМ вопросом — «актуально
# ли ещё», «появились ли симптомы», — а не молчанием и не слепым действием.
# Молчание остаётся только там, где судья не ответил ВООБЩЕ: сбой ≠ сомнение,
# и спрашивать наугад при отказе модели значит рисковать лавиной (01.08).
ASKING_VERDICTS = {"patient", "unsure"}
_KNOWN_VERDICTS = ASKING_VERDICTS | {"not_patient"}


# «Вся история» — не порог и не настройка, а отсутствие окна, выраженное числом:
# `get_lab_series` принимает только n_days, и сотня лет заведомо покрывает жизнь
# человека. Константой это быть имеет право ровно потому, что физически неизменно
# (правило владельца: константа = только неизменное), а любое «разумное» окно вроде
# пяти лет было бы тем самым фильтром, который здесь и снимается.
_FULL_HISTORY_DAYS = 36500


def _measurements_evidence(text: str) -> str:
    """Улика судье: какие из упомянутых аналитов система УЖЕ измеряла. Пусто — молчим.

    Правило «вопрос к данным — не человеку» требует сведений о доступных
    измерениях. Без этой улики судья может отправить человеку вопрос, на
    который система уже умеет ответить по сохранённой истории.

    Улика, а не решение. Вердикт выносит судья — у суждения об адресате один дом
    (инвариант single_judge_of_addressing), и второй в виде списка слов-триггеров
    завести нельзя: «согласовали ли дозу железа с врачом» упоминает железо, измерения
    железа есть, а ответ всё равно только у человека.

    FAIL-OPEN, и это зеркало правила doubt_resolves_into_a_question: любой сбой
    резолвера или чтения — пустая улика, судья решает как раньше, вопрос скорее
    задаётся, чем глохнет. Тишина в этом канале уже однажды была невидима.
    """
    try:
        import lab_canon
        import labs_db
        names = lab_canon.analytes_mentioned(text)
        if not names:
            return ""
        seen = []
        for canon in sorted(names):
            # БЕЗ ОКНА, и это правка от 13.09, а не недосмотр. Дефолт get_lab_series —
            # 730 дней, то есть фильтр между БД и промптом того же класса, что снятый
            # 30.08 ручной allowlist (запись реестра report_absence_claims). Замер на
            # живом каноне: аналиты со строкой старше окна давали ПУСТУЮ
            # улику — «система этого не измеряла», — а аналит с несколькими строками давал
            # урезанный счёт. Улика отвечает на вопрос «есть ли у системы это измерение
            # ВООБЩЕ», и у такого вопроса границы нет: объявлять окно здесь нечего,
            # его надо убрать. Давность скажет сама дата.
            rows = labs_db.get_lab_series(canon, n_days=_FULL_HISTORY_DAYS)
            if rows:
                seen.append(f"{canon} — {len(rows)} знач., последнее {rows[-1]['date']}")
        return ("в системе УЖЕ есть измерения: " + "; ".join(seen)) if seen else ""
    except Exception as e:  # noqa: BLE001 — улика необязательна, вопрос важнее
        log.warning(f"_measurements_evidence: не собрал улику ({e}) — судья решает без неё")
        return ""


def addressed_to_patient(items: list[dict]) -> dict:
    """Единый судья «это вопрос К ЧЕЛОВЕКУ»: {id: {verdict, reason, ru}}.

    Один дом суждения. До 2026-09-12 его выносили ДВА разных промпта — экстрактор
    задач (ставил type) и гейт подъёма из памяти, — и они уже разошлись: экстрактор
    пропускал «согласовать с онкологом» как вопрос к пациенту, гейт такое отсекал.
    Два дома одного суждения расходятся молча, и расходились.

    Fail-closed: сбой модели или неразобранный ответ → пустой вердикт, и вызывающий
    обязан трактовать это как «не адресовано пациенту». Молчание дешевле, чем вопрос,
    на который человек не может ответить: цена ошибки здесь — выключенный канал.

    Вход: [{"id": <любой>, "text": "<формулировка>"}]. Порядок сохраняется моделью,
    но опираемся на id, а не на позицию.

    ПОВТОР ПОТЕРЯННОГО (28.09, решение владельца «переспросить потерянное»). Замер на 7
    кейсах пробы: 6 ответов из 30 не разбирались целиком (все end_turn, 492–696 токенов —
    не обрезка; ломался объект в середине). Пообъектный salvage спасал соседей, а сломанный
    объект пропадал, и на пути экстрактора пропавший вердикт НЕОБРАТИМО делает вопрос
    действием. Поэтому id без вердикта судятся ещё ОДИН раз — только они, тем же промптом:
    суждение не меняется (строгий формат по схеме пробовали и отвергли — 2 из 12 ответов
    Haiku всё равно слал текстом, а корпус из 27 сдвинул поведение на двух). Второй промах —
    прежний fail-closed. Лишние id из ответа модели (бывает больше вердиктов, чем входов)
    в результат не попадают.
    """
    if not items:
        return {}
    wanted = {str(it["id"]) for it in items}
    out = {k: v for k, v in _judge_once(items).items() if k in wanted}
    missing = [it for it in items if str(it["id"]) not in out]
    if missing:
        log.warning(f"addressed_to_patient: без вердикта {len(missing)} из {len(items)} — "
                    f"переспрашиваю только их")
        again = _judge_once(missing)
        out.update({str(it["id"]): again[str(it["id"])] for it in missing
                    if str(it["id"]) in again})
    return out


def _judge_once(items: list[dict]) -> dict:
    """Один вызов судьи → {id: вердикт}; сбой → {} (fail-closed решает вызывающий)."""
    listing = "\n".join(
        f"{it['id']}: {it['text']}" + (f"\n    [{ev}]" if (ev := _measurements_evidence(it["text"])) else "")
        for it in items)
    try:
        client = _get_client()
        response = client.messages.create(task="task_agent._judge_once",
            model=hai_core.get_model("haiku"),
            max_tokens=2000,
            system=QUESTION_ADDRESSING_PROMPT + hai_core.answer_language(),
            messages=[{"role": "user", "content": listing}],
        )
        raw = _parse_tasks_json(llm_client.answer_text(response))
    except Exception as e:
        log.warning(f"addressed_to_patient: судья не отработал ({e}) — "
                    f"fail-closed, ни одна формулировка не считается вопросом")
        return {}

    return _verdicts_from_rows(raw)


def _verdicts_from_rows(raw: list[dict]) -> dict:
    """Разобранные объекты ответа судьи → {id: {verdict, reason, ru}}.

    Отдельной функцией, чтобы ДЕФОЛТ вердикта судился тестом без сети и без денег:
    вся остальная `addressed_to_patient` — вызов модели, и проверить через неё можно
    было бы только мокая клиент, то есть проверяя мок (§20).

    Дефолт "unparsed", а НЕ "not_patient" (нить question-discard-axis, 2026-09-14).
    Оба одинаково fail-closed для СПРАШИВАНИЯ: ни один не входит в ASKING_VERDICTS,
    вопрос не задаётся. Но у вызывающего появился второй акт — снять кандидата с
    активных, — и для него это РАЗНЫЕ события: «судья посмотрел и сказал нет» можно
    закрывать навсегда, «объект разобрался, а поля вердикта в нём не было» закрывать
    нельзя, иначе артефакт разбора хоронит кандидата под видом суждения.
    """
    out = {}
    for row in raw:
        rid = row.get("id")
        if rid is None:
            continue
        out[str(rid)] = {
            # Значение пришло от модели — вход недоверенной границы: вне словаря → "unparsed"
            # (не суждение: не спрашиваем и не хороним), а не пропуск как есть (28.09).
            "verdict": (row.get("verdict") if row.get("verdict") in _KNOWN_VERDICTS
                        else "unparsed"),
            "reason": (row.get("reason") or "").strip(),
            "ru": (row.get("ru") or "").strip(),
        }
    return out


def promote_memory_questions(limit: int | None = None) -> list[dict]:
    """Поднимает вопросы из памяти в задачи, которые реально задаются человеку.

    Вопросы в memory_facts(mem_class='question') — кандидаты, не очередь
    доставки. Общий дом задаваемых вопросов — tasks; накопление в памяти
    само по себе не доказывает, что вопрос был задан.

    Отбор двухступенчатый и fail-closed на каждой: структурный (источник
    'conversation' — не 'arbiter_unverified', где вопрос выдуман моделью по картинке
    без улик в словах человека; окно свежести; не поднимался раньше) и смысловой —
    может ли на вопрос ответить ТОЛЬКО пациент. Личное решение и общий вопрос
    к научным знаниям требуют разных адресатов. Поэтому модель предлагает,
    код решает, а человек отвечает на заданный вопрос или отклоняет его.

    Числа (окно, размер партии) — в system_config: без них не поднимаем ничего.
    """
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    import health_db as db
    import memory_facts_db as mf
    import config_db as cfg

    window = cfg.get_config("questions.memory_window_days", default=None)
    batch = limit if limit is not None else cfg.get_config("questions.promote_batch",
                                                           default=None)
    try:
        window = float(window)
        batch = int(float(batch))
    except (TypeError, ValueError):
        log.warning("promote_memory_questions: нет questions.memory_window_days / "
                    "questions.promote_batch в system_config — не поднимаем")
        return []
    if batch <= 0:
        return []

    # ПОТОЛОК ПРОИЗВОДСТВА (нить question-tails, 2026-09-12). Дроссель стоял только
    # на ДОСТАВКЕ, а рождение вопросов не ограничивалось ничем: job объявлен суточным
    # (interval=86400, first=600), но бот перезапускается на каждый коммит, значит
    # срабатывает раз в РЕСТАРТ. Замер 12.09: 16 вопросов за 2ч17м семью партиями при
    # сливе 2/сутки.
    #
    # Инвариант переезжает с РАСПИСАНИЯ на ДАННЫЕ: не поднимаем, пока в очереди уже
    # лежит недоставленных не меньше дневного бюджета. Как часто врёт таймер, после
    # этого неважно — тот же урок, что с предикатом `sent_at IS NULL` в этой же нити.
    # Своего числа не заводим: потолок это дневной бюджет доставки (§9).
    queued = len(db.get_questions_needing_delivery())
    ceiling = cfg.get_config("questions.max_per_day", default=None)
    try:
        ceiling = int(float(ceiling))
    except (TypeError, ValueError):
        log.warning("promote_memory_questions: questions.max_per_day не задан — "
                    "потолка нет, не поднимаем (fail-closed, как и доставка)")
        return []
    if queued >= ceiling:
        log.info(f"promote_memory_questions: в очереди {queued} ≥ потолка {ceiling} — "
                 f"новых не поднимаем, судью не зовём")
        return []

    candidates = [
        f for f in mf.get_facts("question", since_days=int(window))
        if (f.get("source") or "") == "conversation"
    ]
    if not candidates:
        return []

    # Уже поднятые — по fingerprint, независимо от статуса задачи: вопрос,
    # который человек отклонил, не должен воскресать следующей ночью.
    with db.get_conn() as conn:
        taken = {r[0] for r in conn.execute(
            "SELECT fingerprint FROM tasks WHERE fingerprint LIKE 'question:mem:%'"
        )}
    candidates = [f for f in candidates
                  if f"question:mem:{f['id']}" not in taken][:batch]
    if not candidates:
        return []

    # Судья — общий с экстрактором задач (один дом суждения), fail-closed:
    # пустой вердикт значит «не поднимаем», а не «поднимаем всё».
    verdicts = addressed_to_patient(
        [{"id": f["id"], "text": f["value"]} for f in candidates])

    # Дедуп ПОСЛЕ судьи (нить question-tails, 2026-09-12). Отбор выше сравнивает
    # отпечатки ИСХОДНЫХ фактов и дубли, рождённые судьёй, не видит по построению:
    # два факта о согласовании дозы одной и той же добавки с врачом —
    # разные факты разными словами (близость по Жаккару 0.33, ниже любого разумного
    # порога), а судья переписал оба в одну русскую фразу и родил задачи 197 и 200.
    #
    # Асимметрия цены названа: лишний вопрос стоит одного сообщения, потерянный —
    # молчания, которое не видно. Поэтому сравнение СТРОГОЕ (нормализованное
    # совпадение), а не пороговое: склеить «дозу добавки А» с «дозой добавки Б» хуже,
    # чем пропустить перефразированный дубль.
    def _dedup_key(s: str) -> str:
        return " ".join(re.findall(r"[а-яёa-z0-9]+", (s or "").lower()))

    open_keys = {_dedup_key(r["content"]) for r in db.get_open_questions()}

    import task_guard
    guard_batch = task_guard.start_batch()
    created = []
    for mem_id, v in verdicts.items():
        if v["verdict"] not in ASKING_VERDICTS:
            log.info(f"promote_memory_questions: #{mem_id} не пациенту ({v['reason']})")
            # СЛЕД суждения (нить question-discard-axis, 2026-09-14). До этой строки
            # отклонённый судьёй кандидат оставался активным и неотличимым от того, кого
            # судья не видел НИ РАЗУ; у обоих одинаковый конец — выпасть за окно молча.
            # Датчик выброшенных кандидатов из-за этого считал работу фильтра потерей и
            # краснел тем громче, чем лучше фильтр работает. Дом ретайра уже существует
            # (retire_fact ниже по функции гасит дубли) — своего поля не заводим.
            #
            # Снимаем ТОЛЬКО по явному "not_patient". "unsure" сюда не доходит (он в
            # ASKING_VERDICTS — решение владельца «сомнение разрешается вопросом»), а
            # "unparsed" — не суждение, а артефакт разбора: хоронить по нему нельзя.
            # Цена ошибки асимметрична (потерянный вопрос — молчание, которого снаружи
            # не видно), поэтому сомнение и сбой остаются кандидатами.
            if v["verdict"] == "not_patient":
                mf.retire_fact(int(mem_id), f"судья: не пациенту — {v['reason']}")
            continue
        text = v["ru"]
        if not text:
            continue
        key = _dedup_key(text)
        if key in open_keys:
            log.info(f"promote_memory_questions: #{mem_id} дубль уже открытого вопроса "
                     f"(«{text[:60]}») — задачу не создаём")
            mf.retire_fact(int(mem_id), "дубль уже открытого вопроса")
            continue
        open_keys.add(key)
        guard_verdicts = _shadow_task_guard({"type": "question", "content": text,
                                             "source": "memory_question", "origin": str(mem_id)},
                                           guard_batch)
        task_id = db.save_task(
            guard_verdicts=guard_verdicts,
            source="memory_question",
            type_="question",
            content=text,
            priority="low",          # вопрос из разговора не срочнее клинического
            source_date=str(get_today()),
            reason="вопрос накоплен ассистентом в разговоре",
            fingerprint=f"question:mem:{mem_id}",
            # Суждение судьи — в СВОИ поля, не в `reason`: тот рендерится человеку
            # курсивом под вопросом (format_tasks_message). Строка выше намеренно
            # остаётся человеческой и одинаковой — она объясняет ПРОИСХОЖДЕНИЕ
            # вопроса, а не обоснование машины (15.09, BL-JUDGE-VERDICT-UNRECORDED-1).
            judge_verdict=v["verdict"],
            judge_reason=v.get("reason"),
        )
        if task_id:
            created.append({"id": task_id, "memory_id": mem_id, "content": text})
    log.info(f"promote_memory_questions: поднято {len(created)} из {len(candidates)}")
    return created


def should_ask_again(fingerprint: str | None) -> tuple[bool, str]:
    """Задавать ли вопрос заново, если на него уже отвечали.

    Ось срока годности — та же, что у памяти (memory_temporal_axis), второй не
    заводим. Класс ответа определяет поведение: durable — правда не меняется,
    спрашивать больше никогда; standing — держится до явной смены, по возрасту не
    тускнеет; transient — привязан к дате или относительному дню, стареет по
    memory_tuning.transient_ttl_days (дом срока уже существует, своё число не вводим).

    Этот читатель — первый, который ось УВАЖАЕТ на чтении: инвариант
    read_side_enforcement_open честно открыт, запись класс ставит, чтение до сих пор
    не спрашивало.
    """
    if not fingerprint:
        return True, "нет fingerprint — сравнить не с чем"
    try:
        import memory_facts_db as mf
        import config_db as cfg
    except Exception as e:
        return True, f"память недоступна ({e})"

    rows = [f for f in mf.get_facts("fact") if f.get("key") == fingerprint]
    if not rows:
        return True, "ответа на этот вопрос в памяти нет"

    answer = rows[0]
    tclass = answer.get("temporal_class") or "standing"
    if tclass == "durable":
        return False, "ответ durable — не меняется"
    if tclass == "standing":
        return False, "ответ standing — держится до явной смены, не по возрасту"

    ttl = cfg.get_config("memory_tuning.transient_ttl_days", default=None)
    try:
        ttl_days = float(ttl)
    except (TypeError, ValueError):
        # fail-closed: без срока из данных не перезадаём, а сообщаем
        return False, "срок transient не задан в system_config — вопрос не перезадаётся"

    stamp = (answer.get("valid_from") or answer.get("created_at") or "")[:10]
    try:
        age = (get_today() - date.fromisoformat(stamp)).days
    except Exception:
        return True, "дата ответа нечитаема"
    if age > ttl_days:
        return True, f"ответ transient и старше {ttl_days:.0f} дн. ({age} дн.)"
    return False, f"ответ transient, но свежий ({age} дн.)"


def complete_macos_reminder(task_id: int) -> bool:
    """Помечает ремайндер в macOS как выполненный по task_id в теле заметки."""
    import subprocess
    import reminders_backend
    if reminders_backend.caldav_configured():   # CalDAV (docker-install, этап 3)
        try:
            return reminders_backend.complete_task(task_id, _reminders_list())
        except Exception as e:  # noqa: BLE001 — сеть/сервер: громко
            log.warning(f"complete reminder CalDAV error: {e}")
            return False

    rl = _reminders_list().replace("\\", "\\\\").replace('"', '\\"')
    script = f'''
tell application "Reminders"
    if exists list "{rl}" then
        set matched to (reminders of list "{rl}" whose body contains "[task_id:{task_id}]")
        repeat with r in matched
            set completed of r to true
        end repeat
        return count of matched
    end if
    return 0
end tell'''

    try:
        result = subprocess.run(["osascript", "-e", script],
                                capture_output=True, text=True, timeout=10)
        count = int(result.stdout.strip()) if result.stdout.strip().isdigit() else 0
        log.info(f"Completed {count} reminders for task_id={task_id}")
        return count > 0
    except Exception as e:
        log.warning(f"complete_macos_reminder error: {e}")
        return False
