#!/usr/bin/env python3.11
"""
notify.py — доставка алертов с резервным НЕЗАВИСИМЫМ каналом.

Telegram = единая точка отказа: бот лёг / токен протух / нет сети → алерт
пропадает молча. Здесь: если Telegram-отправка не прошла, best-effort пинг
healthchecks.io/fail с текстом → email (канал, не зависящий от Telegram).

Резервный /fail идёт в СВОЮ проверку healthchecks — healthcheck_fallback_url (решение
владельца 07.12). До 07.12 он бил в healthcheck_url dead-man'а run_checks: недоставленная
понедельничная сводка 07.12 09:10 положила heartbeat в DOWN, и «Telegram не принял одно
сообщение» выглядело как «система умерла». Пока файла healthcheck_fallback_url нет, /fail
по-прежнему уходит в dead-man (лучше лишний email, чем тихая потеря алерта), и каждый такой
случай пишется в журнал сбоев.

notify(msg) / notify_operator(msg) — личное и требующее внимания, в Telegram;
weekly(line) — сведения в понедельничную очередь; fault(tech, person_key=None) —
технический отказ в журнал ночного цикла, без отправки человеку.
email_owner(subject, body) — редкое и читаемое целиком, письмом (заказ
BL-STALLED-THREADS-1, решение владельца 13.09). Почта здесь ТРАНСПОРТ, а не второй
отправитель: 01.08 два отправителя с разными дросселями дали 19278 сообщений, и
выключение одного не выключало другой. Один дом — один рубильник.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# Multitenancy (2026-06-30): per-tenant секреты через HEALTH_SECRETS_DIR
# (default ~/.health_secrets). Алёрт тенанта уходит на ЕГО telegram_chat_id;
# без fallback на чужой каталог.
from secrets_paths import owner_secrets_dir, secrets_dir
_SECRETS = secrets_dir()
FALLBACK_TEXT_LIMIT = 1000


def _telegram_refused(why: str, token: str) -> None:
    """Отказ Telegram — в журнал сбоев, с кодом и описанием ответа (решение владельца 07.12).

    До 07.12 отказ глотался молча: сводка 07.12 09:10 ушла резервом, а почему Telegram её не
    принял, узнать было нечем. Токен вырезается из любого текста до записи (§19): ошибка curl
    может процитировать адрес запроса, а в нём токен."""
    if token:
        why = why.replace(token, "<token>")
    fault(f"notify.telegram: отказ — {' '.join(why.split())[:300]}", person_key=None)


def _telegram(msg: str, secrets=None, reply_markup=None) -> bool:
    s = secrets or _SECRETS
    tok = s / "telegram_token"
    cid = s / "telegram_chat_id"
    if not (tok.exists() and cid.exists()):
        return False
    token = ""
    try:
        token = tok.read_text().strip()
        markup_args = (["--data-urlencode", f"reply_markup={reply_markup.to_json()}"]
                       if reply_markup is not None else [])
        # Без --fail: на 4xx Telegram отвечает телом с description — его и надо записать.
        # Код ответа — последней строкой (-w), отдельно от тела.
        r = subprocess.run(
            ["curl", "-sS", "-m", "15", "-X", "POST", "-w", "\n%{http_code}",
             f"https://api.telegram.org/bot{token}/sendMessage",
             "-d", f"chat_id={cid.read_text().strip()}",
             "--data-urlencode", f"text={msg}"] + markup_args,
            capture_output=True, timeout=25)
        import json
        out = r.stdout or b""
        if isinstance(out, str):          # вызывающий или подмена могли дать текст, а не байты
            out = out.encode()
        head, _, tail = out.rpartition(b"\n")
        code, body = (tail.decode().strip(), head) if tail.strip().isdigit() else ("?", out)
        if r.returncode != 0:
            err = r.stderr or b""
            err = err if isinstance(err, str) else err.decode(errors="replace")
            _telegram_refused(f"curl rc={r.returncode}: {err}", token)
            return False
        try:
            receipt = json.loads(body)
        except ValueError:
            _telegram_refused(f"HTTP {code}, ответ не JSON", token)
            return False
        result = receipt.get("result") if isinstance(receipt, dict) else None
        ok = (receipt.get("ok") is True and isinstance(result, dict)
              and isinstance(result.get("message_id"), int)
              and not isinstance(result["message_id"], bool) and result["message_id"] > 0)
        if ok:
            import screen_trace       # «след экрана» для отчёта о сбое: ушло — отмечаем
            screen_trace.note(msg)
        else:
            desc = receipt.get("description", "без описания") if isinstance(receipt, dict) else "не объект"
            _telegram_refused(f"HTTP {code}, {desc}", token)
        return ok
    except Exception as e:  # любой сбой = Telegram недоступен → fallback решит notify(); причина — в журнал
        _telegram_refused(f"{type(e).__name__}: {e}", token)
        return False


def _healthcheck_fail(msg: str, secrets=None) -> bool:
    s = secrets or _SECRETS
    url = s / "healthcheck_fallback_url"
    if not url.exists():
        url = s / "healthcheck_url"
        if not url.exists():
            return False
        fault("notify.fallback: /fail ушёл в проверку dead-man — healthcheck_fallback_url не настроен",
              person_key=None)
    try:
        r = subprocess.run(
            ["curl", "-fsS", "-m", "10", "--data-raw", msg[:FALLBACK_TEXT_LIMIT],
             url.read_text().strip().rstrip("/") + "/fail"],
            capture_output=True, timeout=15)
        return r.returncode == 0
    except Exception:  # silent-ok: резервный канал недоступен → notify() вернёт 'none'
        return False


def _email_settings(secrets=None):
    """(host, port, user, password, to) или None, если канал не настроен.

    §19: значения читаются в рантайме и НЕ покидают машину — ни в лог, ни в
    возврат. Наружу уходит только факт «настроено / не настроено»."""
    s = secrets or owner_secrets_dir()
    need = ("smtp_host", "smtp_user", "smtp_password")
    if not all((s / n).exists() for n in need):
        return None
    host = (s / "smtp_host").read_text().strip()
    user = (s / "smtp_user").read_text().strip()
    pwd = (s / "smtp_password").read_text().strip()
    port_f = s / "smtp_port"
    port = int(port_f.read_text().strip()) if port_f.exists() else 465
    to_f = s / "email_to"
    to = to_f.read_text().strip() if to_f.exists() else user
    if not (host and user and pwd and to):
        return None
    return host, port, user, pwd, to


def email_owner(subject: str, body: str) -> bool:
    """Положить текстовый блок в письмо владельцу. True — ушло.

    ЗАЧЕМ ОТДЕЛЬНЫЙ ВЫХОД, А НЕ ВТОРОЙ ОТПРАВИТЕЛЬ. Заказ BL-STALLED-THREADS-1:
    еженедельный отчёт нужен письмом, потому что к письму возвращаются, а
    сообщение в ленте пролистывают. Но «система пишет владельцу» обязано остаться
    ОДНИМ домом: 01.08 два отправителя с разными дросселями дали 19278 сообщений,
    и выключение одного не выключало другой. Поэтому это транспорт здесь, рядом с
    telegram и healthchecks, а не новый модуль со своим расписанием.

    ГРАНИЦА КАДЕНЦИИ. Письмо — для того, что приходит РЕДКО и читается целиком
    (недельная сводка). Срочное и ежедневное остаётся в telegram: если по письму
    пойдёт ещё и поток, владелец получит один предмет двумя голосами — ровно то,
    от чего нить избавляется.

    БЕЗОПАСНОСТЬ. Тема собирается из текста, который писала модель
    (night_investigator), поэтому CR/LF из неё вырезаются до сборки письма:
    перевод строки в заголовке — инъекция заголовков SMTP (WSTG-INPV-10), а не
    косметика. Тело в заголовки не попадает вовсе. Протокольных команд руками не
    собираем — stdlib (smtplib + EmailMessage) делает это сам, и он же отвергает
    управляющие символы в заголовках второй линией.

    Fail-closed и тихо: нет секретов — канал не настроен, возврат False. Владелец
    узнаёт об этом не отсюда, а от датчика на стороне того, кто письмо заказывал.
    Никогда не бросает: доставка отчёта не имеет права ронять вызывающего.

    ЧТО ЗНАЧИТ True, ЧЕСТНО. Сервер ПРИНЯЛ письмо — это квитанция протокола, а не
    доказательство, что владелец его увидел (ср. delivery_receipt_not_proxy у
    telegram_bot: там message_id, здесь — отсутствие отказа SMTP). Между «принято
    релеем» и «лежит во входящих» есть спам-фильтр, и машинного оракула на этот
    участок у нас нет. Первая доставка проверяется глазами владельца, дальше — его
    молчанием: не пришло две недели подряд — скажет.
    """
    import re
    import smtplib
    from email.message import EmailMessage

    cfg = _email_settings()
    if cfg is None:
        print("notify.email_owner: почтовый канал не настроен "
              "(нет smtp_host/smtp_user/smtp_password в секретах тенанта-владельца). "
              "Как включить: docs/how-to/email_channel.md",
              file=sys.stderr)
        return False
    host, port, user, pwd, to = cfg
    subj = re.sub(r"[\r\n]+", " ", str(subject or "Health OS")).strip()[:200] or "Health OS"
    try:
        m = EmailMessage()
        m["Subject"] = subj
        m["From"] = user
        m["To"] = to
        m.set_content(str(body or ""))
        with smtplib.SMTP_SSL(host, port, timeout=30) as srv:
            srv.login(user, pwd)
            srv.send_message(m)
        return True
    except Exception as e:
        # Не молчим: «отчёт не пришёл» и «отчёт не отправляли» различаются здесь.
        # Текст исключения печатаем, ЗНАЧЕНИЕ пароля в него не попадает (§19:
        # smtplib не кладёт credentials в сообщение об ошибке).
        print(f"notify.email_owner: письмо не ушло: {type(e).__name__}: {e}", file=sys.stderr)
        return False


def notify(msg: str, fallback: bool = True, *, reply_markup=None) -> str:
    """Шлёт msg в Telegram; при провале — резервный healthchecks/fail (email).

    Возврат: 'telegram' | 'fallback' | 'none' — куда фактически ушло.
    Никогда не бросает: доставка алерта не должна ронять вызывающего.
    """
    return _deliver(msg, fallback, None, reply_markup=reply_markup)


def notify_operator(msg: str, fallback: bool = True) -> str:
    """СЛУЖЕБНОЕ сообщение — всегда ОПЕРАТОРУ (владельцу), чей бы процесс ни звал.

    Решение владельца 2026-08-01: служебное — оператору, содержательное — тому, о ком
    оно. `notify()` честно-per-tenant и для содержательного это верно; для служебного
    оно означало «жалоба системы адресована тому, на кого она жалуется». Инцидент:
    вотчер партнёра три дня слал ЕМУ запросы на ревью, роль ревьюера — владельцана.

    Мед-данные тенанта сюда НЕЛЬЗЯ (канал ведёт к владельцу) — см. `owner_secrets_dir`.
    """
    return _deliver(msg, fallback, owner_secrets_dir())


REPAIR_SEEN = "night_repair_seen"      # отметку кладёт night_repair.run_night рядом с журналом сбоев
REPAIR_FRESH_S = 2 * 24 * 3600         # ремонт ночной: две пропущенные ночи подряд — чинящего нет


def _faults_journal() -> Path:
    return Path(os.environ.get("HEALTH_FAULTS_JOURNAL") or
                Path(__file__).resolve().parent / "logs" / "faults.jsonl")


def faults_journal() -> Path:
    """Путь журнала сбоев для читателей вне notify (отчёт о сбое, bug_report.collect)."""
    return _faults_journal()


def repair_provisioned() -> bool:
    """Whether this installation has a repair session, regardless of current liveness.

    The repair-seen mark's existence is enough: an old mark means repair is late
    or dead, precisely when the owner must still hear the bell. Freshness belongs
    to repairer_alive(), which guards promises of active repair, not invitations
    to the repair session. A stranger's install has no mark.
    """
    return (_faults_journal().parent / REPAIR_SEEN).exists()


def repairer_alive() -> bool:
    """Есть ли у ЭТОЙ установки тот, кто чинит сбои: свежая отметка ночного ремонта.

    Обещание «передал на починку» — утверждение о живом потребителе журнала (§18), поэтому
    оно выводится из отметки со сроком, а не из настройки. Ремонт живёт только там, где его
    поставили (у владельца — Studio); у постороннего отметки нет, и обещать нечего.
    """
    from _time_inject import get_now
    try:
        seen = int((_faults_journal().parent / REPAIR_SEEN).read_text().strip())
    except (OSError, ValueError):
        return False
    return 0 <= get_now().timestamp() - seen <= REPAIR_FRESH_S and _night_cycle_covered()


NIGHT_CYCLE_RECEIPT = "night_cycle_last_run.json"   # пишет night_cycle._heartbeat_path — тот же файл


def _night_cycle_covered() -> bool:
    """Отработал ли ночной разбор свой последний плановый запуск — по живому расписанию.

    Сбой доезжает до ремонта только через разбор: журнал → integrity → night_cycle → стол →
    night_repair. 03.10 ремонт жил (отметка 08:40), а разбор в 08:00 упал на том же сбое, что
    и утренний отчёт; бот обещал починку, которой не могло быть. Порога-числа нет: ритм берётся
    из плиста (plist_env_liveness), «не судимо» (None) — не обещаем."""
    import json
    from _time_inject import get_now
    path = Path(os.environ.get("HEALTH_NIGHT_CYCLE_RECEIPT") or
                _faults_journal().parent / NIGHT_CYCLE_RECEIPT)
    try:
        ran_at = str(json.loads(path.read_text(encoding="utf-8"))["ran_at"])
        import plist_env_liveness as pl
        from owner_nag import NIGHT_CYCLE_LABEL
        return pl.artifact_covers_last_fire(NIGHT_CYCLE_LABEL, ran_at, get_now()) is True
    except Exception:  # noqa: BLE001 — нет квитанции/расписания = дорога не доказана, не обещаем
        return False


def honest_key(person_key: str) -> str:
    """Ключ строки, обещающей «передал на починку», или её пара `.unrepaired`, если дорога
    до ремонта не доказана. У строки без пары ключ не меняется (обещания в ней нет — сторож
    tests/unit/test_repair_promise.py::test_every_repair_promise_has_unrepaired_pair)."""
    alt = f"{person_key}.unrepaired"
    try:
        import i18n
        i18n.t(alt, "ru")
    except KeyError:
        return person_key
    return person_key if repairer_alive() else alt


def _code_rel(filename: str) -> "str | None":
    """Путь файла относительно кода установки, если файл ВНУТРИ кода; иначе None.
    «<string>» (python -c) резолвится в каталог процесса — поэтому требуется настоящий файл."""
    root = Path(__file__).resolve().parent
    p = Path(filename).resolve()
    try:
        return p.relative_to(root).as_posix() if p.is_file() else None
    except ValueError:
        return None


def _caller_place(frame) -> "str | None":
    """«файл:функция» первого кадра над notify, если он в коде установки; иначе None."""
    me = Path(__file__).resolve()
    f = frame
    while f is not None and Path(f.f_code.co_filename).resolve() == me:
        f = f.f_back
    place = _code_rel(f.f_code.co_filename) if f is not None else None
    return f"{place}:{f.f_code.co_name}" if place else None


def _exc_shape(exc: "BaseException | None", place: "str | None" = None) -> dict:
    """Форма исключения без его ТЕКСТА: тип и кадры «файл:функция» внутри кода установки.

    Текст исключения не берётся никогда: у KeyError это сам ключ (например, название
    анализа), у ошибки базы — значения строки. Кадры вне каталога кода (библиотеки, пути
    с именем пользователя) отбрасываются. Это вход отчёта о сбое (bug_report), и
    безопасность отчёта держится здесь, в точке рождения записи, а не в вычистке потом.

    Сбой без исключения (вердикт, состояние) несёт одно место — того, кто позвал fault:
    первый кадр над notify (или `place`, взятый заранее — так делает afault, см. там).
    Без него все такие сбои модуля сливались в один отпечаток («none в llm_admission»,
    живой отчёт R-1 19.10). Кадр вне кода (python -c из оболочки, библиотека) — места нет,
    отчёт возьмёт `where`."""
    if exc is None:
        place = place or _caller_place(sys._getframe(1))
        return {"frames": [place]} if place else {}
    import traceback
    frames = [f"{r}:{fr.name}" for fr in traceback.extract_tb(exc.__traceback__)
              if (r := _code_rel(fr.filename))]
    return {"exc_type": type(exc).__name__, "frames": frames[-6:]}


async def afault(tech: str, person_key: "str | None" = "common.error.our_side", *,
                 exc: "BaseException | None" = None, **kw) -> "str | None":
    """fault из асинхронного кода (бот, задачи по расписанию) — вместо to_thread(fault, …).

    Запись журнала блокирующая, поэтому едет в рабочий поток. Но обрабатываемое исключение
    видно только в потоке, где оно поймано, а стек рабочего потока — код asyncio, не наш:
    через to_thread(fault) сбой терял и тип, и место (замер 20.10: sys.exc_info() в рабочем
    потоке — None; 42 места бота и расписания). Здесь оба берутся ДО передачи в поток."""
    import asyncio
    exc = exc if exc is not None else sys.exc_info()[1]
    place = None if exc is not None else _caller_place(sys._getframe(1))
    return await asyncio.to_thread(fault, tech, person_key, exc=exc, _place=place, **kw)


def claim_repeat(signature: str, state: Path, now: float, repeat_s: float) -> bool:
    """Claim a repeat window; shared pilot throttle, serialized across processes.

    State is caller-owned and tenant-scoped. Changed signature is immediately due.
    Filesystem failure propagates: caller decides whether to defer notification.
    """
    import fcntl
    import json

    state.parent.mkdir(parents=True, exist_ok=True)
    with state.open("a+", encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        try:
            last = json.load(stream)
        except ValueError:
            last = {}
        if (isinstance(last, dict) and last.get("sig") == signature
                and now - last.get("at", 0) < repeat_s):
            return False
        stream.seek(0)
        stream.truncate()
        json.dump({"sig": signature, "at": now}, stream)
    return True


def fault(tech: str, person_key: "str | None" = "common.error.our_side", *,
          exc: "BaseException | None" = None, _place: "str | None" = None,
          detail: "list[str] | None" = None, **kw) -> "str | None":
    """Технический сбой — в журнал, человеку — одна человеческая строка.

    Решение владельца 28.09 (холодное чтение сообщений): «Error code: 529», «проверь
    логи», «disk space на Studio» приходили самому человеку, в том числе партнёру, —
    пугали, а сделать с ними он ничего не мог. Вызывающий шлёт человеку ВОЗВРАТ
    (или ничего, если person_key=None: сбой человека не касается).

    Решение владельца 2026-09-28 (batch 4b): владелец не почтальон. Журнал читает
    integrity, его артефакт — ночной цикл. Мед-данных и секретов в tech не класть.

    detail — необязательные структурные токены писателя, отдельно от tech. В /bug
    допускаются только после проверки места и грамматики в bug_report.

    Текст по умолчанию обещает починку — только если чинящий жив (`repairer_alive`). Нет
    его — оператору установки (посторонний на своей машине) уходит код сбоя и куда с ним
    идти, тенанту — что узнает владелец (нить first-contact, 02.10: посторонний получал
    «ничего делать не нужно», а чинить было некому). Код рождается здесь и пишется в ту
    же строку журнала: код в сообщении и в журнале не могут разойтись.
    """
    import fcntl
    import hashlib
    import json
    import logging
    from collections import deque
    from _time_inject import get_now

    ts = get_now().astimezone().isoformat()
    # Вызов из обработчика исключения: форма того исключения, что сейчас обрабатывается, —
    # из 53 мест вызова 18 стоят в except и exc= не передаёт ни одно (замер 19.10).
    exc = exc if exc is not None else sys.exc_info()[1]
    code = hashlib.sha256(f"{ts}\n{tech}".encode()).hexdigest()[:6]   # код, не защита; sha1 CodeQL отбивает (#42)
    try:
        parts = tech.split(":", 2)
        where = parts[0]
        if len(parts) > 1 and ("/" in where or where.endswith((".py", ".sh"))):
            where += ":" + parts[1]
        # release — версия, на которой случился сбой (08.11): отчёт /bug иначе не отличал сбой
        # до обновления от рецидива после него (окно журнала — неделя).
        record = {"ts": ts, "code": code, "release": os.environ.get("HEALTH_RELEASE", ""),
                  "tenant": Path(secrets_dir()).name, "where": where, "text": tech[:500],
                  **_exc_shape(exc, _place)}
        if detail is not None:
            record["detail"] = detail  # structural writer input; bug_report validates at egress
        path = _faults_journal()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+", encoding="utf-8") as journal:
            # Бот и службы могут писать одновременно, в том числе во время обрезки.
            fcntl.flock(journal, fcntl.LOCK_EX)
            journal.write(json.dumps(record, ensure_ascii=False) + "\n")
            journal.flush()
            if os.fstat(journal.fileno()).st_size > 1024 * 1024:
                journal.seek(0)
                tail = deque(journal, maxlen=2000)
                journal.seek(0)
                journal.truncate()
                journal.writelines(tail)
    except Exception as exc:
        logging.getLogger(__name__).warning("Журнал сбоев не записан: %s", exc)
    if person_key is None:
        return None
    if person_key == "common.error.our_side" and not repairer_alive():
        from secrets_paths import is_owner   # единый сигнал владельца установки (D2)
        person_key = "common.error.self_hosted" if is_owner() else "common.error.owner_will_know"
        import i18n
        from release_notice import REPO   # один дом адреса открытого репозитория
        kw = {**kw, "code": code, "link": f"https://github.com/{REPO}/blob/main/docs/how-to/"
                                          + i18n.t("common.error.fault_page")}
    elif person_key != "common.error.our_side":
        person_key = honest_key(person_key)
    import i18n
    return i18n.t(person_key, **kw)


DESK_STATUS = "devops_desk_status.json"   # пишет devops_desk.run рядом с журналом сбоев (хост и контейнер)
DESK_OUTBOX = "devops_outbox.jsonl"       # пишет technical(), забирает devops_desk
DESK_FRESH_S = 2 * 3600                   # проход каждые 10 минут; два часа тишины — сторож стоит


def desk_status() -> dict | None:
    """Последняя отметка стола DevOps-агента; None — у этой установки его нет (или отметка нечитаема)."""
    import json
    try:
        st = json.loads((_faults_journal().parent / DESK_STATUS).read_text(encoding="utf-8"))
        return st if isinstance(st, dict) else None
    except (OSError, ValueError):
        return None


def desk_silence_hours() -> float | None:
    """Сколько часов молчит сторож DevOps-агента. None — жив или у установки его нет вовсе."""
    from _time_inject import get_now
    path = _faults_journal().parent / DESK_STATUS
    if not path.exists():
        return None
    try:
        age = get_now().timestamp() - float((desk_status() or {})["at"])
    except (KeyError, TypeError, ValueError):
        age = float("inf")                # отметка есть, но не читается — это не «жив»
    return None if 0 <= age <= DESK_FRESH_S else abs(age) / 3600


def technical(key: str, msg: str, *, info: bool = False, owner_too: bool = False, otherwise=None) -> str:
    """ТЕХНИЧЕСКОЕ сообщение — DevOps-агенту (решение владельца 2026-12-27), без медицинских данных.

    key — предмет: пока задача с этим ключом открыта, повтор её не плодит. info — к сведению, результата не ждём.
    owner_too — ещё и владельцу сразу: действие может сделать только он (ключ, счёт, его телефон).
    Сторож стоит, почтамт сломан или у установки агента нет — прежний путь `otherwise` (по умолчанию
    notify_operator): сообщение без получателя хуже сообщения не тому.
    """
    import json
    from _time_inject import get_now
    st = desk_status()
    if st and st.get("ok") is True and desk_silence_hours() is None:
        try:
            line = json.dumps({"ts": get_now().isoformat(), "key": key, "text": msg, "info": info},
                              ensure_ascii=False)
            with (_faults_journal().parent / DESK_OUTBOX).open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
            return notify_operator(msg) if owner_too else "desk"
        except OSError as e:
            print(f"notify.technical: журнал не записан ({type(e).__name__}) — шлю прежним путём", file=sys.stderr)
    return (otherwise or notify_operator)(msg)


def weekly_path() -> Path:
    """Общий дом журнала: писатели и понедельничный сборщик используют один путь."""
    return Path(os.environ.get("HEALTH_OWNER_WEEKLY") or
                Path(__file__).resolve().parent / "logs" / "owner_weekly.jsonl")


def weekly(line: str) -> bool:
    """Одна строка к сведению, БЕЗ медицинских данных. Доставка — owner_weekly.run.

    Журнал не обрезаем: ещё не доставленные события должны пережить отказ канала.
    Ошибка записи остаётся в журнале сбоев, исходный текст туда не копируется.
    Возврат — квитанция записи: True, только если строка легла в журнал (fsync). Вызывающий,
    который пишет «один раз» (safety_net._note_snapshot_absent), ставит отметку по ней — иначе
    отказ записи гасил бы единственное сообщение навсегда (ревью ночного ремонта 01.11).
    """
    import fcntl
    import json
    from _time_inject import get_now

    try:
        text = " ".join(line.split())[:280]
        if not text:
            return False
        path = weekly_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+", encoding="utf-8") as journal:
            fcntl.flock(journal, fcntl.LOCK_EX)
            journal.write(json.dumps({"ts": get_now().isoformat(), "text": text},
                                     ensure_ascii=False) + "\n")
            journal.flush()
            os.fsync(journal.fileno())
        return True
    except Exception as exc:
        fault(f"notify.weekly: journal write failed ({type(exc).__name__})", person_key=None)
        return False


def _deliver(msg: str, fallback: bool, secrets, reply_markup=None) -> str:
    try:
        kw = {"reply_markup": reply_markup} if reply_markup is not None else {}
        if _telegram(msg, secrets, **kw):
            return "telegram"
        if fallback and _healthcheck_fail(msg, secrets):
            return "fallback"
    except Exception as e:
        # Уронить вызывающего доставка права не имеет — но и молчать не имеет.
        # До 2026-08-01 здесь стоял голый `pass`, и он глотал ЛЮБУЮ ошибку, включая
        # неверную сигнатуру вызова: при рефакторинге два теста из пяти зеленели по
        # НЕВЕРНОЙ причине («none» — законный исход и при мёртвой сети, и при дефекте).
        print(f"notify: доставка упала внутри: {e!r}", file=sys.stderr)
    return "none"


if __name__ == "__main__":
    print(notify(" ".join(sys.argv[1:]) or "notify.py test"))
