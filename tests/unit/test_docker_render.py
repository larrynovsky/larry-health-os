"""Рендер расписания для контейнера (scripts/install.py --docker, нить docker-install, этап 1).
Краснеет, если служба молча пропадает из контейнера (нет места в placement.yaml), если в
контейнер протекают пути Мака, если часы теряют пояс или расписание меняет частоту."""
from pathlib import Path

import pytest

from scripts import install

pytestmark = pytest.mark.unit
_V = {**install.DOCKER_VALUES, "PRIMARY_HOST": "h", "TZ": "Europe/Berlin"}


@pytest.mark.parametrize("image", ["health-os:local", "ghcr.io/example/health:v1",
                                  "ghcr.io/example/health@sha256:" + "a" * 64])
def test_образ_у_каждой_службы_включая_cron(image):
    import yaml
    compose = yaml.safe_load(install.render_docker("UTC", image=image)["compose.yaml"])
    assert compose["services"] and all(s["image"] == image for s in compose["services"].values())
    default = yaml.safe_load(install.render_docker("UTC")["compose.yaml"])
    assert all(s["image"] == "health-os:local" for s in default["services"].values())


@pytest.mark.parametrize("image", ["", " ", "a b", "a\tb", "a\nb", "a\u00a0b"])
def test_пустой_образ_или_пробел_отказ_рендера_и_cli(image):
    with pytest.raises(ValueError, match="--image"):
        install.render_docker("UTC", image=image)
    with pytest.raises(SystemExit) as e:
        install.main(["--docker", "--tz", "UTC", "--image", image])
    assert e.value.code == 2


def test_cli_передаёт_образ_и_печатает_общий_итог(tmp_path, monkeypatch, capsys):
    import yaml
    (tmp_path / "publication_zones.yaml").write_text((install.ROOT / "publication_zones.yaml").read_text())
    (tmp_path / "methodology").mkdir()
    (tmp_path / "methodology/llm_providers.json").write_text(
        (install.ROOT / "methodology/llm_providers.json").read_text())
    monkeypatch.setattr(install, "ROOT", tmp_path)
    assert install.main(["--docker", "--tz", "UTC", "--image", "ghcr.io/example/health:v1",
                         "--provider", "openai"]) == 0
    assert "HEALTH_LLM_PROVIDER=openai\n" in (tmp_path / "build/docker/.env").read_text()
    compose = yaml.safe_load((tmp_path / "build/docker/compose.yaml").read_text())
    assert all(s["image"] == "ghcr.io/example/health:v1" for s in compose["services"].values())
    line = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("собрано в "))
    assert line.split(": ", 1)[1] == install.docker_summary("UTC")
    with pytest.raises(SystemExit) as e:
        install.main(["--image", "health-os:local"])
    assert e.value.code == 2


def test_facts_без_окружения_и_значений_пояса(monkeypatch):
    import json
    from pathlib import Path
    facts = install.install_facts()
    def unexpected(*args):
        raise AssertionError("facts обратились к машине")
    monkeypatch.setattr(Path, "home", unexpected)
    monkeypatch.setattr(install.socket, "gethostname", unexpected)
    monkeypatch.setenv("HEALTH_TZ", "Pacific/Auckland")
    monkeypatch.setenv("HEALTH_DATA_DIR", "/Users/foreign/health")
    assert install.install_facts("Europe/Berlin") == facts == install.install_facts()
    assert [s["name"] for s in facts["services"]] == ["bot", "cron", "dashboard", "ingest", "lab-intake"]
    assert facts["secrets"]["required"] == ["telegram_chat_id", "telegram_token"]
    assert "anthropic_key" in facts["secrets"]["optional"]
    assert facts["ocr_langs"] == "eng rus"
    assert facts["cli_flags"] == ["--docker", "--image", "--tz"]
    assert "HEALTH_TZ" in facts["env_keys"]
    assert "/Users/" not in json.dumps(facts) and "Europe/Berlin" not in json.dumps(facts)
    assert install.install_facts_hash(facts) == install.install_facts_hash(dict(reversed(list(facts.items()))))
    assert install.install_facts_hash(facts) != install.install_facts_hash(install.install_facts(image="other:v1"))


