"""Скрипт launchd вне репозитория карта называет полным путём от дома, а не голым именем (22.12: colima перенесли
в ~/Projects/infra/vmdisks, карта написала `colima_start_wait.sh`, и сторож GEN-ссылок покраснел у всех нитей)."""
from pathlib import Path

import gen_schedule as g
from tests.consistency.test_arch_generated_refs import missing_refs


def test_script_outside_repo_is_named_from_home():
    ext = str(Path.home() / "Projects/infra/vmdisks/colima_start_wait.sh")
    own = str(g.REPO / "scripts/x.sh")
    assert g._module_short({"ProgramArguments": ["/bin/bash", ext]}) == "~/Projects/infra/vmdisks/colima_start_wait.sh"
    assert g._module_short({"ProgramArguments": ["/bin/bash", own]}) == "x.sh"
    line = f"<!-- GEN:SCHEDULE:START -->\n| `a` | RunAtLoad | `{g._module_short({'ProgramArguments': ['/bin/bash', ext]})}` |\n<!-- GEN:SCHEDULE:END -->"
    assert missing_refs(line, g.REPO) == []


def test_repo_script_seen_from_another_checkout_keeps_bare_name():
    """Карту пересобирают из копии репо (thread_finish): ~/health_scripts/dashboard.py — файл этого дерева, а не внешний."""
    live = str(Path.home() / "health_scripts" / "gen_schedule.py")
    assert g._module_short({"ProgramArguments": ["python3", live]}) == "gen_schedule.py"
