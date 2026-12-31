#!/bin/bash
# Деплой тенанта, живущего в контейнере (пилот волны Б, docker-install этап 11). Зовёт post-commit
# с MacBook по ssh, в фоне, когда в корне тенанта лежит метка RUNTIME=container.
# Порядок: образ из HEAD (git archive — в контекст едет только закоммиченное) → рендер compose и
# override владельца → compose up (пересоздаёт службы, чей образ сменился) → сверка: у cron образ
# этого коммита. Хост и образ обязаны быть одним коммитом — иначе теневой сторож краснеет на разнице
# кода. Отказ любого шага — notify.fault (громко), успех — строка в логе.
# Сборка — классическим сборщиком (DOCKER_BUILDKIT=0): buildx на Studio нет (замер 29.09).
set -u
LOG="$HOME/Library/Logs/health-container-deploy.log"
mkdir -p "$(dirname "$LOG")"
exec >>"$LOG" 2>&1
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin
CTX="colima-health"
PROJECT="health"
DONE=0
STEP="старт"
alarm() {
    /opt/homebrew/bin/python3.11 -c 'import sys, notify; notify.fault("контейнер владельца не обновился: " + sys.argv[1], person_key=None)' "$1" \
        || echo "$(date '+%F %T') ещё и notify.fault не сработал"
}
LOCK=""; NEXT=""   # заданы ниже; пустые до того — выход до очереди ничего не снимает
on_exit() {
    [ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ] && rm -rf "$LOCK"
    [ "$(cat "$NEXT/pid" 2>/dev/null)" = "$$" ] && rm -rf "$NEXT"
    if [ "$DONE" != 1 ]; then
        echo "$(date '+%F %T') FAIL на шаге: ${STEP}"
        alarm "${STEP} (лог: ${LOG})"
    fi
}
trap on_exit EXIT
# Один деплой за раз. Замер 30.09 06:59: закрытие нити даёт несколько коммитов подряд (слияние,
# журнал, карта), каждый post-commit звал деплой в фоне — два compose up пересоздавали одни службы
# одновременно, оба упали на конфликте имён, бот и дашборд владельца лежали до следующего деплоя.
# Ждущий строит HEAD на момент захвата — поздний деплой накрывает ранние, а не теряется.
#
# ОДНО МЕСТО В ОЧЕРЕДИ (нить queue-and-plain, 03.10). Ждущий строит HEAD на момент захвата, значит
# второму ждущему делать нечего: первый задеплоит коммит не старше его. До 03.10 ждали все, и при
# закрытии пяти нитей подряд хвост очереди сдавался через 15 минут с тревогой «очередь деплоя» —
# 10 ложных сбоев за сутки на стол ночного ремонта, при том что последний коммит доезжал.
# Сбоем остаётся одно: держатель замка жив и не отпускает дольше срока ожидания.
LOCK="${HEALTH_DEPLOY_LOCK:-$HOME/.health_container_deploy.lock}"
NEXT="$LOCK.next"
# НОЧНОЙ ПРОГОН ТЕСТОВ (night_repair 63c4c66b, разбор Марвина 25.11). Прогон идёт в cron-контейнере
# в 00:00 (supercronic), и compose up пересоздаёт этот контейнер — прогон умирает без итога. Так
# было 22.11: деплой 78713d0e закончился в 00:00:08, итога ночи нет, утром тревога «прогон не
# состоялся». Ждём ДО замка: ожидание с замком в руках держит очередь, а её срок — 30 минут (15 до 27.12).
# Проба — /proc контейнера (ps в образе нет); [s] не даёт пробе найти саму себя.
suite_running() {
    if [ -n "${HEALTH_DEPLOY_SUITE_PROBE:-}" ]; then sh -c "$HEALTH_DEPLOY_SUITE_PROBE"; return; fi
    docker --context "$CTX" exec "${PROJECT}-cron-1" sh -c 'grep -qs "run_full_test_[s]uite" /proc/[0-9]*/cmdline' 2>/dev/null
}
wait_suite() {
    local waited=0 limit="${HEALTH_DEPLOY_SUITE_WAIT_S:-7200}" step="${HEALTH_DEPLOY_SUITE_POLL_S:-30}"
    suite_running || return 0
    echo "$(date '+%F %T') идёт ночной прогон тестов в контейнере — жду его конца"
    while suite_running; do
        if [ "$waited" -ge "$limit" ]; then
            echo "$(date '+%F %T') прогон тестов идёт дольше ${limit}s — деплою поверх"
            return 1
        fi
        sleep "$step"; waited=$((waited + step))
    done
    echo "$(date '+%F %T') прогон тестов закончился (ждал ~${waited}s)"
}
STEP="ожидание ночного прогона тестов"
wait_suite || true
STEP="очередь деплоя"
for i in $(seq 1 "${HEALTH_DEPLOY_WAIT_TRIES:-360}"); do
    if mkdir "$LOCK" 2>/dev/null; then echo $$ > "$LOCK/pid"; break; fi
    p=$(cat "$LOCK/pid" 2>/dev/null)
    if [ -n "$p" ] && ! kill -0 "$p" 2>/dev/null; then rm -rf "$LOCK"; continue; fi
    if [ "$i" = 1 ]; then
        if ! mkdir "$NEXT" 2>/dev/null; then
            q=$(cat "$NEXT/pid" 2>/dev/null)
            if [ -n "$q" ] && kill -0 "$q" 2>/dev/null; then
                echo "$(date '+%F %T') место в очереди занято (pid $q) — он задеплоит коммит не старше моего, выхожу"
                DONE=1; exit 0
            fi
            rm -rf "$NEXT"
            mkdir "$NEXT" 2>/dev/null || { echo "$(date '+%F %T') место в очереди взял сосед — выхожу"; DONE=1; exit 0; }
        fi
        echo $$ > "$NEXT/pid"
        echo "$(date '+%F %T') жду предыдущий деплой (pid ${p:-?})"
    fi
    sleep "${HEALTH_DEPLOY_WAIT_S:-5}"
