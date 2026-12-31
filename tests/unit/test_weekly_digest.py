"""Характеризация weekly_digest (нить weekly-digest, 2026-09-05).

Что стережём: (1) отбор сюжетов — код, не модель; (2) гейт краснеет на подсадке и
молчит на чистом тексте (позит+негат); (3) решение outbox-читателя — таблица;
(4) секретные пути не доходят до промпта. API не зовётся: render/judge — вне периметра
(их оракул — dry-run на Studio, квитанция коммита).
"""
import json
from datetime import datetime

import pytest

import weekly_digest as wd

C = wd.Commit


def _cs(n, subj="safety_net: x", files=("safety_net.py",)):
    return [C(f"{i:07x}", "2026-09-01", subj, "", list(files)) for i in range(n)]


def test_group_threads_by_handoff_marker_and_path():
    cs = [C("a", "2026-09-01", "docs(handoff): norm-from-documents — снимок", "", ["docs/handoff/norm-from-documents/x.md"]),
          C("b", "2026-09-01", "реестр: запись", "", ["docs/handoff/norm-from-documents/y.md"]),
          C("c", "2026-09-01", "safety_net: пол по величине", "", ["safety_net.py"]),
          C("d", "2026-09-01", "x", "", ["tests/t.py"])]
    g = wd._group_threads(cs)
    assert set(g) == {"norm-from-documents", "safety_net", "x"}
    assert len(g["norm-from-documents"]) == 2



def test_handoff_subject_with_word_nit_names_the_thread_not_the_word():
    """Ночь 17.10 (карточка 20bfeb78): «docs(handoff): нить nutrition-homes — …» относился к нити
    «нить», и thread_last_activity не знал nutrition-homes — нить-сирота не доходила до владельца
    вопросом «добить или закрыть». Мутант прежнего выражения краснеет здесь."""
    c = C("e", "2026-10-07", "docs(handoff): нить nutrition-homes — конституции", "",
          ["docs/handoff/INDEX.md"])
    assert wd._thread_name(c) == "nutrition-homes"
    assert wd._thread_name(C("f", "2026-09-01", "docs(handoff): norm-from-documents — снимок", "", [])) \
        == "norm-from-documents"

def test_major_threads_is_code_not_model():
    threads = {"big": _cs(6), "mid": _cs(3), "small": _cs(2), "прочее": _cs(40)}
    assert wd._major_threads(threads) == ["big", "mid"]          # «прочее» и <3 — доделки
    raw = wd._threads_as_text(threads)
    assert raw.startswith("ОБЯЗАТЕЛЬНЫЕ СЮЖЕТЫ (в этом порядке): big, mid")
    assert "· small · 2 коммитов" not in raw or "доделка" in raw


def test_visible_by_hints():
    assert wd._is_visible(_cs(1, files=("jobs/scheduled.py",)))
    assert not wd._is_visible(_cs(1, files=("tests/unit/t.py",)))


@pytest.mark.parametrize("text,expect", [
    ("Пациент в ремиссии после лечения", "blocked"),        # литерал diagnosis_guard
    ("Показатель 12.5 ng/mL", "blocked"),                    # значение с единицей
    ("Измерено 29.08.2026", "blocked"),                      # дата измерения
    ("Сделали коммит и триаж", "blocked"),                   # жаргон из файла данных
    ("Тренд онкомаркеров теперь ждёт второго забора", "pass"),  # возможность — можно
    ("Каталог логики тестостерона", "pass"),                 # «лог»/«тест» внутри слов — нет
])
def test_gate_positive_and_negative(text, expect):
    lex = frozenset({"в ремиссии", "доктор_икс"})
    assert wd.gate_text(text, lex).verdict == expect, wd.gate_text(text, lex)


def test_header_line_not_judged():
    v = wd.gate_text("*Что изменилось за неделю: 31.08–06.09.2026*\n\n*А*\nчисто", frozenset(), raw="")
    assert v.verdict == "pass"


def test_unsupported_numbers_catches_invented_and_allows_sourced():
    assert wd._unsupported_numbers("три клика и 300 МБ, шкала 0 до 100", "score_0_100") == ["300"]
    assert wd.gate_text("39 дней молчал", frozenset(), raw="молчал 39 дней").verdict == "pass"
    assert "unsupported_numbers:40" in wd.gate_text("40 дней", frozenset(), raw="39 дней").hits_class[0]


