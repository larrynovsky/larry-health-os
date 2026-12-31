#!/bin/bash
# test_on_studio.sh — прогнать регрессию КОДА (pytest) против СНАПШОТА канона на
# Studio, БЕЗ коммита и БЕЗ касания деплой-target (~/health_scripts на Studio).
#
# Закрывает корень BL-MULTISESSION-1 (CLAUDE.md §12, инцидент 2026-07-05):
# раньше проверить незакоммиченный код на реальных данных было негде, кроме правки
# Studio напрямую → грязный деплой-target → блок деплоя для всех сессий. Теперь
# WIP-дерево MacBook едет в ИЗОЛИРОВАННЫЙ ~/health_staging, там pytest гоняется
# против read-only копии health.db. Данные не покидают Studio (снапшот на том же
# диске, что канон) — приватность не страдает.
#
# Запуск:  ./scripts/test_on_studio.sh                              (полный прогон)
#          ./scripts/test_on_studio.sh tests/unit/test_x.py        (ЧАСТИЧНЫЙ)
#          ./scripts/test_on_studio.sh 'tests/unit -k rejected'    (ЧАСТИЧНЫЙ)
#
# ЗАЧЕМ СЕЛЕКТОР (2026-07-30, нить validation-gate-repair): доказательство, что оракул
# КРАСНЕЕТ, требует мутации, а мутации гоняются по одной — иначе покраснение не
# атрибутируется. Шесть мутаций × полный набор — неподъёмно; targeted-прогон в песочнице
# делает это секундами. Мутировать деплой-target на Studio НЕЛЬЗЯ (§12: грязное дерево →
# молчаливый отказ push → все сессии гоняют недеплоенный код), поэтому селектор гоняет
# ровно там же, где полный прогон — в изолированном staging.
#
# ЧАСТИЧНЫЙ ПРОГОН НЕ ЗАМЕНЯЕТ ПОЛНЫЙ и это не косметика формулировки: он не гоняет
# integrity code-guard и говорит о подмножестве. Отсюда — другой текст вердикта и
# запрет ставить им отметку о прогоне (датчик свежести считает только полные).
#
# ГРАНИЦЫ (осознанно):
#  - Гоняет `pytest tests/` — сеть регрессий КОДА (fixture-БД + чтение снапшота).
#  - НЕ гоняет integrity_tests.py — это монитор ЖИВЫХ данных (свежесть, cross-tenant,
#    split-brain). На суточном снапшоте он даёт ложь (устаревшая свежесть, «дубль
#    канона» = ложный cross-tenant). Живой монитор остаётся ночным на каноне
#    (run_checks.sh --scheduled, 07:50). Здесь мы ловим «плохой код», не «плохие данные».
#  - Staging изолирован как отдельный тенант: HEALTH_DATA_DIR + HEALTH_SECRETS_DIR
#    указывают в staging (снапшот + ФИКТИВНЫЕ секреты). Настоящие секреты владельца
#    в прогоне не участвуют → suite не может послать реальное сообщение/утечь секрет.
set -euo pipefail

STUDIO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && /opt/homebrew/bin/python3.11 -c 'import infra_config; print(infra_config.STUDIO_SSH)')"   # адрес — private/infra.yaml
LOCAL_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CANON_DB="$HOME/health/data/health.db"
REFERENCE_DB="$HOME/health_reference/loinc.db"
PY="/opt/homebrew/bin/python3.11"

