#!/usr/bin/env python3.11
"""
memory_consolidation — SHADOW-движок консолидации memory_facts (R3, 2026-07-04).

⚠️ SHADOW-ONLY на этом этапе: propose() ПРЕДЛАГАЕТ действия и пишет их в
memory_consolidation_proposals со status='pending'. НИЧЕГО НЕ ПРИМЕНЯЕТ к
memory_facts. Применение — отдельный человек-гейт (R3-d), после ревью качества.

Два яруса (см. дизайн R3):
  1. DEFER-to-authority: генетика→геномный пайплайн, диагноз/онко→patient_profile,
     анализы→lab_results. Медицинские/генетические противоречия НЕ примиряются
     LLM'ом (иначе риск выбрать не тот генотип) — помечаются DEFER + medical_flag.
  2. LLM-консолидация только для чат-родных lifestyle-фактов (устройства, мелатонин,
     среда сна, кофе): MERGE разросшихся ключей, выбор текущего значения.

Действия: KEEP | MERGE | DEFER | STALE | SUPERSEDE; и ADD — долгая запись из разговора,
которую в память пускает только «да» владельца (заводит hai_chat, не эта консолидация).
"""
from __future__ import annotations
import api_spend_log
import llm_client

import hashlib
import json as _json
import logging
import re

import health_db as _hdb
import hai_core
import i18n

log = logging.getLogger(__name__)

_MODEL_ROLE = "sonnet"  # задача-суждение, не haiku
_BATCH_SIZE = 40        # больше — ответ обрезается по max_tokens
# О факте, на который ответ уже есть, заново не спрашиваем столько дней (§9, системная механика: ретраи).
# Не «никогда»: факт стареет и без правки текста (поездка прошла), и STALE иначе не появится.
_REASK_DAYS = 30


