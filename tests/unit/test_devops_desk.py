"""Стол DevOps-агента (devops_desk): агент не теряет технические сообщения health, а потерю видит владелец.

Почтамт, стол, Telegram и запись в контейнер подменены на границе (§20); правила сторожа — настоящие.
Данные в тестах выдуманы."""
import json
import re
from pathlib import Path

import pytest

import devops_desk as dd
import notify

pytestmark = pytest.mark.unit
T0 = 1_798_365_600.0        # 2026-12-27 10:00 UTC — дневные часы дома
H, D = 3600, 86400


class World:
    def __init__(self):
        self.cards, self.outbox, self.rows, self.told, self.status = {"done": card(status="resolved")}, [], [], [], []
        self.post_ok, self.tg_ok, self.sends, self.resolved = True, True, True, []
        self.now = T0

    def post(self, text):
        if self.post_ok:
            self.rows.append([self.now, 1 if self.sends else 0, None, text])
        return self.post_ok

    def ack(self):
        for r in self.rows:
            r[2] = r[2] or self.now

    def go(self, dt=0):
        self.now += dt
        return dd.run(now=self.now)

    def letters(self, head):
        return [r[3] for r in self.rows if r[3].startswith(dd.HEAD[head])]


def card(status="open", kind="dev_fix", summary="выдуманная поломка"):
    return {"status": status, "kind": kind, "summary": summary, "created": "2026-12-27"}


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = World()
    monkeypatch.setenv("HEALTH_DEVOPS_DESK_HOME", str(tmp_path / "desk"))
    monkeypatch.setattr(dd, "_read_cards", lambda: world.cards)
    monkeypatch.setattr(dd, "_read_outbox", lambda: world.outbox)
    monkeypatch.setattr(dd, "_post_alert", world.post)
    monkeypatch.setattr(dd, "_alert_rows", lambda: [tuple(r) for r in world.rows])
    monkeypatch.setattr(dd, "_tell_owner", lambda t: world.tg_ok and (world.told.append(t) or True))
    monkeypatch.setattr(dd, "_write_status", lambda s: world.status.append(s) or True)
    monkeypatch.setattr(dd, "_resolve_card", lambda c, d: world.resolved.append((c, d)) or True)
    monkeypatch.setattr(dd, "_home_hour", lambda now: 12)
    monkeypatch.setattr(dd, "agent_name", lambda: "Агент")
    return world


def msg(key="k", text="выдуманное сообщение", info=False, ts="1"):
    return json.dumps({"ts": ts, "key": key, "text": text, "info": info}, ensure_ascii=False)


def test_каждая_карточка_уходит_один_раз(w):
    w.cards.update({f"warn:{i}": card(summary=f"поломка-{i} " + "я" * 500) for i in range(20)})
    w.go(); w.go(600)
    text = "\n".join(w.letters("new"))
    assert all(text.count(f"поломка-{i} ") == 1 for i in range(20))
    assert all(len(r[3]) <= 4000 for r in w.rows) and len(w.rows) > 1


def test_ответ_агента_карточку_не_закрывает_а_закрывает_её_статус(w):
    """Повод сторожа: тревоги отмечены решёнными за минуты, а карточки открыты."""
    w.cards["warn:a"] = card()
    w.go(); w.ack()
    assert w.go(600)["open"] == 1
    w.cards["warn:a"] = {**card(status="resolved"), "decision": "починено"}
    st = w.go(600)
    assert st["open"] == 0 and st["closed_week"] == 1


def test_молчание_напоминание_потом_владелец(w):
    w.cards["warn:a"] = card()
    w.go(); w.go(2 * H - 60)
    assert not w.letters("remind")
    w.go(120)
    assert len(w.letters("remind")) == 1 and not w.told
    w.go(2 * H)
    assert len(w.told) == 1 and "выдуманная поломка" in w.told[0]
    w.go(D)
    assert len(w.told) == 1, "владельцу об одном и том же — не чаще раза в три дня"
    w.go(2 * D)
    assert len(w.told) == 2


def test_принял_и_пропал(w):
    w.cards["warn:a"] = card()
    w.go(); w.ack(); w.go(600)
    w.go(3 * D)
    assert len(w.letters("nudge")) == 1 and not w.told
    w.ack(); w.go(D)              # ответ без новости срок не сбрасывает
    assert len(w.told) == 1


def test_названная_помеха_начинает_срок_заново(w):
    w.cards["warn:a"] = card()
    w.go(); w.ack(); w.go(600)
    w.now += 2 * D
    assert dd.wait_item("H1", "жду решения владельца о версии", "owner", now=w.now)[0] == 0
    w.go(2 * D)
    assert not w.letters("nudge") and not w.told
    w.go(D + 1)
    assert len(w.letters("nudge")) == 1