# ── Связь со Studio: keepalive и различимый обрыв (18.10, урок C-178) ─────────
# Обрыв сети посреди прогона (17–18.10, дважды) не превращался в отказ: ssh без keepalive
# ждёт ответа мёртвого канала вечно, закрытие нити висело часами и держало очередь. Замер на
# настоящей Studio заморозкой удалённой сессии (kill -STOP её sshd-session): без опций клиент
# жив через 206 с, с опциями ниже — выход через 74 с, rc=255. Числа: 15 с × 4 пропуска =
# ~60 с тишины канала — короче прогона не бывает, длиннее короткого сетевого провала.
# Одна обёртка на ВСЕ вызовы ssh скрипта (их девять) — мимо неё не проскочит новый вызов;
# rsync и scp получают те же опции явно.
SSH_OPTS=(-o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
ssh() { command ssh "${SSH_OPTS[@]}" "$@"; }
# Обрыв — не красные тесты: свой текст и свой код выхода 75, иначе человек пойдёт чинить код,
# а закрытие нити сочтёт прогон красным.
say_link_lost() {
  echo "⛔ СВЯЗЬ со Studio потеряна и не вернулась ($1) — это НЕ красные тесты." >&2
  if [[ -n "${KEEP_STAND:-}" ]]; then
    echo "   Прогон на Studio продолжается сам ($STAGING). Повтори ту же команду, когда связь вернётся: она заберёт итог." >&2
  else
    echo "   Каталог стенда мог остаться на Studio ($STAGING): уборка ходит туда же по ssh." >&2
  fi
}
# Повтор шага подготовки при плохой связи (27.12, раздача с телефона). ssh повторяем только на 255
# (обрыв): другой код — ответ самой команды. У rsync и scp обрыв кодом не отличить — на любом отказе.
# --- link_retry: begin ---
link_retry() {
  local n=1 rc
  while :; do
    rc=0; "$@" || rc=$?
    ((rc == 0)) && return 0
    case "$1" in rsync|scp) ;; *) ((rc == 255)) || return "$rc" ;; esac
    ((n >= ${STAND_PREP_TRIES:-20})) && return 255
    echo "  ⏳ связь со Studio: $1 не прошёл (rc=$rc), попытка $n — повторяю" >&2
    n=$((n + 1)); sleep "${STAND_LINK_PAUSE:-15}"
  done
}
# --- link_retry: end ---

# ── Каталог стенда: свой на КАЖДЫЙ запуск (2026-09-11) ───────────────────────
# Было: один жёсткий $HOME/health_staging на всех. Два одновременных
# запуска rsync'или в него по очереди, и второй перезаписывал дерево первого —
# первый получал зелёный на ЧУЖОМ коде, молча. Сколько раз это случалось, узнать
# нельзя: скрипт не логирует свои запуски, так что правка сделана по устройству,
# а не по замеренной частоте.
# Уникальность на запуск, а не на ветку: одну ветку могут проверять две нити.
STAGING_ROOT="$HOME/health_staging_runs"
STAGING=""          # заполняется после sanity — до неё в сеть не ходим
STAGING_SECRETS=""
# Уборка только СВОЕГО каталога — чужие прогоны не трогаем. Путь проверяется на
# принадлежность корню: пустая или неожиданная переменная не должна дать rm -rf /.
# Сначала ОСТАНОВИТЬ свой прогон, потом удалить каталог (нить staging-orphan, 05.10). ssh без tty
# не шлёт удалённой стороне сигнал, когда умирает местная: 05.10 управляющий процесс на MacBook
# погиб посреди прогона, ловушка удалила каталог, а pytest на Studio ещё 10 минут гонял тесты в
# пустоте — 6118 ошибок FileNotFoundError и занятый процессор. Прогон идёт своей группой процессов,
# её номер — в $STAGING/.run.pid; уборка гасит группу (pytest и его потомков) до rm.
# --- cleanup_staging: begin (тест вырезает функцию по этим меткам) ---
cleanup_staging() {
  [ -z "${KEEP_STAND:-}" ] || return 0
  case "$STAGING" in
    "$STAGING_ROOT"/run.*|"$STAGING_ROOT"/close.*) ssh "$STUDIO" "p=\$(cat '$STAGING/.run.pid' 2>/dev/null); \
if [ -n \"\$p\" ] && { kill -- \"-\$p\" || kill \"\$p\"; } 2>/dev/null; then for _ in 1 2 3 4 5; do kill -0 \"\$p\" 2>/dev/null || break; sleep 1; done; { kill -9 -- \"-\$p\" || kill -9 \"\$p\"; } 2>/dev/null; fi; \
rm -rf '$STAGING'" >/dev/null 2>&1 || true ;;
  esac
}
# --- cleanup_staging: end ---
trap cleanup_staging EXIT
# Сигнал — тоже выход: без этого TERM/HUP убивали бы оболочку мимо ловушки EXIT.
# С ключом (закрытие нити) начатый прогон при этом ОСТАЁТСЯ на Studio: смерть сессии на MacBook не
# повод терять 20 минут, повтор закрытия подхватит его. Брошенный гасит следующее закрытие (claim).
on_signal() { [[ -n "${STAND_RUN_KEY:-}" && -n "${RUN_STARTED:-}" ]] && KEEP_STAND=1; exit "$1"; }
trap 'on_signal 129' HUP
trap 'on_signal 130' INT
trap 'on_signal 143' TERM