def test_итог_считает_каждое_место_и_причины_исключений(monkeypatch):
    """Независимый численный оракул, чтобы общая функция не скрыла ошибку печати и facts."""
    plan = {str(i): (state, {}) for i, state in enumerate(
        ("cron", "cron", "service", "env", "host: нужен хост", "none: не ставится"))}
    monkeypatch.setattr(install, "docker_plan", lambda values: plan)
    assert install.docker_summary() == "cron 2, service 1, env 1, host 1, none 1 (всего 6)"


def test_facts_читают_источники_а_не_вторую_копию(tmp_path, monkeypatch):
    """Подменяем данные рендера и исходный код: новый порт, env, OCR и секрет попадают в facts."""
    import yaml
    baseline = install.install_facts()
    rendered = install.render_docker("UTC")
    compose = yaml.safe_load(rendered["compose.yaml"])
    compose["services"]["dashboard"]["ports"] = ["127.0.0.1:8888:8001"]
    compose["services"]["bot"]["restart"] = "always"
    rendered["compose.yaml"] = yaml.safe_dump(compose)
    rendered[".env"] += "NEW_INSTALL_KEY=value\n"
    (tmp_path / "bot").mkdir()
    (tmp_path / "docker").mkdir()
    (tmp_path / "bot/filters.py").write_text('TOKEN_FILE = directory / "new_token"\nCHAT_ID_FILE = directory / "new_chat"\n')
    (tmp_path / "docker/Dockerfile").write_text('ARG OCR_LANGS="eng deu" # комментарий\n')
    monkeypatch.setattr(install, "ROOT", tmp_path)
    monkeypatch.setattr(install, "render_docker", lambda *a, **kw: rendered)
    moved = install.install_facts()
    assert moved["ocr_langs"] == "eng deu"
    assert moved["secrets"]["required"] == ["new_chat", "new_token"]
    assert "NEW_INSTALL_KEY" in moved["env_keys"]
    svc = {s["name"]: s for s in moved["services"]}
    assert svc["dashboard"]["ports"] == ["127.0.0.1:8888:8001"]
    assert svc["bot"]["restart"] == "always"
    assert moved["volumes"] == ["health-applogs", "health-home"]
    assert all(s["volumes"] == moved["volumes"] for s in moved["services"])
    assert install.install_facts_hash(moved) != install.install_facts_hash(baseline)
    (tmp_path / "docker/Dockerfile").write_text("FROM x\n")
    with pytest.raises(ValueError, match="OCR_LANGS"):
        install.install_facts()


def test_у_каждого_шаблона_ровно_одно_место_и_сумма_сходится():
    plan = install.docker_plan(_V)
    assert set(plan) == set(install.placement())                     # в обе стороны
    files = install.render_docker("Europe/Berlin")
    cron_jobs = [l for l, (p, _) in plan.items() if p == "cron"]
    services = [l for l, (p, _) in plan.items() if p == "service"]
    lines = [l for l in files["crontab"].splitlines() if l and not l.startswith("#")]
    for label in cron_jobs:
        pl = plan[label][1]
        whens = pl.get("StartCalendarInterval", [None])
        want = len(whens) if isinstance(whens, list) else 1           # oura-import — пять раз в сутки
        got = sum(l.endswith(" " + install._cron_shell(label, pl)) for l in lines)
        assert got == want, (label, got, want)
    # метка задачи в окружении — как у launchd; без неё носитель проб пишет runner=manual (30.09)
    probes = [l for l in lines if "run_probes.sh" in l]
    assert probes and all("XPC_SERVICE_NAME=com.larry.health.probes" in l for l in probes), probes
    assert len(lines) == sum(
        len(w) if isinstance(w := plan[l][1].get("StartCalendarInterval"), list) else 1 for l in cron_jobs)
    compose = files["compose.yaml"]
    assert all(f"  {l.rsplit('.', 1)[-1]}:\n" in compose for l in services)
    rest = [p for p, _ in plan.values() if p not in ("cron", "service")]
    assert len(cron_jobs) + len(services) + len(rest) == len(plan) == len(install.render_launchd(_V))


