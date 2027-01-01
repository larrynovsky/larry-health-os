"""Опора о питании (нить nutrition-homes, 01.01.2027). Все значения и тексты выдуманы.

Держит: конституция и правила судятся одними фактами; подложенное противоречие не публикуется;
ИМТ читается из веса со штампом даты; конституцию бот и облако видят одинаково.
"""
import copy
import json
import sqlite3
import sys
import types

import pytest

import clinical_kb
import food_rule_generator as frg
import generate_constitutions as gc
import mcp_tools
import nutrition_ground as ng

pytestmark = pytest.mark.unit


ICE = {"id": "ice_bath", "fact": "ледян[^.]{0,40}нельзя", "claim": r"ледян\w+ ванн",
       "say": "Ледяная ванна недоступна: не советуй её."}      # ограничение выдумано


# Болезнь, операция и даты выдуманы.
MED = {"names": ["Лимфома выдуманная"], "stage": "ii", "now": ["remission"],
       "words": "лимфома выдуманная тонзиллэктомия",
       "events": [("surgery", "Тонзиллэктомия", "2011-03-04", "2011-03-04"),
                  ("treatment", "Курс А", "2012-01-10", "2012-06-20"),
                  ("remission", "Наблюдение", "2012-07-01", None)]}


def _ground(**kw):
    g = {"constraints": {"dumping_aware", "lactose_free"}, "micro": {"iron"},
         "impossible": [ICE], "bans": ["не предлагай мне сельдерей"],
         "stopped": ["Магний"], "weight": ("2026-02-01", 61.5), "weight_class": "normal",
         "weight_trend": "down", "medical": copy.deepcopy(MED),
         "labs": {"Ferritin": {"last": ("2026-02-01", 47.3), "past": [91.2, 52.0],
                               "years": {"2025": 71.6}, "n": 3},
                  "Homocysteine": {"last": ("2026-02-01", 8.4), "past": [], "years": {}, "n": 1}}}
    g.update(kw)
    return g


OK = ("Есть часто и малыми порциями. Чай и кофе отдельно от железа. Алкоголь — по минимуму. "
      "Ледяная ванна невозможна. Ферритин в среднем за 2025 год 71,6 нг/мл; ниже 50 — повод для врача. "
      "Магний остановлен, возобновлять ли его, решает врач.")


def test_consistent_text_passes():
    assert ng.contradictions(OK, _ground(), whole_diet=True) == []


@pytest.mark.parametrize("line, key", [
    ("Ешь 3–4 приёма в сутки.", "meal_count"),
    ("Три-четыре приёма пищи достаточно.", "meal_count"),
    ("Есть понемногу, но часто (5–6 раз).", "meal_count"),
    ("Железо разносить с чаем минимум на 2 часа.", "tea_iron_gap"),
    ("Ледяная ванна каждое утро.", "ice_bath"),
    ("Гомоцистеин не измерялся.", "Homocysteine"),
    ("Ферритин ни разу не перепроверен.", "Ferritin"),
    ("Ферритин держится около 72 нг/мл.", "Ferritin"),
    ("Ферритин 91.2 нг/мл.", "Ferritin"),
    ("Вес около 66 кг.", "вес"),
    ("Выдуманный дефицит массы тела мешает.", "вес"),
    ("Это на фоне недостатка веса, решает врач.", "вес"),
    ("Избыточный вес нагружает суставы.", "вес"),
    ("Якорь веса: 65 кг — нижняя граница.", "вес"),
    ("Принимать магний каждое утро, добавка нужна.", "Магний"),
    ("Творог лактозы почти не содержит.", "cottage_cheese"),
    ("Добавь сельдерей в салат.", "запрет"),
    ("При истории саркомы алкоголь вреден.", "саркомы"),
    ("После гастрэктомии порции малы.", "гастрэктомии"),
    ("Лимфома III стадии в прошлом.", "стадия в базе — II"),
    ("Операция (весной 2013) изменила глотание.", "surgery: год 2013"),
    ("После химиотерапии в 2011 году силы вернулись.", "treatment: год 2011"),
    ("Я прохожу химиотерапию и ем часто.", "лечение сейчас не идёт"),
    ("Липиды меняются на фоне набора веса.", "не то направление"),
    ("Усреднённая норма и неровная динамика на фоне набора веса.", "не то направление"),
    ("Вес стабилен годами.", "не то направление"),
])
def test_each_planted_contradiction_is_caught(line, key):
    found = ng.contradictions(OK + "\n" + line, _ground(), whole_diet=True)
    assert found and all(key in f for f in found), found