done
[ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ] || exit 1
[ "$(cat "$NEXT/pid" 2>/dev/null)" = "$$" ] && rm -rf "$NEXT"
# Шов проверки очереди (tests/unit/test_deploy_queue.py): дальше — сборка и compose, их тест не трогает.
[ -n "${HEALTH_DEPLOY_QUEUE_ONLY:-}" ] && { DONE=1; exit 0; }
cd "$HOME/health_scripts" || exit 1
SHA=$(git rev-parse --short HEAD)
TZ_HOST=$(readlink /etc/localtime | sed 's#.*/zoneinfo/##')
echo "$(date '+%F %T') деплой ${SHA} (пояс ${TZ_HOST})"
STEP="сборка образа ${SHA}"
# Классический сборщик не задаёт TARGETARCH сам (это делает только BuildKit; замер 29.09: «TARGETARCH:
# parameter not set» на шаге supercronic) — архитектура берётся у движка профиля.
case "$(docker --context "$CTX" info --format '{{.Architecture}}')" in
    aarch64|arm64) ARCH=arm64 ;; x86_64|amd64) ARCH=amd64 ;; *) ARCH=unknown ;;
esac
STEP="языки OCR тенанта"
# Языки OCR — данные тенанта (system_config ocr.languages, решение владельца 29.09), не код образа.
# Источник — база работающего контейнера (после переключения авторитетна она); контейнера нет —
# база на хосте; нет и её — умолчание образа (ARG в Dockerfile), с записью в лог. Замер 30.09:
# первый образ пилота собран без этого аргумента — одного из языков тенанта в контейнере не было.
Q="SELECT value_text FROM system_config WHERE key='ocr.languages'"
LANGS=$(docker --context "$CTX" exec "${PROJECT}-cron-1" sh -c "sqlite3 \"\$HEALTH_DATA_DIR/data/health.db\" \"$Q\"" 2>/dev/null | tail -1)
[ -n "$LANGS" ] || LANGS=$(sqlite3 "$HOME/health/data/health.db" "$Q" 2>/dev/null | tail -1)
OCR_ARGS=()
if [ -n "$LANGS" ]; then
    OCR_ARGS=(--build-arg "OCR_LANGS=${LANGS//+/ }")
    echo "$(date '+%F %T') языки OCR тенанта: ${LANGS}"
else
    echo "$(date '+%F %T') языки OCR тенанта не найдены — умолчание образа"
