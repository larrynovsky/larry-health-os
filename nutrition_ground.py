"""nutrition_ground — общая опора двух авторов текста о питании: конституции и правил консилиума.

Замер 01.01.2027: авторы расходились, потому что каждый видел своё. Конституция — средние за год,
которые подавала как нынешние; правила — значения на день создания; ограничений из памяти, запретов
«не предлагай мне» и остановленных добавок не видел никто. Опора одна: одни факты уходят обоим в
промпт, и ею же код судит готовый текст. Клинический словарь — methodology/nutrition_ground.yaml.

Граница: судья ловит названные в словаре темы, числа из базы и запреты по словам. Противоречие,
пересказанное иначе, он не увидит — «пусто» не доказывает, что текст верен.
"""
# INTENT: generated_food_rules, constitutions — замысел и инварианты в subsystem_intent.yaml.
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

_YAML_PATH = Path(__file__).resolve().parent / "methodology" / "nutrition_ground.yaml"


@lru_cache(maxsize=1)
def _policy() -> dict:
    return yaml.safe_load(_YAML_PATH.read_text(encoding="utf-8"))


def _norm(text: str) -> str:
    return re.sub(r"(?<=\d),(?=\d)", ".", str(text or "").lower().replace("ё", "е"))


def _weight_class(bmi: float | None) -> str | None:
    """Категория веса взрослого по ИМТ; неизвестен ИМТ — неизвестна и категория."""
    if bmi is None:
        return None
    return next(b["id"] for b in _policy()["weight_class"]["bands"] if b["below"] is None or bmi < b["below"])


def _labs(conn) -> dict:
    """{аналит: {last: (дата, значение), past: [прежние], years: {год: среднее}, n: дат}}."""
    series: dict = {}
    for name, day, value in conn.execute(
            "SELECT test_name, substr(date,1,10), value FROM lab_results WHERE value IS NOT NULL "
            "AND date IS NOT NULL AND COALESCE(source,'') NOT LIKE 'instrument:%' "
            "AND COALESCE(unit,'') NOT LIKE 'score%' ORDER BY date, id").fetchall():
        series.setdefault(name, {})[day] = float(value)
    out = {}
    for name, points in series.items():
        days = sorted(points)
        years: dict = {}
        for d in days:
            years.setdefault(d[:4], []).append(points[d])
        out[name] = {"last": (days[-1], points[days[-1]]), "past": [points[d] for d in days[:-1]],
                     "years": {y: sum(v) / len(v) for y, v in years.items() if len(v) > 1},
                     "n": len(days)}
    return out


IMPOSSIBLE_KEY = "nutrition_ground_impossible"


def _impossible_topics(facts: list[dict]) -> list[dict]:
    """Что этому человеку недоступно: темы из данных установки, подтверждённые его памятью.
    Запись: {id, fact — как это сказано в памяти, claim — как звучит совет, say — строка для промпта}.
    Факт погашен в памяти — тема молчит сама."""
    import config_db
    return [t for t in config_db.get_config(IMPOSSIBLE_KEY, [])
            if any(re.search(t["fact"], _norm(f["value"])) for f in facts)]


def _clean_title(title: str) -> str:
    """Имя состояния без хвоста с замерами: число из названия устаревает, как любое другое."""
    return re.sub(r"\s*\([^)]*\d[^)]*\)", "", re.split(r"\s+[—–]\s+|:\s", str(title))[0]).strip()


