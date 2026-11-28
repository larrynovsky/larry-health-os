"""Главная «С чего начать»: состояние каждой возможности судится из данных, каталог полон.

Оракулы (каждый краснеет при поломке своего механизма):
- источник, молчащий дольше SOURCE_STALE_DAYS, — broken (мутация «убрать проверку свежести»);
- накопление до личной полосы — acc с долей n/BAND_MIN_OBS;
- токен без данных — wait, ни токена ни данных — not;
- ждущее решения человека поднимается в «следующий шаг» раньше нового источника;
- содержимое секрета не попадает в доску (§19);
- каждая возможность каталога имеет судью, каждый её intent есть в реестре, каждая запись
  реестра либо покрыта, либо названа в skip_intent с причиной.
"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

import getting_started as gs

pytestmark = pytest.mark.unit

TODAY = date(2030, 1, 20)


@pytest.fixture
def env(db, tmp_path):
    """Настоящая схема базы (фикстура db), пустой каталог ключей, каталог данных тенанта."""
    import health_db
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    conn = sqlite3.connect(str(health_db.DB_PATH))
    yield conn, secrets, Path(health_db.DB_PATH).parent
    conn.close()


def _board(env):
    conn, secrets, data_dir = env
    return gs.board(conn=conn, secrets=secrets, data_dir=data_dir, today=TODAY, lang="ru")


def _cap(board, cid):
    return next(c for c in board["caps"] if c["id"] == cid)


def _oura_days(conn, last: date, n: int):
    for i in range(n):
        d = (last - timedelta(days=i)).isoformat()
        conn.execute("INSERT OR REPLACE INTO daily_metrics (date, readiness) VALUES (?, 80)", (d,))
    conn.commit()


def test_fresh_install_nothing_green_but_consult_and_next_is_introduction(env):
    conn, secrets, _ = env
    (secrets / "anthropic_key").write_text("x")
    b = _board(env)
    states = {c["id"]: c["state"] for c in b["caps"]}
    assert states["consult"] == "ok"
    assert [k for k, v in states.items() if v == "ok"] == ["consult"]
    assert b["next"]["id"] == "about"


def test_device_states_follow_data_not_flags(env):
    conn, secrets, _ = env
    assert _cap(_board(env), "oura")["state"] == "not"
    (secrets / "oura_token").write_text("tok")
    assert _cap(_board(env), "oura")["state"] == "wait"
    _oura_days(conn, TODAY, 9)
    c = _cap(_board(env), "oura")
    from brief_gate import BAND_MIN_OBS
    assert c["state"] == "acc" and c["progress"] == pytest.approx(9 / BAND_MIN_OBS)
    _oura_days(conn, TODAY, BAND_MIN_OBS)
    assert _cap(_board(env), "oura")["state"] == "ok"


@pytest.mark.parametrize("location", ["seed", "live"])
def test_oura_oauth_presence_connects_without_reading_secret_values(env, monkeypatch, location):
    _, secrets, data_dir = env
    credential = (secrets if location == "seed" else data_dir) / "oura_oauth.json"
    credential.write_text("INVALID-JSON-SENTINEL")  # judge must check presence only
    original = Path.read_text
    def guarded(path, *args, **kwargs):
        assert path != credential, "Oura card read credential content"
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", guarded)
    card = _cap(_board(env), "oura")
    assert card["state"] == "wait"
    assert "INVALID-JSON-SENTINEL" not in repr(card)


def test_silent_source_is_broken_and_becomes_the_next_step(env):
    conn, secrets, _ = env
    from metrics_db import SOURCE_STALE_DAYS
    (secrets / "oura_token").write_text("tok")
    _oura_days(conn, TODAY - timedelta(days=SOURCE_STALE_DAYS + 1), 20)
    b = _board(env)
    c = _cap(b, "oura")
    assert c["state"] == "broken"
    assert b["next"]["id"] == "oura"
    assert c["primary"]["text"] == "Заменить токен Oura"
    assert c["primary"]["href"].endswith("how-to/connect_oura.md") and c["primary"]["kind"] == "warning"
    # граница: ровно порог — ещё не сломано
    _oura_days(conn, TODAY - timedelta(days=SOURCE_STALE_DAYS), 1)
    assert _cap(_board(env), "oura")["state"] != "broken"


def test_pending_decision_beats_new_source(env):
    conn, secrets, _ = env
    import problems_db   # настоящий писатель предложений, тот же, что у знакомства
    problems_db.save_problem_proposal("onboarding", [{
        "action": "add", "problem_id": None,
        "new_value": {"title": "Example_Condition_A", "status": "active", "description": "x"},
        "reason": "test"}])
    b = _board(env)
    rec = _cap(b, "record")
    assert rec["pending"] == 1 and rec["primary"]["href"] == "/proposals"
    assert b["next"]["id"] == "record"


def test_labs_wait_for_person_and_open_oldest_unfinished_run(env):
    """Мутации: считать только pending; вести в /labs; выбрать новый прогон; забыть счётчик."""
    conn, secrets, data_dir = env
    rows = [("a-new", "pending", "2030-01-02")]
    rows += [("z-old", s, "2030-01-01") for s in ("auto", "review", "gold", None)]
    rows += [("finished", s, "2029-01-01") for s in ("promoted", "rejected", "specialized")]
    conn.executemany("INSERT INTO lab_results_staging "
                     "(run_id,extractor_version,source_file,date,review_status,created_at) "
                     "VALUES (?,'test','synthetic.pdf','2029-01-01',?,?)", rows)
    conn.commit()
    b = _board(env)
    c = _cap(b, "labs")
    assert c["pending"] == 5 and "5" in c["status"]
    assert c["label"] == "ждёт вас" and "Ждёт вас" in c["status"]
    assert c["primary"]["href"] == "/lab-review/z-old?show=waiting"
    assert b["next"]["id"] == "labs" and b["counts"]["pending"] == 1
    en = _cap(gs.board(conn=conn, secrets=secrets, data_dir=data_dir, today=TODAY, lang="en"), "labs")
    assert en["label"] == "waiting for you" and "5" in en["status"]
    conn.execute("UPDATE lab_results_staging SET review_status='promoted' WHERE run_id='z-old'")
    conn.commit()
    c = _cap(_board(env), "labs")
    assert c["pending"] == 1 and c["primary"]["href"] == "/lab-review/a-new?show=waiting"
    conn.execute("UPDATE lab_results_staging SET review_status='rejected' WHERE run_id='a-new'")
    conn.commit()
    assert _cap(_board(env), "labs")["pending"] == 0


def test_secret_content_never_reaches_the_board(env):
    conn, secrets, _ = env
    for n in ("oura_token", "hae_ingest_token", "anthropic_key", "google_calendar_token.json"):
        (secrets / n).write_text("SENTINEL-SECRET-7f3a")
    assert "SENTINEL-SECRET-7f3a" not in repr(_board(env))


def test_links_threshold_comes_from_signal_family(env):
    conn, secrets, _ = env
    from signal_family import MIN_OVERLAP_DAYS
    _oura_days(conn, TODAY, 20)
    c = _cap(_board(env), "links")
    assert c["state"] == "acc"
    assert str(MIN_OVERLAP_DAYS) in c["status"] and str(MIN_OVERLAP_DAYS) in c["need"]


def test_catalog_complete_against_registry():
    cat = gs.load_catalog()
    ids = [c["id"] for c in cat["capabilities"]]
    assert set(ids) == set(gs.JUDGES), "у каждой возможности — судья, у судьи — возможность"
    reg = {e["id"] for e in yaml.safe_load((Path(gs.__file__).parent / "subsystem_intent.yaml").read_text())}
    used = {i for c in cat["capabilities"] for i in c["intent"]}
    assert used <= reg, f"ссылки на несуществующие записи реестра: {used - reg}"
    skipped = set(cat["skip_intent"])
    assert skipped <= reg, f"skip_intent называет несуществующее: {skipped - reg}"
    missing = reg - used - skipped
    assert not missing, f"запись реестра без карточки и без причины: {sorted(missing)}"
    assert not (used & skipped), f"и покрыто, и пропущено: {used & skipped}"


def test_every_state_text_renders_in_both_languages(env):
    cat = gs.load_catalog()
    for lang in ("ru", "en"):
        for key, val in cat["texts"].items():
            assert val.get(lang), f"{key}: нет текста {lang}"
        for c in cat["capabilities"]:
            for f in ("title", "need"):
                assert c[f].get(lang), f"{c['id']}.{f}: нет {lang}"
    conn, secrets, data_dir = env
    gs.board(conn=conn, secrets=secrets, data_dir=data_dir, today=TODAY, lang="en")


def test_home_page_renders_every_capability(dashboard_client, monkeypatch, tmp_path):
    client, _db = dashboard_client
    monkeypatch.setenv("HEALTH_SECRETS_DIR", str(tmp_path))
    r = client.get("/")
    assert r.status_code == 200
    for cid in gs.JUDGES:
        assert f'data-cap="{cid}"' in r.text, cid


def test_home_page_survives_a_failing_judge_and_says_so(dashboard_client, monkeypatch, tmp_path):
    client, _db = dashboard_client
    monkeypatch.setenv("HEALTH_SECRETS_DIR", str(tmp_path))
    def boom(*a, **k):
        raise RuntimeError("judge down")
    monkeypatch.setattr(gs, "board", boom)
    r = client.get("/")
    assert r.status_code == 200
    import i18n
    assert i18n.t("dashboard.home.board_failed", "ru") in r.text


def test_brief_trace_is_the_gate_table_not_agent_reports(env):
    """Ежедневный бриф оставляет след в context_cards, а не в agent_reports (gp_daily там нет).
    Регрессия 02.10: живая главная владельца с ежедневным брифом показывала «ждёт данных»."""
    conn, secrets, _ = env
    assert _cap(_board(env), "brief")["state"] == "wait"
    conn.execute("INSERT INTO context_cards (date, provider, semantic_key, lane) "
                 "VALUES (?, 'sleep', 'sleep:deep', 'routine')", (TODAY.isoformat(),))
    conn.commit()
    c = _cap(_board(env), "brief")
    assert c["state"] == "ok" and c["receipt"] == TODAY.isoformat()


def test_answer_names_what_is_not_working_and_open_questions_lead(env):
    """Замечание владельца 02.10: «16 из 17» не говорит, какая не работает, а «вопросов ждут: 4»
    не говорит, как ответить. Ответ называет неработающее по имени; открытый вопрос — ждущее
    решение со ссылкой на how-to ответа, и он становится следующим шагом."""
    conn, secrets, _ = env
    import health_db
    tid = health_db.save_task(source="test", type_="question", content="Состоялся ли визит?")
    b = _board(env)
    q = _cap(b, "questions")
    assert q["pending"] == 1 and q["primary"]["href"].endswith("how-to/answer_a_question.md")
    assert "реплаем" in q["status"]
    assert b["next"]["id"] == "questions"
    assert "Вопросы системы" in b["answer"]


def test_bot_actions_are_text_and_links_lead_where_their_label_says(env):
    """Холодное чтение 02.10: «Отправить бланки боту» вело на очередь проверки, «Подробнее»
    календаря — на установку Докера, «Инструкция» среды — на «добавить человека». Действие,
    которое делается в боте, — текст без ссылки; ссылка на инструкцию идёт отдельной строкой со
    своей подписью; у возможности без инструкции ссылки нет вовсе."""
    b = _board(env)
    for cid in ("about", "record", "labs", "genome", "place"):
        p = _cap(b, cid)["primary"]
        assert p["kind"] == "text" and p["href"] is None, cid
    assert _cap(b, "labs")["secondary"]["text"] == "Как добавить анализы"
    assert _cap(b, "labs")["secondary"]["href"].endswith("how-to/add_labs.md")
    assert _cap(b, "place")["secondary"] is None
    assert _cap(b, "calendar")["secondary"]["href"].endswith("how-to/connect_google_calendar.md")
    cat = gs.load_catalog()
    howtos = {c["howto"] for c in cat["capabilities"] if c.get("howto")}
    root = Path(gs.__file__).parent / "docs"
    assert all((root / h).exists() for h in howtos), "ссылка на несуществующую инструкцию"


def test_calendar_data_token_is_seen_without_reading_it(env):
    conn, secrets, data_dir = env
    token = data_dir / "google_calendar_token.json"
    token.write_text("SENTINEL-SECRET-7f3a")
    b = _board(env)
    assert _cap(b, "calendar")["state"] == "wait"
    assert "SENTINEL-SECRET-7f3a" not in repr(b)


def _direct_sleep():
 import metrics_db
 from tests.unit.test_autosleep_payload import payload,NOW
 metrics_db.upsert_autosleep_session(payload(),received_at=NOW,expected_timezone='Europe/Moscow')


def _auto_board(env,today=date(2026,2,12),lang='ru'):
 conn,secrets,data_dir=env
 return gs.board(conn=conn,secrets=secrets,data_dir=data_dir,today=today,lang=lang)


def test_autosleep_replaces_oura_setup_card_without_oura_token(env):
 _direct_sleep();card=_cap(_auto_board(env),'oura')
 assert card['title']=='Сон и восстановление · AutoSleep'
 assert card['state']=='wait' and card['receipt']=='2026-02-12'
 assert 'Oura' not in repr(card) and 'Личная норма' not in card['status']
 assert 'Сохранённый анализ сна пока недоступен' in card['status']
 en=_cap(_auto_board(env,lang='en'),'oura')
 assert en['title']=='Sleep and recovery · AutoSleep'
 assert 'medical analysis' in en['note']['text']


def test_autosleep_card_waits_for_today_and_stale_source_is_broken(env):
 _direct_sleep()
 wait=_cap(_auto_board(env,date(2026,2,13)),'oura')
 assert wait['state']=='wait' and wait['receipt']=='2026-02-12'
 from metrics_db import SOURCE_STALE_DAYS
 stale=_cap(_auto_board(env,date(2026,2,12)+timedelta(days=SOURCE_STALE_DAYS+1)),'oura')
 assert stale['state']=='broken'
 assert stale['primary']['text']=='Проверить отправку AutoSleep'
 assert stale['primary']['href'].endswith('how-to/autosleep_analysis.md')


def test_autosleep_card_rejects_incoherent_snapshot(env):
 import json
 _direct_sleep();conn,_,_=env
 raw=json.loads(conn.execute("SELECT raw FROM daily_metrics WHERE date='2026-02-12'").fetchone()[0])
 raw['autosleep']['hours']=5
 conn.execute("UPDATE daily_metrics SET raw=? WHERE date='2026-02-12'",(json.dumps(raw),));conn.commit()
 card=_cap(_auto_board(env),'oura')
 assert card['state']=='broken' and 'не согласован' in card['status']


def test_newer_oura_source_retains_legacy_card(env):
 import health_db
 _direct_sleep()
 health_db.upsert_metrics_from_json('2026-02-13',{'sleep':{'totalSleep':8,'sleep_score':80,'source':'Oura'}},source='Oura')
 card=_cap(_auto_board(env,date(2026,2,13)),'oura')
 assert card['title']=='Сон и восстановление'
 assert 'кольца Oura' in card['benefit']


def test_future_autosleep_does_not_enable_dashboard_card(env):
 _direct_sleep();card=_cap(_auto_board(env,date(2026,2,11)),'oura')
 assert card['state']=='not' and card['title']=='Сон и восстановление'


def test_home_renders_autosleep_replacement_not_oura_setup(dashboard_client,monkeypatch,tmp_path):
 import re
 client,_=dashboard_client
 monkeypatch.setenv('HEALTH_SECRETS_DIR',str(tmp_path))
 monkeypatch.setattr(gs,'get_today',lambda:date(2026,2,12))
 _direct_sleep()
 response=client.get('/')
 assert response.status_code==200
 card=re.search(r'<article[^>]*data-cap="oura"[^>]*>(.*?)</article>',response.text,re.S).group(1)
 assert 'Сон и восстановление · AutoSleep' in card and '2026-02-12' in card
 assert 'Как подключить Oura' not in card and 'Данных ещё не было' not in card
 assert 'Сохранённый анализ сна пока недоступен' in card


def test_home_shows_cached_analysis_and_escapes_html(dashboard_client,monkeypatch,tmp_path):
 import re,metrics_db,agent_reports_db,gp_agent
 from autosleep_analysis import evidence_id
 client,_=dashboard_client;monkeypatch.setenv('HEALTH_SECRETS_DIR',str(tmp_path))
 monkeypatch.setattr(gs,'get_today',lambda:date(2026,2,12));_direct_sleep()
 basis=metrics_db.get_autosleep_analysis_basis('2026-02-12')
 agent_reports_db.save_autosleep_analysis('2026-02-12',evidence_id(basis),'Синтетический анализ: ВСР за предыдущий день. <script>unsafe()</script>',
 generated_at='2026-02-12T09:00:00+00:00',context_id='c'*64)
 def forbidden():raise AssertionError('Dashboard must not call a model')
 monkeypatch.setattr(gp_agent,'_get_client',forbidden)
 response=client.get('/')
 card=re.search(r'<article[^>]*data-cap="oura"[^>]*>(.*?)</article>',response.text,re.S).group(1)
 assert 'Анализ качества сна' in card and 'ВСР за предыдущий день' in card
 assert '&lt;script&gt;' in card and '<script>unsafe' not in card
 assert 'Сохранённый анализ сна пока недоступен' not in card
 # Editing a basis input must make the cached conclusion visibly outdated.
 import health_db
 health_db.upsert_metrics_from_json('2026-02-11',{'hrv':{'avg':55,'unit':'ms','source':'Synthetic'}},source='AppleHealth')
 response=client.get('/');assert 'Устаревший вывод' in response.text


def test_corrupt_cached_analysis_is_explicit_without_breaking_other_cards(env):
 import json,agent_reports_db,metrics_db
 from autosleep_analysis import evidence_id
 _direct_sleep();basis=metrics_db.get_autosleep_analysis_basis('2026-02-12')
 agent_reports_db.save_autosleep_analysis('2026-02-12',evidence_id(basis),'Synthetic',
 generated_at='2026-02-12T09:00:00+00:00',context_id='c'*64)
 conn,_,_=env;conn.execute("UPDATE agent_reports SET raw_output='[]' WHERE agent_type='autosleep_analysis'");conn.commit()
 b=_auto_board(env);card=_cap(b,'oura')
 assert card['state']=='broken' and 'техническая ошибка' in card['status']
 assert len(b['caps'])==len(gs.JUDGES)