def test_lost_alcohol_topic_is_caught_only_for_constitution():
    text = OK.replace("Алкоголь — по минимуму. ", "")
    assert ng.contradictions(text, _ground(), whole_diet=True)
    assert ng.contradictions(text, _ground()) == []


def test_topics_do_not_fire_without_their_ground():
    g = _ground(constraints=set(), micro=set(), impossible=[], bans=[], stopped=[], weight=None, labs={})
    assert ng.contradictions("Ешь 3–4 приёма. Ледяная ванна утром. Чай от железа за 2 часа.", g) == []


def test_fresh_lab_value_does_not_wake_rebuild():
    g = _ground()
    before = copy.deepcopy(ng.input_key(g))
    g["labs"]["Ferritin"]["last"] = ("2026-03-01", 10.0)
    assert ng.input_key(g) == before
    assert ng.input_key(_ground(bans=[])) != before


def test_collect_reads_tenant_facts(monkeypatch):
    c = sqlite3.connect(":memory:")
    c.executescript("""
        CREATE TABLE lab_results(id INTEGER PRIMARY KEY, date, test_name, value REAL, unit, source);
        CREATE TABLE daily_metrics(date, weight REAL);
        CREATE TABLE medications(name, modality, status);
        CREATE TABLE problem_list(problem_id, title, status, plain_summary);
        CREATE TABLE patient_profile(key, value_text);
        CREATE TABLE periods(id INTEGER PRIMARY KEY, type, name, start_date, end_date, notes, deleted_at);
        INSERT INTO problem_list VALUES ('a','Лимфома выдуманная (ремиссия 2012) — наблюдение','active_monitoring',NULL),
            ('b','Саркома выдуманная','resolved',NULL);
        INSERT INTO patient_profile VALUES ('medical.diagnosis','Лимфома II ст.'),('identity.sex','x');
        INSERT INTO periods(type,name,start_date,end_date,notes,deleted_at) VALUES
            ('surgery','Тонзиллэктомия','2011-03-04','2011-03-04',NULL,NULL),
            ('treatment','Ошибочная','2010-01-01',NULL,NULL,'2012-01-01'),
            ('travel','Поездка','2012-08-01',NULL,NULL,NULL),
            ('remission','Наблюдение','2012-07-01',NULL,NULL,NULL);
        INSERT INTO lab_results(date,test_name,value,unit,source) VALUES
          ('2025-01-01','Ferritin',80,'ng/mL','doc:x'),('2025-06-01','Ferritin',60,'ng/mL','doc:x'),
          ('2026-02-01','Ferritin',47.3,'ng/mL','doc:x'),('2026-02-01','isi_q1',3,'score_0_4','instrument:isi');
        INSERT INTO daily_metrics VALUES ('2026-01-01',63),('2026-02-01',61.5),('2026-02-02',NULL);
        INSERT INTO medications VALUES ('Магний','supplement','discontinued'),
          ('Цинк','supplement','discontinued'),('Цинк','supplement','active');""")
    import config_db
    import memory_facts_db
    other = {**ICE, "id": "no_such_fact", "fact": "батут"}
    monkeypatch.setattr(config_db, "get_config", lambda k, d=None, conn=None: [ICE, other] if k == ng.IMPOSSIBLE_KEY else d)
    monkeypatch.setattr(memory_facts_db, "get_facts", lambda *a, **k: [
        {"mem_class": "fact", "key": "k", "value": "ледяную ванну нельзя"},
        {"mem_class": "preference", "key": "no_suggest:x", "value": "не предлагай мне сельдерей"}])
    g = ng.gather_ground(c, {"low_GI"}, {"iron"})
    assert g["labs"]["Ferritin"] == {"last": ("2026-02-01", 47.3), "past": [80.0, 60.0],
                                     "years": {"2025": 70.0}, "n": 3}
    assert "isi_q1" not in g["labs"] and g["weight"] == ("2026-02-01", 61.5)
    assert g["impossible"] == [ICE] and g["stopped"] == ["Магний"]
    assert g["bans"] == ["не предлагай мне сельдерей"]
    med = g["medical"]
    assert med["names"] == ["Лимфома выдуманная"] and med["stage"] == "ii" and med["now"] == ["remission"]
    assert [e[1] for e in med["events"]] == ["Тонзиллэктомия", "Наблюдение"]
    assert "саркома" in med["words"] and g["weight_trend"] is None      # закрытая болезнь — тоже правда о прошлом