def test_отписка_срок_не_сбрасывает(w):
    """31.12: «не делал, задача не закрыта» каждую ночь начинало три дня заново, и владелец не узнавал ничего."""
    w.cards["warn:a"] = card()
    w.go(); w.ack(); w.go(600)
    for _ in range(4):
        w.now += D
        code, said = dd.wait_item("H1", "Находка на месте. В этом проходе не делал, задача не закрыта.", now=w.now)
        assert code == 0 and "срок не сдвинут" in said
        w.go(600)
    assert len(w.letters("nudge")) == 1 and len(w.told) == 1
    assert "не делал" in dd.show(), "заметка хранится"


def test_одна_и_та_же_помеха_сдвигает_срок_один_раз(w):
    w.cards["warn:a"] = card()
    w.go(); w.ack(); w.go(600)
    for _ in range(5):
        w.now += D
        dd.wait_item("H1", "исправленной версии всё ещё нет", "outside", now=w.now)
        w.go(600)
    assert len(w.letters("nudge")) == 1 and len(w.told) == 1
    assert dd.wait_item("H1", "теперь жду решения владельца", "owner", now=w.now)[1].endswith("срок идёт заново")


def test_помеха_только_из_списка(w):
    w.cards["warn:a"] = card()
    w.go()
    code, said = dd.wait_item("H1", "не делал, задача не закрыта", "потом", now=w.now)
    assert code == 2 and "outside" in said and "не делал" not in dd.show()
    assert dd.main(["wait", "H1", "жду ответа сайта", "outside"]) == 0
    assert dd.main(["wait", "H1", "посмотрел ещё раз"]) == 0
    assert dd.main(["close", "H1", "обновил библиотеку", "outside"]) == 2


def test_непрочитанный_стол_не_закрывает_задачи_и_виден_владельцу(w):
    w.cards["warn:a"] = card()
    w.go(); w.ack()
    keep, w.cards = w.cards, None
    assert w.go(600)["open"] == 1
    w.go(2 * H)
    assert len(w.told) == 1
    w.cards = {k: v for k, v in keep.items() if k == "done"}      # стол забыл карточку — это не «починено»
    assert w.go(600)["open"] == 1


def test_почтамт_не_принимает_задачи_целы_владелец_знает(w):
    w.cards["warn:a"] = card()
    w.post_ok = False
    assert w.go()["ok"] is True and not w.told
    st = w.go(31 * 60)
    assert st["ok"] is False and len(w.told) == 1
    w.post_ok = True
    assert w.go(600)["ok"] is True and len(w.letters("new")) == 1


def test_почтамт_принял_но_не_отправил(w):
    w.cards["warn:a"] = card()
    w.sends = False
    w.go()
    assert w.go(31 * 60)["ok"] is False and len(w.told) == 1


def test_почтамт_забыл_тревогу_она_уходит_снова(w):
    w.cards["warn:a"] = card()
    w.go(); w.rows.clear(); w.go(600)
    assert len(w.letters("new")) == 1


def test_рецидив_новая_задача_и_старый_ответ_не_в_счёт(w):
    w.cards["warn:a"] = card()
    w.go(); w.ack(); w.go(600)
    w.cards["warn:a"] = card(status="resolved"); w.go(600)
    w.cards["warn:a"] = card()
    assert w.go(600)["unacked"] == 1
    assert "снова открыта" in w.letters("new")[-1]


def test_медицинское_агенту_не_уходит_а_карточка_второго_человека_уходит(w):
    for i, p in enumerate(dd.desk_policy()["owner_cards"]):
        w.cards[p] = card(summary=f"медицинское-{i}")
    w.cards["warn:x"] = card(summary="у партнёра выдуманный показатель 7.7")
    w.cards["q"] = card(kind="owner_decision", summary="вопрос владельцу")
    assert w.go()["open"] == 1
    text = "\n".join(r[3] for r in w.rows)
    assert "7.7" in text and "медицинское" not in text and "вопрос владельцу" not in text
    assert "[H1]" in text


def test_сообщение_без_карточки_и_к_сведению(w):
    w.outbox = [msg("k", "сломалось"), msg("i", "обновлено", info=True), "{оборв"]
    assert w.go()["open"] == 2
    w.outbox.append(msg("k", "сломалось опять", ts="2"))
    w.go(600)
    assert sum("сломалось" in t for t in w.letters("new")) == 1, "открытая задача не плодит вторую"
    w.go(3 * H)
    assert not any("обновлено" in t for t in w.letters("remind"))