def test_шаблон_без_места_отказ(monkeypatch):
    """Мутация ворот этапа 1: служба, забытая в placement.yaml, — отказ, а не тихий пропуск."""
    full = install.placement()
    monkeypatch.setattr(install, "placement", lambda: {k: v for k, v in full.items()
                                                       if k != "com.larry.health.night-cycle"})
    with pytest.raises(ValueError, match="night-cycle"):
        install.render_docker("Europe/Berlin")


def test_в_контейнер_не_протекают_пути_мака_и_пояс_явный():
    files = install.render_docker("Europe/Berlin")
    body = "".join(files.values())
    assert "/opt/homebrew" not in body and "/Users/" not in body and "{{" not in body
    assert "TZ=Europe/Berlin" in files[".env"] and "HEALTH_MULTITENANT=1" in files[".env"]
    assert "0 8 * * * " in files["crontab"]                           # ночной цикл в 08:00 местного


def test_расписание_без_дрейфа_частоты():
    assert install._cron_line({"Weekday": 0, "Hour": 5, "Minute": 30}) == "30 5 * * 0"
    assert install._cron_interval(300) == "*/5 * * * *"
    assert install._cron_interval(7200) == "0 */2 * * *"
    with pytest.raises(ValueError):
        install._cron_interval(420 * 60)                               # 7 ч не делит сутки
    with pytest.raises(ValueError):
        install._cron_line({"Year": 2026, "Hour": 9})                  # год cron не выражает


def test_порты_только_на_loopback_секреты_только_чтение_приватное_не_в_образе():
    """Этап 5 (WSTG-CONF): Colima публикует на все интерфейсы Мака то, что опубликовано без
    адреса (BL-COLIMA-DNS-1) — дашборд без пароля оказался бы в домашней сети. Секреты не
    пишутся из контейнера. Образ не несёт приватную зону владельца."""
    import yaml
    compose = yaml.safe_load(install.render_docker("Europe/Berlin")["compose.yaml"])
    for name, s in compose["services"].items():
        for p in s.get("ports", []):
            if name == "ingest":
                # Приём с телефона (hae-lan, 02.10): в Wi-Fi — только по явному --lan-ingest,
                # по умолчанию loopback; сам процесс несёт только запись под токеном.
                assert p == "${HEALTH_INGEST_BIND:-127.0.0.1}:8011:8011", p
                continue
            assert p.startswith("127.0.0.1:"), (name, p)
        sec = [v for v in s["volumes"] if v.split(":")[-2 if v.endswith(":ro") else -1]
               .endswith(".health_secrets")]
        assert sec and all(v.endswith(":ro") for v in sec), (name, s["volumes"])
    ignore = install.render_dockerignore().splitlines()
    assert "private/*" in ignore and "methodology/clinical_kb/*" in ignore and ".git" in ignore


def test_агент_colima_не_переключает_общий_контекст_докера():
    """Этап 8: старт профиля без --activate=false переключает ОБЩИЙ контекст Докера хоста, и соседний
    проект (соседний проект на той же машине) начинает ходить в нашу ВМ. Профиль свой, стартует, только если лежит."""
    import plistlib
    pl = plistlib.loads(install.render_colima_agent("/Users/x").encode("utf-8"))
    cmd = pl["ProgramArguments"][-1]
    assert "--activate=false" in cmd
    assert f"colima start --profile {install.COLIMA_PROFILE}" in cmd
    assert f"colima status --profile {install.COLIMA_PROFILE}" in cmd.split("||")[0]
    assert install.COLIMA_PROFILE != "default"
    assert pl["RunAtLoad"] is True and pl["StandardOutPath"].startswith("/Users/x/")


