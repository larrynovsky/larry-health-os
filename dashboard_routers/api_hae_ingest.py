"""dashboard_routers.api_hae_ingest — приём health-данных от Health Auto Export по REST.

Замена хрупкого iCloud-file-sync + poll (гонка с ленивой докачкой iCloud, лаг 1-3 дня):
HAE POST'ит JSON прямо на этот эндпоинт → пишем локальный файл (provenance) → тот же
battle-tested парсер import_apple_health.process_hae_json → save_daily_summaries → daily_metrics.
Данные свежие сразу, без iCloud-лага. См. HAE REST API doc.

Безопасность: дашборд за Tailscale Serve (tailnet-приватный), но WRITE-эндпоинт обязан
иметь токен (иначе любое устройство в тайлнете могло бы залить фейковые метрики).
Токен: <HEALTH_SECRETS_DIR>/hae_ingest_token (per-tenant, как у /location/ingest): у
каждого человека свой дашборд и свой токен. До 23.09 путь был жёстко ~/.health_secrets —
телефон второго человека мог войти только токеном владельца. HAE шлёт
`Authorization: Bearer <token>`.
"""
from __future__ import annotations
from _time_inject import get_today, get_utcnow  # seam

import logging
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Request

log = logging.getLogger(__name__)
router = APIRouter(prefix="/hae", tags=["hae-ingest"])

_DATA = Path(__import__("os").environ.get("HEALTH_DATA_DIR", str(Path.home() / "health"))) / "data"
_REST_DIR = _DATA / "hae_rest"
_ECG_DIR = _DATA / "hae_rest_ecg"


def _payload_is_fresh(daily, max_age_days: int = 2) -> bool:
    """True, если распарсенный HAE-payload несёт день в пределах max_age_days.
    Гейт маркера свежести apple_health: пустой/heartbeat (daily={}) и исторический
    backfill (только старые даты) → False. Иначе датчик зеленел бы на стуке
    (ложно-зелёное), которого он призван не допускать. daily = dict[date_str→summary]."""
    if not daily:
        return False
    cutoff = (get_today() - timedelta(days=max_age_days)).isoformat()
    return max(daily) >= cutoff


def _token_path() -> Path:
    from secrets_paths import secrets_dir
    return secrets_dir() / "hae_ingest_token"


def _check_token(authorization: str | None, x_api_key: str | None) -> None:
    p = _token_path()
    if not p.exists():
        raise HTTPException(503, "hae_ingest_token не настроен на сервере")
    expected = p.read_text().strip()
    provided = ""
    if authorization and authorization.startswith("Bearer "):
        provided = authorization[len("Bearer "):].strip()
    provided = provided or (x_api_key or "").strip()
    if not expected or provided != expected:
        raise HTTPException(401, "неверный или отсутствующий токен")