def _medical(conn) -> dict:
    """Твёрдые факты болезни: открытые состояния, стадия, операции и лечение с датами, что идёт сейчас.
    words — всё, как это названо в базе: чего там нет, то текст назвал по-своему."""
    p = _policy()["medical"]
    problems = conn.execute("SELECT title, status, COALESCE(plain_summary,'') FROM problem_list ORDER BY problem_id").fetchall()
    profile = [str(x[0]) for x in conn.execute("SELECT value_text FROM patient_profile WHERE key = 'medical.diagnosis' "
                                               "AND value_text IS NOT NULL").fetchall()]
    periods = [tuple(x) for x in conn.execute(
        "SELECT type, name, substr(start_date,1,10), substr(end_date,1,10), COALESCE(notes,'') FROM periods "
        "WHERE deleted_at IS NULL ORDER BY start_date, id").fetchall() if x[0] in p["events"]]
    words = _norm(" ".join([*profile, *(x for r in problems for x in (r[0], r[2])), *(f"{e[1]} {e[4]}" for e in periods)]))
    stage = re.search(p["stage"], _norm(" ".join(profile)))
    return {"names": [n for n in (_clean_title(r[0]) for r in problems if r[1] not in p["closed"]) if n],
            "stage": next((g for g in stage.groups() if g), None) if stage else None,
            "events": [e[:4] for e in periods], "words": words,
            "now": sorted({e[0] for e in periods if not e[3]})}


def _weight_trend(conn) -> str | None:
    """Куда идёт вес за год: среднее последних замеров против тех же дней год назад. Мало замеров — None."""
    p = _policy()["weight_trend"]

    def ago(days: int):
        return conn.execute(
            "SELECT AVG(weight), COUNT(*) FROM daily_metrics, (SELECT MAX(date) AS d FROM daily_metrics WHERE weight > 0) "
            "WHERE weight > 0 AND date <= date(d, ?) AND date > date(d, ?)",
            (f"-{days} day", f"-{days + p['window_days']} day")).fetchone()

    now, then = ago(0), ago(p["back_days"])
    if min(now[1], then[1]) < p["min_points"]:
        return None
    change = now[0] / then[0] - 1
    return "stable" if abs(change) < p["min_change"] else "up" if change > 0 else "down"


def gather_ground(conn, constraints: set, micro: set, bmi: float | None = None) -> dict:
    """Опора тенанта из его базы. constraints, micro и bmi — из food_profile.medical_frame.
    Сбой чтения не глотается: без опоры автор снова писал бы вслепую."""
    import memory_facts_db
    facts = [f for f in memory_facts_db.get_facts() if f["mem_class"] in ("fact", "state", "preference")]
    weight = conn.execute("SELECT date, weight FROM daily_metrics WHERE weight > 0 "
                          "ORDER BY date DESC LIMIT 1").fetchone()
    taking = {r[0] for r in conn.execute("SELECT name FROM medications WHERE modality='supplement' "
                                         "AND status='active'").fetchall()}
    stopped = {r[0] for r in conn.execute("SELECT name FROM medications WHERE modality='supplement' "
                                          "AND status='discontinued'").fetchall()} - taking
    return {"constraints": set(constraints), "micro": set(micro), "impossible": _impossible_topics(facts),
            "bans": sorted(f["value"] for f in facts if (f.get("key") or "").startswith("no_suggest:")),
            "stopped": sorted(stopped), "labs": _labs(conn),
            "weight": (weight[0], float(weight[1])) if weight else None, "weight_class": _weight_class(bmi),
            "weight_trend": _weight_trend(conn), "medical": _medical(conn)}


def for_tenant(conn=None) -> dict:
    """Опора с рамкой тенанта — для промптов и для окон чтения."""
    import food_profile
    import health_db
    conn = conn if conn is not None else health_db.get_conn()
    frame = food_profile.medical_frame(conn)
    return gather_ground(conn, frame["constraints"], frame["micro"], frame.get("bmi"))


def input_key(ground: dict) -> dict:
    """Вводная отпечатка пересборки: решения, запреты, болезнь, категория и ход веса, БЕЗ значений анализов — новый забор не
    повод переписывать документ с горизонтом в год."""
    return {"impossible": sorted(t["id"] for t in ground["impossible"]),
            "medical": {k: ground["medical"][k] for k in ("names", "stage", "events")},
            **{k: ground[k] for k in ("bans", "stopped", "weight_class", "weight_trend")}}


def _no_numbers(ground: dict) -> list[dict]:
    have = ground["constraints"] | ground["micro"]
    return [t for t in _policy()["no_source_number"] if t["when"] in have]