def test_агент_теневого_сторожа_находит_docker_и_свой_контейнер():
    """Этап 10: под launchd без PATH Homebrew docker не находится (замер 29.09) — сторож молча
    падал бы каждый час; контейнер и контекст — те же имена, что у профиля и compose-проекта."""
    import plistlib
    pl = plistlib.loads(install.render_shadow_agent("/Users/x").encode("utf-8"))
    env = pl["EnvironmentVariables"]
    assert "/opt/homebrew/bin" in env["PATH"].split(":")
    assert env["HEALTH_SHADOW_CONTAINER"] == f"{install.COMPOSE_PROJECT}-cron-1"
    assert env["HEALTH_SHADOW_CONTEXT"] == f"colima-{install.COLIMA_PROFILE}"
    assert env["HEALTH_DATA_DIR"] == "/Users/x/health"          # мультитенантный Studio: без него падение
    assert pl["StartInterval"] == 3600 and pl["ProgramArguments"][-1].endswith("/pilot_shadow.py")


def test_пилот_выгружает_только_службы_владельца_а_общие_оставляет():
    """Пилот волны Б (этап 11): счёт «36 служб владельца» по префиксу метки выгрузил бы бэкап
    партнёра и соседний проект, флаг мультитенантности партнёрских служб и сторожей машины (замер 29.09)."""
    split = install.pilot_split()
    assert set(split) == set(install.placement())                    # каждая служба решена, в обе стороны
    keep = {l for l, v in split.items() if v != "bootout"}
    for label in ("backup", "logrotate", "weekly-digest", "multitenant-env",
                  "uncommitted-watchdog"):
        assert f"com.larry.health.{label}" in keep, label
    assert "com.larry.healthbot.morningwake" in keep
    # code-watcher — служба машины, но судит данные владельца ($HOME/health): после переезда она
    # второй писатель замороженной копии (замер 30.09 12:52 — сиды перезаписали нативную базу)
    for label in ("bot", "dashboard", "lab-intake", "night-cycle", "triage", "import-watchdog",
                  "import-poll", "watcher", "code-watcher"):
        assert split[f"com.larry.health.{label}"] == "bootout", label
    assert all(v == "bootout" or v.startswith("keep: ") and len(v) > 12 for v in split.values())


def test_override_владельца_имя_машины_слой_только_чтение_порты_loopback(tmp_path):
    import yaml
    repo = tmp_path / "repo"
    (repo / "private").mkdir(parents=True)
    for n in ("infra.yaml", "region.yaml", "cpic_curated_ru.json"):
        (repo / "private" / n).write_text("x")
    out = install.render_owner_override("/Users/o", repo, "host-a.local", "Europe/Berlin")
    assert yaml.safe_load(out["infra.yaml"]) == {"primary_host": "host-a.local"}
    # Адрес дашборда для ссылок в сообщениях едет в контейнер; порты от него не меняются (27.12).
    with_host = install.render_owner_override("/Users/o", repo, "host-a.local", "Europe/Berlin",
                                              studio_host="192.0.2.7")
    assert yaml.safe_load(with_host["infra.yaml"]) == {"primary_host": "host-a.local", "studio_host": "192.0.2.7"}
    assert with_host["compose.override.yaml"] == out["compose.override.yaml"]
    svc = yaml.safe_load(out["compose.override.yaml"])["services"]
    base = yaml.safe_load(install.render_docker("Europe/Berlin")["compose.yaml"])["services"]
    assert set(base) <= set(svc) and "caldav" in svc                 # ни одна служба не без настроек
    for name in base:
        s = svc[name]
        assert s["hostname"] == "host-a.local"                        # иначе запись запрещена
        vols = s["volumes"]
        backups = f"/Users/o/{install.OWNER_BACKUPS_REL}:{install.DOCKER_VALUES['DATA']}/backups"
        digest = f"{repo}/outputs/weekly_digest:{install.DIGEST_DIR}"
        assert backups in vols                                        # бэкапы — вне ВМ Colima (30.09)
        assert digest in vols                                         # дайджест с хоста (digest-container 05.10)
        mail = f"/Users/o/{install.AGENT_MAIL_REL}:{install.DOCKER_VALUES['DATA']}/agent_mail"
        assert mail in vols                                           # каталог моста почты агентов (agent-post 05.11)
        assert not any("agent_post" in v for v in vols)               # корень почтамта контейнеру не дают
        infra = f"/Users/o/{install.INFRA_REL}:{install.DOCKER_VALUES['HOME']}/{install.INFRA_REL}:ro"
        assert infra in vols                                          # словарь классов поломок — один дом в infra (06.11)
        assert all(v.endswith(":ro") for v in vols if v not in (backups, digest, mail))  # остальное — только чтение
        assert f"{repo}/private/region.yaml:/app/private/region.yaml:ro" in vols
        assert not any(v.startswith(f"{repo}/private/infra.yaml") for v in vols)   # адреса машин не едут
        assert f"{repo}/build/docker/host/infra.yaml:/app/private/infra.yaml:ro" in vols
        assert f"/Users/o/.health_secrets:{install.DOCKER_VALUES['SECRETS']}:ro" in vols
        assert f"/Users/o/health_reference:{install.DOCKER_VALUES['HOME']}/health_reference:ro" in vols
        # веса PGS (30.09 07:50: без них FAIL монитора «PGS reference-БД отсутствует»)
        assert f"/Users/o/.health_reference:{install.DOCKER_VALUES['HOME']}/.health_reference:ro" in vols
        assert "ports" not in s                                        # порты — только из базового рендера
        assert f"{repo}/logs:{install.HOST_LOGS}:ro" in vols            # журнал сбоев хоста (partner-faults)
    assert svc["cron"]["environment"] == {"HEALTH_FAULTS_EXTRA": f"{install.HOST_LOGS}/faults.jsonl",
                                          "HEALTH_HOST_LOGS": install.HOST_LOGS,
                                          "HEALTH_LLM_PROVIDER": "${HEALTH_LLM_PROVIDER:-anthropic}"}
    assert svc["caldav"]["ports"] == ["127.0.0.1:5232:5232"]           # наружу — только tailscale serve
    assert f"radicale[bcrypt]=={install.RADICALE_VERSION}" in svc["caldav"]["command"][-1]  # пароль — хешем


