"""Ночной ремонт (слово владельца 30.09, 1б/2б/3б): гейт коммита в main и обвязка слияния патча.

Studio и стенд подменены: гейт получает список ожидающих починок функцией, land — готовый каталог починки и
прогон тестов-оракулов. Настоящий git — во временном каталоге (гейт и land читают ветку, HEAD, индекс)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import night_repair as nr

pytestmark = pytest.mark.unit


def _git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    # Предмет — ночной ремонт, а он живёт на хосте Studio (placement.yaml: host), где git есть.
    # В контейнере владельца git нет по замыслу образа: там эти тесты судить нечем, их судит
    # полный прогон при слиянии нити (решение владельца 05.10). Пропуск только по отсутствию git.
    if shutil.which("git") is None:
        pytest.skip("git нет в этой среде: ночной ремонт судится на хосте, при слиянии нити")
    bare = tmp_path / "studio.git"
    r = tmp_path / "mac"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@t"); _git(r, "config", "user.name", "t")
    (r / "code.py").write_text("X = 1\n")
    _git(r, "add", "."); _git(r, "commit", "-q", "-m", "init")
    _git(tmp_path, "clone", "-q", "--bare", str(r), str(bare))
    _git(r, "remote", "add", "studio", str(bare)); _git(r, "fetch", "-q", "studio")
    return r


@pytest.mark.host_only
def test_gate_blocks_main_only_and_passes_on_silence(repo):
    code, text = nr.fix_gate(repo, pending=lambda: (["2026-10-01-abcd"], True, 3))
    assert code == nr.GATE_CODE and "2026-10-01-abcd" in text
    assert nr.fix_gate(repo, pending=lambda: ([], True, 3)) == (0, "")
    code, text = nr.fix_gate(repo, pending=lambda: ([], True, 50))
    assert code == 0 and "не бежал 50 ч" in text, "ремонт молчит дольше суток — каждая сессия видит строку"
    assert "ни разу" in nr.fix_gate(repo, pending=lambda: ([], True, None))[1]
    code, text = nr.fix_gate(repo, pending=lambda: ([], False, None))
    assert code == 0 and "не ответила" in text, "Studio молчит — пропуск вслух, не блок"
    _git(repo, "checkout", "-q", "-b", "thread/x")
    assert nr.fix_gate(repo, pending=lambda: (["id"], True, 3))[0] == 0, "2б: деревья нитей не блокируются"


def _carrier(tmp_path, kind, patch="", tests=()):
    d = tmp_path / "carrier" / "rid"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"id": "rid", "kind": kind, "tests": list(tests)}))
    (d / "NIGHT_FIX.md").write_text("Причина")
    (d / "review.md").write_text("принять")
    if patch:
        (d / "fix.patch").write_text(patch)
    return d


PATCH = ("diff --git a/code.py b/code.py\n--- a/code.py\n+++ b/code.py\n@@ -1 +1 @@\n-X = 1\n+X = 2\n"
         "diff --git a/tests/test_x.py b/tests/test_x.py\nnew file mode 100644\n--- /dev/null\n+++ b/tests/test_x.py\n"
         "@@ -0,0 +1 @@\n+import code\n")


@pytest.mark.host_only
def test_land_requires_red_without_fix_and_green_with_it(repo, tmp_path):
    d = _carrier(tmp_path, nr.KIND_CODE, PATCH, ["tests/test_x.py"])
    seen = []

    def run_tests(tree, sel):   # «зелёный» ⇔ правка кода на месте
        seen.append((tree / "tests" / "test_x.py").exists())
        return (tree / "code.py").read_text() == "X = 2\n"
    code, text = nr.land_fix(repo, "rid", run_tests=run_tests, fetch=lambda rid: d)
    assert code == 0, text
    assert seen == [True, True], "оба прогона видят тест: без правки — только тестовая часть патча"
    assert "code.py" in _git(repo, "diff", "--cached", "--name-only")
    head = _git(repo, "rev-parse", "HEAD")
    assert (repo / ".git" / nr.LANDING).read_text().split() == ["rid", head]
    assert nr.fix_gate(repo, pending=lambda: (["rid"], True, 3))[0] == 0, "маркер пропускает коммит слияния"


@pytest.mark.host_only
def test_land_refuses_oracle_that_is_green_without_fix(repo, tmp_path):
    d = _carrier(tmp_path, nr.KIND_CODE, PATCH, ["tests/test_x.py"])
    code, text = nr.land_fix(repo, "rid", run_tests=lambda t, s: True, fetch=lambda rid: d)
    assert code == 1 and "без правки" in text
    assert _git(repo, "diff", "--cached", "--name-only") == ""


def test_land_refuses_environment_fix(repo, tmp_path):
    d = _carrier(tmp_path, nr.KIND_ENV)
    code, text = nr.land_fix(repo, "rid", run_tests=lambda t, s: pytest.fail("не гонять"), fetch=lambda rid: d)
    assert code == 1 and "close rid" in text, "3б: среду закрывают словами о сделанном, не патчем"


def test_secret_in_author_output_is_never_carried():
    key = "sk-ant-" + "x" * 30
    assert nr._leaks(["Причина: ...", "diff ... " + key], key)
    assert not nr._leaks(["Причина: ..."], key)
    assert not nr._leaks([key], ""), "нет ключа — нечего искать"


def test_settings_deny_neighbor_secrets_from_config(monkeypatch):
    """Каталоги секретов соседей — из infra_config.NEIGHBORS, не литералом в публичном json."""
    import json as _json
    from pathlib import Path as _P
    import infra_config
    import night_repair
    monkeypatch.setattr(infra_config, "NEIGHBORS", {"crm": {"path": _P("/x/crm"), "secrets": _P("/x/.crm_secrets")}})
    s = _json.loads(_P(night_repair._settings()).read_text(encoding="utf-8"))
    assert "/x/.crm_secrets/**" in s["sandbox"]["filesystem"]["denyRead"]
    assert "Read(/x/.crm_secrets/**)" in s["permissions"]["deny"]
    monkeypatch.setattr(infra_config, "NEIGHBORS", {})
    s = _json.loads(_P(night_repair._settings()).read_text(encoding="utf-8"))
    assert not any("crm" in x for x in s["sandbox"]["filesystem"]["denyRead"])


@pytest.mark.host_only
def test_close_receipt_names_fix_commit_not_later_head(repo, monkeypatch, tmp_path):
    """01.10: после коммита починки post-commit положил коммит doc_agent, и квитанция
    «слито <HEAD>» назвала CHANGELOG вместо починки."""
    d = _carrier(tmp_path, "code")
    monkeypatch.setattr(nr, "_fetch", lambda rid: d)
    notes = []
    monkeypatch.setattr(nr, "_move_remote", lambda rid, where, note: notes.append(note) or True)
    base = _git(repo, "rev-parse", "HEAD")
    (repo / ".git" / nr.LANDING).write_text(f"rid {base}")
    (repo / "code.py").write_text("X = 2\n")
    _git(repo, "commit", "-qam", "починка (ночная починка rid)")
    fix = _git(repo, "rev-parse", "HEAD")
    (repo / "CHANGELOG.md").write_text("x\n")
    _git(repo, "add", "."); _git(repo, "commit", "-qm", "docs: артефакты doc_agent")
    _git(repo, "push", "-q", "studio", "main"); _git(repo, "fetch", "-q", "studio")
    code, text = nr.close_fix(repo, "rid")
    assert code == 0 and notes == [f"слито {fix[:7]}"], (text, notes)


def test_split_patch_keeps_test_code_not_test_data():
    """15.10: фикстура под tests/ — часть правки. Прогон «без правки» обязан идти БЕЗ неё,
    иначе починка фикстуры зелёная и без правки, и оракул её отклоняет (2026-10-13-3d7cba83)."""
    import night_repair as nr
    patch = ("diff --git a/tests/fixtures/health_schema.sql b/tests/fixtures/health_schema.sql\n+CREATE TABLE x();\n"
             "diff --git a/tests/unit/test_a.py b/tests/unit/test_a.py\n+def test_a(): pass\n"
             "diff --git a/code.py b/code.py\n+y = 1\n")
    part = nr._split_patch(patch)
    assert "tests/unit/test_a.py" in part
    assert "health_schema.sql" not in part and "code.py" not in part


def test_reviewer_swap_is_counted_and_shown_at_the_gate(repo, tmp_path, monkeypatch):
    """Кодекс молчит — запасной ревьюер называет причину, ночь считает подмены подряд, гейт показывает счёт."""
    monkeypatch.setattr(nr, "CODEX", str(tmp_path / "нет-такого-кодекса"))
    monkeypatch.setattr(nr, "_settings", lambda: "s.json")
    real = nr._run
    monkeypatch.setattr(nr, "_run", lambda cmd, **k: real(["echo", "доработать"]) if cmd[0] == nr.CLAUDE
                        else real(cmd, **k))
    review = nr._reviewer("патч", tmp_path)
    assert review.startswith(nr.FALLBACK) and "FileNotFoundError" in review.splitlines()[0]

    home = tmp_path / "nr"
    home.mkdir()
    swapped = {"kind": "code", "codex": False, "codex_why": review.splitlines()[0]}
    nr._note_reviewer(home, [swapped, {"kind": "env"}])
    nr._note_reviewer(home, [swapped])
    fb = (home / nr.FALLBACK_FILE).read_text(encoding="utf-8")
    assert fb.startswith("2\t"), "починка вида «среда» счёт не трогает, две подмены — два"
    code, text = nr.fix_gate(repo, pending=lambda: ([], True, 3, fb))
    assert code == 0 and "подряд: 2" in text and "FileNotFoundError" in text, "подмена не блокирует, но видна"
    nr._note_reviewer(home, [{"kind": "code", "codex": True}])
    assert not (home / nr.FALLBACK_FILE).exists(), "Кодекс ответил — счёт снят"
    assert nr.fix_gate(repo, pending=lambda: ([], True, 3, "")) == (0, "")


# ── Правило 05.12 (ретро 34 отклонённых карточек): пометки замер/гипотеза, контр-тест, соседи; вариант Б ──

FIX_OK = ("## Причина\nx\n## Утверждения под решением\n- замер: grep по улике → строка 12\n"
          "## Соседи правки\n- tasks_db.guard_coverage читает task_guard_journal\n")


def test_claims_need_a_mark_on_every_line():
    assert nr.claims_of(FIX_OK) == (True, False)
    hyp = FIX_OK.replace("## Соседи", "- гипотеза: колонка в °C; проверить: SELECT … на Studio\n## Соседи")
    assert nr.claims_of(hyp) == (True, True), "гипотеза помечена — карточка подписана ГИПОТЕЗА"
    assert nr.claims_of("## Причина\nx\n") == (False, False), "нет раздела — не носитель"
    assert nr.claims_of("## Утверждения под решением\n\n") == (False, False), "пустой раздел — не носитель"
    bad = FIX_OK.replace("## Соседи", "- колонка в °C\n## Соседи")
    assert nr.claims_of(bad) == (False, False), "строка без пометки — не носитель"


def test_word_hypothesis_inside_text_is_not_a_mark():
    """Контр-сценарий: «гипотеза» внутри замера не делает карточку гипотезой, а «замер» внутри — замером."""
    inner = "## Утверждения под решением\n- замер: проверил гипотезу автора запросом → не подтвердилась\n"
    assert nr.claims_of(inner) == (True, False)
    fake = "## Утверждения под решением\n- по замеру ясно: всё так\n"
    assert nr.claims_of(fake) == (False, False), "пометка — только в начале строки"


def test_counter_block_in_oracle():
    text = "tests/unit/test_a.py::test_red\n# контр\ntests/unit/test_a.py::test_bad_input\nrm -rf /\n"
    assert nr._oracle_selectors(text)[:1] == ["tests/unit/test_a.py::test_red"]
    assert nr._counter_selectors(text) == ["tests/unit/test_a.py::test_bad_input"]
    assert nr._counter_selectors("tests/unit/test_a.py::test_red\n") == [], "нет «# контр» — нет контр-теста"


def _night(repo, monkeypatch, tmp_path, fix, oracle, code=True):
    """Один ночной разбор на настоящем клоне временного репозитория; автор и ревьюер подменены."""
    monkeypatch.setattr(nr, "REPO", repo)
    monkeypatch.setenv("HEALTH_NIGHT_REPAIR_HOME", str(tmp_path / "home"))

    def author(prompt, cwd):
        assert "Утверждения под решением" in prompt and "# контр" in prompt and "Соседи правки" in prompt
        (cwd / "NIGHT_FIX.md").write_text(fix, encoding="utf-8")
        (cwd / "ORACLE.txt").write_text(oracle, encoding="utf-8")
        if code:
            (cwd / "code.py").write_text("X = 2\n")
        return True
    card = {"id": "warn:x", "created": "2026-12-05", "summary": "s"}
    return nr._repair_one(card, "улики", author, lambda p, c: "принять", 1796450000.0)


@pytest.mark.host_only
def test_carrier_requires_claims_counter_and_neighbors(repo, monkeypatch, tmp_path):
    good = "tests/test_x.py::test_red\n# контр\ntests/test_x.py::test_bad\n"
    assert _night(repo, monkeypatch, tmp_path, "## Причина\nx\n", good)["status"] == "no_claims"
    assert _night(repo, monkeypatch, tmp_path, FIX_OK, "tests/test_x.py::test_red\n")["status"] == "no_counter"
    no_nb = FIX_OK.split("## Соседи")[0]
    assert _night(repo, monkeypatch, tmp_path, no_nb, good)["status"] == "no_neighbors"
    r = _night(repo, monkeypatch, tmp_path, FIX_OK, good)
    assert r["status"] == "done", r
    meta = json.loads((tmp_path / "home" / "pending" / r["id"] / "meta.json").read_text())
    assert meta["counter"] == ["tests/test_x.py::test_bad"] and meta["hypothesis"] is False


@pytest.mark.host_only
def test_environment_card_needs_claims_but_no_counter(repo, monkeypatch, tmp_path):
    env = "## Причина\nx\n## Утверждения под решением\n- гипотеза: лог разросся; проверить: ls -laS на Studio\n"
    r = _night(repo, monkeypatch, tmp_path, env, "", code=False)
    assert r["status"] == "done" and r["kind"] == nr.KIND_ENV, r
    meta = json.loads((tmp_path / "home" / "pending" / r["id"] / "meta.json").read_text())
    assert meta["hypothesis"] is True


def _hyp_carrier(tmp_path, kind, measured=False, **kw):
    d = _carrier(tmp_path, kind, **kw)
    m = json.loads((d / "meta.json").read_text())
    m.update(hypothesis=True, counter=["tests/test_x.py::test_bad"])
    (d / "meta.json").write_text(json.dumps(m))
    if measured:
        (d / nr.MEASURED).write_text("SELECT … → 37.1 degC")
    return d


@pytest.mark.host_only
def test_hypothesis_lands_only_after_measure(repo, tmp_path):
    """Вариант Б 05.12: карточку-гипотезу сначала замеряет дневная сессия; без замера слить нельзя."""
    d = _hyp_carrier(tmp_path, nr.KIND_CODE, patch=PATCH, tests=["tests/test_x.py"])
    code, text = nr.land_fix(repo, "rid", run_tests=lambda t, s: pytest.fail("не гонять"), fetch=lambda rid: d)
    assert code == 1 and "measure rid" in text
    (d / nr.MEASURED).write_text("SELECT … → подтвердилось")
    seen = []

    def run_tests(tree, sel):
        seen.append(list(sel))
        return (tree / "code.py").read_text() == "X = 2\n"
    code, text = nr.land_fix(repo, "rid", run_tests=run_tests, fetch=lambda rid: d)
    assert code == 0, text
    assert seen[0] == ["tests/test_x.py", "tests/test_x.py::test_bad"], "контр-тест гоняется вместе с оракулом"


def test_environment_hypothesis_closes_only_after_measure(monkeypatch, tmp_path):
    d = _hyp_carrier(tmp_path, nr.KIND_ENV)
    monkeypatch.setattr(nr, "_fetch", lambda rid: d)
    monkeypatch.setattr(nr, "_move_remote", lambda *a: pytest.fail("без замера не закрывать"))
    code, text = nr.close_fix(tmp_path, "rid", "сделал")
    assert code == 1 and "measure rid" in text


def _no_git(*a, **k):
    raise FileNotFoundError("git")   # контейнер владельца: git в образе нет (ночь 06.12)


def test_environment_close_does_not_touch_git(monkeypatch, tmp_path):
    """Ночь 06.12: close вида «среда» звал _gitdir до своей ветки и падал там, где git нет."""
    d = _hyp_carrier(tmp_path, nr.KIND_ENV)
    monkeypatch.setattr(nr, "_fetch", lambda rid: d)
    monkeypatch.setattr(nr, "_git", _no_git)
    monkeypatch.setattr(nr, "_move_remote", lambda *a: pytest.fail("без замера не закрывать"))
    code, text = nr.close_fix(tmp_path, "rid", "сделал")
    assert code == 1 and "measure rid" in text
    (d / nr.MEASURED).write_text("телефон → автоматизация включена")
    moved = []
    monkeypatch.setattr(nr, "_move_remote", lambda *a: moved.append(a) or True)
    assert nr.close_fix(tmp_path, "rid", "")[0] == 1 and not moved, "пустой текст среды не закрывает"
    code, text = nr.close_fix(tmp_path, "rid", "включил Workouts")
    assert code == 0 and moved == [("rid", "done", "включил Workouts")]


def test_code_close_still_requires_landing(monkeypatch, tmp_path):
    """Контр: перенос _gitdir не должен снять с вида «код» проверку слияния."""
    d = _carrier(tmp_path, nr.KIND_CODE, PATCH, ["tests/test_x.py"])
    monkeypatch.setattr(nr, "_fetch", lambda rid: d)
    gd = tmp_path / "gitdir"
    gd.mkdir()
    monkeypatch.setattr(nr, "_git", lambda cwd, *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=str(gd) if a[:1] == ("rev-parse",) and "--git-common-dir" in a else "abc\n", stderr=""))
    monkeypatch.setattr(nr, "_move_remote", lambda *a: pytest.fail("код без слияния не закрывать"))
    code, text = nr.close_fix(tmp_path, "rid", "сделал")
    assert code == 1 and "слияния rid не было" in text
    with pytest.raises(FileNotFoundError):
        monkeypatch.setattr(nr, "_git", _no_git)
        nr.close_fix(tmp_path, "rid", "сделал")


def test_measure_requires_what_and_result(monkeypatch):
    monkeypatch.setattr(nr, "_ssh", lambda *a, **k: pytest.fail("без «→» на Studio не ходить"))
    assert nr.measure_fix("rid", "посмотрел")[0] == 1
    assert nr.measure_fix("../x", "a → b")[0] == 1, "id — только безопасные символы"


@pytest.mark.host_only
def test_gate_names_hypothesis_cards(repo):
    code, text = nr.fix_gate(repo, pending=lambda: (["2026-12-05-aaaa~H", "2026-12-05-bbbb"], True, 3))
    assert code == nr.GATE_CODE
    line_a = next(x for x in text.splitlines() if "aaaa" in x)
    line_b = next(x for x in text.splitlines() if "bbbb" in x)
    assert "ГИПОТЕЗА" in line_a and "~H" not in line_a and "ГИПОТЕЗА" not in line_b


@pytest.mark.host_only
def test_pending_listing_survives_empty_dir_under_zsh(monkeypatch, tmp_path):
    """05.12: оболочка Studio — zsh; глоб «*» в пустом pending/ ронял всю команду, и гейт молча писал
    «Studio не ответила». Команда гейта исполняется настоящим zsh на временном каталоге."""
    zsh = shutil.which("zsh")
    if zsh is None or shutil.which("stat") is None:
        pytest.skip("нет zsh — оболочки Studio — в этой среде")
    home = tmp_path / "nr"
    (home / "pending").mkdir(parents=True)
    (home / "last_run.json").write_text("{}")
    monkeypatch.setattr(nr, "NR_REMOTE", str(home))
    monkeypatch.setattr(nr, "_ssh", lambda cmd, timeout=15: subprocess.run(
        [zsh, "-c", cmd], capture_output=True, text=True, timeout=timeout))
    ids, fresh, *_ = nr._pending_remote()
    assert fresh and ids == [], "пустой pending/ — Studio ответила, ждущих нет"
    for rid, hyp in (("2026-12-05-aaaa", True), ("2026-12-05-bbbb", False)):
        (home / "pending" / rid).mkdir()
        (home / "pending" / rid / "meta.json").write_text(json.dumps({"id": rid, "hypothesis": hyp}, indent=2))
    ids, fresh, *_ = nr._pending_remote()
    assert fresh and ids == ["2026-12-05-aaaa~H", "2026-12-05-bbbb"]


# ── Тень мутаций (решение владельца 08.12): мутация применяется, итог пишется, носитель не отбивается ──────
def test_mutation_line_belongs_to_counter_selector_above():
    text = ("tests/a.py::t_red\n# контр\ntests/a.py::t_bad\n"
            "мутация: code.py: if x:\\n    y() → pass; результат: красный\n"
            "tests/a.py::t_other\n")
    got = nr._mutations(text)
    assert [g["test"] for g in got] == ["tests/a.py::t_bad", "tests/a.py::t_other"]
    assert got[0]["mutation"] == {"file": "code.py", "old": "if x:\n    y()", "new": "pass", "claimed": "красный"}
    assert got[1]["mutation"] is None, "без строки «мутация:» — не названа"
    assert nr._counter_selectors(text) == ["tests/a.py::t_bad", "tests/a.py::t_other"], \
        "строка мутации не ломает прежний разбор контр-тестов"


def _shadow_night(repo, monkeypatch, tmp_path, mutation_lines, expect="done"):
    """Ночь с правкой code.py X=1→X=2; «тест» краснеет, только если в клоне code.py несёт X = 3."""
    if not (repo / "keep.py").exists():   # строка, которой правка не касается
        (repo / "keep.py").write_text("K = 1\n")
        _git(repo, "add", "."); _git(repo, "commit", "-q", "-m", "keep")
    seen = []

    def fake_run(src, sel):
        body = (src / "code.py").read_text()
        seen.append(body)
        return "красный" if "X = 3" in body else "зелёный"
    monkeypatch.setattr(nr, "_pytest_one", fake_run)
    oracle = "tests/test_x.py::test_red\n# контр\ntests/test_x.py::test_bad\n" + mutation_lines
    r = _night(repo, monkeypatch, tmp_path, FIX_OK, oracle)
    assert r["status"] == expect, r
    if expect != "done":
        rec = [json.loads(l) for l in (tmp_path / "home" / nr.SHADOW_LOG).read_text().splitlines()]
        assert not (tmp_path / "home" / "pending").exists() or not any((tmp_path / "home" / "pending").iterdir()), \
            "отбитый разбор не пишет носитель"
        return rec[-1:], seen, r
    meta = json.loads((tmp_path / "home" / "pending" / r["id"] / "meta.json").read_text())
    return meta["shadow_mutations"], seen, (tmp_path / "home" / nr.SHADOW_LOG)


@pytest.mark.host_only
def test_shadow_applies_mutation_in_fix_and_records_red(repo, monkeypatch, tmp_path):
    shadow, seen, log = _shadow_night(repo, monkeypatch, tmp_path,
                                      "мутация: code.py: X = 2 → X = 3; результат: красный\n")
    assert shadow[0]["result"] == "красный"
    assert seen == ["X = 2\n", "X = 3\n"], "сначала база с правкой, потом мутант"
    line = json.loads(log.read_text().splitlines()[0])
    assert line["test"] == "tests/test_x.py::test_bad" and line["result"] == "красный"


@pytest.mark.host_only
def test_shadow_green_mutant_bounces_before_review(repo, monkeypatch, tmp_path):
    """Решение владельца 22.12: мутант зелёный — разбор возвращается автору, ревьюер не зовётся."""
    shadow, _, r = _shadow_night(repo, monkeypatch, tmp_path,
                                 "мутация: code.py: X = 2 → X = 4; результат: красный\n", expect="bounced_mutation")
    assert shadow[0]["result"] == "зелёный" and "зелёный" in r["detail"]


@pytest.mark.host_only
def test_shadow_refuses_mutation_outside_the_fix(repo, monkeypatch, tmp_path):
    """Контр: мутация не в строках правки (или в самом тесте) — не замер правки, тест не гоняется."""
    shadow, seen, _ = _shadow_night(repo, monkeypatch, tmp_path,
                                    "мутация: keep.py: K = 1 → K = 2; результат: красный\n", expect="bounced_mutation")
    assert shadow[0]["result"].startswith("вне правки") and seen == []
    shadow, seen, _ = _shadow_night(repo, monkeypatch, tmp_path,
                                    "мутация: tests/test_x.py: a → b; результат: красный\n", expect="bounced_mutation")
    assert shadow[0]["result"].startswith("вне правки") and seen == []


@pytest.mark.host_only
def test_shadow_unnamed_mutation_is_counted(repo, monkeypatch, tmp_path):
    shadow, seen, _ = _shadow_night(repo, monkeypatch, tmp_path, "")
    assert shadow == [{"test": "tests/test_x.py::test_bad", "mutation": None, "result": "не названа"}] and seen == []


# ── Правило 11.12 (ретро 2026-12-11-e2ab750b): память отказов передаёт машина, стоп после двух ─────

def _rejected(home, rid, card, review, at, resolution="доработать"):
    d = home / "rejected" / rid
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"id": rid, "card": card, "created_at": at}), encoding="utf-8")
    (d / "review.md").write_text(review, encoding="utf-8")
    (d / "resolution.txt").write_text(resolution, encoding="utf-8")


def test_past_reviews_reach_author_and_reviewer(repo, monkeypatch, tmp_path):
    """Часть 1: текст прошлого ревью этой карточки — в задании автора И ревьюера; чужой карточки — нет."""
    home = tmp_path / "home"
    _rejected(home, "2026-12-08-aaaa", "warn:x", "доработать\nпункт: синхронный вызов в async", 100)
    _rejected(home, "2026-12-09-bbbb", "warn:other", "чужое ревью", 200)
    past = nr.past_rejections("warn:x", home)
    assert [p["rid"] for p in past] == ["2026-12-08-aaaa"]
    monkeypatch.setattr(nr, "REPO", repo)
    monkeypatch.setenv("HEALTH_NIGHT_REPAIR_HOME", str(home))
    seen = {}

    def author(prompt, cwd):
        seen["author"] = prompt
        (cwd / "NIGHT_FIX.md").write_text(FIX_OK, encoding="utf-8")
        (cwd / "ORACLE.txt").write_text("tests/test_x.py::test_red\n# контр\ntests/test_x.py::test_bad\n", encoding="utf-8")
        (cwd / "code.py").write_text("X = 2\n")
        return True

    def reviewer(prompt, cwd):
        seen["reviewer"] = prompt
        return "доработать"
    card = {"id": "warn:x", "created": "2026-12-05", "summary": "s"}
    r = nr._repair_one(card, "улики", author, reviewer, 1796450000.0, past=past)
    assert r["status"] == "done", r
    for who in ("author", "reviewer"):
        assert "синхронный вызов в async" in seen[who], f"{who} не видит прошлое ревью"
        assert "чужое ревью" not in seen[who]
    assert "прошлый пункт" in seen["reviewer"], "ревьюер не получил вопрос «закрыт чем / не закрыт почему»"


def test_rejection_does_not_change_the_mark():
    """Часть 3: прошлые ревью идут в улики, но метку разбора не меняют — иначе отказ сам вернул бы карточку в ночь."""
    store = {"warn:a": {"kind": "dev_fix", "status": "open", "created": "2026-10-01", "summary": "x"}}
    calls = []

    def one(c, ev, a, r, now, past=None):
        calls.append(past)
        return {"card": c["id"], "status": "done"}
    state: dict = {}
    history = []
    import pytest as _pt
    mp = _pt.MonkeyPatch()
    mp.setattr(nr, "_repair_one", one)
    try:
        nr.repair_step(store, {}, "", state, None, None, now=1.0, harm={}, past=lambda cid: list(history))
        history.append({"rid": "r1", "at": 1, "review": "доработать: гонка", "resolution": "доработать"})
        res = nr.repair_step(store, {}, "", state, None, None, now=2.0, harm={}, past=lambda cid: list(history))
    finally:
        mp.undo()
    assert len(calls) == 1 and res["results"] == [], "один отказ при тех же уликах перезапустил разбор"


def test_card_with_two_rejections_goes_to_day_and_message_is_queued():
    """Часть 2: два отклонённых разбора — карточка не выбирается, сообщение ставится один раз; не поставилось — повтор."""
    store = {"warn:a": {"kind": "dev_fix", "status": "open", "created": "2026-10-01", "summary": "x"},
             "warn:b": {"kind": "dev_fix", "status": "open", "created": "2026-10-02", "summary": "y"}}
    two = [{"rid": "r1", "at": 1, "review": "", "resolution": ""}, {"rid": "r2", "at": 2, "review": "", "resolution": ""}]
    sent, picked, ok = [], [], [False]
    import pytest as _pt
    mp = _pt.MonkeyPatch()
    mp.setattr(nr, "_repair_one", lambda c, ev, a, r, now, past=None: picked.append(c["id"]) or {"card": c["id"]})
    try:
        state: dict = {}
        notify = lambda cid, rids: sent.append((cid, rids)) or ok[0]
        past = lambda cid: two if cid == "warn:a" else two[:1]
        res = nr.repair_step(store, {}, "", state, None, None, now=1.0, harm={}, past=past, notify=notify)
        assert picked == ["warn:b"] and res["day_only"] == ["warn:a"], "карточку с двумя отказами взяли в ночь"
        assert sent == [("warn:a", ["r1", "r2"])] and state["day_only"]["warn:a"]["notified"] is False
        ok[0] = True
        nr.repair_step(store, {}, "", state, None, None, now=2.0, harm={}, past=past, notify=notify)
        nr.repair_step(store, {}, "", state, None, None, now=3.0, harm={}, past=past, notify=notify)
        assert len(sent) == 2 and state["day_only"]["warn:a"]["notified"] is True, "сообщение: повтор после сбоя, потом тишина"
        state["lifted"] = {"warn:a": {"count": 2}}      # новое решение снимает стоп: счёт заново
        picked.clear(); state["attempted"] = {}
        nr.repair_step(store, {}, "", state, None, None, now=4.0, harm={}, past=past, notify=notify)
        assert "warn:a" in picked, "снятый стоп не вернул карточку"
    finally:
        mp.undo()


def test_lift_needs_a_decision(tmp_path):
    home = tmp_path / "home"
    _rejected(home, "r1", "warn:a", "x", 1)
    assert nr.lift_day_only("warn:a", "  ", home)[0] == 2, "стоп снимается только с решением"
    code, _ = nr.lift_day_only("warn:a", "владелец 11.12", home)
    state = json.loads((home / "state.json").read_text(encoding="utf-8"))
    assert code == 0 and state["lifted"]["warn:a"]["count"] == 1


# ── Решение владельца 12.12 (t545u): ждущая решения починка не держит main вечно ─────────────────

def test_stale_pending_goes_to_deferred_without_verdict(tmp_path):
    home = tmp_path / "home"
    now = 1797100000.0
    for rid, age_h in (("old", nr.DEFER_AFTER_H), ("young", nr.DEFER_AFTER_H - 1)):
        d = home / "pending" / rid
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({"id": rid, "card": "warn:x", "created_at": now - age_h * 3600}))
    assert nr.defer_stale(home, now) == ["old"]
    assert sorted(p.name for p in (home / "pending").iterdir()) == ["young"], "молодая ушла или старая осталась"
    assert (home / "deferred" / "old" / "deferred.txt").read_text(encoding="utf-8").startswith("отложено по таймауту")
    assert not (home / "rejected").exists(), "отложенная получила вердикт"
    assert nr.past_rejections("warn:x", home) == [], "отложенная засчитана отказом (правило 11.12)"
    assert nr.defer_stale(home, now) == [], "повтор прогона двигает снова"


def test_day_only_notice_goes_to_post_alert_not_tenant_outbox(tmp_path, monkeypatch):
    """13.12, карточка 2026-12-13-35725f39: заявка в out/ тенанта мимо agent_mail.send давала квитанцию-сироту в sent/, и poll_sent
    падал каждые 5 минут. Сообщение о дневной карточке — только тревогой почтамта, каталог тенанта не трогается."""
    calls = []

    class R:
        def __init__(self, rc, out):
            self.returncode, self.stdout = rc, out
    run = lambda cmd, input=None, timeout=None: calls.append((cmd, input)) or R(0, "тревога принята\n")
    monkeypatch.setattr(nr, "REPO", tmp_path)          # если бы код искал private/agent_mail.yaml — не нашёл бы
    assert nr._notify_day_only("warn:x", ["r1", "r2"], run=run) is True
    (cmd, body), = calls
    assert cmd[-2:] == ["alert", nr.NOTIFY_KIND] and cmd[-3].endswith("post.py"), cmd
    assert "warn:x" in body and "r1, r2" in body
    assert not list(tmp_path.rglob("out")), "заявка легла в каталог тенанта"
    assert nr._notify_day_only("warn:x", ["r1"], run=lambda *a, **k: R(2, "")) is False, "отказ почтамта засчитан успехом"