def _medical_lines(ground: dict) -> list[str]:
    p, med = _policy()["medical"], ground.get("medical")
    lines = []
    if med and med["names"]:
        lines.append(f"- Открытые диагнозы и состояния: {'; '.join(med['names'])}"
                     + (f". Стадия {med['stage'].upper()}" if med["stage"] else "")
                     + ". Называй их только так: другой вид опухоли, орган или стадию не пиши.")
    if med and med["events"]:
        lines.append("- Операции, лечение и ход болезни (других не было, даты только эти): " + "; ".join(
            f"{name} {a[:7]}" + ("" if b and b[:7] == a[:7] else f" – {b[:7] if b else 'идёт сейчас'}")
            for _, name, a, b in med["events"]) + ".")
        lines += [f"- {p['now_say'][k]}" for k in med["now"] if k in p["now_say"]]
        if not set(med["now"]) & set(p["treatment"]):
            lines.append("- Активного лечения сейчас нет.")
    if trend := ground.get("weight_trend"):
        lines.append(f"- {_policy()['weight_trend']['say'][trend]}")
    return lines


def prompt_block(ground: dict, *, long_horizon: bool, whole_diet: bool = True) -> str:
    """Факты и ограничения для промпта. long_horizon — конституция: свежих значений не даём,
    только что измерялось; правилам консилиума — последнее значение с датой.
    whole_diet — текст описывает питание целиком, а не другую тему (сон, стресс…)."""
    p = _policy()
    lines = [f"- {t['say']}" for t in ground["impossible"]]
    lines += [f"- {t['say']}" for t in _no_numbers(ground)]
    lines += [f"- {t['say']}" for t in p["product"] if t["when"] in ground["constraints"]]
    lines += [f"- НЕ ПРЕДЛАГАТЬ (решение человека): {b}" for b in ground["bans"]]
    if ground["stopped"]:
        lines.append(f"- Приём остановлен: {', '.join(ground['stopped'])}. Возобновлять или нет, решает врач; "
                     "не пиши так, будто приём идёт или его надо начать.")
    if band := _band(ground):
        lines.append(f"- Категория веса по ИМТ (ВОЗ): {band['name']}. Другой категорией вес не называй; "
                     "снижение или набор описывай как снижение или набор.")
    lines += _medical_lines(ground)
    labs = {k: v for k, v in ground["labs"].items() if k in p["analytes"]}
    if long_horizon:
        lines.append("- Измерялось (не пиши «не измерялось»): "
                     + (", ".join(f"{k} — дат {v['n']}" for k, v in sorted(labs.items())) or "ничего из списка"))
        lines.append("- Ряды ниже — СРЕДНИЕ ЗА ГОД. Число из них называй только со словами «в среднем за <год>», "
                     "никогда как нынешнее. Вес тела числом — так же; границу веса числом не назначай.")
        if whole_diet:
            lines.append("- Базовые рекомендации обязаны сказать про алкоголь: по минимуму.")
    else:
        lines += [f"- {k}: последнее {v['last'][1]:g} от {v['last'][0]}, всего дат {v['n']}"
                  for k, v in sorted(labs.items())]
        if ground["weight"]:
            lines.append(f"- Вес: последний замер {ground['weight'][1]:g} кг от {ground['weight'][0]}")
        lines.append("- Правило живёт дольше анализа: значений анализов и веса в label, mechanism и why НЕ пиши.")
    return "## Факты и ограничения из базы (текст им не противоречит; проверяет код)\n" + "\n".join(lines)


def _numbers(sentence: str) -> list[tuple[str, float]]:
    """Числа, похожие на измеренное значение: не порог («ниже 30»), не срок, не доза."""
    p = _policy()["number"]
    out = []
    for m in re.finditer(r"(?<![\w.])\d+(?:\.\d+)?(?![\d.]*\d)", sentence):
        if re.search(rf"(?:{p['threshold_before']})\s*~?$", sentence[:m.start()]) \
                or re.match(rf"\s*(?:{p['not_a_value_after']})", sentence[m.end():]):
            continue
        out.append((m.group(0), float(m.group(0))))
    return out