def test_том_дайджеста_ведёт_туда_где_бот_ищет_файл_недели():
    """Том смотрит в weekly_digest.OUT_DIR образа (ROOT=/app): переименуй папку в модуле — том
    уедет в пустоту, и бот снова будет молча ждать (так терялась W40, 04.10)."""
    import weekly_digest as wd
    assert install.DIGEST_DIR == "/app/" + wd.OUT_DIR.relative_to(wd.ROOT).as_posix()


def test_сторож_переезда_контейнер_видит_всё_что_читает_у_хостовых_служб(tmp_path):
    """Каждая служба, оставшаяся вне контейнера (host:/none:), отвечает в placement.yaml::host_outputs,
    что контейнер у неё читает; каждый такой путь едет томом в override владельца. Новая хостовая
    служба без ответа или путь без тома — красное здесь, а не тишина у получателя (W40, 04.10)."""
    import yaml
    doc = yaml.safe_load((install.TPL / "launchd" / "placement.yaml").read_text(encoding="utf-8"))
    outside = {k for k, v in doc["services"].items() if isinstance(v, str) and v.startswith(("host: ", "none: "))}
    shares = doc.get("host_outputs") or {}
    assert set(shares) == outside, (f"без ответа «что читает контейнер»: {sorted(outside - set(shares))}; "
                                    f"лишние: {sorted(set(shares) - outside)}")
    repo = tmp_path / "repo"
    (repo / "private").mkdir(parents=True)
    out = install.render_owner_override("/Users/o", repo, "h", "Europe/Berlin")
    svc = yaml.safe_load(out["compose.override.yaml"])["services"]
    for label, paths in shares.items():
        for rel in paths:
            src = f"/Users/o/{rel[2:]}" if rel.startswith("~/") else f"{repo}/{rel}"   # «~/» — от дома хоста
            for name in ("bot", "cron"):
                assert any(v.startswith(f"{src}:") for v in svc[name]["volumes"]), \
                    f"{label} пишет {rel}, контейнер ({name}) его читает, тома нет"