def _ensure_proposals_table():
    with _hdb.get_conn() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS memory_consolidation_proposals (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            fact_id          INTEGER,
            current_key      TEXT,
            current_value    TEXT,
            action           TEXT NOT NULL,
            canonical_key    TEXT,
            proposed_value   TEXT,
            authority_source TEXT,
            medical_flag     INTEGER DEFAULT 0,
            rationale        TEXT,
            status           TEXT DEFAULT 'pending',
            created_at       TEXT DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_mcp_status ON memory_consolidation_proposals(status);
        """)
        # additive: source_keys — список исходных ключей для entity-level MERGE (JSON)
        cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(memory_consolidation_proposals)").fetchall()]
        if "source_keys" not in cols:
            conn.execute("ALTER TABLE memory_consolidation_proposals ADD COLUMN source_keys TEXT")
        # additive (28.09.2026): квитанция отправки карточки человек-гейта. Без неё
        # неотвеченная карточка уходила заново каждую ночь (см. run_nightly).
        if "sent_at" not in cols:
            conn.execute("ALTER TABLE memory_consolidation_proposals ADD COLUMN sent_at TEXT")
        # additive (29.12.2026): отпечаток факта, о котором дан ответ. Без него одни и те же
        # факты уходили модели каждую ночь (замер с 23.10: повторы на ~$27 у двух тенантов).
        # До 31.12 колонка звалась batch_fp и хранила отпечаток ПАРТИИ: один новый факт сдвигал
        # границы, и все партии считались новыми. Старые значения ни с чем не совпадут.
        if "fact_fp" not in cols:
            conn.execute("ALTER TABLE memory_consolidation_proposals " +
                         ("RENAME COLUMN batch_fp TO fact_fp" if "batch_fp" in cols
                          else "ADD COLUMN fact_fp TEXT"))
        # additive (01.01.2027): ADD — долгая запись ждёт «да»; чего (fact|state) и из какого окна.
        for col in ("mem_class", "origin", "card_text"):
            if col not in cols:
                conn.execute(f"ALTER TABLE memory_consolidation_proposals ADD COLUMN {col} TEXT")


SYSTEM = (
    "Ты консолидируешь персональную медицинскую память, извлечённую из чата. "
    "Она разрослась: десятки ключей об одном и том же, с противоречиями. Твоя задача — "
    "предложить действие для каждого факта. Ты НЕ применяешь ничего, только предлагаешь. "
    "Безопасность важнее полноты: при сомнении — KEEP или DEFER, не SUPERSEDE."
)

PROMPT = """Факты (mem_class='fact', key | value):
{facts}

Для КАЖДОГО факта предложи ОДНО действие. Верни JSON-массив объектов:
{{"current_key": "...", "action": "KEEP|MERGE|DEFER|STALE|SUPERSEDE",
  "canonical_key": "<для MERGE — единый ключ>", "proposed_value": "<для MERGE — текущее значение>",
  "authority_source": "<для DEFER: genome|patient_profile|lab_results>",
  "medical_flag": true/false, "rationale": "кратко почему"}}

ПРАВИЛА (жёсткие):
1. DEFER (не примиряй сам!) — если факт дублирует авторитетный источник:
   - генетика/генотип/варианты (APOE, CYP2C19, FTO, genotype_*, genetic_*) → authority_source=genome
   - диагноз, химиотерапия, онкостатус, стадия → authority_source=patient_profile
   - значения анализов крови (b12, ferritin, CEA, CA19-9, гомоцистеин) → authority_source=lab_results
   Всегда medical_flag=true для DEFER. НЕ выбирай, какой генотип верный — это решает геном.
2. MERGE — разросшиеся ключи про одну lifestyle-сущность (все device_*/<имя прибора>_* про один прибор;
   melatonin_* про мелатонин; sleep_environment_* про среду сна). Дай один canonical_key и
   ВЫБЕРИ текущее значение (при противоречии доз/настроек — самое свежее/«maintained»),
   противоречие опиши в rationale. medical_flag=true если касается лечения/дозы.
3. STALE — явно устаревшее (прошедшие поездки/даты: travel_* за прошлые месяцы, next_*_date в прошлом).
4. KEEP — актуальный чат-родной lifestyle-факт без дубля и без разрастания.
5. SUPERSEDE — только если факт прямо противоречит ДРУГОМУ чат-факту и явно устарел; при
   медицинском содержании обязательно medical_flag=true (пойдёт на человек-гейт, не авто).

Только JSON-массив, без пояснений вокруг."""


def consolidation_card_text(prop: dict) -> str:
    """Текст карточки человек-гейта — с точки зрения пользователя, не БД. БЕЗ жаргона
    (valid_to/Ключ/Значение/консолидация): называет действие, показывает обратимость.
    Чистая функция → копия под регресс-тестом (жаргон не вернётся тихо). Живёт в домене
    консолидации (не в jobs/scheduled с telegram+секретами) → импортируется в тестах."""
    med = "⚕️ " if prop.get("medical_flag") else ""
    topic = i18n.t("cards.memory.topic", topic=prop.get('current_key')) if prop.get("current_key") else ""
    return i18n.t("cards.memory.review", med=med, value=(prop.get('current_value') or '')[:120],
                  topic=topic, reason=(prop.get('rationale') or '')[:220])


def _facts_for_consolidation() -> list[dict]:
    """Активные fact-строки для LLM-консолидации без authoritative-топиков:
    ими управляет назначенный источник, а не LLM по свежести текста.
    Исключаемые ключи берутся из beliefs.authoritative_keys() (анти-splitbrain),
    чтобы консолидация не предлагала заменить данные авторитетного источника."""
    import memory_facts_db as _mf
    import beliefs
    auth = beliefs.authoritative_keys()
    facts = sorted(_mf.get_facts("fact"), key=lambda f: (f.get("key") or ""))
    return [f for f in facts if (f.get("key") or "") not in auth]


def _fact_fp(fact: dict) -> str:
    """Отпечаток факта: модель, инструкция, язык, текст и id (предложение привязано к строке).
    Соседей по партии в нём нет: исчезнувший или сдвинувшийся сосед не делает факт новым."""
    return hashlib.sha256(_json.dumps(
        [hai_core.get_model(_MODEL_ROLE), SYSTEM + hai_core.answer_language(), PROMPT,
         fact.get("id"), fact["key"], fact["value"]],
        ensure_ascii=False).encode()).hexdigest()[:16]


def _batches(facts: list[dict], batch_size: int = _BATCH_SIZE,
             answered: "set[str] | frozenset" = frozenset()) -> list[list[dict]]:
    """Партии, которые надо спросить: те, где есть хоть один факт без ответа. Такая партия
    уходит целиком — новый факт может отменять соседа, и модель должна видеть обоих."""
    chunks = (facts[i:i + batch_size] for i in range(0, len(facts), batch_size))
    return [c for c in chunks if any(_fact_fp(f) not in answered for f in c)]


def _answered(fps: list[str]) -> set[str]:
    """Отпечатки фактов, о которых модель уже ответила за последние _REASK_DAYS дней.
    Непрочитанный ответ строк не оставляет — такая партия спрашивается снова."""
    if not fps:
        return set()
    with _hdb.get_conn() as conn:
        return {row[0] for row in conn.execute(
            f"SELECT DISTINCT fact_fp FROM memory_consolidation_proposals "
            f"WHERE fact_fp IN ({','.join('?' * len(fps))}) "
            f"AND created_at > datetime('now', ?)", (*fps, f"-{_REASK_DAYS} days"))}


def propose(persist: bool = True, batch_size: int = _BATCH_SIZE,
            skip: "set[str] | frozenset" = frozenset()) -> list[dict]:
    """SHADOW: LLM предлагает действия для активных fact-строк. Пишет в proposals
    (status='pending'), НЕ трогает memory_facts. Возвращает список предложений.
    Батчами (иначе ответ на 112 фактов обрезается по max_tokens); сортировка по key
    группирует разросшиеся кластеры (<прибор>_*/genetic_*) в один батч для MERGE.
    skip — отпечатки фактов, о которых ответ уже есть (решает run_nightly)."""
    facts = _facts_for_consolidation()
    if not facts:
        return []
    _ensure_proposals_table()
    by_key = {f["key"]: f for f in facts}
    client = hai_core.get_client()

    proposals: list[dict] = []
    unnamed: list[dict] = []
    for chunk in _batches(facts, batch_size, skip):
        prompt = PROMPT.format(facts="\n".join(f"{f['key']} | {f['value']}" for f in chunk))
        with api_spend_log.items([_fact_fp(f) for f in chunk]):
            resp = client.messages.create(task="memory_consolidation.propose", max_tokens=8192,
                                          model=hai_core.get_model(_MODEL_ROLE),
                                          system=SYSTEM + hai_core.answer_language(),
                                          messages=[{"role": "user", "content": prompt}])
        raw = llm_client.answer_text(resp).strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            raw = raw[4:] if raw.startswith("json") else raw
        try:
            answer = _json.loads(raw)
        except Exception as e:
            log.warning(f"Консолидация, партия с {chunk[0]['key']}: не распарсил JSON: {e}",
                        exc_info=True)
            continue
        proposals.extend(answer)
        # Факт, который модель пропустила в прочитанном ответе, остаётся как есть. Строка нужна:
        # без неё он числился бы новым и каждую ночь тянул за собой всю партию.
        named = {p.get("current_key") for p in answer}
        if answer:
            unnamed.extend({"current_key": f["key"], "action": "KEEP",
                            "rationale": "модель не назвала факт в ответе"}
                           for f in chunk if f["key"] not in named)

    if persist:
        with _hdb.get_conn() as conn:
            asked = {r[0] for r in conn.execute(
                "SELECT fact_id FROM memory_consolidation_proposals WHERE action='SUPERSEDE' "
                "AND fact_id IS NOT NULL AND (status='rejected' OR "
                "(status='pending' AND sent_at IS NOT NULL))")}
            for p in proposals + unnamed:
                ck = p.get("current_key")
                src = by_key.get(ck) or {}
                if _scalar(p.get("action")) == "SUPERSEDE" and src.get("id") in asked:
                    # человек уже спрошен или ответил «оставить» — не переспрашиваем
                    p = {"current_key": ck, "action": "KEEP", "rationale": "решает человек"}
                conn.execute(
                    """INSERT INTO memory_consolidation_proposals
                       (fact_id, current_key, current_value, action, canonical_key,
                        proposed_value, authority_source, medical_flag, rationale, fact_fp)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (src.get("id"), ck, src.get("value"), _scalar(p.get("action")),
                     _scalar(p.get("canonical_key")), _scalar(p.get("proposed_value")),
                     _scalar(p.get("authority_source")), 1 if p.get("medical_flag") else 0,
                     _scalar(p.get("rationale")), _fact_fp(src) if src else None),
                )
    return proposals