def test_negative_control_mutation_kills_lexicon_hit():
    """Снятый лексикон → подсадка проходит: доказывает, что позитив выше держится
    лексиконом, а не случайным классом."""
    assert wd.gate_text("Пациент в ремиссии", frozenset()).verdict == "pass"


def test_sujets_split():
    t = "*Шапка*\n\n*А*\nтекст\n\n*Б*\nтекст\n\n*Ещё починили:* x"
    assert wd._sujets(t) == ["*А*\nтекст", "*Б*\nтекст"]


D = {"week": "2026-W36", "text": "t", "gate": {"verdict": "pass"}}
OK = {"health": "pass", "health_partner": "pass"}
SUN9 = datetime(2026, 9, 6, 9, 0)


@pytest.mark.parametrize("now,digest,verd,last,expect", [
    (SUN9, None, OK, None, "wait"),
    (datetime(2026, 9, 5, 23, 0), D, OK, None, "not_yet"),
    (datetime(2026, 9, 6, 8, 59), D, OK, None, "not_yet"),
    (SUN9, D, OK, None, "send"),
    (SUN9, D, {"health": "pass", "health_partner": None}, None, "wait"),
    (SUN9, D, {"health": "pass", "health_partner": "blocked"}, None, "blocked"),
    (SUN9, {**D, "text": None, "gate": {"verdict": "blocked"}}, OK, None, "blocked"),
    (SUN9, D, OK, "2026-W36", "done"),
    (SUN9, D, OK, "2026-W35", "send"),
])
def test_due_table(now, digest, verd, last, expect):
    assert wd.due(now, digest, verd, last) == expect


@pytest.mark.parametrize("decision,now,digest,dir_ok,expect", [
    # 04.10: текста нет, папка генератора есть, вс после 09:00 — раньше молчало, W40 потерян
    ("wait", SUN9, None, True, True),
    ("wait", SUN9, None, False, False),          # генератора у установки нет — молчание законно
    ("wait", datetime(2026, 9, 6, 8, 59), None, True, False),   # до окна доставки
    ("wait", datetime(2026, 9, 5, 23, 0), None, True, False),   # суббота
    ("wait", SUN9, D, False, True),              # текст есть, вердикта соседа нет
    ("blocked", datetime(2026, 9, 5, 22, 5), D, True, True),    # блок — сразу
    ("blocked", SUN9, None, True, False),
    ("send", SUN9, D, True, False),
    ("done", SUN9, D, True, False),
])
def test_alarm_table(decision, now, digest, dir_ok, expect):
    assert wd.alarm(decision, now, digest, dir_ok) is expect


def test_чужой_блок_из_общей_папки_блокирует_и_того_кто_видит_только_себя(tmp_path, monkeypatch):
    """С 30.09 владелец (контейнер) и партнёр (хост) видят тенантом только себя; общая папка —
    единственное место, где встречаются их вердикты. Блок соседа обязан остановить и меня."""
    monkeypatch.setattr(wd, "OUT_DIR", tmp_path)
    w = "2026-W41"
    (tmp_path / f"{w}.gate.health.json").write_text('{"verdict": "pass"}')
    (tmp_path / f"{w}.gate.health_partner.json").write_text('{"verdict": "blocked"}')
    (tmp_path / f"{w}.gate.health_partner.tmp").write_text("недописанный")   # tmp не вердикт
    v = wd.verdicts(w, ["health"])
    assert v == {"health": "pass", "health_partner": "blocked"}
    assert wd.due(datetime(2026, 10, 11, 9, 0), {**D, "week": w}, v, "2026-W40") == "blocked"
    (tmp_path / f"{w}.gate.health_partner.json").write_text("{битый")
    assert "blocked" in wd.verdicts(w, ["health"]).values()          # битый чужой — не pass
    assert wd.verdicts("2026-W42", ["health"]) == {"health": None}    # своего нет — ждём