def test_каталог_логов_данных_создаётся_до_первой_задачи():
    """Репетиция этапа 11 (29.09): `at_start.sh: cannot create …/health/logs/import_watchdog.log` —
    каталога нет в образе, и sh не запускает команду с несостоявшимся перенаправлением. Каждая задача,
    пишущая в {{DATA}}/logs, молча не шла бы никогда."""
    import yaml
    files = install.render_docker("Europe/Berlin")
    cmd = yaml.safe_load(files["compose.yaml"])["services"]["cron"]["command"][-1]
    assert cmd.startswith('mkdir -p "$$HEALTH_DATA_DIR/logs" &&'), cmd
    writers = [l for l in (install.TPL / "launchd").glob("*.tmpl") if "{{DATA}}/logs" in l.read_text()]
    assert writers, "никто не пишет в {{DATA}}/logs — тогда и проверка не нужна"
    assert f"HEALTH_DATA_DIR={install.DOCKER_VALUES['DATA']}" in files[".env"]


def test_every_service_renders_the_schedule_it_is_pointed_at():
    """.env всех служб указывает на build/docker/plists; до 03.10 каталог рендерил только cron,
    и бот судил живость ночного разбора вслепую («не судимо» → обещание без основания)."""
    import yaml
    services = yaml.safe_load(install.render_docker("UTC")["compose.yaml"])["services"]
    blind = [n for n, s in services.items()
             if "scripts/install.py --docker" not in " ".join(s["command"])]
    assert not blind, f"службы без каталога расписаний: {blind}"


def test_override_mcp_только_по_выбору_и_наружу_только_funnel_на_mcp(tmp_path):
    """Сервер MCP (нить mcp-gateway, 06.10): без адреса — ни одной новой службы; с адресом —
    у mcp нет портов хоста, а публичная точка узла mcp-funnel ровно одна: 443 → mcp:8765.
    Мутация «Funnel на дашборд» или «порт mcp на хост» краснеет здесь."""
    import json as _json
    import yaml
    repo = tmp_path / "repo"
    repo.mkdir()
    off = install.render_owner_override("/Users/o", repo, "h", "Europe/Berlin")
    assert "mcp" not in yaml.safe_load(off["compose.override.yaml"])["services"] and "mcp_serve.json" not in off
    out = install.render_owner_override("/Users/o", repo, "h", "Europe/Berlin", "https://health-mcp.example.ts.net")
    svc = yaml.safe_load(out["compose.override.yaml"])["services"]
    assert "ports" not in svc["mcp"] and "ports" not in svc["mcp-funnel"]
    assert svc["mcp"]["environment"]["MCP_PUBLIC_BASE"] == "https://health-mcp.example.ts.net"
    # без адреса в cron ночной датчик публичной поверхности молчит как «сервер не заведён» (07.10)
    assert svc["cron"]["environment"]["MCP_PUBLIC_BASE"] == "https://health-mcp.example.ts.net"
    assert "MCP_PUBLIC_BASE" not in yaml.safe_load(off["compose.override.yaml"])["services"]["cron"]["environment"]
    assert svc["mcp-funnel"]["hostname"] == "health-mcp"
    assert svc["mcp-funnel"]["environment"]["TS_HOSTNAME"] == "health-mcp"   # иначе `up` отказывает
    assert svc["mcp-funnel"]["environment"]["TS_AUTH_ONCE"] == "true"
    assert "tag:mcp" in svc["mcp-funnel"]["environment"]["TS_EXTRA_ARGS"]
    # вход узла живёт в томе Docker: на каталоге хоста он не сохранялся (замер 06.10)
    assert f"{install.MCP_TS_VOLUME}:/var/lib/tailscale" in svc["mcp-funnel"]["volumes"]
    assert yaml.safe_load(out["compose.override.yaml"])["volumes"] == {install.MCP_TS_VOLUME: {"external": True}}
    serve = _json.loads(out["mcp_serve.json"])
    assert serve["TCP"] == {"443": {"HTTPS": True}}
    (site, cfg), = serve["Web"].items()
    assert cfg == {"Handlers": {"/": {"Proxy": "http://mcp:8765"}}}
    assert serve["AllowFunnel"] == {site: True}