def _scalar(v):
    """Граница доверия «ответ LLM»: MERGE-промпт сам просит СТРУКТУРИРОВАННЫЕ значения
    (JSON-фасеты), и модель законно возвращает dict в proposed_value — а sqlite ждёт
    скаляр. До 2026-08-13 один такой ответ ронял ВЕСЬ ночной джоб (две ночи подряд:
    «Error binding parameter 6»), и все предложения — включая SUPERSEDE для человека —
    не доезжали. Не-скаляр сериализуется в JSON-строку: фасетные значения в state и так
    живут JSON-текстом, читатели (карточка Telegram, apply) получают то же представление."""
    if isinstance(v, (dict, list)):
        return _json.dumps(v, ensure_ascii=False)
    return v


MERGE_SYSTEM = (
    "Ты сводишь разросшиеся lifestyle-факты в МИНИМУМ канонических сущностей со "
    "СТРУКТУРИРОВАННЫМ значением (JSON-фасеты). Железные правила: (1) не терять "
    "информацию — каждая деталь исходников попадает в фасет; (2) противоречия "
    "разрешать ЯВНО — текущее значение + краткая история в отдельном фасете."
)

MERGE_PROMPT = """Исходные lifestyle-факты (key | value):
{facts}

Сведи их в МИНИМУМ канонических сущностей (например: ОДИН прибор, ОДИН melatonin,
одна sleep_environment, одна sleep_aids). Для КАЖДОЙ сущности верни объект:
{{"canonical_key": "sauna",
  "value": {{"current_duration_min": 20, "current_temp_c": 80, "timing": "...",
             "start_date": "...", "history": "10→15→20 мин", "status": "active"}},
  "current_note": "если были противоречия доз/настроек — какое текущее и почему",
  "medical_flag": true/false,
  "source_keys": ["sauna_settings", "current_sauna_duration", ...]}}

ТРЕБОВАНИЯ:
- value — JSON-ОБЪЕКТ с именованными фасетами, НЕ одна строка. Сохрани ВСЮ информацию
  (при 30-vs-15 — оба, current= самое свежее/«maintained», прошлое в history).
- Одна сущность на прибор, не четыре. Точно так же melatonin, sleep_*.
- source_keys — ВСЕ исходные ключи, вошедшие в сущность.
Только JSON-массив, без пояснений."""


