"""trips_snapshot — поездки владельца по снимку от его агента-консьержа, а не по календарю.

Календарь общий: в нём лежат рейсы родных, и Health принимал чужой перелёт за поездку владельца
(30.12: задачи #404/#413 привязались к рейсу, на котором летел не он). Снимок присылает
письмом агент из списка trips.snapshot_senders (system_config, данные тенанта; пусто — приём выключен).
Снимок действует, пока не придёт следующий, сколько бы времени ни прошло (решение владельца 30.12:
рейсы меняются редко, ежедневная рассылка — лишние токены). Календарь — только пока снимка не было ни разу.

Письмо: тема «Поездки владельца: снимок», тело — один JSON схемы health-trips-v1 (можно в блоке ```json):
{"schema":"health-trips-v1","generated_at":ISO+зона,"source":<отправитель>,
 "trips":[{"id","kind":flight|trip,"depart":ISO+зона,"arrive":ISO+зона|null,"from","to",
           "flight":str|null,"status":planned|cancelled,"is_owner":bool (нет — true)}]}
Строки is_owner=false отбрасываются и не хранятся (чужие поездки в медицинской базе не нужны).
"""
import json
import logging
import re
from datetime import datetime

import config_db
import health_db

log = logging.getLogger(__name__)

SUBJECT = "Поездки владельца: снимок"
SCHEMA = "health-trips-v1"
_KINDS = ("flight", "trip")
_STATUSES = ("planned", "cancelled")
_BODY = re.compile(r"<письмо[^>]*>\n?(.*?)</письмо>", re.S)


def senders() -> set[str]:
    raw = config_db.get_config("trips.snapshot_senders") or ""
    return {p.strip() for p in str(raw).split(",") if p.strip()}


def is_snapshot_letter(letter: dict) -> bool:
    subj = re.sub(r"^(\s*re:\s*)+", "", letter.get("subject") or "", flags=re.I).strip()
    return subj == SUBJECT


def _when(v, field: str, *, null: bool = False) -> str | None:
    if v is None and null:
        return None
    if not isinstance(v, str):
        raise ValueError(f"{field}: нужна строка ISO с зоной")
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{field}: не ISO-дата") from None
    if dt.tzinfo is None:
        raise ValueError(f"{field}: нет часовой зоны")
    return dt.isoformat()


def _str(v, field: str, *, null: bool = False) -> str | None:
    if v is None and null:
        return None
    if not isinstance(v, str) or not v.strip() or len(v) > 80:
        raise ValueError(f"{field}: нужна непустая строка до 80 знаков")
    return v.strip()