# Reference (loinc.db, 232 МБ) общий на все запуски: тесты только читают его, а
# копировать четверть гигабайта в каждый прогон — плата без выгоды. Обновление
# атомарное: cp во временный файл в том же каталоге + mv, иначе два одновременных
# прогона, одновременно увидевших устаревший файл, писали бы в него вдвоём.
SHARED_REF="$STAGING_ROOT/_reference_shared"

# Селектор. Пусто = полный набор. Непусто = ЧАСТИЧНЫЙ прогон (см. шапку).
TARGET="${1:-tests/}"
if [[ "$TARGET" == "tests/" ]]; then
  PARTIAL=0
else
  PARTIAL=1
fi

echo "== 1/4 sanity =="
if [[ "$(hostname)" == Studio* ]]; then
  echo "ОШИБКА: запускай с MacBook. На Studio это бессмысленно (и опасно)." >&2
  exit 1
fi
echo "  repo=$LOCAL_REPO"

# STAND_RUN_KEY — дерево, которое судим (его ставит thread_finish.sh: хеш дерева ветки). С ключом
# каталог называется по нему, и повтор закрытия того же дерева находит свой прогон: идёт — ждём его,
# зелёный моложе 6 ч — берём итог. Красный не берём: красное бывает от среды, повтор обязан судить
# заново. Закрытия идут по одному (очередь), поэтому любой ДРУГОЙ close.* — брошенный: гасим и убираем.
# --- claim_stand: begin ---
CLAIM='
root=$1; key=$2; mkdir -p "$root" || exit 1
running() { p=$(cat "$1/.run.pid" 2>/dev/null); [ -n "$p" ] && ps -o command= -p "$p" 2>/dev/null | grep -q stand_run.sh; }
[ -n "$key" ] || { echo "new $(mktemp -d "$root/run.XXXXXXXX")"; exit 0; }
mine="$root/close.$key"; state=new
if [ -n "$(find "$mine/.run.rc" -mmin -360 2>/dev/null)" ] && grep -q "^green " "$mine/.run.rc"; then state=attach
elif [ ! -f "$mine/.run.rc" ] && running "$mine"; then state=attach; fi
for d in "$root"/close.*; do
  [ -d "$d" ] || continue
  [ "$d" = "$mine" ] && [ "$state" = attach ] && continue
  running "$d" && { kill -- "-$p"; sleep 2; kill -9 -- "-$p"; } 2>/dev/null
  rm -rf "$d"
done
mkdir -p "$mine" && echo "$state $mine"
'
claim_stand() { ssh "$STUDIO" "bash -s -- '$STAGING_ROOT' '${STAND_RUN_KEY:-}'" <<<"$CLAIM"; }
# --- claim_stand: end ---
CLAIMED="$(STAND_PREP_TRIES=3 link_retry claim_stand || echo "")"
STAND_STATE="${CLAIMED%% *}"; STAGING="${CLAIMED#* }"
case "$STAGING" in
  "$STAGING_ROOT"/run.*|"$STAGING_ROOT"/close.*) ;;
  *) echo "ОШИБКА: не удалось создать каталог стенда на Studio (получено: '$STAGING')" >&2
     # Урок C-146 (03.10): пустой ответ чаще всего значит, что Studio недоступна, — так было, когда
     # Tailscale на MacBook разлогинился, и очередь закрытий простояла ~6 часов. Называем причину.
     TS=/Applications/Tailscale.app/Contents/MacOS/Tailscale
     if [[ -x "$TS" ]] && "$TS" status 2>&1 | grep -qi "logged out"; then
       echo "  ПРИЧИНА: Tailscale на этой машине разлогинен — войдите в Tailscale и повторите." >&2
     elif ! ssh -o ConnectTimeout=8 "$STUDIO" true 2>/dev/null; then
       echo "  ПРИЧИНА: Studio ($STUDIO) не отвечает по ssh — проверьте, что она включена и в сети." >&2
     fi
     exit 75 ;;