def propose_merges(persist: bool = True) -> list[dict]:
    """Переделывает MERGE как entity-level: одна сущность на канонический ключ со
    структурированным JSON-значением (сохраняет все фасеты, резолвит противоречия).
    Заменяет прежние фрагментированные MERGE-предложения. Применяет НОЛЬ."""
    import memory_facts_db as _mf
    _ensure_proposals_table()
    with _hdb.get_conn() as conn:
        keys = [r[0] for r in conn.execute(
            "SELECT DISTINCT current_key FROM memory_consolidation_proposals "
            "WHERE action='MERGE' AND status='pending'").fetchall()]
    facts = {f["key"]: f["value"] for f in _mf.get_facts("fact")}
    src = [(k, facts[k]) for k in keys if k in facts]
    if not src:
        return []
    facts_txt = "\n".join(f"{k} | {v}" for k, v in src)

    client = hai_core.get_client()
    resp = client.messages.create(task="memory_consolidation.propose_merges",
        model=hai_core.get_model(_MODEL_ROLE),
        max_tokens=4096,
        system=MERGE_SYSTEM,
        messages=[{"role": "user", "content": MERGE_PROMPT.format(facts=facts_txt)}],
    )
    raw = llm_client.answer_text(resp).strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        raw = raw[4:] if raw.startswith("json") else raw
    try:
        entities = _json.loads(raw)
    except Exception as e:
        log.warning(f"Merge: не распарсил JSON: {e}", exc_info=True)
        return []

    if persist:
        with _hdb.get_conn() as conn:
            conn.execute("DELETE FROM memory_consolidation_proposals "
                         "WHERE action='MERGE' AND status='pending'")
            for e in entities:
                conn.execute(
                    """INSERT INTO memory_consolidation_proposals
                       (current_key, action, canonical_key, proposed_value,
                        source_keys, medical_flag, rationale)
                       VALUES (?, 'MERGE', ?, ?, ?, ?, ?)""",
                    (e.get("canonical_key"), e.get("canonical_key"),
                     _json.dumps(e.get("value"), ensure_ascii=False),
                     _json.dumps(e.get("source_keys", []), ensure_ascii=False),
                     1 if e.get("medical_flag") else 0, e.get("current_note")),
                )
    return entities