@pytest.mark.parametrize("line", [
    "Лимфома II стадии в прошлом.", "После тонзиллэктомии (март 2011) порции малы.", "Риск меланомы от солнца.",
    "У матери саркома.", "Химиотерапия 2012 года позади.", "Рамка питания — набор веса.", "Если вес растёт, скажи врачу.",
    "В 2012 году вес вырос.", "Вес снижается.", "Полипэктомия — обычная часть колоноскопии.",
    "После операции сон в 2015 году был хуже.", "Активной химиотерапии нет.", "Сейчас в ремиссии."])
def test_true_or_unclaimed_medical_words_pass(line):
    assert ng.contradictions(line, _ground()) == []


def test_remission_and_treatment_follow_the_open_period():
    now = _ground(medical={**MED, "now": ["treatment"]})
    assert ng.contradictions("Я сейчас в ремиссии.", now) and not ng.contradictions("Я прохожу химиотерапию.", now)
    assert "Активного лечения" not in ng.prompt_block(now, long_horizon=True)


def test_every_author_sees_disease_and_weight_direction():
    for long_horizon in (True, False):
        block = ng.prompt_block(_ground(), long_horizon=long_horizon)
        for part in ("Лимфома выдуманная", "Стадия II", "Тонзиллэктомия 2011-03", "Курс А 2012-01 – 2012-06",
                     "Сейчас ремиссия", "Активного лечения сейчас нет", "снижается"):
            assert part in block, part


@pytest.mark.parametrize("old, new, trend", [(200, 150, "down"), (150, 200, "up"), (200, 199, "stable")])
def test_weight_direction_is_counted(old, new, trend):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE daily_metrics(date, weight REAL)")

    def add(rows):
        conn.executemany("INSERT INTO daily_metrics VALUES (?,?)", rows)

    add([("2025-02-01", old), ("2025-01-20", old), ("2025-01-10", old), ("2025-08-01", 99)])
    add([("2026-02-01", new), ("2026-01-20", new), ("2026-02-03", None)])
    assert ng._weight_trend(conn) is None      # двух замеров мало
    add([("2026-01-10", new)])
    assert ng._weight_trend(conn) == trend


def test_changed_disease_or_weight_direction_wakes_rebuild():
    base = ng.input_key(_ground())
    assert ng.input_key(_ground(weight_trend="up")) != base
    assert ng.input_key(_ground(medical={**MED, "names": ["Другое"]})) != base