def test_блок_гейтом_генератора_не_выдаётся_за_пропавший_вердикт(tmp_path, monkeypatch):
    """W48 (29.11): текст отбит гейтом генератора → write_tenant_verdict не пишет файла ни у
    одного тенанта, свой тег = None, и алерт звучал «missing verdicts=1» — искали вердикт,
    которого быть не могло. Причина обязана называть гейт генератора и его класс."""
    monkeypatch.setattr(wd, "OUT_DIR", tmp_path)
    w = "2026-W48"
    # Как было на деле: W48 отбит словарём за «датчик» (weekly_digest.log 28.11 22:00), kind lexicon.
    digest = {"week": w, "text": None, "gate": {"verdict": "blocked", "kind": "lexicon",
                                                 "hits_class": ["jargon:датчик"]}}
    (tmp_path / f"{w}.json").write_text(json.dumps(digest))
    assert wd.write_tenant_verdict(w, "health") is None
    verd = wd.verdicts(w, ["health"])
    assert verd == {"health": None}
    assert wd.due(datetime(2026, 11, 29, 9, 0), digest, verd, "2026-W47") == "blocked"
    reason = wd.block_reason(digest, verd)
    assert reason == "generator gate blocked (lexicon)"
    assert "missing" not in reason
    # остальные ветки — та же очерёдность, что в due()
    assert wd.block_reason(None, {"health": None}) == "no digest file"
    assert wd.block_reason(D, {"health": "pass", "health_partner": "blocked"}) == \
        "tenant verdict blocked: health_partner"
    assert wd.block_reason(D, {"health": "pass", "health_partner": None}) == "missing verdicts=1"


def test_outbox_alert_names_generator_gate_not_missing_verdict(db, tmp_path, monkeypatch):
    """Поведение, а не функция (ревью 29.11, ce1d474b): настоящий weekly_digest_outbox на
    отбитом тексте недели. W48: генератор отбил текст за jargon:датчик (kind lexicon), файлов
    вердиктов ни у кого нет — алерт обязан назвать гейт генератора, а не «missing verdicts».
    Отрицательный контроль: со старой строкой jobs/scheduled.py этот тест красный."""
    import asyncio
    import types
    from zoneinfo import ZoneInfo
    import config_db
    import notify
    from jobs import scheduled
    w = "2026-W48"
    monkeypatch.setattr(wd, "OUT_DIR", tmp_path)
    (tmp_path / f"{w}.json").write_text(json.dumps(
        {"week": w, "text": None, "gate": {"verdict": "blocked", "kind": "lexicon",
                                          "hits_class": ["jargon:датчик"]}}))

    class Sunday(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 29, 9, 30, tzinfo=tz)
    monkeypatch.setattr(scheduled, "_dt", Sunday)
    monkeypatch.setattr(scheduled, "get_chat_id", lambda: 1)
    monkeypatch.setattr(scheduled, "_resolve_brief_tz", lambda: (ZoneInfo("UTC"), "UTC", True))

    async def no_send(*a, **kw):
        raise AssertionError("отбитый текст ушёл читателю")
    monkeypatch.setattr(scheduled, "send_long", no_send)
    faults = []
    monkeypatch.setattr(notify, "fault", lambda tech, **kw: faults.append(tech))
    asyncio.run(scheduled.weekly_digest_outbox(types.SimpleNamespace(bot=None)))
    assert len(faults) == 1, faults
    assert faults[0] == f"weekly_digest: blocked {w}; generator gate blocked (lexicon)", faults[0]
    assert config_db.get_config(scheduled._DIGEST_ALERT_KEY) == w
    asyncio.run(scheduled.weekly_digest_outbox(types.SimpleNamespace(bot=None)))
    assert len(faults) == 1, "алерт о той же неделе повторился"


def test_scrub_secret_paths():
    assert wd._scrub_secret_paths("файл ~/.health_secrets/anthropic_key") == "файл <secret-path>"
    assert wd._scrub_secret_paths("/Users/x/.health_secrets_partner/telegram_token и") == "<secret-path> и"


def test_current_week_iso():
    assert wd.current_week(datetime(2026, 9, 5)) == "2026-W36"
    assert wd.current_week(datetime(2026, 9, 6)) == "2026-W36"
    assert wd.current_week(datetime(2026, 9, 7)) == "2026-W37"