def _authority_contains(conn, authority_source: str | None, text: str | None) -> bool:
    """D-guard (finding 4): True ТОЛЬКО если авторитет ДЕМОНСТРАТИВНО содержит факт.
    При любом сомнении False → DEFER не применяется, факт остаётся видимым (потеря
    нового медфакта дороже, чем дубль). Проверяемо для genome (ген-токен в
    genetic_variants) и lab (имя аналита в lab_results); patient_profile — свободный
    текст диагноза, containment не доказать → False (держим видимым, консервативно).
    `text` = key + value факта: идентичность гена/аналита часто в КЛЮЧЕ (genotype_MTHFR),
    а не в value (p.Trp500Ter) — матчим по обоим."""
    if not text:
        return False
    src = (authority_source or "").lower()
    low = text.lower()
    up = text.upper()
    try:
        if "genom" in src or "genetic" in src:
            genes = conn.execute(
                "SELECT DISTINCT UPPER(gene) FROM genetic_variants WHERE gene IS NOT NULL"
            ).fetchall()
            return any(g[0] and g[0] in up for g in genes)
        if "lab" in src:
            names = conn.execute(
                "SELECT DISTINCT LOWER(test_name) FROM lab_results WHERE test_name IS NOT NULL"
            ).fetchall()
            return any(n[0] and n[0] in low for n in names)
    except Exception:
        return False
    # patient_profile / неизвестный источник — не доказать → консервативно keep
    return False


def apply_safe(dry_run: bool = True) -> dict:
    """Применяет ТОЛЬКО DEFER+STALE (низкий риск, обратимо): помечает исходные
    memory_facts active=0 + valid_to (не delete → откат тривиален). MERGE и
    SUPERSEDE НЕ трогает — они на человек-гейт (R3-d, вариант 2). Аудит: статус
    proposal → 'applied'. dry_run=True — только считает, ничего не пишет."""
    _ensure_proposals_table()
    with _hdb.get_conn() as conn:
        rows = conn.execute(
            "SELECT p.id, p.fact_id, p.action, p.authority_source, "
            "mf.key AS mkey, mf.value AS mval "
            "FROM memory_consolidation_proposals p "
            "LEFT JOIN memory_facts mf ON mf.id = p.fact_id "
            "WHERE p.status='pending' AND p.action IN ('DEFER','STALE') "
            "AND p.fact_id IS NOT NULL"
        ).fetchall()
        if dry_run:
            from collections import Counter
            return dict(Counter(r["action"] for r in rows))
        applied = {"DEFER": 0, "STALE": 0, "DEFER_kept_no_authority": 0}
        for r in rows:
            # D-guard (finding 4): DEFER прячет факт, полагая что он ДУБЛИРУЕТ
            # авторитет. Если авторитет его НЕ содержит (новый медфакт, ещё не в
            # genome/profile/labs) — прятать нельзя (потеря). Держим видимым.
            if r["action"] == "DEFER" and not _authority_contains(
                    conn, r["authority_source"],
                    f"{r['mkey'] or ''} {r['mval'] or ''}"):
                conn.execute(
                    "UPDATE memory_consolidation_proposals "
                    "SET status='deferred_kept' WHERE id=?", (r["id"],))
                applied["DEFER_kept_no_authority"] += 1
                continue
            cur = conn.execute(
                "UPDATE memory_facts SET active=0, valid_to=date('now'), "
                "updated_at=datetime('now') WHERE id=? AND valid_to IS NULL",
                (r["fact_id"],),
            )
            if cur.rowcount:
                applied[r["action"]] += 1
                conn.execute(
                    "UPDATE memory_consolidation_proposals SET status='applied' WHERE id=?",
                    (r["id"],),
                )
        return applied