@router.post("/ingest")
async def hae_ingest(
    request: Request,
    authorization: str | None = Header(None),
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    """Приём HAE Health Metrics JSON → daily_metrics. Идемпотентно (merge)."""
    _check_token(authorization, x_api_key)
    body = await request.body()
    if not body:
        raise HTTPException(400, "пустое тело")

    import json
    import os
    import uuid
    from datetime import timezone
    from hae_snapshot_policy import normalise_period, normalise_aggregation
    _REST_DIR.mkdir(parents=True, exist_ok=True)
    received = get_utcnow().replace(tzinfo=timezone.utc)
    ts = received.strftime("%Y%m%dT%H%M%S")
    fpath = _REST_DIR / f"HealthAutoExport-REST-{ts}-{uuid.uuid4().hex}.json"
    headers = getattr(request, "headers", {})
    export_context = {
        "period": normalise_period(headers.get("automation-period")),
        "aggregation": normalise_aggregation(headers.get("automation-aggregation")),
        "received_at": received.isoformat(), "reference_day": str(get_today()),
    }
    # Preserve only whitelisted coverage metadata, never authorization or device/person names.
    for target, payload in ((fpath, body), (Path(str(fpath) + ".context"), json.dumps(export_context).encode())):
        temp = target.with_name("." + target.name + ".tmp")
        try:
            with temp.open("wb") as out:
                os.chmod(temp, 0o600)
                out.write(payload)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
    try:
        import import_apple_health as ia
        daily = ia.process_hae_json(fpath, export_context=export_context)
        rows = ia.save_daily_summaries(daily, mode="merge")
    except Exception as exc:
        log.error("hae_ingest processing failed type=%s", type(exc).__name__)
        raise HTTPException(503, "data archived; canonical write not confirmed: " + type(exc).__name__)

    # Тренировки (11.11): у HAE отдельная автоматизация «Workouts» шлёт data.workouts сюда же.
    # До этого ключ лежал в файле и не читался — фитнес с часов не доходил до брифа.
    workouts_written = 0
    try:
        import json as _json
        import import_apple_health as _iaw
        import workouts_db as _wdb
        for w in _iaw.parse_hae_workouts(_json.loads(body)):
            _wdb.upsert_workout(w["date"], w)
            workouts_written += 1
    except Exception as e:  # noqa: BLE001 — метрики уже приняты; тренировки — громко, но не 500
        log.error("hae_ingest: тренировки не записаны: %s", e, exc_info=True)
        raise HTTPException(400, f"не удалось записать тренировки: {type(e).__name__}: {e}")

    # У каждой пришедшей метрики — хозяин (26.09). Прежний файловый скан (hae_checker.run_check,
    # снят 26.09) смотрел iCloud-каталоги, пустые после миграции на REST (06.07) — реестр не видел
    # НИ одной метрики, и давление тонометра пропадало молча. Судим здесь, на приёме; отказ судьи
    # не должен ронять уже принятые данные — но и не молчит (ночной триаж читает реестр).
    try:
        import hae_checker
        loud = hae_checker.judge_payload(fpath)
        if loud:
            log.warning("hae_ingest: метрики без хозяина: %s", ", ".join(loud))
    except Exception as _e:  # noqa: BLE001 — данные уже приняты
        log.error("hae_ingest: судья метрик упал: %s", _e, exc_info=True)

    # Свежесть apple_health: метим ТОЛЬКО при свежем payload (гейт). Файловый
    # _export_is_fresh смотрит iCloud-каталоги, пустые после миграции на REST, —
    # поэтому REST-путь обязан метить сам, иначе датчик врёт «мёртво» при живом потоке.
    marked_fresh = False
    try:
        if _payload_is_fresh(daily):
            import import_apple_health as _ia
            _ia._mark_apple_health_fresh()
            marked_fresh = True
    except Exception as _e:  # noqa: BLE001 — маркер не должен ронять уже принятые данные
        log.warning("hae_ingest: не удалось пометить свежесть apple_health: %s", _e)

    log.info("hae_ingest: %d дней, %d строк, тренировок %d, fresh=%s из %s",
             len(daily), rows, workouts_written, marked_fresh, fpath.name)
    pending = sorted({key for item in daily.values() for key, meta in item.get("_hae_export", {}).items()
                      if meta.get("state") not in {"complete_day", "day_to_date"}})
    return {"ok": True, "days": len(daily), "rows_written": rows, "marked_fresh": marked_fresh,
            "workouts_seen": workouts_written, "pending_complete_snapshot": pending}


@router.post("/ecg")
async def hae_ecg(
    request: Request,
    authorization: str | None = Header(None),
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    """Приём HAE ECG JSON (`data.ecg[]`) → ecg_readings (вердикт+метаданные, без волны).

    Полный payload с волной (512 Гц) сохраняется в провенанс-файл ecg_rest_ecg/;
    в БД идут только классификация/HR/severity/sampling. Идемпотентно (dedup start_time+source).
    """
    _check_token(authorization, x_api_key)
    body = await request.body()
    if not body:
        raise HTTPException(400, "пустое тело")

    _ECG_DIR.mkdir(parents=True, exist_ok=True)
    ts = get_utcnow().strftime("%Y%m%dT%H%M%S")
    fpath = _ECG_DIR / f"HealthAutoExport-ECG-{ts}.json"
    fpath.write_bytes(body)

    try:
        import json as _json
        payload = _json.loads(body)
        data = payload.get("data", payload)
        entries = data.get("ecg") or payload.get("ecg") or []
        import ecg_db
        inserted = ecg_db.save_ecg_readings(entries, source_file=fpath.name)
    except Exception as e:  # noqa: BLE001 — 400, чтобы HAE показал ошибку
        log.error("hae_ecg: парсинг/запись упали: %s", e, exc_info=True)
        raise HTTPException(400, f"не удалось обработать ECG payload: {type(e).__name__}: {e}")

    log.info("hae_ecg: %d записей получено, %d новых из %s", len(entries), inserted, fpath.name)
    return {"ok": True, "readings": len(entries), "inserted": inserted}


@router.post("/autosleep")
async def autosleep_ingest(request: Request, authorization: str | None = Header(None),
                          x_api_key: str | None = Header(None, alias="X-API-Key")):
    """Direct AutoSleep Shortcuts snapshots; use this tenant's existing ingest credential."""
    _check_token(authorization, x_api_key)
    import json
    import os
    import uuid
    import sqlite3
    from datetime import timezone
    from autosleep_payload import parse_snapshot
    import metrics_db
    size = 0
    chunks = []
    async for chunk in request.stream():
        size += len(chunk)
        if size > 65536:
            raise HTTPException(413, 'snapshot exceeds 64 KiB')
        chunks.append(chunk)
    received = get_utcnow().replace(tzinfo=timezone.utc)
    try:
        payload = json.loads(b''.join(chunks))
        fallback_timezone = None
        if isinstance(payload, dict) and payload.get('timezone') in (None, ''):
            from location_signal import tenant_timezone
            fallback_timezone = tenant_timezone()
        session = parse_snapshot(payload, received_at=received, fallback_timezone=fallback_timezone)
    except json.JSONDecodeError:
        log.warning('autosleep snapshot rejected reason=invalid_json')
        raise HTTPException(422, 'invalid AutoSleep JSON') from None
    except (ValueError, TypeError) as exc:
        reason = str(exc)
        if not reason or any(c not in 'abcdefghijklmnopqrstuvwxyz_' for c in reason):
            reason = 'invalid_snapshot'
        log.warning('autosleep snapshot rejected reason=%s', reason)
        raise HTTPException(422, 'invalid AutoSleep snapshot; check dates, timezone and duration') from None
    if session is None:
        return dict(ok=True, status='no_sleep', canonical_updated=False)
    directory = _DATA / 'autosleep_direct'
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination = directory / (uuid.uuid4().hex + '.json')
        # Archive only normalized fields, not arbitrary content/notes from the request.
        temporary = destination.with_suffix('.pending')
        try:
            with temporary.open('x', encoding='utf-8') as out:
                os.chmod(temporary, 0o600)
                json.dump(dict(session.to_dict(), source='AutoSleepDirect', received_at=received.isoformat()), out, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return metrics_db.upsert_autosleep_session(payload, received_at=received, fallback_timezone=fallback_timezone)
    except ValueError as exc:
        log.warning('autosleep snapshot not applied reason=%s', str(exc))
        raise HTTPException(409, 'snapshot conflicts with existing primary or revision') from None
    except (OSError, sqlite3.Error) as exc:
        log.error('autosleep persistence failed type=%s', type(exc).__name__)
        raise HTTPException(503, 'AutoSleep persistence not confirmed; retry') from None
