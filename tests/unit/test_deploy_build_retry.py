"""Сборка образа при плохой сети: предел памяти, повтор, без пересборки готового (нить image-build-net).

Замер 27.12: apt-get внутри сборки дважды занял 3,3 ГБ при обрывах сети и был убит ядром — память
кончилась у всей виртуальной машины, где живут бот и база, а контейнеры остались на старом коде.
Исполняется настоящий скрипт целиком; docker, git, python и install подменены заглушками в PATH
копии скрипта (сам он задаёт PATH, поэтому строка PATH в копии заменена). Граница: принимает ли
движок --memory у классического сборщика, показывает только живая выкатка.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "deploy_container.sh"

DOCKER = r"""#!/bin/bash
echo "$*" >> "$FAKE/calls"
case "$*" in
  *" info "*) echo aarch64 ;;
  *"ocr.languages"*) echo "eng+rus" ;;
  *" exec "*grep*) exit 1 ;;
  *" exec "*df*) printf 'h\nd 1 1 1 10%% /\n' ;;
  *" build "*)
    cat > /dev/null
    n=$(( $(cat "$FAKE/builds" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE/builds"
    [ "$n" -gt "$BUILD_FAILS" ] || exit 137 ;;
  *"image inspect"*health.ocr*) [ -n "$READY_OCR" ] && echo "sha256:x ocr=$READY_OCR" || exit 1 ;;
  *inspect*) echo sha256:x ;;
  *"--list-langs"*) printf 'eng\nrus\n' ;;
esac
exit 0
"""


@pytest.fixture
def deploy(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fakes = {"docker": DOCKER,
             "git": '#!/bin/bash\ncase "$1" in rev-parse) echo abc1234 ;; archive) echo tar ;; esac\n',
             "python3.11": '#!/bin/bash\necho "$*" >> "$FAKE/python"\n'}
    for name, body in fakes.items():
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    (tmp_path / "health_scripts" / "build" / "docker").mkdir(parents=True)
    src = SCRIPT.read_text(encoding="utf-8")
    path_line = "export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    assert path_line in src and "/opt/homebrew/bin/python3.11" in src
    copy = tmp_path / "deploy.sh"
    copy.write_text(src.replace(path_line, f"export PATH={bin_dir}:/usr/bin:/bin")
                    .replace("/opt/homebrew/bin/python3.11", str(bin_dir / "python3.11")), encoding="utf-8")

    def run(fails=0, ready=""):
        env = dict(os.environ, HOME=str(tmp_path), FAKE=str(tmp_path), BUILD_FAILS=str(fails),
                   READY_OCR=ready, HEALTH_DEPLOY_LOCK=str(tmp_path / "lock"), HEALTH_BUILD_PAUSE_S="0",
                   HEALTH_DEPLOY_SUITE_PROBE="false")
        env.pop("HEALTH_DEPLOY_QUEUE_ONLY", None)
        rc = subprocess.run(["bash", str(copy)], env=env, timeout=30).returncode
        calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
        log = (tmp_path / "Library/Logs/health-container-deploy.log").read_text(encoding="utf-8")
        return rc, [c for c in calls if " build " in c], calls, log
    return run


def test_broken_download_is_retried_and_deploy_succeeds(deploy):
    rc, builds, calls, log = deploy(fails=2)
    assert rc == 0 and len(builds) == 3, log
    assert any(" up -d" in c for c in calls) and "OK abc1234" in log


def test_persistent_failure_is_loud_and_services_stay(deploy, tmp_path):
    rc, builds, calls, log = deploy(fails=99)
    assert rc == 1 and len(builds) == 3
    assert not any(" up -d" in c for c in calls), "службы не трогаются без нового образа"
    assert "FAIL на шаге: сборка образа abc1234" in log
    assert "notify.fault" in (tmp_path / "python").read_text(encoding="utf-8")


def test_build_has_its_own_memory_limit(deploy):
    _, builds, _, _ = deploy()
    assert len(builds) == 1
    assert "--memory 2g --memory-swap 2g" in builds[0], "без предела гибнут соседи по машине"
    assert "--force-rm" in builds[0], "контейнер убитой сборки остаётся лежать"


def test_ready_image_of_this_commit_is_not_rebuilt(deploy):
    rc, builds, calls, log = deploy(ready="eng+rus")
    assert rc == 0 and builds == [], log
    assert any("tag health-os:abc1234 health-os:local" in c for c in calls)
    assert any(" up -d" in c for c in calls), "compose up обязан пройти и с готовым образом"


def test_changed_ocr_languages_force_a_rebuild(deploy):
    rc, builds, _, _ = deploy(ready="eng")
    assert rc == 0 and len(builds) == 1