# ── Разбор git-истории: коммит = коммит, а не обрезок имени файла (14.09) ──────

def _repo_with_commits(tmp_path, monkeypatch):
    """Настоящий маленький репозиторий. Подменяем ФАЙЛЫ (историю), а не слой под ними:
    предмет проверки — разбор вывода git, и мокать git значило бы проверять свой мок."""
    import subprocess
    r = tmp_path / "r"
    r.mkdir()
    run = lambda *a: subprocess.run(a, cwd=r, check=True, capture_output=True)
    run("git", "init", "-q")
    run("git", "config", "user.email", "t@t")
    run("git", "config", "user.name", "t")
    for i, (subj, body, files) in enumerate([
        ("first: одно", "", ["a.py"]),
        # тело со слэшами — ровно то, на чём ломалась эвристика «строка со слэшем = файл»
        ("second: два файла", "ponytail:\n  reuse: ref:tests/conftest.py:git_bearing_src — есть",
         ["b.py", "docs/handoff/some-thread/x.md"]),
        ("docs(handoff): third-thread — снимок", "", ["c.py"]),
    ]):
        for f in files:
            p = r / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"x{i}", encoding="utf-8")
        run("git", "add", "-A")
        run("git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", subj, "-m", body)
    monkeypatch.setattr(wd, "ROOT", r, raising=True)
    return r


@pytest.mark.host_only
def test_collect_returns_one_record_per_commit(tmp_path, monkeypatch):
    """Позитив: сколько коммитов насчитал git, столько записей и вернул разборщик.

    Мутация исполнена 14.09: с прежним форматом (`%x1e` в КОНЕЦ, файлы по эвристике)
    живая история за четыре дня дала 97 «коммитов» вместо 96, у большинства sha равнялась
    обрезку имени файла ('BACKLOG', 'CLAUDE.'), а тело коммита попадало в files."""
    from datetime import date
    _repo_with_commits(tmp_path, monkeypatch)
    cs = wd._collect(date(2000, 1, 1), date.today())
    assert len(cs) == 3, [c.sha for c in cs]
    assert [c.subject for c in cs] == ["docs(handoff): third-thread — снимок",
                                       "second: два файла", "first: одно"]
    assert all(len(c.sha) == 7 and c.day.count("-") == 2 for c in cs), [(c.sha, c.day) for c in cs]


@pytest.mark.host_only
def test_body_lines_never_become_file_names(tmp_path, monkeypatch):
    """Негатив к тому же дефекту: строка тела со слэшем — не файл, и наоборот."""
    from datetime import date
    _repo_with_commits(tmp_path, monkeypatch)
    second = next(c for c in wd._collect(date(2000, 1, 1), date.today())
                  if c.subject.startswith("second"))
    assert sorted(second.files) == ["b.py", "docs/handoff/some-thread/x.md"]
    assert "ref:tests/conftest.py" in second.body
    assert not any("ref:" in f for f in second.files)


@pytest.mark.host_only
def test_thread_last_activity_takes_the_newest_commit(tmp_path, monkeypatch):
    from datetime import date
    _repo_with_commits(tmp_path, monkeypatch)
    last = wd.thread_last_activity(date.today(), lookback_days=9000)
    assert "third-thread" in last
    assert "some-thread" in last          # нить узнана по пути docs/handoff/<slug>/
    assert all(isinstance(v, date) for v in last.values())


@pytest.mark.host_only
def test_far_future_bound_would_silence_git(tmp_path, monkeypatch):
    """Грабля, найденная при написании тестов выше: `git log --until=2100-01-02` отдаёт
    ПУСТО с кодом 0 — разборщик тут ни при чём, столько ему и дали. Записано, чтобы
    следующий не искал дефект в коде: верхняя граница окна обязана быть реальной датой."""
    from datetime import date, timedelta
    _repo_with_commits(tmp_path, monkeypatch)
    assert wd._collect(date(2000, 1, 1), date(2099, 12, 31)) == []
    assert len(wd._collect(date(2000, 1, 1), date.today() + timedelta(days=1))) == 3