def parse_trips_letter(wrapped: str, peer: str) -> dict:
    """Тело письма → {generated_at, trips}. Любая ошибка схемы — ValueError с причиной."""
    m = _BODY.search(wrapped or "")
    body = m.group(1) if m else (wrapped or "")
    a, z = body.find("{"), body.rfind("}")
    if a < 0 or z < a:
        raise ValueError("в теле нет JSON")
    try:
        doc = json.loads(body[a:z + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON не разбирается: {exc.msg}") from None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise ValueError(f"schema должна быть {SCHEMA}")
    if doc.get("source") != peer:
        raise ValueError("source не совпадает с отправителем")
    trips_in = doc.get("trips")
    if not isinstance(trips_in, list) or len(trips_in) > 200:
        raise ValueError("trips: нужен список (до 200)")
    trips = []
    for i, t in enumerate(trips_in):
        f = f"trips[{i}]"
        if not isinstance(t, dict):
            raise ValueError(f"{f}: нужен объект")
        mine = t.get("is_owner", True)
        if not isinstance(mine, bool):
            raise ValueError(f"{f}.is_owner: нужен true/false")
        if t.get("kind") not in _KINDS or t.get("status") not in _STATUSES:
            raise ValueError(f"{f}: kind из {_KINDS}, status из {_STATUSES}")
        row = {"id": _str(t.get("id"), f + ".id"), "kind": t["kind"], "status": t["status"],
               "depart": _when(t.get("depart"), f + ".depart"),
               "arrive": _when(t.get("arrive"), f + ".arrive", null=True),
               "from": _str(t.get("from"), f + ".from"), "to": _str(t.get("to"), f + ".to"),
               "flight": _str(t.get("flight"), f + ".flight", null=True)}
        if row["arrive"] and row["arrive"] < row["depart"]:
            raise ValueError(f"{f}: arrive раньше depart")
        if mine:   # чужая строка проверена, но не хранится
            trips.append(row)
    return {"generated_at": _when(doc.get("generated_at"), "generated_at"), "trips": trips}


def record_snapshot_letter(letter: dict) -> str:
    """Письмо-снимок → строка trip_snapshots. Возвращает исход: saved | duplicate | older | refused:<причина>.
    Чужой отправитель и кривая схема ничего не меняют."""
    peer = letter.get("peer")
    if peer not in senders():
        log.warning("trips_snapshot: отправитель %r не в trips.snapshot_senders — снимок не принят", peer)
        return "refused:отправитель не в списке приёма снимков"
    try:
        snap = parse_trips_letter(letter.get("wrapped") or "", peer)
    except ValueError as exc:
        log.warning("trips_snapshot: снимок от %s отклонён — %s", peer, exc)
        return f"refused:{exc}"
    with health_db.get_conn() as conn:
        last = conn.execute("SELECT generated_at FROM trip_snapshots ORDER BY generated_at DESC, id DESC "
                            "LIMIT 1").fetchone()
        if last and _utc(last["generated_at"]) > _utc(snap["generated_at"]):
            log.warning("trips_snapshot: снимок от %s старее действующего — пропущен", peer)
            return "older"
        cur = conn.execute("INSERT OR IGNORE INTO trip_snapshots (message_id, peer, generated_at, trips_json) "
                           "VALUES (?,?,?,?)", (letter["message_id"], peer, snap["generated_at"],
                                                json.dumps(snap["trips"], ensure_ascii=False)))
    return "saved" if cur.rowcount else "duplicate"


def _utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def current() -> dict | None:
    """Действующий снимок (самый поздний generated_at) или None, если снимков не было ни разу."""
    with health_db.get_conn() as conn:
        rows = conn.execute("SELECT generated_at, peer, trips_json FROM trip_snapshots").fetchall()
    if not rows:
        return None
    r = max(rows, key=lambda r: _utc(r["generated_at"]))
    return {"generated_at": r["generated_at"], "peer": r["peer"], "trips": json.loads(r["trips_json"])}


def reply_text(outcome: str) -> str:
    """Ответ своему отправителю — только о беде (saved/duplicate молча: эхо «принято» гоняло бы ботов)."""
    if outcome == "older":
        return "Снимок старее действующего — не принят. Пришлите актуальный."
    return ("Снимок не принят: " + outcome.split(":", 1)[-1] +
            f". Нужна схема {SCHEMA}, см. письмо BERR-261230-1.")


if __name__ == "__main__":
    w = ('<письмо от="concierge-example">\n```json\n{"schema":"health-trips-v1","generated_at":"2030-12-30T08:00:00+02:00",'
         '"source":"concierge-example","trips":[{"id":"a","kind":"flight","depart":"2031-01-15T10:00:00+02:00",'
         '"arrive":null,"from":"X","to":"X","flight":"A1","status":"planned"},{"id":"b","kind":"flight",'
         '"depart":"2031-01-03T10:00:00+02:00","arrive":null,"from":"X","to":"Y","flight":"ZZ333",'
         '"status":"planned","is_owner":false}]}\n```\n</письмо>\nхвост')
    got = parse_trips_letter(w, "concierge-example")
    assert [t["id"] for t in got["trips"]] == ["a"], got
    print("ok")
