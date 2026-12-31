"""Предложение цели и пробы (goal_proposals, sleep-goals 30.12). Модель, PubMed и данные подменены,
все значения выдуманы: проверяем, что негодное предложение до человека не доходит."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import goal_proposals as gp
import goal_trials as gt
from tests.unit.test_goal_trials import world  # noqa: F401

pytestmark = pytest.mark.unit
GOAL = dict(metric="sleep_total", direction="up", target=375, label="сон за ночь", why="выдумано",
            evidence=[{"id": "D1", "say": "сон за месяц короче обычного"}])
IDEA = dict(title="Прогулка", why_him="выдумано", evidence=["E1"], query="evening walking sleep duration")
TRIAL = dict(title="Прогулка вечером", behavior="20 минут шагом", frequency="ежедневно", why="выдумано",
             evidence=[{"id": "E1", "say": "Гуляешь 2 раза в неделю"}], articles=["111"], nights=14, lag_nights=0,
             duration_why="выдумано", reversible=True, back="без прогулки", watch="боль")
SAFE = dict(involves="none", dose_change=False, several_changes=False, risk="none", note="риска не видно")


@pytest.fixture
def model(world, monkeypatch):  # noqa: F811
    """Ответы по задачам; список — по одному на вызов, последний повторяется."""
    import health_db
    import hypothesis_factors
    answers, calls, searched = {}, [], []

    def create(**kw):
        name = kw["task"].split(".")[1]
        calls.append((name, kw["messages"][0]["content"]))
        said = answers[name]
        out = said.pop(0) if isinstance(said, list) and len(said) > 1 else said[0] if isinstance(said, list) else said
        return SimpleNamespace(content=[SimpleNamespace(
            type="text", text=out if isinstance(out, str) else json.dumps(out, ensure_ascii=False))])

    def search(query, **kw):
        searched.append(query)
        return [dict(pmid="111", title="Invented study", year=2040, abstract="Invented.")]
    monkeypatch.setattr(gp.hai_core, "get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(gp.hai_core, "get_model", lambda tier: tier)
    monkeypatch.setattr(gp.hai_core, "answer_language", lambda: "")
    monkeypatch.setattr(gp.pubmed_client, "search_pubmed", search)
    monkeypatch.setattr(gp, "get_today", gt.get_today)
    monkeypatch.setattr(gt, "metrics", lambda: ["wake_time", "bed_time", "sleep_total", "steps"])   # не все 40
    monkeypatch.setattr(hypothesis_factors, "evidence", lambda: ["записано: прогулки, 2 раза в неделю"])
    monkeypatch.setattr(health_db, "get_active_protocols", lambda: [])
    import patient_context
    monkeypatch.setattr(patient_context, "build_patient_brief", lambda: "выдуманная карта: непереносимость X")
    answers.update(goal=GOAL, ideas={"ideas": [IDEA]}, trial=TRIAL, safety=SAFE)
    gid = gt.create_goal("хочу спать дольше")
    return SimpleNamespace(answers=answers, calls=calls, searched=searched, goal=gid)


def _accepted(model):
    assert gp.propose_goal(model.goal)
    assert gt.move_goal(model.goal, "accept")
    model.calls.clear()


def _names(model):
    return [name for name, _ in model.calls]


def test_цель_выбрана_по_данным_и_вход_сохранён(model):
    assert gp.propose_goal(model.goal)
    goal = gt.get_goal(model.goal)
    assert (goal["status"], goal["metric"], goal["target"], goal["sign"]) == ("proposed", "sleep_total", 375.0, 1)
    assert "хочу спать дольше" in goal["model_input"] and "D1. " in goal["model_input"]
    assert goal["proposal"]["evidence"] == ["сон за месяц короче обычного"]


def test_время_подъёма_как_цель(model):
    """Подъём в синтетике постоянный — вариации нет, показателя в таблице быть не должно."""
    model.answers["goal"] = dict(GOAL, metric="wake_time", target="07:00")
    with pytest.raises(gp.ProposalRejected, match="показателя нет"):
        gp.propose_goal(model.goal)


@pytest.mark.parametrize("over,why", [
    (dict(metric="mood"), "показателя нет"), (dict(direction="sideways"), "direction"),
    (dict(target=361), "ближе обычных колебаний"), (dict(target=600), "не было ни разу"),
    (dict(target="много"), "нужно число"), (dict(evidence=[]), "evidence"),
    (dict(evidence=[{"id": "D99", "say": "x"}]), "evidence"),
    (dict(evidence=[{"id": "D1", "say": "сон был 987 минут"}]), "чисел"), (dict(why=" "), "пусто")])
def test_негодная_цель_не_доходит_до_человека(model, over, why):
    model.answers["goal"] = dict(GOAL, **over)
    with pytest.raises(gp.ProposalRejected, match=why):
        gp.propose_goal(model.goal)
    assert gt.get_goal(model.goal)["status"] == "new" and gt.unsent() == []
    assert _names(model) == ["goal", "goal"]                       # один повтор, не бесконечность


def test_повтор_называет_причину_и_спасает(model):
    model.answers["goal"] = ["не json", GOAL]
    assert gp.propose_goal(model.goal)
    assert "Прошлый ответ отклонён" in model.calls[1][1]


def test_проба_с_опорой_статьёй_и_проверкой_безопасности(model):
    _accepted(model)
    trial = gt.get_trial(gp.propose_trial(model.goal))
    p = trial["proposal"]
    assert trial["status"] == "proposed" and trial["needs_doctor"] == 0 and p["threshold"] > 0
    assert p["evidence"] == ["Гуляешь 2 раза в неделю"] and p["articles"][0]["pmid"] == "111"
    assert _names(model) == ["ideas", "trial", "safety"]
    assert "непереносимость X" in model.calls[2][1]                 # безопасность судит по всей карте
    assert "PMID 111" in trial["model_input"] and "хочу спать дольше" in trial["model_input"]


@pytest.mark.parametrize("over,why", [
    (dict(nights=5), "nights"), (dict(nights=14.5), "nights"), (dict(nights=400), "не хватает истории"),
    (dict(lag_nights=-1), "lag_nights"), (dict(articles=["999"]), "PMID"), (dict(reversible="да"), "reversible"),
    (dict(evidence=[]), "evidence"), (dict(evidence=[{"id": "E1", "say": "гуляешь 7 раз"}]), "чисел"),
    (dict(back=""), "пусто")])
def test_негодная_проба_не_доходит_до_человека(model, over, why):
    _accepted(model)
    model.answers["trial"] = dict(TRIAL, **over)
    with pytest.raises(gp.ProposalRejected, match=why):
        gp.propose_trial(model.goal)
    assert gt.trials(model.goal) == []


def test_две_перемены_сразу_отбиты(model):
    _accepted(model)
    model.answers["safety"] = dict(SAFE, several_changes=True)
    with pytest.raises(gp.ProposalRejected, match="больше одной"):
        gp.propose_trial(model.goal)


@pytest.mark.parametrize("over,doctor", [
    ({}, False), (dict(involves="supplement"), False), (dict(involves="supplement", risk="unknown"), True),
    (dict(involves="supplement", risk="found"), True), (dict(involves="otc"), True),
    (dict(involves="prescription"), True), (dict(dose_change=True), True), (dict(risk="unknown"), True)])
def test_когда_нужен_врач(model, over, doctor):
    _accepted(model)
    model.answers["safety"] = dict(SAFE, **over)
    assert bool(gt.get_trial(gp.propose_trial(model.goal))["needs_doctor"]) is doctor


def test_проверка_безопасности_не_ответила_пробы_нет(model):
    _accepted(model)
    model.answers["safety"] = dict(SAFE, risk="наверное")
    with pytest.raises(gp.ProposalRejected):
        gp.propose_trial(model.goal)
    assert gt.trials(model.goal) == []


def test_личное_в_pubmed_не_уходит(model, monkeypatch):
    _accepted(model)
    monkeypatch.setattr(gp.pubmed_client, "egress_safe", lambda q: False)
    model.answers["trial"] = dict(TRIAL, articles=[])
    assert gp.propose_trial(model.goal) and model.searched == []


def test_pubmed_молчит_и_карточка_это_знает(model, monkeypatch):
    _accepted(model)

    def down(query, **kw):
        raise OSError("down")
    monkeypatch.setattr(gp.pubmed_client, "search_pubmed", down)
    model.answers["trial"] = dict(TRIAL, articles=[])
    p = gt.get_trial(gp.propose_trial(model.goal))["proposal"]
    assert p["pubmed_answered"] is False and p["articles"] == []


def test_отказ_и_его_причина_видны_следующему_предложению(model):
    _accepted(model)
    gt.decline(gp.propose_trial(model.goal), "вечером занят")
    model.calls.clear()
    gp.propose_trial(model.goal)
    assert "Прогулка вечером — 20 минут шагом: человек отказался. Его слова: вечером занят" in model.calls[0][1]