def test_закрыть_можно_только_с_результатом(w):
    w.cards["warn:a"] = card()
    w.go()
    assert dd.close_item("H1", " ")[0] == 2 and dd.close_item("H9", "сделано и проверено")[0] == 1
    assert dd.close_item("H1", "обновил filelock, прогон зелёный", now=w.now)[0] == 0
    assert w.resolved == [("warn:a", "Агент: обновил filelock, прогон зелёный")]


def test_отказ_стола_оставляет_задачу_открытой(w, monkeypatch):
    w.cards["warn:a"] = card()
    w.go()
    monkeypatch.setattr(dd, "_resolve_card", lambda c, d: False)
    assert dd.close_item("H1", "обновил filelock, прогон зелёный")[0] == 1
    assert w.go(600)["open"] == 1


def test_ночью_владельца_не_будят_и_недоставленное_повторяют(w, monkeypatch):
    w.cards["warn:a"] = card()
    monkeypatch.setattr(dd, "_home_hour", lambda now: 3)
    w.go(); w.go(2 * H); w.go(2 * H)
    assert not w.told
    monkeypatch.setattr(dd, "_home_hour", lambda now: 9)
    w.tg_ok = False
    w.go(600)
    w.tg_ok = True
    w.go(600)
    assert len(w.told) == 1


def test_битое_состояние_не_становится_пустым(w):
    w.go()
    (dd._home() / "state.json").write_text("{")
    with pytest.raises(ValueError):
        w.go(600)
    assert len(w.status) == 1, "без прохода нет отметки «жив» — о стоящем стороже скажет owner_nag"


# ── notify.technical: куда идёт сообщение ───────────────────────────────────────

@pytest.fixture
def route(tmp_path, monkeypatch):
    monkeypatch.setenv("HEALTH_FAULTS_JOURNAL", str(tmp_path / "faults.jsonl"))
    out = []
    monkeypatch.setattr(notify, "notify_operator", lambda m, *a, **k: out.append(m) or "telegram")

    def desk(age_s=0, ok=True):
        from _time_inject import get_now
        (tmp_path / notify.DESK_STATUS).write_text(json.dumps(
            {"at": get_now().timestamp() - age_s, "ok": ok, "agent": "Агент", "open": 2, "closed_week": 1,
             "oldest_days": 4}))
    return out, desk, tmp_path / notify.DESK_OUTBOX


def test_живой_стол_забирает_техническое_себе(route):
    out, desk, box = route
    desk()
    assert notify.technical("k", "техника") == "desk" and out == []
    assert json.loads(box.read_text())["text"] == "техника"
    assert notify.technical("s", "счёт", owner_too=True) == "telegram" and out == ["счёт"]


@pytest.mark.parametrize("kw", [None, {"age_s": 3 * H}, {"ok": False}])
def test_нет_сторожа_сообщение_идёт_прежним_путём(route, kw):
    out, desk, box = route
    if kw:
        desk(**kw)
    assert notify.technical("k", "техника") == "telegram" and out == ["техника"] and not box.exists()
    other = []
    notify.technical("k", "строка", info=True, otherwise=other.append)
    assert other == ["строка"]


def _sensor():
    """Одна функция из исходника: импорт integrity_tests исполняет весь ночной монитор (урок C-207)."""
    import ast
    src = (Path(dd.__file__).parent / "integrity_tests.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.parse(src).body if getattr(n, "name", "") == "check_devops_desk_alive")
    ns: dict = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "integrity_tests.py", "exec"), ns)
    return ns["check_devops_desk_alive"]


def test_молчащий_сторож_датчик_красный_и_строка_владельцу_раз_в_день(route):
    import owner_nag as on
    from datetime import datetime
    check = _sensor()
    out, desk, _ = route
    noon = datetime(2026, 12, 27, 12, tzinfo=on.HOME_TZ)
    assert check() == {"devops_desk": "not_provisioned"}
    desk()
    assert on._desk_silence_alert(noon) is None and check() == {"devops_desk": "alive"}
    desk(age_s=5 * H)
    with pytest.raises(AssertionError):
        check()
    on._desk_silence_alert(noon); on._desk_silence_alert(noon)
    assert len(out) == 1 and "5 ч" in out[0]


def test_недельная_строка_техника_у_агента_здоровье_у_владельца(route):
    import owner_nag as on
    from datetime import date
    _, desk, _ = route
    desk()
    gates = [{"id": dd.desk_policy()["owner_cards"][0], "kind": "dev_fix"}, {"id": "warn:a", "kind": "dev_fix"}]
    line = on.engineering_queue_line(gates, date(2026, 12, 27))
    assert re.search(r"Агент ведёт технических задач: 2.*4 дня.*за неделю: 1", line) and "твоего слова: 1" in line
