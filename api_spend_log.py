"""api_spend_log — логгер LLM-вызовов в logs/agent_api_spend.log (SX-20).

Универсальная обёртка, которую можно вызвать после каждого client.messages.create().
Формат записи — одна JSON-строка на вызов, аналогично logs/test_api_spend.log.

Использование:

    from api_spend_log import log_call
    resp = client.messages.create(model="...", ...)
    log_call(agent="literature_curator", model=resp.model or "haiku",
             tokens_in=resp.usage.input_tokens,
             tokens_out=resp.usage.output_tokens)

Здесь же — всё, что нужно, чтобы по журналу судить о потерях (api_waste): отпечаток запроса,
пометка сорванного прогона и цена вызова.
"""
from __future__ import annotations
from _time_inject import get_utcnow  # seam

import functools
import hashlib
import inspect
import json
import logging
import os
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

LOG_PATH = Path(__file__).parent / "logs" / "agent_api_spend.log"
PRICES_PATH = Path(__file__).parent / "methodology" / "llm_prices.json"
_RUN: "ContextVar[str | None]" = ContextVar("api_spend_run", default=None)
_ITEMS: "ContextVar[list[str] | None]" = ContextVar("api_spend_items", default=None)


def log_paths() -> list[Path]:
    """Журналы, по которым считается общий расход: свой и — в контейнере владельца — журнал
    хоста, куда пишет нативный бот партнёра (ключ у них общий)."""
    host = os.environ.get("HEALTH_HOST_LOGS")
    return [LOG_PATH] + ([Path(host) / LOG_PATH.name] if host else [])


def prices() -> dict:
    """{модель: {input, output[, long]}} — USD за миллион токенов."""
    return json.loads(PRICES_PATH.read_text(encoding="utf-8"))["models"]


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> "float | None":
    """Цена вызова; None — цены этой модели нет (не «бесплатно» и не «как у соседней»)."""
    table = prices()
    p = table.get(model) or table.get(re.sub(r"-\d{8}$", "", str(model)))
    if p is None:
        return None
    long = p.get("long")
    if long and tokens_in > long["above_input_tokens"]:
        p = long
    return (tokens_in * p["input"] + tokens_out * p["output"]) / 1_000_000


def request_fingerprint(request: dict) -> str:
    """Отпечаток вопроса к модели: два вызова с одним отпечатком спрашивали одно и то же.
    Необратим, текста в журнале нет."""
    asked = [request.get(k) for k in ("model", "system", "messages", "tools")]
    return hashlib.sha256(json.dumps(asked, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


def run(name: str):
    """Декоратор многошагового прогона (консилиум, консультация): вызовы внутри получают общий
    номер, а исключение помечает прогон сорванным — всё потраченное в нём ушло впустую."""
    def wrap(fn):
        def begin():
            return _RUN.set(f"{name}:{uuid.uuid4().hex[:8]}")

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def inner(*a, **kw):
                token = begin()
                try:
                    return await fn(*a, **kw)
                except Exception as e:
                    run_failed(type(e).__name__)
                    raise
                finally:
                    _RUN.reset(token)
        else:
            @functools.wraps(fn)
            def inner(*a, **kw):
                token = begin()
                try:
                    return fn(*a, **kw)
                except Exception as e:
                    run_failed(type(e).__name__)
                    raise
                finally:
                    _RUN.reset(token)
        return inner
    return wrap


@contextmanager
def items(fps: "list[str]"):
    """Вызовы внутри спрашивают о списке: fps — отпечатки его элементов. Без них сдвиг границ
    пачки выглядит новым вопросом, хотя обо всех элементах ответ уже был (31.12.2026)."""
    token = _ITEMS.set(list(fps))
    try:
        yield
    finally:
        _ITEMS.reset(token)


def run_failed(reason: str) -> None:
    """Текущий прогон кончился ничем, хотя исключения наружу не вышло. Вне прогона — ничего."""
    if _RUN.get():
        _append({"ts": get_utcnow().isoformat(timespec="seconds"), "event": "run_failed",
                 "run": _RUN.get(), "reason": reason})


def _append(rec: dict) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:   # журнал не должен ломать работу, но и не молчит
        logging.getLogger(__name__).warning("журнал расходов не записан: %r", e)


def log_call(agent: str, model: str, tokens_in: int = 0, tokens_out: int = 0,
             cache_hit: bool = False, extra: dict | None = None) -> None:
    """Append one JSON-line per call. Fail-silent (логгер не должен ломать пайплайн)."""
    try:
        rec = {
            "ts": get_utcnow().isoformat(timespec="seconds"),
            "agent": agent,
            "model": model,
            "tokens_in": int(tokens_in),
            "tokens_out": int(tokens_out),
            "cache_hit": bool(cache_hit),
        }
        if extra:
            rec.update(extra)
        if _RUN.get():
            rec["run"] = _RUN.get()
        if _ITEMS.get():
            rec["items"] = _ITEMS.get()
        _append(rec)
    except Exception:  # silent-ok: log должен fail-silent
        pass