def _same(raw: str, shown: float, value: float) -> bool:
    return round(value, len(raw.partition(".")[2])) == shown


def _lab_problems(s: str, ground: dict) -> list[str]:
    import lab_canon
    p = _policy()
    out = []
    dated = re.search(p["number"]["dated"], s)
    nums = None
    for name in sorted(lab_canon.analytes_mentioned(s) & set(ground["labs"])):
        lab = ground["labs"][name]
        if re.search(p["never_measured"], s) or (lab["n"] > 1 and re.search(p["never_repeated"], s)):
            out.append(f"{name}: сказано, что не измерялось или не повторялось, а в базе дат {lab['n']}")
        nums = _numbers(s) if nums is None else nums
        if dated or any(_same(r, x, lab["last"][1]) for r, x in nums):
            continue
        for raw, x in nums:
            if any(_same(raw, x, v) for v in lab["past"] + list(lab["years"].values())):
                out.append(f"{name}: {raw} подано без даты, а последнее значение в базе другое")
                break
    return out


def _weight_problem(s: str, ground: dict) -> str | None:
    p = _policy()["weight"]
    if not ground["weight"] or not re.search(p["word"], s):
        return None
    last = ground["weight"][1]
    values = [float(m) for m in re.findall(r"(\d{2,3}(?:\.\d+)?)\s*кг\b", s) if float(m) >= p["min_kg"]]
    if any(v > last for v in values) and re.search(p["bound"], s):
        return "вес: граница выше последнего замера подана как ещё не пройденная"
    if values and not re.search(_policy()["number"]["dated"], s) \
            and not any(abs(v - last) < 0.05 for v in values):
        return "вес: число не последнее и без «в среднем»"
    return None


def _band(ground: dict) -> dict | None:
    return next((b for b in _policy()["weight_class"]["bands"] if b["id"] == ground.get("weight_class")), None)


def _not_claimed(s: str, m: re.Match, also: str = "") -> bool:
    """Перед словом стоит риск, отрицание или условие: это не утверждение о человеке сегодня."""
    return bool(re.search(rf"(?<![а-я])(?:{_policy()['weight_class']['not_now']}{also})(?![а-я])[^,;:]{{0,40}}$", s[:m.start()]))


def _trend_problem(s: str, ground: dict) -> str | None:
    p, real = _policy()["weight_trend"], ground.get("weight_trend")
    if not real or re.search(_policy()["number"]["dated"], s):
        return None
    for other, claim in p["claim"].items():
        if other != real and any(not _not_claimed(s, m, p["not_now"]) for m in re.finditer(claim, s)):
            return f"вес: сказано не то направление, а по замерам — {p['say'][real]}"
    return None


def _medical_problems(s: str, ground: dict) -> list[str]:
    """Болезнь, операция, стадия, даты и статус против того, как это записано в базе."""
    med, p = ground.get("medical"), _policy()["medical"]
    if not med or re.search(p["not_about_me"], s):
        return []
    out = [f"в базе нет такого названия болезни или операции: «{m.group(0)}»" for m in re.finditer(p["named"], s)
           if m.group("stem") not in med["words"] and not _not_claimed(s, m)]
    if med["stage"]:
        out += [f"стадия в базе — {med['stage'].upper()}" for m in re.finditer(p["stage"], s)
                if next(g for g in m.groups() if g) != med["stage"]]
    for kind, word in p["events"].items():
        spans = [(a[:4], (b or "9999")[:4]) for k, _, a, b in med["events"] if k in p["same_as"].get(kind, [kind])]
        out += [f"{kind}: год {m.group('year')} не сходится с датами в базе"
                for m in re.finditer(rf"(?:{word})[\s(]+(?:(?:{p['date_words']})\s+){{0,3}}(?P<year>20\d\d)", s)
                if spans and not any(a <= m.group("year") <= b for a, b in spans) and not _not_claimed(s, m)]
    if med["events"] and not set(med["now"]) & set(p["treatment"]):
        out += [f"лечение сейчас не идёт, а сказано «{m.group(0)}»" for m in re.finditer(p["treated_now"], s)
                if not _not_claimed(s, m)]
    if med["events"] and "remission" not in med["now"]:
        out += ["ремиссии в базе нет" for m in re.finditer(p["in_remission"], s) if not _not_claimed(s, m)]
    return out