def test_constitution_prompt_gets_no_fresh_value_but_rules_do():
    assert "47.3" not in ng.prompt_block(_ground(), long_horizon=True)
    assert "47.3" in ng.prompt_block(_ground(), long_horizon=False)
    for long in (True, False):
        block = ng.prompt_block(_ground(), long_horizon=long)
        assert "сельдерей" in block and "Ледяная ванна" in block and "Магний" in block


@pytest.fixture
def generator(monkeypatch):
    monkeypatch.setattr(gc, "_get_snp_data", lambda cfg: {
        "bad": [{"rsid": "rs1", "gene": "G", "significance": "bad", "clinical_summary": "x"}], "good": [], "unknown": []})
    monkeypatch.setattr(gc, "_get_metric_summary", lambda k: "ряд")
    monkeypatch.setattr(gc, "_get_medical_history", lambda: "  анамнез")
    monkeypatch.setattr(gc, "_read_previous", lambda d: "")
    monkeypatch.setattr(gc, "horizon_days", lambda: 365)
    monkeypatch.setattr(gc, "_frame_text", lambda: "  рамка")
    monkeypatch.setattr(ng, "for_tenant", lambda conn=None: _ground())
    import food_profile
    monkeypatch.setattr(food_profile, "medical_frame", lambda *a, **k: {"energy": "gain"})
    parked, prompts = [], []
    import parked_decisions
    monkeypatch.setattr(parked_decisions, "park", lambda *a, **k: parked.append(a))

    def run(*answers, domain="nutrition"):
        left = list(answers)
        monkeypatch.setattr(gc, "_call_claude", lambda p, max_tokens=0: prompts.append(p) or left.pop(0))
        return gc._generate_one(domain)
    return run, parked, prompts


def test_planted_meal_count_is_never_published(generator):
    run, parked, _ = generator
    bad = OK + "\nЕшь 3–4 приёма в сутки."
    assert run(bad, bad, bad) is None
    assert len(parked) == 1 and parked[0][1] == "dev_fix" and "meal_count" in parked[0][2]


def test_corrected_text_is_published(generator):
    run, parked, prompts = generator
    assert run(OK + "\nЕшь 3–4 приёма в сутки.", OK) == OK
    assert not parked and "meal_count" in prompts[1] and "сельдерей" in prompts[0]


@pytest.mark.parametrize("domain", [d for d in gc.DOMAINS if d != "nutrition"])
def test_other_constitutions_are_judged_by_the_same_facts(generator, domain):
    """Вес, добавки и запреты общие; алкоголь обязано назвать только «Питание»."""
    run, parked, prompts = generator
    bad = "Дефицит массы тела мешает спать."
    assert run("Сон ровный.", domain=domain) == "Сон ровный." and not parked
    assert "сельдерей" in prompts[0] and "в пределах нормы" in prompts[0] and "алкоголь" not in prompts[0].lower()
    assert run(bad, bad, bad, domain=domain) is None
    assert f"constitution:{domain}:" in parked[0][0]


@pytest.mark.parametrize("bmi, band", [(None, None), (18.4, "underweight"), (18.5, "normal"), (21.7, "normal"),
                                       (25, "overweight"), (30, "obesity")])
def test_weight_class_comes_from_bmi(bmi, band):
    assert ng._weight_class(bmi) == band


def test_tenant_ground_takes_bmi_from_the_frame(monkeypatch):
    import food_profile
    monkeypatch.setattr(food_profile, "medical_frame", lambda *a: {"constraints": set(), "micro": set(), "bmi": 17.0})
    monkeypatch.setattr(ng, "gather_ground", lambda c, cons, mic, bmi=None: bmi)
    assert ng.for_tenant(object()) == 17.0


@pytest.mark.parametrize("line, band", [
    ("Дефицит массы тела.", "underweight"), ("Дефицит мышечной массы после болезни.", "normal"),
    ("Риск дефицита массы тела растёт.", "normal"), ("Дефицита массы тела нет, вес в норме.", "normal"),
    ("Вариант гена связан с ожирением.", "normal"), ("Избыточный вес снижать медленно.", "obesity"),
    ("Дефицит массы тела.", None)])