def apply_merges(dry_run: bool = True) -> dict:
    """Применяет entity-level MERGE (человек-гейт, после ревью): создаёт канонический
    факт (value=структурный JSON, source='consolidation') + помечает исходные ключи
    active=0+valid_to (supersede, не delete → откат). status→applied. dry_run — считает."""
    _ensure_proposals_table()
    with _hdb.get_conn() as conn:
        props = conn.execute(
            "SELECT id, canonical_key, proposed_value, source_keys, medical_flag "
            "FROM memory_consolidation_proposals WHERE action='MERGE' "
            "AND status='pending' AND source_keys IS NOT NULL"
        ).fetchall()
        if dry_run:
            n_src = sum(len(_json.loads(p["source_keys"] or "[]")) for p in props)
            return {"entities": len(props), "source_keys": n_src}
        created, retired = 0, 0
        for p in props:
            conn.execute(
                "INSERT INTO memory_facts (mem_class, key, value, confidence, source, "
                "subject, critical_flag) VALUES ('fact', ?, ?, 0.9, 'consolidation', "
                "'self', ?)",
                (p["canonical_key"], p["proposed_value"], p["medical_flag"] or 0),
            )
            created += 1
            for k in _json.loads(p["source_keys"] or "[]"):
                cur = conn.execute(
                    "UPDATE memory_facts SET active=0, valid_to=date('now'), "
                    "updated_at=datetime('now') WHERE key=? AND mem_class='fact' "
                    "AND valid_to IS NULL AND source!='consolidation'", (k,))
                retired += cur.rowcount
            conn.execute("UPDATE memory_consolidation_proposals SET status='applied' "
                         "WHERE id=?", (p["id"],))
        return {"created": created, "retired": retired}


def summary() -> dict:
    """Сводка pending-предложений по действиям (для ревью)."""
    _ensure_proposals_table()
    with _hdb.get_conn() as conn:
        rows = conn.execute(
            "SELECT action, COUNT(*) FROM memory_consolidation_proposals "
            "WHERE status='pending' GROUP BY action"
        ).fetchall()
    return {r[0]: r[1] for r in rows}


# ── Непрерывная консолидация (A): nightly прогон + человек-гейт SUPERSEDE ──────

def pending_supersedes() -> list[dict]:
    """SUPERSEDE-предложения на человек-гейт, ещё НЕ отправленные (медицинские — не авто)."""
    _ensure_proposals_table()
    with _hdb.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, current_key, current_value, rationale, medical_flag "
            "FROM memory_consolidation_proposals WHERE status='pending' AND action='SUPERSEDE' "
            "AND sent_at IS NULL ORDER BY id"
        ).fetchall()
    return [dict(r) for r in rows]


def mark_supersede_sent(proposal_id: int) -> None:
    """Квитанция: карточка ушла человеку — больше её не шлём, ждём ответа кнопкой."""
    with _hdb.get_conn() as conn:
        conn.execute("UPDATE memory_consolidation_proposals SET sent_at=datetime('now') "
                     "WHERE id=?", (proposal_id,))


# ── Долгое — только после «да» (решение владельца 07.10, нить borrow-botkin) ──────────

def _same(text) -> str:
    return " ".join(str(text or "").casefold().split()).strip(" .!")


def _readable(text: str, own: str) -> bool:
    """Человек прочтёт это на своём языке: в русском тексте нет английских слов, кроме сказанных им самим."""
    if i18n.lang_of() != "ru":
        return bool(text.strip())
    known = set(re.findall(r"[a-z]{3,}", own.lower()))
    return bool(re.search("[а-яё]", text.lower())) and set(re.findall(r"[a-z]{3,}", text.lower())) <= known


def _nums(text: str) -> set[int]:
    """Числа записи для сверки; 07:00 и «7» — одно, единицу словами («одна чашка») не требуем цифрой."""
    return {int(x) for x in re.findall(r"\d+", text)} - {0, 1}


def card_words(value: str, say, own: str, keyed: bool) -> str:
    """Какими словами карточка спросит о записи. Слова модели (say) — если понятны, несут все числа
    записи и не короче её втрое; иначе сказанное самим человеком: машинный ключ и «none» не показываем."""
    say, own = str(say or "").strip(), " ".join(str(own or "").split())
    if say and _readable(say, own) and _nums(value) <= _nums(say) and len(value) <= 3 * len(say) + 100:
        return say
    if _readable(value, own) and (not keyed or len(own) > 600 or not own):
        return value
    return i18n.t("cards.memory.add_quote", text=own[:3000])


