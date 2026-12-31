#!/bin/bash
# stand_run.sh — прогон стенда целиком на Studio, без MacBook (нить modem-close, 27.12).
#
# Зовёт scripts/test_on_studio.sh: отдельной сессией ОС, из каталога стенда. Раньше каждый шаг
# pytest висел на своём ssh-канале с MacBook: пропала сеть или уснул ноутбук — прогон пропал.
# Теперь канал нужен только чтобы забрать вывод (.run.log) и итог (.run.rc).
#
#   stand_run.sh full
#   stand_run.sh partial <селектор pytest…>
#
# Итог — одна строка в .run.rc, пишется через mv (недописанного итога не бывает):
#   <green|red> <rc fail-fast> <rc pytest> <rc code-guard> <passed>     «-» — шаг не запускался
set -uo pipefail
PY="${STAND_PY:-/opt/homebrew/bin/python3.11}"
MARKS='not slow and not requires_anthropic_key and not owner_env'
export HEALTH_DATA_DIR="$PWD" HEALTH_SECRETS_DIR="$PWD/.secrets_staging" HEALTH_REFERENCE_DIR="$PWD/reference"

MODE="${1:?full|partial}"; shift
FF=-; RC=-; GUARD=-; PASSED=-
verdict() {
  printf '%s %s %s %s %s\n' "$1" "$FF" "$RC" "$GUARD" "$PASSED" > .run.rc.tmp && mv .run.rc.tmp .run.rc
  exit 0
}

if [[ "$MODE" == full ]]; then
  # Fail-fast (C-174): полный прогон идёт ~13 минут, а tests/consistency (~2 минуты) краснеют на
  # закрытии чаще прочих. Красные — стоп. Код берём напрямую, без конвейера (C-40).
  echo "== 4a/5 fail-fast: tests/consistency =="
  "$PY" -m pytest tests/consistency -q --tb=short -m "$MARKS"
  FF=$?
  if ((FF != 0)); then
    echo "❌ FAIL fail-fast (tests/consistency rc=$FF) — полный прогон НЕ запускался. Канон не тронут."
    verdict red
  fi
  echo "== 4/5 pytest tests/ против снапшота (HEALTH_DATA_DIR + HEALTH_SECRETS_DIR = staging) =="
  set -- tests/
else
  echo "== 4/5 pytest ЧАСТИЧНО: '$*' (НЕ заменяет полный прогон) =="
fi

# Код — через pipefail: tee возвращает 0, значит rc конвейера = rc pytest.
"$PY" -m pytest "$@" -q --tb=short -m "$MARKS" | tee .pytest.out
RC=$?
PASSED="$(grep -Eo '[0-9]+ passed' .pytest.out | tail -1 | grep -Eo '[0-9]+')" || PASSED=-

if [[ "$MODE" == full ]]; then
  # Шаг 5 (2026-07-17): pytest не ловит сломанный check() в integrity_tests — тот глотает исключение.
  # Страж гоняет монитор на снапшоте и падает ТОЛЬКО на ошибках КОДА: data-FAIL на снапшоте ложны.
  echo "== 5/5 integrity code-guard: монитор на снапшоте, ТОЛЬКО ошибки КОДА (data-FAIL игнор) =="
  "$PY" scripts/integrity_code_guard.py
  GUARD=$?
fi
[[ "$RC" == 0 && ( "$GUARD" == 0 || "$GUARD" == - ) ]] && verdict green
verdict red