def test_true_or_unclaimed_weight_words_pass(line, band):
    assert ng.contradictions(line, _ground(weight_class=band)) == []


def test_frame_hands_its_bmi_to_the_rule_judge(monkeypatch):
    """Без ИМТ рамки судья правил молчал бы о категории веса."""
    import food_profile
    import generated_food_rules
    seen = []
    monkeypatch.setattr(generated_food_rules, "get_active_rules", lambda conn=None: [{"rule_key": "r", "payload": {}}])
    monkeypatch.setattr(food_profile, "rule_fires", lambda *a: True)
    monkeypatch.setattr(ng, "gather_ground", lambda c, cons, mic, bmi=None: seen.append(bmi) or _ground())
    monkeypatch.setattr(ng, "rule_contradictions", lambda p, g: ["x"])
    food_profile._apply_active_generated({"constraints": set(), "micro": set(), "bmi": 21.7}, None, "")
    assert seen == [21.7]


def _rule(why):
    return {"id": "r", "condition": {"label": "дефицит железа", "detect": {"regex": "желез"}},
            "frame": {"energy": "gain"}, "evidence": {"source": "mechanism", "why": why}}


def test_rule_critic_rejects_what_contradicts_ground(monkeypatch):
    monkeypatch.setattr(frg.food_floor, "assert_floor", lambda *a, **k: [])
    prov = {k: "x" for k in frg._REQUIRED_PROV}
    assert frg.critique_proposal(_rule("Ешь мясо."), prov, med_text="желез", ground=_ground()) == []
    got = frg.critique_proposal(_rule("Ледяная ванна на ночь."), prov, med_text="желез", ground=_ground())
    assert got and got[0].startswith("опора:ice_bath")


def test_rule_generator_sees_ground_and_gets_one_retry(monkeypatch):
    monkeypatch.setattr(ng, "for_tenant", lambda conn=None: _ground())
    monkeypatch.setattr(frg, "process_proposals", lambda p, *a, **k: p)
    asked = []
    def llm(system, user):
        asked.append(user)
        return json.dumps([_rule("Ешь 3–4 приёма." if len(asked) == 1 else "Ешь мясо.")])
    out = frg.generate_shadow("вход", llm_call=llm, prompt_text="s", conn=object())
    assert "сельдерей" in asked[0] and len(asked) == 2 and "meal_count" in asked[1]
    assert out[0]["evidence"]["why"] == "Ешь мясо."


@pytest.mark.parametrize("weight, bmi", [("60.0 (замер 2026-02-01)", 20.8), ("60,0", 20.8), (60, 20.8),
                                         (None, None), ("не указан", None)])
def test_bmi_reads_dated_weight(weight, bmi):
    import food_profile
    prof = {"identity": {"height_cm": "170", "weight_kg": weight}}
    assert clinical_kb.bmi_of(prof) == food_profile._bmi(prof) == bmi


def test_new_kind_of_input_does_not_rewrite_anyones_text(monkeypatch):
    import config_db
    built, writes = [], {}
    snap = {"links": [], "nutrition_ground": {"bans": []}}
    monkeypatch.setattr(gc, "_current_fingerprint", lambda: ("fp2", snap))
    monkeypatch.setattr(config_db, "get_config", lambda k, d=None, conn=None:
                        {"fp": "fp1", "snap": {"links": []}} if k == gc.FP_KEY else d)
    monkeypatch.setattr(config_db, "upsert_config", lambda k, **kw: writes.__setitem__(k, kw))
    monkeypatch.setattr(gc, "_generate_one", lambda d, dry_run=False: built.append(d))
    monkeypatch.setattr(sys, "argv", ["g", "--if-changed"])
    gc.main()
    assert not built and gc.FP_KEY in writes and gc.CHECKED_KEY in writes


