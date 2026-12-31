"""Прогон стенда переживает обрыв связи, сон MacBook и смерть сессии (27.12, нить modem-close).

27.12 через раздачу с телефона копирование дерева на Studio оборвалось трижды, а закрытие phq-gad
погибло вместе с сессией. Здесь test_on_studio.sh и stand_run.sh исполняются целиком: «Studio» —
каталог на этой машине, ssh/rsync/scp — подмены, которые умеют рваться по счёту, pytest —
подменный интерпретатор. Настоящую сеть тест не судит: он судит, что делает скрипт при обрыве.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.host_only]

ROOT = Path(__file__).resolve().parents[2]

# Общий счётчик вызовов сети; номера из DROP рвутся (255) ДО удалённой команды, из DROP_AFTER — после
# неё: «команда выполнилась, а ответ потерялся».
FAKE_SSH = '''#!/bin/bash
while [[ "$1" == -* ]]; do [[ "$1" == -o ]] && shift; shift; done
shift
n=$(( $(cat "$FAKE/n" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE/n"
[[ -e "$FAKE/down" ]] && exit 255
[[ " $DROP " == *" $n "* ]] && exit 255
bash -c "$*"; rc=$?
[[ " $DROP_AFTER " == *" $n "* ]] && exit 255
exit $rc
'''
# Подмена питона: прогоны пишет в журнал, снимок/манифест/адрес — отвечает коротко.
FAKE_PY = '''#!/bin/bash
case "$*" in
  *infra_config*) echo studio ;;
  *os.setsid*)    exec "$REAL_PY" "$@" ;;
  *"-m pytest"*)
     echo "$*" >> "$FAKE/pytest.log"
     while [[ -e "$FAKE/hold" ]]; do sleep 0.1; done
     echo "7 passed"; exit $(cat "$FAKE/rc" 2>/dev/null || echo 0) ;;
esac
exit 0
'''


@pytest.fixture()
def stand(tmp_path):
    home, fake, repo = tmp_path / "home", tmp_path / "fake", tmp_path / "repo"
    (home / "health" / "data").mkdir(parents=True)
    (home / "health" / "data" / "health.db").write_text("")
    (home / "health_scripts").mkdir()
    (repo / "scripts").mkdir(parents=True)
    fake.mkdir()
    real_py = shutil.which("python3.11") or "/opt/homebrew/bin/python3.11"
    for name in ("test_on_studio.sh", "stand_run.sh"):
        src = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        (repo / "scripts" / name).write_text(src.replace("/opt/homebrew/bin/python3.11", str(fake / "py")))
    (repo / "scripts" / "stand_secrets.sh").write_text("mkdir -p \"$1\"\n")
    (repo / ".git_facts.json").write_text("{}")
    git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for args in (("init", "-q"), ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x", "--allow-empty")):
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=git_env)
    bodies = {
        "ssh": FAKE_SSH, "py": FAKE_PY,
        "hostname": "#!/bin/bash\necho MacBook\n",
        # Последние два аргумента — откуда и куда; первые RSYNC_DROP вызовов рвутся.
        "rsync": '#!/bin/bash\nn=$(( $(cat "$FAKE/rn" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE/rn"\n'
                 '((n <= ${RSYNC_DROP:-0})) && exit 12\n'
                 'a=("$@"); d="${a[${#a[@]}-1]#*:}"; cp -R "${a[${#a[@]}-2]}." "$d"\n',
        "scp": '#!/bin/bash\nexit 0\n',
    }
    for name, body in bodies.items():
        (fake / name).write_text(body)
        (fake / name).chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "STAND_", "HEALTH_"))}
    env.update(HOME=str(home), FAKE=str(fake), REAL_PY=real_py, PATH=f"{fake}:{os.environ['PATH']}",
               DROP="", DROP_AFTER="", STAND_LINK_PAUSE="0", STAND_POLL="0.1", TMPDIR=str(tmp_path))

    def start(*args, **extra):
        return subprocess.Popen(["bash", str(repo / "scripts" / "test_on_studio.sh"), *args],
                                env={**env, **extra}, text=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def run(*args, **extra):
        p = start(*args, **extra)
        out, _ = p.communicate(timeout=60)
        return p.returncode, out

    s = type("Stand", (), {})()
    s.run, s.start, s.fake, s.root = run, start, fake, home / "health_staging_runs"
    s.stands = lambda: sorted(p.name for p in s.root.glob("*") if p.name != "_reference_shared")
    s.pytests = lambda: ((fake / "pytest.log").read_text().splitlines()
                         if (fake / "pytest.log").exists() else [])
    yield s
    (fake / "hold").unlink(missing_ok=True)
    for pid in s.root.glob("*/.run.pid"):
        try:
            os.killpg(int(pid.read_text()), signal.SIGKILL)
        except (ProcessLookupError, ValueError, PermissionError):
            pass


def _until(cond, what, seconds=15):
    end = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < end, f"не дождался: {what}"
        time.sleep(0.05)


def test_хорошая_связь_зелёный_и_уборка(stand):
    rc, out = stand.run()
    assert rc == 0, out
    assert "7 passed" in out and "passed=7" in out, out
    assert len(stand.pytests()) == 2 and "tests/consistency" in stand.pytests()[0]
    assert stand.stands() == [], "стенд не убран"


def test_обрывы_на_каждом_шаге_не_роняют_прогон(stand):
    """Рвётся каждый второй запрос и первые копирования — прогон всё равно один и зелёный."""
    rc, out = stand.run(DROP=" ".join(str(n) for n in range(1, 60, 2)), RSYNC_DROP="2")
    assert rc == 0, out
    assert len(stand.pytests()) == 2, f"прогон запущен не один раз: {stand.pytests()}"


def test_потерянный_ответ_на_запуск_не_запускает_второй_прогон(stand):
    """Вызовы: 1 — каталог, 2 — снимок, 3 — запуск. Запуск удался, ответ потерян → повтор без дубля."""
    rc, out = stand.run(DROP_AFTER="3")
    assert rc == 0, out
    assert "ssh не прошёл" in out, "ответ не терялся — тест бьёт мимо"
    assert len(stand.pytests()) == 2, stand.pytests()


def test_связь_пропала_насовсем_это_не_красный_и_повтор_забирает_итог(stand):
    (stand.fake / "hold").touch()
    p = stand.start(STAND_RUN_KEY="abc", STAND_LINK_TRIES="3")
    _until(lambda: stand.pytests(), "старт прогона")
    (stand.fake / "down").touch()
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 75, out
    assert "НЕ красные тесты" in out and "продолжается сам" in out, out
    (stand.fake / "down").unlink()
    (stand.fake / "hold").unlink()
    rc, out = stand.run(STAND_RUN_KEY="abc")
    assert rc == 0 and "подключаюсь" in out, out
    assert len(stand.pytests()) == 2, "повтор прогнал тесты заново вместо готового прогона"
    assert stand.stands() == []


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGKILL])
def test_смерть_сессии_не_убивает_прогон_закрытия(stand, sig):
    (stand.fake / "hold").touch()
    p = stand.start(STAND_RUN_KEY="abc")
    _until(lambda: stand.pytests(), "старт прогона")
    p.send_signal(sig)
    p.communicate(timeout=30)
    pid = int((stand.root / "close.abc" / ".run.pid").read_text())
    os.kill(pid, 0)
    (stand.fake / "hold").unlink()
    rc, out = stand.run(STAND_RUN_KEY="abc")
    assert rc == 0 and len(stand.pytests()) == 2, out


def test_без_ключа_сигнал_гасит_прогон_как_раньше(stand):
    (stand.fake / "hold").touch()
    p = stand.start()
    _until(lambda: stand.pytests(), "старт прогона")
    pid = int(next(stand.root.glob("run.*/.run.pid")).read_text())
    p.send_signal(signal.SIGTERM)
    p.communicate(timeout=30)
    with pytest.raises(ProcessLookupError):
        os.killpg(pid, 0)
    assert stand.stands() == []


def test_закрытие_другого_дерева_гасит_брошенный_прогон(stand):
    (stand.fake / "hold").touch()
    p = stand.start(STAND_RUN_KEY="old")
    _until(lambda: stand.pytests(), "старт прогона")
    p.kill()
    p.communicate(timeout=30)
    pid = int((stand.root / "close.old" / ".run.pid").read_text())
    (stand.fake / "pytest.log").unlink()
    q = stand.start(STAND_RUN_KEY="new")
    _until(lambda: stand.pytests(), "старт второго прогона")
    with pytest.raises(ProcessLookupError):
        os.killpg(pid, 0)
    (stand.fake / "hold").unlink()
    out, _ = q.communicate(timeout=30)
    assert q.returncode == 0, out
    assert stand.stands() == []


def test_красный_итог_не_переиспользуется(stand):
    """Красное бывает от среды: повтор обязан судить заново, а не вернуть вчерашний отказ."""
    (stand.fake / "rc").write_text("1")
    (stand.fake / "hold").touch()
    p = stand.start(STAND_RUN_KEY="abc")
    _until(lambda: stand.pytests(), "старт прогона")
    p.kill()
    p.communicate(timeout=30)
    (stand.fake / "hold").unlink()
    _until(lambda: (stand.root / "close.abc" / ".run.rc").exists(), "красный итог")
    (stand.fake / "rc").write_text("0")
    rc, out = stand.run(STAND_RUN_KEY="abc")
    assert rc == 0 and "подключаюсь" not in out, out
    assert len(stand.pytests()) == 3, stand.pytests()


def test_прогон_умер_без_итога_это_отказ_а_не_вечное_ожидание(stand):
    (stand.fake / "hold").touch()
    p = stand.start()
    _until(lambda: stand.pytests(), "старт прогона")
    os.killpg(int(next(stand.root.glob("run.*/.run.pid")).read_text()), signal.SIGKILL)
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 1 and "прервался без итога" in out, out


def test_селектор_с_пробелами_доходит_целым(stand):
    rc, out = stand.run("tests/unit -k 'a or b'")
    assert rc == 0 and "ЧАСТИЧНЫЙ PASS" in out, out
    assert stand.pytests() == ["-m pytest tests/unit -k a or b -q --tb=short -m "
                               "not slow and not requires_anthropic_key and not owner_env"]


def test_копирование_идёт_от_задеплоенного_дерева():
    """Без основы и сверки по содержимому rsync везёт дерево целиком (17.8 МБ против 0.28)."""
    line = next(l for l in (ROOT / "scripts" / "test_on_studio.sh").read_text(encoding="utf-8").splitlines()
                if l.startswith("link_retry rsync"))
    assert " -azc " in line and '--copy-dest="$HOME/health_scripts"' in line, line