esac
STAGING_SECRETS="$STAGING/.secrets_staging"
echo "  стенд=$STAGING (свой на этот запуск, убирается при выходе)"

if [[ "$STAND_STATE" == attach ]]; then
  echo "== прогон этого же дерева уже есть на Studio — подключаюсь, заново не копирую и не гоняю =="
  RUN_STARTED=1
else

echo "== 2/4 rsync WIP-дерева → Studio:$STAGING (без .git/logs/secrets/*.db; data/ репо едет, data/ тенанта защищён) =="
# --copy-dest + -c (27.12): каталог стенда новый, и без основы rsync вёз дерево целиком — 17.8 МБ на
# каждый прогон, на раздаче с телефона копирование рвалось трижды за день. Основа — задеплоенное
# дерево на той же Studio: едет только отличающееся, 0.28 МБ (замер локально на том же openrsync).
# -c обязателен: время правки файлов у двух копий разное, без него везётся всё те же 17.8 МБ.
# СТОЛКНОВЕНИЕ ДВУХ data/ (2026-09-05): на staging корень репо = HEALTH_DATA_DIR, поэтому
# `data/` — и каталог тенанта (health.db, documents/, reports/), и с 2026-09-02 каталог
# КОДОВЫХ активов репо (data/norm_docs — снимки норм, data/prompts). Прежний `--exclude 'data/'`
# защищал первое и молча не довозил второе: safety_net падал на импорте (FileNotFoundError
# ctcae_lab_v6.0.json) и 4 файла тестов не собирались. Защищаем тенантские имена точечно;
# исключённое --delete не трогает.
link_retry rsync -azc --delete --copy-dest="$HOME/health_scripts" \
  `# '.git' БЕЗ слэша (2026-09-13). В главной копии .git — КАТАЛОГ, и шаблон со` \
  `# слэшем его ловил. В дереве нити (§21) .git — ФАЙЛ с указателем gitdir на` \
  `# главную копию, и шаблон со слэшем его НЕ ловит: в песочницу уезжал висячий` \
  `# указатель, git внутри неё падал rc=128, и четыре теста краснели так, будто` \
  `# сломан код. Первый же полный прогон из дерева нити это и показал. Шаблон без` \
  `# слэша совпадает и с файлом, и с каталогом.` \
  --exclude '.git' \
  --exclude '/data/health.db*' \
  --exclude '/data/documents/' \
  --exclude '/data/reports/' \
  --exclude 'logs/' \
  --exclude '.health_secrets/' \
  --exclude '.secrets_staging/' \
  --exclude '__pycache__/' \
  --exclude '*.db' \
  --exclude '.venv/' \
  --filter=':- .gitignore' \
  -e "ssh ${SSH_OPTS[*]}" \
  "$LOCAL_REPO"/ "$STUDIO:$STAGING/" || { say_link_lost "копирование дерева"; exit 75; }

# ФАКТЫ О GIT — БЕЗ САМОГО GIT (2026-08-10). `.git` в песочницу не едет и ехать не
# должен: репозиторий там означал бы, что оттуда можно коммитить и пушить. Но всё,
# что спрашивало git, в песочнице врало — пять doc-тестов падали `ls-files` rc=128,
# а снимок pass-set писал `head_sha: unknown`. Три «разные поломки», один корень.
# Манифест снимается в НАСТОЯЩЕМ репозитории и кладётся рядом с деревом.
"$PY" -c "import sys; sys.path.insert(0,'$LOCAL_REPO'); import datetime, git_facts, weekly_digest; print('  манифест git:', git_facts.write_manifest(thread_dates=weekly_digest.thread_last_activity(datetime.date.today())))"
link_retry scp -qC "${SSH_OPTS[@]}" "$LOCAL_REPO/.git_facts.json" "$STUDIO:$STAGING/.git_facts.json" || { say_link_lost "манифест git"; exit 75; }