fi
STEP="манифест git для образа"
# В образе нет ни .git, ни git: тесты и сторожа, спрашивающие «что отслеживается», берут ответ из
# манифеста (git_facts, тот же, что у песочницы test_on_studio). Замер 30.09 07:50: без него утренний
# pytest в контейнере упал на сборе (INTERNALERROR) и не прогнал ни одного теста.
FACTS_DIR=$(mktemp -d)
# Даты нитей едут там же (30.12): без них сторож застрявших нитей падал в контейнере 90 ночей (C-229).
/opt/homebrew/bin/python3.11 -c 'import sys, pathlib, datetime, git_facts, weekly_digest; git_facts.write_manifest(pathlib.Path(sys.argv[1]), thread_dates=weekly_digest.thread_last_activity(datetime.date.today()))' \
    "$FACTS_DIR/.git_facts.json" || exit 1
STEP="сборка образа ${SHA}"
# СЕТЬ НЕ ДОЛЖНА РОНЯТЬ НИ СБОРКУ, НИ БОТА (нить image-build-net). Замер 27.12: сеть Studio отдавала
# 35–122 КБ/с с обрывами, apt-get внутри сборки дважды вырос до 3,3 ГБ и был убит ядром (код 137) — память
# кончилась у ВСЕЙ виртуальной машины, где живут бот и база, контейнеры остались на старом коде.
# Причина роста в apt не найдена (похожий отчёт: Launchpad 2133030), поэтому лечится не она, а три следствия:
#   --memory — убит будет шаг сборки, а не сосед; 2 ГБ при пике pip 275 МБ (замер того же дня);
#   повтор — обрыв сети проходит сам; срок ожидания очереди выше поднят под три попытки;
#   готовый образ этого коммита не собирается заново — ждавший деплой пересобирал тот же HEAD.
# Метка языков: сменились языки тенанта — образ того же коммита уже не подходит.
READY=$(docker --context "$CTX" image inspect --format '{{.Id}} ocr={{index .Config.Labels "health.ocr"}}' "health-os:${SHA}" 2>/dev/null)
# ${arr[@]+...}: /bin/bash 3.2 на macOS с set -u падает на пустом массиве.
build_image() {
    git archive --add-file="$FACTS_DIR/.git_facts.json" "$SHA" | DOCKER_BUILDKIT=0 docker --context "$CTX" build -q -f docker/Dockerfile \
        --force-rm --memory "${HEALTH_BUILD_MEMORY:-2g}" --memory-swap "${HEALTH_BUILD_MEMORY:-2g}" \
        --label "health.ocr=${LANGS}" \
        --build-arg "TARGETARCH=${ARCH}" ${OCR_ARGS[@]+"${OCR_ARGS[@]}"} \
        -t "health-os:${SHA}" -t health-os:local -
}
if [ -n "$READY" ] && [ "${READY#* ocr=}" = "$LANGS" ]; then
    echo "$(date '+%F %T') образ ${SHA} уже собран — беру его"
    docker --context "$CTX" tag "health-os:${SHA}" health-os:local || exit 1
else
    BUILD_TRIES="${HEALTH_BUILD_TRIES:-3}"
    for i in $(seq 1 "$BUILD_TRIES"); do
        build_image && break
        echo "$(date '+%F %T') сборка ${SHA}: попытка ${i} из ${BUILD_TRIES} не удалась"
        [ "$i" -lt "$BUILD_TRIES" ] || exit 1
        sleep "${HEALTH_BUILD_PAUSE_S:-30}"
    done