def test_cloud_does_not_get_rule_that_contradicts_facts(monkeypatch):
    import food_profile
    monkeypatch.setattr(food_profile, "medical_frame", lambda *a, **k: {
        "energy": "gain", "constraints": set(), "micro": set(), "reasons": []})
    monkeypatch.setattr(ng, "for_tenant", lambda conn=None: _ground())
    monkeypatch.setitem(sys.modules, "generated_food_rules", types.SimpleNamespace(
        get_rules=lambda status=None: [{"payload": _rule(w)} for w in ("Ешь мясо.", "Ледяная ванна на ночь.")]))
    monkeypatch.setattr(mcp_tools, "_redactor_cache", [None])
    body = json.loads(mcp_tools.call("nutrition_frame", {})[0].split("\n", 1)[1])
    assert [r["why"] for r in body["not_approved_rules"]] == ["Ешь мясо."]
    assert body["withheld_rules_contradicting_facts"] == 1


def test_active_rule_gone_stale_is_not_applied(monkeypatch):
    import food_profile
    import generated_food_rules
    rule = lambda w, c: {"rule_key": c, "payload": {**_rule(w), "frame": {"constraints": [c]}}}  # noqa: E731
    monkeypatch.setattr(generated_food_rules, "get_active_rules", lambda conn=None: [
        rule("Ешь мясо.", "fresh"), rule("Ферритин 91.2 нг/мл.", "stale")])
    monkeypatch.setattr(ng, "gather_ground", lambda *a: _ground())
    monkeypatch.setattr(frg.food_floor, "assert_floor", lambda *a, **k: [])
    out = food_profile._apply_active_generated({"constraints": set(), "micro": set()}, None, "желез")
    assert out["constraints"] == {"fresh"}


def test_bot_and_cloud_read_the_same_redacted_constitution(monkeypatch):
    import re

    import hai_context
    monkeypatch.setitem(sys.modules, "constitutions_db", types.SimpleNamespace(
        get_constitution=lambda d: {"body_md": "Testovich ест часто.", "generated_at": "2026-02-01 03:00"}
        if d == "nutrition" else None))
    monkeypatch.setattr(mcp_tools, "_redactor_cache", [re.compile("Testovich")])
    cloud, err = mcp_tools.call("constitution", {"domain": "nutrition"})
    assert not err and "2026-02-01" in cloud and mcp_tools.CONSTITUTION_NOTE in cloud and "Testovich" not in cloud
    assert hai_context._execute_tool("constitution", {"domain": "nutrition"}) == cloud
    assert "constitution" in {t["name"] for t in hai_context.HEALTH_TOOLS}
    assert mcp_tools.call("constitution", {"domain": "sleep"})[0].startswith("нет данных")
    assert mcp_tools.call("constitution", {"domain": "x"})[1]


def test_low_bmi_does_not_make_every_new_problem_a_duplicate(monkeypatch):
    """Условие по ИМТ подходит человеку, а не тексту. Пока ИМТ не читался, этого не было видно:
    с ним ЛЮБЫЕ две новые проблемы получили бы один ключ, и вторая молча не дошла бы до человека."""
    import problems_db
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE clinical_kb_conditions (id TEXT, trigger_json TEXT, temporal_class TEXT)")
    conn.executemany("INSERT INTO clinical_kb_conditions VALUES (?,?,'standing')",
                     [("low_bmi", '{"bmi_below": 22}'), ("iron", '{"problem_regex": "дефицит железа"}')])
    monkeypatch.setattr(clinical_kb, "_bmi", lambda c: 20.0)
    keys = [problems_db.proposal_dedup_key({"action": "add", "title": t}, "gp", conn)
            for t in ("Выдуманная боль в колене", "Выдуманная сыпь", "Дефицит железа", "Повторный дефицит железа")]
    assert keys[0] != keys[1] and keys[2] == keys[3] == "add|cond:iron"