def test_override_приёмник_отчётов_без_данных_и_только_post_report(tmp_path):
    """Приёмник отчётов о сбоях (нить bug-report, 19.10): только по выбору владельца; у приёмника
    нет ни одного тома, кроме своих отчётов, нет .env и портов хоста; наружу узел отдаёт только
    /report; ночной разбор видит отчёты только на чтение. Мутация «том данных у приёмника» или
    «Funnel на весь приёмник» краснеет здесь."""
    import json as _json
    import yaml
    repo = tmp_path / "repo"
    repo.mkdir()
    off = install.render_owner_override("/Users/o", repo, "h", "Europe/Berlin")
    off_svc = yaml.safe_load(off["compose.override.yaml"])["services"]
    assert "bug-inbox" not in off_svc
    # без приёмника /bug владельца честно говорит «не настроено», а не шлёт в пустоту
    assert all("HEALTH_BUG_RECEIVER" not in (s.get("environment") or {}) for s in off_svc.values())
    out = install.render_owner_override("/Users/o", repo, "h", "Europe/Berlin", None, True)
    doc = yaml.safe_load(out["compose.override.yaml"])
    svc = doc["services"]
    assert svc["bug-inbox"]["volumes"] == [f"{install.REPORTS_VOLUME}:/app/reports"]
    assert "env_file" not in svc["bug-inbox"] and "ports" not in svc["bug-inbox"]
    assert "ports" not in svc["reports-funnel"]
    assert svc["reports-funnel"]["environment"]["TS_HOSTNAME"] == install.REPORTS_NODE
    assert f"{install.REPORTS_VOLUME}:/app/reports:ro" in svc["cron"]["volumes"]
    serve = _json.loads(out["reports_serve.json"])
    handlers = next(iter(serve["Web"].values()))["Handlers"]
    assert handlers == {"/report": {"Proxy": "http://bug-inbox:8766/report"}}
    # /bug владельца (решение 19.10) — в тот же приёмник изнутри сети compose: бот отправляет,
    # cron повторяет очередь; адрес — тот же, куда смотрит Funnel
    for name in ("bot", "cron"):
        assert svc[name]["environment"]["HEALTH_BUG_RECEIVER"] == handlers["/report"]["Proxy"]
    assert doc["volumes"][install.REPORTS_TS_VOLUME] == {"external": True}


def test_том_infra_покрывает_словарь_из_lessons_yaml():
    """lessons.yaml::shared_subjects и том infra в контейнере — один путь от дома (ночные починки 06.11):
    разъедутся — ночной прогон в контейнере снова не прочтёт общий словарь классов поломок."""
    import re
    text = (Path(install.__file__).resolve().parents[1] / "lessons.yaml").read_text(encoding="utf-8")
    m = re.search(r"^shared_subjects:\s*(\S+)", text, re.M)
    assert m and m.group(1).startswith(f"~/{install.INFRA_REL}/"), m and m.group(1)


def test_provider_template_is_unset_and_all_services_receive_env():
    import yaml
    files = install.render_docker("UTC")
    env = dict(line.split("=", 1) for line in files[".env"].splitlines()
               if line and not line.startswith("#"))
    assert env["HEALTH_LLM_PROVIDER"] == ""
    services = yaml.safe_load(files["compose.yaml"])["services"]
    for service in services.values():
        assert ".env" in service["env_file"]
        assert service["environment"]["HEALTH_LLM_PROVIDER"] == "${HEALTH_LLM_PROVIDER:-}"