def test_doctor_pattern_survives_move_from_literal(monkeypatch, tmp_path):
    """Invented name: bounded regex must remain guarded by the digest reader."""
    import pii_census as pc
    (tmp_path / 'private').mkdir()
    (tmp_path / 'private/pii_terms.yaml').write_text(
        "patterns:\n  doctor: ['\\bzorblax\\b']\n")
    original = pc.pattern
    monkeypatch.setattr(pc, 'pattern', lambda classes: original(classes, root=tmp_path))
    assert wd.gate_text('Dr. Zorblax', frozenset()).verdict == 'blocked'
    assert wd.gate_text('azorblaxish', frozenset()).verdict == 'pass'


# ── 21.12.2026: W51 вышла пустой при четырёх коммитах понедельника ─────────────
# git дополняет дату без времени ТЕКУЩИМ временем суток; коммит в 00:00:30 первого дня
# недели выпадал при любом запуске позже 00:00:30, то есть всегда.

@pytest.mark.host_only   # зовёт git; в контейнере git нет
def test_collect_keeps_commit_at_start_of_first_day(tmp_path, monkeypatch):
    import subprocess
    from datetime import date
    env = {"GIT_AUTHOR_DATE": "2026-12-14T00:00:30", "GIT_COMMITTER_DATE": "2026-12-14T00:00:30",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/opt/homebrew/bin"}
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "f.txt").write_text("x")
    subprocess.run(["git", "add", "f.txt"], cwd=tmp_path, check=True, env=env)
    # временный репозиторий теста: глобальные хуки машины к нему не относятся
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "first-day"], cwd=tmp_path, check=True, env=env)
    monkeypatch.setattr(wd, "ROOT", tmp_path)
    got = wd._collect(date(2026, 12, 14), date(2026, 12, 20))
    assert [c.subject for c in got] == ["first-day"], got


def test_quiet_week_writes_empty_file_and_nothing_is_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(wd, "OUT_DIR", tmp_path)
    monkeypatch.setattr(wd, "_collect", lambda since, until: [])
    res = wd.build("2026-W51", dry_run=False)
    saved = json.loads((tmp_path / "2026-W51.json").read_text(encoding="utf-8"))
    assert res["empty"] is True and saved["empty"] is True and saved["text"] is None
    sunday = datetime(2026, 12, 20, 12, 0)
    assert wd.due(sunday, saved, {}, None) == "done"


# ── Даты нитей там, где git нет: контейнер владельца (30.12, C-229) ────────────

def _no_git(tmp_path, monkeypatch, manifest):
    """Контейнер: программы git нет вовсе, рядом с кодом — манифест выкатки."""
    import git_facts

    def gone(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "git")
    monkeypatch.setattr(wd.subprocess, "run", gone)
    path = tmp_path / ".git_facts.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(git_facts, "MANIFEST", path)


def test_thread_dates_come_from_the_manifest_without_git(tmp_path, monkeypatch):
    from datetime import date
    _no_git(tmp_path, monkeypatch, {"head_sha": "abc", "files": ["a.py"], "thread_dates": {
        "fresh": "2026-12-28", "stalled": "2026-11-01", "ancient": "2026-01-01"}})
    assert wd.thread_last_activity(date(2026, 12, 30)) == {
        "fresh": date(2026, 12, 28), "stalled": date(2026, 11, 1)}


@pytest.mark.parametrize("manifest", [{"head_sha": "abc", "files": ["a.py"]},
                                      {"head_sha": "abc", "files": ["a.py"], "thread_dates": {}}])
def test_no_source_of_thread_dates_is_a_refusal_not_silence(tmp_path, monkeypatch, manifest):
    """Пустой словарь читался бы как «никто не застрял» — ровно та тишина, что длилась 90 ночей."""
    from datetime import date
    _no_git(tmp_path, monkeypatch, manifest)
    with pytest.raises(RuntimeError, match="взять неоткуда"):
        wd.thread_last_activity(date(2026, 12, 30))


def test_this_tree_can_name_thread_dates():
    """Живая проверка места запуска: на хосте отвечает git, в песочнице и в образе — манифест.
    Ночной прогон идёт в контейнере, поэтому выкатка без дат краснеет здесь."""
    from datetime import date
    assert wd.thread_last_activity(date.today())