def propose_add(mem_class: str, value: str, key: str | None = None, origin: str = "bot",
                grounded: bool = True, card_text: str | None = None) -> str:
    """Долгая запись из разговора → предложение ADD. Возвращает, что с ней стало:
    waiting — ждёт «да» карточкой; known — так уже записано; asked — про это уже спрашивали
    (ждёт ответа или ответ был «нет»), второй карточки не будет; unverified — в словах человека
    этого нет (вывод модели, картинка): хранится здесь без карточки, в память не идёт;
    refused — у темы есть свой источник (beliefs), разговор её не правит."""
    import beliefs
    import memory_facts_db as _mf
    if beliefs.authoritative_source_for_key(key):
        return "refused"
    value = value[:3000]      # карточка показывает запись целиком: «да» на невидимый хвост не даётся
    _ensure_proposals_table()
    if any(_same(f["value"]) == _same(value) and (key is None or f.get("key") == key)
           for f in _mf.get_facts(mem_class)):
        return "known"
    with _hdb.get_conn() as conn:
        if any(_same(r[0]) == _same(value) for r in conn.execute(
                "SELECT proposed_value FROM memory_consolidation_proposals WHERE action='ADD' AND mem_class=? "
                "AND COALESCE(current_key,'')=COALESCE(?,'') AND status IN ('pending','rejected')",
                (mem_class, key))):
            return "asked"
        conn.execute("INSERT INTO memory_consolidation_proposals (current_key, action, proposed_value, "
                     "mem_class, origin, status, card_text) VALUES (?, 'ADD', ?, ?, ?, ?, ?)",
                     (key, value, mem_class, origin, "pending" if grounded else "unverified", card_text))
    return "waiting" if grounded else "unverified"


def pending_adds() -> list[dict]:
    """ADD, карточки которых ещё не ушли, — не больше суточного остатка. Потолок стережёт
    человека: облачная модель может прислать сколько угодно, лишнее дождётся следующих суток."""
    import config_db
    import memory_facts_db as _mf
    per_day = int(config_db.get_config("memory_cards_per_day", 5))
    _ensure_proposals_table()
    with _hdb.get_conn() as conn:
        sent = conn.execute("SELECT COUNT(*) FROM memory_consolidation_proposals WHERE action='ADD' "
                            "AND sent_at > datetime('now','-1 day')").fetchone()[0]
        rows = [dict(r) for r in conn.execute(
            "SELECT id, current_key, proposed_value, mem_class, origin, card_text FROM memory_consolidation_proposals "
            "WHERE action='ADD' AND status='pending' AND sent_at IS NULL ORDER BY id LIMIT ?",
            (max(per_day - sent, 0),))]
    now = {f["key"]: f["value"] for f in _mf.get_facts("fact") if f.get("key")}
    return [{**r, "was": now.get(r["current_key"])} for r in rows]


def add_card_text(prop: dict) -> str:
    """Карточка «записать в память?». Прежнее значение показываем: «да» его заменит."""
    value = prop.get("card_text") or prop["proposed_value"]
    was = str(prop.get("was") or "")
    if was:
        was = i18n.t("cards.memory.add_was", value=was[:120]) if _readable(was, "") else i18n.t("cards.memory.add_was_other")
    return i18n.t("cards.memory.add", value=value, was=was,
                  window=hai_core.WINDOWS.get(prop.get("origin") or "", i18n.t("cards.memory.window_bot")))


def proposal_action(proposal_id: int) -> str | None:
    _ensure_proposals_table()
    with _hdb.get_conn() as conn:
        r = conn.execute("SELECT action FROM memory_consolidation_proposals WHERE id=?", (proposal_id,)).fetchone()
    return r[0] if r else None


def apply_add(proposal_id: int) -> bool:
    """«Да» владельца: записать долгое. Единственный путь долгого из разговора в память."""
    import memory_facts_db as _mf
    with _hdb.get_conn() as conn:
        p = conn.execute("SELECT * FROM memory_consolidation_proposals WHERE id=? AND action='ADD'",
                         (proposal_id,)).fetchone()
        # Занимаем строку ДО записи: второе нажатие той же кнопки не должно писать второй раз.
        if not p or not conn.execute("UPDATE memory_consolidation_proposals SET status='applied' "
                                     "WHERE id=? AND status='pending'", (proposal_id,)).rowcount:
            return False
    try:
        # standing — не догадка о классе: человек сам ответил «да» на «записать надолго».
        ok = _mf.save_fact(p["mem_class"], p["proposed_value"], key=p["current_key"], confidence=1.0,
                           source="conversation", temporal_class="standing", origin=p["origin"] or "bot") > 0
        if ok and p["mem_class"] == "fact" and p["current_key"]:
            _hdb.apply_stated(p["current_key"], p["proposed_value"], source="conversation")
    except Exception:
        with _hdb.get_conn() as conn:       # не записалось — кнопка должна сработать ещё раз
            conn.execute("UPDATE memory_consolidation_proposals SET status='pending' WHERE id=?", (proposal_id,))
        raise
    return ok


