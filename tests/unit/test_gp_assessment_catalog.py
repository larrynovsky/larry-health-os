"""GP знает каталог опросников (решение владельца 06.12, вариант А; задачи #313, #347, #369).

Что краснеет, если вернуть старое:
- секции каталога нет в контексте GP → test_catalog_reaches_gp_context;
- правило велит форму, которую маршрутизатор не узнаёт → test_rule_form_routes_to_assessment;
- маршрутизатор начал ловить пересказ вместо имени → test_paraphrase_stays_text (контр);
- сломанный каталог роняет отчёт GP → test_broken_catalog_does_not_break_context.
Данные выдуманы.
"""
from __future__ import annotations

from datetime import date

import pytest

pytestmark = pytest.mark.unit

WBQ = {"id": "wbq", "title_ru": "Самочувствие (WBQ)"}
EBQ = {"id": "ebq", "title_ru": "Энергия (EBQ)"}


@pytest.fixture
def catalogue(monkeypatch):
    import assessment_scheduler
    monkeypatch.setattr(assessment_scheduler, "load_instruments",
                        lambda tenant_dir=None, *, applicable_only=False: [WBQ, EBQ])


def test_catalog_reaches_gp_context(db, catalogue):
    import gp_context
    ctx = gp_context.build_gp_context(date(2040, 3, 20), 7)
    assert "- Самочувствие (WBQ)" in ctx and "- Энергия (EBQ)" in ctx


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_rule_form_routes_to_assessment(catalogue, lang):
    """Задача, написанная ровно по правилу из секции, становится опросником."""
    import i18n
    import task_agent
    rule = i18n.t("gp_context.assessments.rule", lang=lang)
    form = rule[rule.index("«") + 1:rule.index("»")]
    task = form.replace(form[form.index("<"):form.index(">") + 1], WBQ["title_ru"])
    assert task_agent._assessment_requested(task, [WBQ, EBQ]) is WBQ


@pytest.mark.parametrize("text", [
    "Заполнить анкету о самочувствии",       # пересказ своими словами, как писал GP: мимо бота
    "Отслеживать самочувствие, сообщить при ухудшении",
])
def test_paraphrase_stays_text(text):
    import task_agent
    assert task_agent._assessment_requested(text, [WBQ, EBQ]) is None


def test_broken_catalog_does_not_break_context(monkeypatch):
    import assessment_scheduler
    import gp_context

    def boom(tenant_dir=None, *, applicable_only=False):
        raise ValueError("Invalid instrument: x.json")
    monkeypatch.setattr(assessment_scheduler, "load_instruments", boom)
    assert gp_context._build_assessment_catalog_block() == []