fi
STEP="языки OCR в образе ${SHA} (${LANGS:-умолчание})"
if [ -n "$LANGS" ]; then
    HAVE=$(docker --context "$CTX" run --rm --entrypoint tesseract "health-os:${SHA}" --list-langs 2>&1)
    for l in ${LANGS//+/ }; do
        printf '%s\n' "$HAVE" | grep -qx "$l" || exit 1
    done
fi
STEP="манифест git в образе ${SHA}"
docker --context "$CTX" run --rm --entrypoint python "health-os:${SHA}" -c \
    "import git_facts, sys; sys.exit(git_facts.source() != 'manifest' or git_facts.head_sha() != '${SHA}' or not git_facts.manifest_thread_dates())" || exit 1
rm -rf "$FACTS_DIR"
STEP="рендер compose и override"
/opt/homebrew/bin/python3.11 scripts/install.py --docker --tz "$TZ_HOST" >/dev/null || exit 1
/opt/homebrew/bin/python3.11 scripts/install.py --owner-override --tz "$TZ_HOST" >/dev/null || exit 1
STEP="каталог бэкапов на хосте"
# Бэкапы базы — на диске хоста (install.OWNER_BACKUPS_REL), только владельцу учётки: без каталога
# docker создал бы его сам с чужими правами.
mkdir -p "$HOME/container_backups/health" && chmod 700 "$HOME/container_backups" "$HOME/container_backups/health" || exit 1
STEP="повторная проба ночного прогона"
# Прогон мог стартовать, пока шла сборка (замок взят до 00:00, compose up — после). Ждать с замком
# нельзя (очередь, см. выше): отпускаем замок, ждём, и если за это время HEAD ушёл — следующий
# деплой накроет наш коммит, выходим; иначе берём замок снова и пересоздаём службы.
if suite_running; then
    echo "$(date '+%F %T') прогон тестов начался во время сборки ${SHA} — отпускаю замок"
    rm -rf "$LOCK"
    wait_suite || true
    if [ "$(git rev-parse --short HEAD)" != "$SHA" ]; then
        echo "$(date '+%F %T') HEAD ушёл дальше ${SHA} — его задеплоит следующий, выхожу"
        DONE=1; exit 0
    fi
    STEP="очередь деплоя (повторно)"
    for i in $(seq 1 "${HEALTH_DEPLOY_WAIT_TRIES:-360}"); do
        if mkdir "$LOCK" 2>/dev/null; then echo $$ > "$LOCK/pid"; break; fi
        p=$(cat "$LOCK/pid" 2>/dev/null)
        if [ -n "$p" ] && ! kill -0 "$p" 2>/dev/null; then rm -rf "$LOCK"; continue; fi
        sleep "${HEALTH_DEPLOY_WAIT_S:-5}"
    done
    [ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ] || exit 1
fi
STEP="compose up"
(cd build/docker && docker --context "$CTX" compose -p "$PROJECT" up -d --remove-orphans) || exit 1
STEP="сверка образа службы cron"
RUNNING=$(docker --context "$CTX" inspect --format '{{.Image}}' "${PROJECT}-cron-1")
WANT=$(docker --context "$CTX" image inspect --format '{{.Id}}' "health-os:${SHA}")
[ -n "$RUNNING" ] && [ "$RUNNING" = "$WANT" ] || exit 1
DONE=1
# Уборка старых образов. Замер 01.10: каждый коммит в main оставлял образ (109 штук, 19,5 ГБ),
# диск виртуальной машины Докера (20 ГБ) заполнился на 100% в 13:26 — сборки падали, база
# владельца отвечала «disk I/O error», документ из входящих не разобрался. Оставляем только
# образ этого коммита (он же :local); откат — пересборка из git, образы данных не несут.
# Отказ уборки деплой не роняет: службы уже на новом образе, а место проверяется ниже.
for t in $(docker --context "$CTX" image ls health-os --format '{{.Tag}}'); do
    [ "$t" = "$SHA" ] || [ "$t" = "local" ] || docker --context "$CTX" rmi "health-os:${t}" >/dev/null 2>&1 || true
done
docker --context "$CTX" image prune -f >/dev/null 2>&1 || true
# Место на диске Докера — тот же диск, где база владельца. Меньше 15% свободного — тревога сразу,
# а не когда база перестанет писать. Граница: меряется только на деплое (а их десятки в день).
USED=$(docker --context "$CTX" exec "${PROJECT}-cron-1" df -P /home/health 2>/dev/null | awk 'NR==2 {gsub("%","",$5); print $5}')
if [ -n "$USED" ] && [ "$USED" -ge 85 ]; then
    /opt/homebrew/bin/python3.11 -c 'import sys, notify; notify.fault("диск Докера владельца занят на " + sys.argv[1] + "% — база может перестать писать", person_key=None)' "$USED" \
        || echo "$(date '+%F %T') ещё и notify.fault не сработал"
    echo "$(date '+%F %T') ВНИМАНИЕ: диск Докера занят на ${USED}%"
fi
echo "$(date '+%F %T') OK ${SHA}: образ собран, службы пересозданы, cron на образе этого коммита"