echo "== 3/4 снапшот канона + фиктивные секреты → staging (всё остаётся на Studio) =="
rc=0
link_retry ssh "$STUDIO" "
  set -e
  mkdir -p '$STAGING/data' '$STAGING_SECRETS'
  # Тенант в контейнере (метка RUNTIME): канон — живая база в томе, нативная — замороженная копия
  # на момент переезда (замер 30.09: стенд семь часов судил базу 06:34). Снимок — backup API
  # внутри контейнера (база в WAL, cp одного файла дал бы её без последних записей); контейнер
  # недоступен — отказ, не тихий откат на замороженную копию.
  if [ \"\$(cat ~/health/RUNTIME 2>/dev/null)\" = container ]; then
    export PATH=/opt/homebrew/bin:\$PATH
    docker --context colima-health exec health-cron-1 sh -c 'sqlite3 \"\$HEALTH_DATA_DIR/data/health.db\" \".backup /home/health/stand_snapshot.db\"'
    docker --context colima-health cp health-cron-1:/home/health/stand_snapshot.db '$STAGING/data/health.db'
    docker --context colima-health exec health-cron-1 rm -f /home/health/stand_snapshot.db
    echo \"  снимок из контейнера: events=\$(sqlite3 '$STAGING/data/health.db' 'SELECT count(*) FROM events')\"
  else
    cp '$CANON_DB' '$STAGING/data/health.db'
  fi
  chmod 600 '$STAGING/data/health.db'
  # Фиктивные секреты: гард secrets_dir доволен (HEALTH_SECRETS_DIR задан), но
  # реальные токены не в игре — реальный send/утечка невозможны.
  sh '$STAGING/scripts/stand_secrets.sh' '$STAGING_SECRETS'   # один дом списка (06.10.2026)
  # Справочник LOINC живёт ОТДЕЛЬНЫМ общим файлом и в снапшот канона не попадает.
  # Без явного копирования тесты сопоставления шли бы на ПУСТОМ словаре и зеленели
  # бы, не проверив ничего (§12) — тот же класс, что git ls-files rc=128 в
  # периметре. Копируем и говорим размер вслух.
  # Копируем ТОЛЬКО если изменился: справочник перезаливается раз в полгода, а
  # прогон идёт по многу раз в день. Копия при каждом запуске была бы 232 МБ
  # переписывания ради данных, которые не менялись.
  # Кэш справочника ОБЩИЙ для всех прогонов (2026-09-11): каталог стенда теперь
  # свой на каждый запуск, и держать кэш внутри него значило бы копировать 232 МБ
  # каждый раз — ровно та плата, которую условие -nt и убирало.
  # Обновление атомарное: два одновременных прогона, увидевших устаревший файл,
  # без этого писали бы в него вдвоём и оставили бы обрезанную базу. Временное имя
  # несёт \$\$, mv в пределах одной ФС атомарен. В стенде — симлинк на общий файл:
  # тесты его только читают.
  mkdir -p '$SHARED_REF' '$STAGING/reference'
  if [ -f '$REFERENCE_DB' ]; then
    # Отсутствие кэша проверяется ОТДЕЛЬНО от -nt: удалённая команда идёт через
    # логин-шелл Studio, а там -nt против несуществующего файла дал false (первый
    # прогон 2026-09-11: «общий кэш свеж» при пустом каталоге — тесты LOINC пошли
    # бы на пустом словаре и зазеленели, не проверив ничего, §12).
    if [ ! -f '$SHARED_REF/loinc.db' ] || [ '$REFERENCE_DB' -nt '$SHARED_REF/loinc.db' ]; then
      cp '$REFERENCE_DB' '$SHARED_REF/loinc.db.tmp.'\$\$ && mv '$SHARED_REF/loinc.db.tmp.'\$\$ '$SHARED_REF/loinc.db'
      echo '  reference: обновлён в общем кэше, '\$(ls -lah '$SHARED_REF/loinc.db' | awk '{print \$5}')
    else
      echo '  reference: общий кэш свеж, '\$(ls -lah '$SHARED_REF/loinc.db' | awk '{print \$5}')
    fi
    ln -sf '$SHARED_REF/loinc.db' '$STAGING/reference/loinc.db'
  else
    echo '  ⚠ справочник $REFERENCE_DB не найден — тесты LOINC пойдут на пустом словаре'
  fi
  echo '  snapshot size: '\$(ls -lah '$STAGING/data/health.db' | awk '{print \$5}')
  # Миграции ветки — на снимок, как их применит бот после выкатки (gp_agent/import_* зовут
  # init_db). Без этого снимок несёт схему ДО ветки: новая колонка ветки краснела в тестах
  # схемы как «подпись без колонки», хотя в проде её добавит первый же запуск (11.11,
  # нить activity-temp). Заодно миграция проверяется на настоящих данных, а не на пустой базе.
  cd '$STAGING' && HEALTH_DATA_DIR='$STAGING' HEALTH_SECRETS_DIR='$STAGING_SECRETS' $PY -c 'import health_db; health_db.init_db()' >/dev/null
  echo '  миграции ветки применены к снимку'
" || rc=$?
((rc == 255)) && { say_link_lost "снимок базы"; exit 75; }
((rc == 0)) || { echo "❌ подготовка стенда на Studio не прошла (rc=$rc) — тесты не запускались." >&2; exit 1; }

# Прогон идёт на Studio сам: своя сессия ОС, вывод в .run.log, итог в .run.rc (scripts/stand_run.sh).
# Проверка .run.pid делает запуск безопасным для повтора: ответ мог потеряться уже ПОСЛЕ старта.
# $TARGET без кавычек намеренно: его разбирает удалённая оболочка (селектор вида «tests/unit -k x»).
MODE=full; [[ "$PARTIAL" -eq 1 ]] && MODE="partial $TARGET"
link_retry ssh "$STUDIO" "cd '$STAGING' && { [ -s .run.pid ] || { $PY -c 'import os,sys; os.getpgrp()==os.getpid() or os.setsid(); os.execvp(\"bash\", [\"bash\", \"scripts/stand_run.sh\"]+sys.argv[1:])' $MODE </dev/null >.run.log 2>&1 & echo \$! > .run.pid; }; }" \
  || { say_link_lost "запуск прогона"; exit 75; }
RUN_STARTED=1
fi

# --- follow_run: begin ---
# Забирает вывод и ждёт итог короткими запросами. Обрыв и сон MacBook прогону безразличны: считаем
# неудачные запросы ПОДРЯД, а не часы — после пробуждения часы показали бы ложный таймаут.
# Первой строкой ответа — «размер_лога жив итог…», дальше байты лога с места остановки; пришло
# байтов меньше обещанного — ответ оборван, выбрасываем и спрашиваем заново.
# → 0: итог в VERDICT; 75: связь не вернулась; 70: прогон на Studio умер без итога.
follow_run() {
  local off=0 miss=0 rc size alive verdict buf
  buf="$(mktemp -t stand_poll)"
  while :; do
    rc=0
    ssh "$STUDIO" "cd '$STAGING' || exit 3; p=\$(cat .run.pid); a=0; ps -o command= -p \"\$p\" | grep -q stand_run.sh && a=1; v=\$(cat .run.rc 2>/dev/null); s=\$((\$(wc -c < .run.log))); echo \$s \$a \$v; [ \$s -gt $off ] && tail -c +$((off + 1)) .run.log | head -c \$((s - $off)); true" >"$buf" 2>/dev/null || rc=$?
    size=""; read -r size alive verdict <"$buf" || :
    if ((rc == 0)) && [[ "$size" =~ ^[0-9]+$ ]] && (( $(tail -n +2 "$buf" | wc -c) == size - off )); then
      ((miss == 0)) || echo "▶ связь со Studio вернулась, продолжаю"
      miss=0
      tail -n +2 "$buf"; off=$size
      if [[ -n "$verdict" ]]; then VERDICT="$verdict"; rm -f "$buf"; return 0; fi
      if ((alive == 0)); then rm -f "$buf"; return 70; fi
      sleep "${STAND_POLL:-10}"
    elif ((rc == 3)); then
      rm -f "$buf"; return 70
    else
      miss=$((miss + 1))
      ((miss == 1)) && echo "⏳ Studio не ответила — прогон там идёт сам, жду связь" >&2
      ((miss >= ${STAND_LINK_TRIES:-240})) && { rm -f "$buf"; return 75; }
      sleep "${STAND_LINK_PAUSE:-15}"
    fi
  done
}
# --- follow_run: end ---
rc=0; follow_run || rc=$?
if ((rc == 75)); then
  [[ -n "${STAND_RUN_KEY:-}" ]] && KEEP_STAND=1
  say_link_lost "ожидание итога"; exit 75
elif ((rc != 0)); then
  echo "❌ прогон на Studio прервался без итога (перезагрузка или остановлен) — вердикта нет, повтори." >&2
  exit 1
fi
read -r COLOR RC_FF RC RC_GUARD PASSED <<<"$VERDICT"

if [[ "$PARTIAL" -eq 1 ]]; then
  # Код-гард гоняет ВЕСЬ монитор — для подмножества тестов это не по адресу и
  # только маскировало бы, что прогон частичный.
  echo
  if [[ "$COLOR" == green ]]; then
    echo "🟡 ЧАСТИЧНЫЙ PASS — селектор '$TARGET'. Код-гард НЕ гонялся."
    echo "   Это НЕ вердикт о регрессии: полный прогон обязателен до коммита."
    exit 0
  else
    echo "❌ ЧАСТИЧНЫЙ FAIL (pytest rc=$RC) — селектор '$TARGET'. Канон не тронут."
    exit 1
  fi
fi

echo
if [[ "$COLOR" == green ]]; then
  echo "✅ PASS — регрессия кода зелёная + монитор без код-ошибок. Деплой-target и канон не тронуты."
  # Отметка о прогоне — единственное, что обнуляет возраст доказательства (Р-3).
  # Ставится ТОЛЬКО здесь: полный прогон + зелёный. Частичный говорит о подмножестве,
  # красный не подтверждение — ни тот, ни другой сюда не доходят по конструкции.
  # Читает `integrity_tests.check_suite_freshness` → ночной монитор → триаж.
  # Пишем в `logs/` (в .gitignore), поэтому деплой-target не становится грязным.
  # Версия записывается вместе с отметкой: §12 — зелёный без имени версии не вердикт.
  SHA="$(git -C "$LOCAL_REPO" rev-parse --short HEAD)"
  if ! git -C "$LOCAL_REPO" diff --quiet || ! git -C "$LOCAL_REPO" diff --cached --quiet; then
    SHA="$SHA+wip"
  fi
  [[ "$PASSED" =~ ^[0-9]+$ ]] || PASSED=""
  link_retry ssh "$STUDIO" "mkdir -p ~/health_scripts/logs && printf '%s\n' \
    '{\"ran_at\": \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\", \"commit\": \"$SHA\", \"full\": true, \"where\": \"staging\", \"passed\": ${PASSED:-null}}' \
    > ~/health_scripts/logs/suite_last_run.json" \
    || echo "   ⚠ отметка о прогоне не записана (связь) — на вердикт не влияет" >&2
  # Монитор владельца живёт в контейнере и читает отметку из СВОИХ logs/ (30.09) — туда же копия.
  link_retry ssh "$STUDIO" "[ \"\$(cat ~/health/RUNTIME 2>/dev/null)\" = container ] || exit 0
    export PATH=/opt/homebrew/bin:\$PATH
    docker --context colima-health cp ~/health_scripts/logs/suite_last_run.json health-cron-1:/app/logs/suite_last_run.json" \
    || echo "   ⚠ отметка в контейнер не доставлена — монитор владельца её не увидит"
  echo "   отметка о прогоне: logs/suite_last_run.json ($SHA, passed=${PASSED:-?})"
  exit 0
else
  echo "❌ FAIL (fail-fast rc=$RC_FF, pytest rc=$RC, integrity-code rc=$RC_GUARD) — почини ДО коммита. Канон не тронут."
  exit 1
fi