def _class_problem(s: str, ground: dict) -> str | None:
    """Слова о категории веса против категории, посчитанной по ИМТ."""
    p, band = _policy()["weight_class"], _band(ground)
    for other in p["bands"] if band else ():
        if other is band or other["id"] in band.get("also", ()):
            continue
        for m in re.finditer(other["claim"], s):
            if not _not_claimed(s, m) \
                    and not re.match(r"\s*(?:тела\s+)?(?:нет|не)(?![а-я])", s[m.end():]):
                return f"вес: назван «{m.group(0)}», а категория по ИМТ — {band['name']}"
    return None


def _ban_hit(ban: str, s: str) -> bool:
    words = [w for w in re.findall(r"[а-яa-z]+", _norm(ban)) if not re.fullmatch(_policy()["ban_filler"], w)]
    stems = [w if len(w) <= 3 else w[:max(3, len(w) - 2)] for w in words]
    tail = r"(?:[аеиоуыэюя][а-я]{0,2})?(?![а-яa-z])"
    return bool(stems) and all(
        re.search(rf"(?<![а-яa-z]){st}" + (tail if len(st) <= 3 and len(w) <= 3 else ""), s)
        for st, w in zip(stems, words)) and not re.search(_policy()["negation"], s)


def contradictions(text: str, ground: dict, *, whole_diet: bool = False) -> list[str]:
    """Чем текст противоречит опоре (пусто — противоречий из словаря нет). Каждая строка —
    «тема: причина — «место»»: без места модель не знает, что исправлять (проба 01.01.2027).
    whole_diet — текст описывает питание целиком и обязан сказать об алкоголе."""
    p = _policy()
    out: dict = {}

    def add(reasons: list[str], where: str) -> None:
        for r in reasons:
            out.setdefault(r, f"{r} — «{where.strip()[:160]}»")

    for line in _norm(text).splitlines():
        for s in re.split(r"(?<=[.!?;])(?<! г\.)\s+", line):
            add([f"{t['id']}: невыполнимо, а текст советует" for t in ground["impossible"]
                 if re.search(t["claim"], s)
                 and not re.search(p["negation"], s)], s)
            add([f"{t['id']}: число без источника" for t in _no_numbers(ground)
                 if all(re.search(rx, s) for rx in t["claim"])], s)
            add([f"{t['id']}: совет против рамки" for t in p["product"]
                 if t["when"] in ground["constraints"] and re.search(t["claim"], s)
                 and not re.search(t["ok"], s)], s)
            add([f"запрет человека: {b}" for b in ground["bans"] if _ban_hit(b, s)], s)
            add(_lab_problems(s, ground), s)
            add([w for w in (_weight_problem(s, ground), _class_problem(s, ground),
                            _trend_problem(s, ground)) if w], s)
            add(_medical_problems(s, ground), s)
            add([f"{name}: приём остановлен, а текст велит принимать" for name in ground["stopped"]
                 if _told_to_take(name, s) and not re.search(p["intake_ok"], line)], s)
    if whole_diet and not re.search(p["must_mention"]["alcohol"], _norm(text)):
        out["alcohol"] = "alcohol: рамка ограничивает, а в тексте темы нет"
    return list(out.values())


def _told_to_take(name: str, s: str) -> bool:
    p = _policy()
    stem = next((t["text"] for t in p["supplement"] if re.search(t["name"], _norm(name))), None)
    return bool(stem and re.search(stem, s) and re.search(p["intake"], s))


def rule_contradictions(payload: dict, ground: dict) -> list[str]:
    """То же для правила консилиума: судятся слова, которые увидит человек или облако."""
    p = payload or {}
    return contradictions("\n".join(str(x or "") for x in (
        (p.get("condition") or {}).get("label"), (p.get("fault") or {}).get("mechanism"),
        (p.get("evidence") or {}).get("why"))), ground)