@pytest.mark.parametrize("provider", [None, "openai"])
def test_all_rendered_services_have_explicit_provider(tmp_path, provider):
    import plistlib
    import yaml
    selected = provider or "anthropic"
    values = {**_V, **({"LLM_PROVIDER": provider} if provider else {})}
    owner = install.render_launchd(values)
    tenant = install.render_tenant(values, "t2", 8002)
    assert {n.removesuffix(".plist") for n in owner} == set(install.placement())
    assert len(tenant) == sum(st == "ready" for st in install.tenant_services().values())
    # Плисты несут переменную только при явном выборе; без него решает единственный файл
    # ключа, несколько — отказ provider() (BL-LLM-PROVIDER-STRICT-1, строгий с 09.11).
    for name, body in {**owner, **tenant}.items():
        pl = plistlib.loads(body.encode() if isinstance(body, str) else body)
        assert pl.get("EnvironmentVariables", {}).get("HEALTH_LLM_PROVIDER") == provider, name
    assert plistlib.loads(install.render_shadow_agent("/Users/test", provider).encode())[
        "EnvironmentVariables"].get("HEALTH_LLM_PROVIDER") == provider
    assert "EnvironmentVariables" not in plistlib.loads(
        install.render_colima_agent("/Users/test", provider).encode()), "Colima не запускает Python"
    files = install.render_docker("UTC", provider=selected)
    assert f"HEALTH_LLM_PROVIDER={selected}\n" in files[".env"]
    base = yaml.safe_load(files["compose.yaml"])["services"]
    override = yaml.safe_load(install.render_owner_override(
        "/Users/test", tmp_path, "test-host", "UTC", "https://mcp.example.test", True,
        provider=provider)["compose.override.yaml"])["services"]
    assert {"bot", "cron", "lab-intake", "ingest", "dashboard"} <= set(base)
    assert {"mcp", "bug-inbox", "mcp-funnel", "reports-funnel", "caldav"} <= set(override)
    for name, service in base.items():
        assert service["environment"]["HEALTH_LLM_PROVIDER"] == "${HEALTH_LLM_PROVIDER:-}", name
    for name, service in override.items():
        assert service["environment"]["HEALTH_LLM_PROVIDER"] == "${HEALTH_LLM_PROVIDER:-" + selected + "}", name
    for name, body in files.items():
        if name.startswith("plists/"):
            assert plistlib.loads(body.encode()).get("EnvironmentVariables", {}).get(
                "HEALTH_LLM_PROVIDER") in (None, selected), name


def test_container_command_does_not_override_selected_provider(tmp_path):
    import os
    import subprocess
    import sys
    # Real command generator, a native Anthropic plist and a foreign container environment.
    command = install._cron_shell("synthetic-job", {
        "EnvironmentVariables": {"HEALTH_LLM_PROVIDER": "anthropic"},
        "ProgramArguments": [sys.executable, "-c",
                             "import os; print(os.environ['HEALTH_LLM_PROVIDER'])"]})
    result = subprocess.run(["sh", "-c", command], env={**os.environ, "HEALTH_LLM_PROVIDER": "openai"},
                            capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "openai"


def test_provider_render_guard_is_red_when_common_environment_is_lost(monkeypatch, tmp_path):
    monkeypatch.setattr(install, "_native_environment", lambda provider=None: {})
    with pytest.raises((AssertionError, KeyError)):
        test_all_rendered_services_have_explicit_provider(tmp_path, None)


@pytest.mark.parametrize("owner,provider,expected", [
    (True, "", "anthropic"), (True, "openai", "openai"), (False, "gemini", "gemini")])
def test_compose_resolves_provider_in_every_service(tmp_path, owner, provider, expected):
    import json
    import os
    import shutil
    import subprocess
    standalone, docker = shutil.which("docker-compose"), shutil.which("docker")
    if not standalone and not docker:
        pytest.skip("Docker Compose CLI is required; no daemon is used")
    compose = [standalone] if standalone else [docker, "compose"]
    files = install.render_docker("UTC", provider=provider)
    for name in ("compose.yaml", ".env"):
        (tmp_path / name).write_text(files[name])
    if owner:
        override = install.render_owner_override(
            "/Users/test", tmp_path, "test-host", "UTC", "https://mcp.example.test", True)
        (tmp_path / "compose.override.yaml").write_text(override["compose.override.yaml"])
    env = {**os.environ, "DOCKER_CONFIG": str(tmp_path / "docker-config")}
    env.pop("HEALTH_LLM_PROVIDER", None)
    if subprocess.run([*compose, "version"], env=env, capture_output=True).returncode:
        pytest.skip("Docker Compose CLI is unavailable; rendering guards still run")
    result = subprocess.run([*compose, "config", "--format", "json"], cwd=tmp_path,
                            env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    assert services
    for name, service in services.items():
        assert service["environment"]["HEALTH_LLM_PROVIDER"] == expected, name