def apply_supersede(proposal_id: int) -> bool:
    """Применить ОДНУ SUPERSEDE после одобрения в Telegram: пометить факт active=0+
    valid_to (обратимо, не delete). Возвращает True если факт снят."""
    with _hdb.get_conn() as conn:
        p = conn.execute(
            "SELECT fact_id, current_key, status FROM memory_consolidation_proposals "
            "WHERE id=? AND action != 'ADD'", (proposal_id,)).fetchone()
        if not p or p["status"] != "pending":
            return False
        if p["fact_id"]:
            cur = conn.execute(
                "UPDATE memory_facts SET active=0, valid_to=date('now'), "
                "updated_at=datetime('now') WHERE id=? AND valid_to IS NULL", (p["fact_id"],))
        else:
            cur = conn.execute(
                "UPDATE memory_facts SET active=0, valid_to=date('now'), "
                "updated_at=datetime('now') WHERE key=? AND mem_class='fact' "
                "AND valid_to IS NULL", (p["current_key"],))
        conn.execute("UPDATE memory_consolidation_proposals SET status='applied' WHERE id=?",
                     (proposal_id,))
        return cur.rowcount > 0


def reject(proposal_id: int) -> bool:
    """Отклонить предложение (человек сказал 'нет'): status→rejected, факт не тронут."""
    _ensure_proposals_table()
    with _hdb.get_conn() as conn:
        cur = conn.execute(
            "UPDATE memory_consolidation_proposals SET status='rejected' "
            "WHERE id=? AND status='pending'", (proposal_id,))
        return cur.rowcount > 0


def run_nightly() -> dict:
    """Непрерывная консолидация (launchd nightly). propose() над активными фактами;
    авто-применяет DEFER+STALE (обратимо); SUPERSEDE оставляет pending на Telegram-гейт.
    Чистит прежние pending, чтобы набор был свежий. Партия, о каждом факте которой
    ответ уже есть, модели не отправляется: её предложения остаются в силе.
    Возвращает сводку для доставки."""
    # Партнёрская база могла родиться до появления таблицы: DELETE до ensure ронял
    # весь джоб «no such table» две ночи подряд (12–13.08) — консолидация у тенанта
    # не работала вовсе, а heartbeat честно старел.
    _ensure_proposals_table()
    facts = _facts_for_consolidation()
    answered = _answered([_fact_fp(f) for f in facts])
    kept = answered - {_fact_fp(f) for c in _batches(facts, answered=answered) for f in c}
    marks = ",".join("?" * len(kept))   # пусто → «NOT IN ()»: SQLite это принимает, чистятся все
    with _hdb.get_conn() as conn:
        # Отправленную карточку, ждущую ответа, не стираем: до 28.09 её пересоздавали
        # под новым id и слали снова каждую ночь, а кнопки старой указывали в пустоту.
        # ADD не стираем вовсе: её завёл разговор, а не эта ночь, — заново её никто не создаст.
        conn.execute("DELETE FROM memory_consolidation_proposals WHERE status='pending' "
                     "AND action != 'ADD' AND NOT (action='SUPERSEDE' AND sent_at IS NOT NULL) "
                     f"AND COALESCE(fact_fp, '') NOT IN ({marks})", tuple(kept))
        # DEFER, отложенный без подтверждения в авторитетном источнике: источник мог
        # пополниться с прошлой ночи. Сверяет apply_safe по базе, модель для этого не нужна.
        # Только последний ответ о факте: прежний мог быть DEFER, а новый уже KEEP.
        conn.execute("UPDATE memory_consolidation_proposals SET status='pending' "
                     f"WHERE status='deferred_kept' AND fact_fp IN ({marks}) AND id IN "
                     "(SELECT MAX(id) FROM memory_consolidation_proposals GROUP BY fact_id)",
                     tuple(kept))
    proposed = propose(persist=True, skip=answered)
    applied = apply_safe(dry_run=False)
    sup = pending_supersedes()
    return {"proposed": len(proposed), "auto_applied": applied,
            "pending_supersede": len(sup)}
