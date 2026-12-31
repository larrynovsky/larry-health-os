"""stand_run.sh: красные проверки согласованности останавливают прогон ДО полного pytest.

C-174 (07.10): нить canon-provenance узнала о красном consistency-тесте только в конце
13-минутного полного прогона. Скрипт исполняется здесь по-настоящему, «pytest» — подменный
интерпретатор: пишет свои аргументы в журнал и отвечает заданным кодом. Без fail-fast или с
потерянным кодом возврата красный набор не останавливает прогон — тест краснеет."""
import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "stand_run.sh"


def _run(tmp_path, *mode, rc: int):
    log = tmp_path / "py.log"
    py = tmp_path / "py"
    py.write_text(f'#!/bin/bash\necho "$@" >> "{log}"\nexit {rc}\n')
    py.chmod(0o755)
    subprocess.run(["bash", str(SCRIPT), *mode], cwd=tmp_path, check=True, timeout=30,
                   capture_output=True, env={**os.environ, "STAND_PY": str(py)})
    return (tmp_path / ".run.rc").read_text().split(), log.read_text().splitlines()


def test_красный_consistency_останавливает_до_полного(tmp_path):
    verdict, calls = _run(tmp_path, "full", rc=1)
    assert verdict[:3] == ["red", "1", "-"], verdict
    assert len(calls) == 1 and "tests/consistency" in calls[0]


def test_зелёный_consistency_пропускает_к_полному(tmp_path):
    verdict, calls = _run(tmp_path, "full", rc=0)
    assert verdict[:4] == ["green", "0", "0", "0"], verdict
    assert len(calls) == 3 and "tests/consistency" in calls[0] and " tests/ " in calls[1]


def test_частичный_прогон_не_гоняет_fail_fast(tmp_path):
    verdict, calls = _run(tmp_path, "partial", "tests/unit/x.py", rc=1)
    assert verdict[:4] == ["red", "-", "1", "-"], verdict
    assert len(calls) == 1 and "tests/unit/x.py" in calls[0]
