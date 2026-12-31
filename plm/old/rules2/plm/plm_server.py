# -*- coding: utf-8 -*-
"""MCP-сервер багатоагентної PLM-системи.

    python plm_server.py --role medium|iv|am|rk|ore|solo

Кожна роль бачить лише свої інструменти, а роль задана під час запуску сервера, тому агент не
може діяти від імені іншого. medium - «нервова система» (головна сесія): запускає названих
агентів, але нічого не вирішує. solo - один агент з інструментами всіх пар, для порівняння.
"""
import argparse
import functools
import inspect
import json
import sys
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

import env as E  # noqa: E402
import server as threadmas  # noqa: E402  геометрія і МСЕ
from env import CLASSES, NAMES, OPPOSITE, PAIRS, SOLO, Env, Refusal, error, open_needs, results  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("--role", choices=["medium", *PAIRS, SOLO], required=True)
ROLE = parser.parse_args().role
mcp = MCPServer(f"plm-{ROLE}")

# за абеткою, щоб порядок переліку не підказував агентам порядок життєвого циклу
Agent = Literal["am", "iv", "ore", "rk"]
Cls = Literal["А", "В", "І", "К", "М", "О", "Р", "Ре"]
Text = Annotated[str, Field(description=f"Суть, до {E.TEXT_MAX} символів")]
Parents = Annotated[list[str], Field(description="id результатів, на які ви спираєтесь, напр. [\"В3\",\"А7\"]")]
Closes = Annotated[list[int], Field(description="Номери ваших відкритих потреб, які цим виконано")]
Choices = Annotated[list[str], Field(description="Точні назви чинників із каталогу")]
Dims = Annotated[dict[str, float], Field(description="Лише змінені розміри, мм, напр. {\"r_n\": 0.36}. "
                                                     "Радіальні розміри - радіуси, lm - половина муфти")]


def tool(*roles, solo=True, name=None):
    """Реєструє інструмент для вказаних ролей; відмову середовища повертає агентові як помилку.

    Одинак отримує інструменти всіх пар, крім позначених solo=False."""
    def deco(f):
        if ROLE in roles or (ROLE == SOLO and solo and "medium" not in roles):
            if inspect.iscoroutinefunction(f):
                @functools.wraps(f)
                async def g(*a, **k):
                    try:
                        return await f(*a, **k)
                    except Refusal as e:
                        raise ToolError(str(e))
            else:
                @functools.wraps(f)
                def g(*a, **k):
                    try:
                        return f(*a, **k)
                    except Refusal as e:
                        raise ToolError(str(e))
            mcp.tool(name=name)(g)
        return f
    return deco


def dump(x):
    return json.dumps(x, ensure_ascii=False)


# ---------------------------------------------------------------- середовище-носій
@tool("medium")
async def start_run(
    turns: Annotated[int, Field(ge=1, le=20, description="Скільки витків спіралі пройти")] = 1,
    max_steps: Annotated[int, Field(ge=1, le=200, description="Межа запусків агентів")] = 16,
    mode: Annotated[Literal["rotating", "fixed", "solo"], Field(
        description="Змінний керівник, постійний керівник або один агент без команди")] = "rotating",
    coded: Annotated[bool, Field(description="Знеособлені назви чинників (перевірка взаємодії без знань моделі)")] = False,
    seed: Annotated[int, Field(description="Поділ бази на відкриту і закриту частини")] = 1,
) -> str:
    """Починає новий запуск системи. Попередні запуски зберігаються."""
    g = await threadmas.build_geometry()
    stress = (await threadmas.compute_stress(g.model_id)).max_seqv_mpa
    env = Env.create(mode=mode, turns=turns, max_steps=max_steps, coded=coded, seed=seed, nominal_stress=stress)
    return f"Запуск {env.dir.name} створено. Номінальне напруження {stress} МПа. Далі next_agents."


@tool("medium")
def next_agents() -> str:
    """Кого запустити зараз: список агентів (можна паралельно) або причина зупинки."""
    return dump(Env().next_agents())


@tool("medium")
def extend_run(turns: Annotated[int, Field(ge=0, le=20)] = 1, steps: Annotated[int, Field(ge=0, le=200)] = 16) -> str:
    """Додає до поточного запуску витки і кроки, щоб продовжити спіраль."""
    env = Env()
    with env.tx() as db:
        env._set(db, turns=max(env.meta["turns"], env.meta["turn"] - 1) + turns, max_steps=env.meta["max_steps"] + steps)
        return dump({k: env.meta[k] for k in ("turn", "turns", "max_steps")})


@tool("medium")
def status() -> str:
    """Стан запуску: виток, керівники, версії. Для користувача, не для агентів."""
    env = Env()
    with env.tx() as db:
        lines = [f"Запуск {env.dir.name}, режим {env.meta['mode']}, виток {env.meta['turn']} з {env.meta['turns']}"]
        for r in db.execute("SELECT a.*, e.why AS ew FROM activations a LEFT JOIN elections e ON e.step=a.step ORDER BY a.step"):
            lines.append(f"{r['step']}. {NAMES[r['agent']]} {'керівник' if r['lead'] else 'виконавець'} ({r['why']})"
                         f"{': ' + (r['reason'] or '') if r['done'] else ' - працює'}")
        lines += versions_table(env, db)
        return "\n".join(lines)


@tool("medium")
def compare_runs() -> str:
    """Порівняння всіх запусків: режим, витрачений бюджет, якість за витками."""
    import report
    return report.compare()


@tool("medium")
def make_report() -> str:
    """Створює report.html поточного запуску і повертає шлях до нього."""
    import report
    return str(report.build(Env()))


# ---------------------------------------------------------------- спільне для агентів
def goal_text(env):
    """Мета, однакова для всіх пар і для одинака."""
    drop = round(E.W_S * 50 * 10 / env.meta["stress0"], 1)
    return (f"Спільна мета: якнайвища Q випробуваної версії. Q = {E.W_E}·E + {E.W_S}·S. "
            "E - середнє за показниками (підвищено 100, без відмови 50, відмова 0) з вагами: "
            + ", ".join(f"{o['name']} {o['weight']}" for o in env.world.outcomes)
            + f". S = 100·(1 − 0,5·σ/σ₀): мінус 10 МПа додає до Q лише {drop}.")


def turn_text(env, db):
    """Стан витка команди: експлуатації, розвідка, застій."""
    done, ideas = env.trials(db), env.ideas(db)
    out = [f"Експлуатацій у витку: {len(done)} з {E.TRIALS} ({', '.join(done) or 'ще не було'}). "
           + ("Розвідка вже була." if env.probed(db) else
              "Розвідки ще не було: одна з двох експлуатацій має перевірити нову ідею.")]
    if env.stagnant(db):
        out.append(f"ЗАСТІЙ: за попередній виток найкраща Q змінилась на {env.growth(db)}, це в межах розкиду партій. Дрібні "
                   "зміни найкращої версії вже не допомагають: потрібна інша основа.")
    if ideas:
        out.append("Ще не перевірені ідеї, у дужках кількість чинників, яких не було в жодній версії (розвідка - найбільша): "
                   + ", ".join(f"{i} ({len(new)})" for i, _, new in ideas[:8]))
    if not ideas or len(ideas[0][2]) < E.PROBE_MIN:
        out.append(f"Для розвідки потрібна нова ідея (клас І) щонайменше з {E.PROBE_MIN} чинниками, яких ще не було.")
    return out


def forecasts_text(env, db):
    """Журнал прогнозів: найкращі за цей виток і те, як прогнози справдились."""
    rows, tested = env.forecasts(db), results(db)
    now = sorted((r for r in rows if r[0] == env.meta["turn"]), key=lambda r: -r[3])[:6]
    out = [f"  E={e}: {'; '.join(map(env.world.show, c))}; розміри {d or 'номінальні'}" for _, c, d, e in now]
    known = {(json.dumps(c), json.dumps(d)): e for _, c, d, e in rows}
    fact = [f"{v['version']} {known[k]} -> {tested[v['version']]['e']}" for v in env.versions(db)
            if v["version"] in tested and (k := (json.dumps(v["choices"]), json.dumps(v["dims"]))) in known]
    if fact:
        out.append("  Прогноз E -> справжня E: " + ", ".join(fact))
    return ["Прогнози цього витка (закритих чинників не бачать, близькі варіанти розрізняють погано):", *out] if out else []


def versions_table(env, db):
    out = [f"Версії (E - експлуатація, S - напруження, Q - разом; похибка Q однієї партії ±{E.Q_ERR}, тож різниця Q до "
           f"{E.GROWTH} нічого не доводить):"]
    done = results(db)
    for r in db.execute("SELECT id,data FROM artifacts WHERE cls='Р' ORDER BY n"):
        d = json.loads(r["data"])
        h = done.get(d["version"])
        res = f"E={h['e']} S={h['s']} Q={h['q']}" + (f" (партій {h['n']})" if h["n"] > 1 else "") if h else "ще не експлуатувалась"
        probe = f", розвідка {d['probe']}" if d.get("probe") and env.meta["mode"] != SOLO else ""
        out.append(f"  {d['version']} ({r['id']}{probe}): {res}, {d['stress']} МПа")
    return out


def design_text(env, d, specimens=E.SPECIMENS):
    parts = []
    n = specimens * d.get("batches", 1)
    if "choices" in d:
        parts.append("чинники: " + ("; ".join(env.world.show(c) for c in d["choices"]) or "немає"))
        parts.append(f"розміри: {d['dims'] or 'номінальні'}")
    if "stress" in d:
        parts.append(f"напруження {d['stress']} МПа")
    if "table" in d:
        parts.append("показники, % (± похибка; дві версії різняться, якщо різниця більша за 1,4 похибки): "
                     + "; ".join(f"{k}: відмов {v['відмов_%']}±{error(v['відмов_%'], n)}, підвищено {v['підвищено_%']}"
                                 for k, v in d["table"].items()))
        parts.append("ознаки у зразках, %: " + "; ".join(f"{k} {v}" for k, v in d["signs"].items()))
    return "\n   ".join(parts)


def full(env, r):
    d = design_text(env, json.loads(r["data"]))
    parents = ", ".join(json.loads(r["parents"]))
    return (f"[{r['id']}] {CLASSES[r['cls']]}, крок {r['step']}: {r['title']}{' <- ' + parents if parents else ''}\n   "
            f"{r['text']}" + (f"\n   {d}" if d else ""))


@tool(*PAIRS)
def look() -> str:
    """Стан середовища для вас: мандат, потреби, нові результати, версії. Викличте першим."""
    env = Env()
    with env.tx() as db:
        act = env._active(db, ROLE)
        lead = bool(act["lead"])
        out = [f"Виток {env.meta['turn']}, крок {act['step']} з {env.meta['max_steps']}. "
               f"Ви - {NAMES[ROLE]}, {'КЕРІВНИК' if lead else 'виконавець'} ({act['why']})."]
        out.append(goal_text(env))
        if ROLE != SOLO:
            out += turn_text(env, db)
        mine = open_needs(db, ROLE)
        if ROLE == "iv" and not any(n["author"] == "world" for n in mine):  # завдання завжди перед очима В
            out.append(env.world.sc["brief"])
        out.append("Ваші відкриті потреби:" if mine else "Відкритих потреб до вас немає.")
        out += [f"  {n['n']} [{n['cls']}, терміновість {n['urgency']}, від {NAMES.get(n['author'], 'замовника')}] {n['text']}"
                for n in mine]
        if lead:
            other = [n for a in PAIRS if a != ROLE and ROLE != SOLO for n in open_needs(db, a)]
            out += ["Потреби до інших:" if other else "Потреб до інших немає."] if ROLE != SOLO else []
            out += [f"  {n['n']} [{n['cls']}, {n['urgency']}] {n['text'][:160]}" for n in other]
            if env.meta["mode"] == "rotating":
                out.append("Напруга (право керувати): " + ", ".join(f"{NAMES[a]} ({a}) {v}" for a, v in sorted(env.drives(db).items())))
        seen = {r["id"] for r in db.execute("SELECT id FROM seen WHERE agent=?", (ROLE,))}
        old, new = [], []
        for r in db.execute("SELECT * FROM artifacts ORDER BY n"):
            if r["id"] in seen or (r["author"] == ROLE and ROLE != SOLO):
                old.append(f"{r['id']} {r['title']}")
            elif r["author"] == OPPOSITE.get(ROLE):  # антипослідовність: лише заголовок
                new.append(f"[{r['id']}] {CLASSES[r['cls']]}: {r['title']} (протилежна пара; повний текст - read)")
            else:
                new.append(full(env, r))
            db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)", (ROLE, r["id"]))
        out += ["Нові результати:" if new else "Нових результатів немає.", *new]
        if old:
            out.append("Раніше: " + " | ".join(old[-25:]))
        out += versions_table(env, db) + forecasts_text(env, db)
        cand = db.execute("SELECT * FROM facts WHERE status='кандидат'").fetchall()
        if cand:
            out.append("Факти-кандидати (потребують незалежної перевірки А–М або Р–К):")
            out += [f"  Ф{f['n']} {env.world.show(f['cause'])} -> {env.world.show(f['effect'])} (з {f['evidence']})" for f in cand]
        out.append(f"Залишилось розрахунків МСЕ у витку: {env.calc_left(db)}")
        return "\n".join(out)


@tool(*PAIRS)
def read(ids: Annotated[list[str], Field(max_length=8)]) -> str:
    """Повний текст результатів за id."""
    env = Env()
    with env.tx() as db:
        rows = [db.execute("SELECT * FROM artifacts WHERE id=?", (i,)).fetchone() for i in ids]
        return "\n".join(full(env, r) if r else f"немає {i}" for i, r in zip(ids, rows))


@tool(*PAIRS)
def need(
    cls: Annotated[Cls, Field(description="Клас, від якого потрібен результат")],
    text: Annotated[str, Field(description="Що саме потрібно і навіщо, до 500 символів")],
    urgency: Annotated[int, Field(ge=1, le=3)] = 2,
) -> str:
    """Залишає в середовищі потребу для класу. Вона підвищує напругу цієї пари."""
    return f"Потребу {Env().need(ROLE, cls, text, urgency)} записано"


@tool(SOLO, name="finish")
def finish_solo(reason: Annotated[str, Field(description="Одне речення: що зроблено і що далі")]) -> str:
    """Завершує ваш крок. Обов'язковий останній виклик. Якщо виток не замкнено, ви отримаєте ще крок."""
    Env().finish(ROLE, reason)
    return "Крок завершено. Більше нічого не робіть, поверніть одне речення підсумку."


@tool(*PAIRS, solo=False)
def finish(
    reason: Annotated[str, Field(description="Одне речення: що зроблено і чому таке рішення про керівництво")],
    wake: Annotated[list[Agent], Field(description="Лише керівник: кого розбудити зараз як виконавців")] = [],
    successor: Annotated[Agent | None, Field(description="Лише керівник: хто керує далі (можна себе)")] = None,
    claim: Annotated[bool, Field(description="Виконавець: претендую на керівництво")] = False,
) -> str:
    """Завершує ваш крок. Обов'язковий останній виклик."""
    Env().finish(ROLE, reason, wake, successor, claim)
    return "Крок завершено. Більше нічого не робіть, поверніть одне речення підсумку."


@tool(*PAIRS)
def kb_facts(
    words: Annotated[list[str], Field(description="Частини назв; факт підходить, якщо містить хоч одну")],
    side: Annotated[Literal["cause", "effect", "any"], Field(description="Де шукати")] = "any",
) -> str:
    """Факти відкритої бази знань: причина -> наслідок."""
    env = Env()
    env_facts = []
    with env.tx() as db:
        env._active(db, ROLE)
        for f in db.execute("SELECT * FROM facts ORDER BY cause"):
            c, e = env.world.show(f["cause"]), env.world.show(f["effect"])
            hay = {"cause": c, "effect": e, "any": c + " " + e}[side].lower()
            if any(w.lower() in hay for w in words):
                env_facts.append(f"Ф{f['n']} {c} -> {e}" + ("" if f["status"] == "стверджено" else f" [{f['status']}]"))
    more = len(env_facts) - 60
    return "\n".join(env_facts[:60]) + (f"\n... ще {more}, уточніть запит" if more > 0 else "") or "Нічого не знайдено"


# ---------------------------------------------------------------- І–В
@tool("iv", "rk")
def catalogue() -> str:
    """Чинники, які можна вибрати, взаємні обмеження і допустимі розміри."""
    w = Env().world
    return "\n".join([
        f"Не більше {w.sc['max_choices']} чинників. Лише один із кожної групи: "
        + "; ".join("/".join(w.show(p) if w.coded else p for p in g) for g in (w.sc["exclusive"] if not w.coded else [])),
        *map(w.show, w.catalogue()), "Розміри, мм [номінал, межа допуску]: " + dump(w.sc["dims"])])


@tool("iv")
def requirement(title: str, text: Text, parents: Parents = [], closes: Closes = []) -> str:
    """Клас В: записує вимогу з вимірюваним критерієм."""
    return Env().put(ROLE, "В", title, text, None, parents, closes)


@tool("iv")
def idea(title: str, text: Text, choices: Choices, dims: Dims = {}, parents: Parents = [], closes: Closes = []) -> str:
    """Клас І: записує ідею - набір чинників і розмірів із поясненням задуму."""
    env = Env()
    choices, dims = env.parse(choices, dims)
    return env.put(ROLE, "І", title, text, dict(choices=choices, dims=dims), parents, closes)


# ---------------------------------------------------------------- А–М
@tool("am")
async def calculate(dims: Dims, hypothesis: Annotated[str, Field(description="Що очікуєте побачити", max_length=300)],
                    parents: Parents = [], closes: Closes = []) -> str:
    """Клас А: МСЕ-розрахунок напружень у ніпелі, близько 30 с. Результат записується сам."""
    env = Env()
    dims = env.check_dims(dims)
    with env.tx() as db:
        env._active(db, ROLE)
        if env.stress_of(db, dims) is not None:
            raise Refusal(f"Для {dims or 'номінальних розмірів'} уже відомо: {env.stress_of(db, dims)} МПа")
        if env.calc_left(db) <= 0:
            raise Refusal("Ліміт розрахунків у цьому витку вичерпано")
    g = await threadmas.build_geometry(**dims)
    s = await threadmas.compute_stress(g.model_id)
    data = dict(dims=dims, stress=s.max_seqv_mpa, root=s.root_seqv_mpa, groove=s.groove_seqv_mpa, model_id=g.model_id)
    i = env.put(ROLE, "А", f"МСЕ {dims}: {s.max_seqv_mpa} МПа", f"Гіпотеза: {hypothesis}", data, parents, closes)
    return f"{i}: западини {s.root_seqv_mpa} МПа, канавка {s.groove_seqv_mpa} МПа (номінал {env.meta['stress0']} МПа)"


@tool("am")
def infer(choices: Choices, dims: Dims = {}) -> str:
    """Формальний вивід за відкритою базою: усі наслідки рішення, якщо кожен зв'язок спрацює."""
    env = Env()
    choices, dims = env.parse(choices, dims)
    facts, given = env.facts(), env.given(choices, dims)
    active = env.world.infer(given, facts)
    was = env.world.infer([], facts)
    s = env.world._score(active)
    return "\n".join(["Показники: " + "; ".join(f"{k}: {'погано' if v == 0 else 'добре' if v == 1 else 'нейтрально'}"
                                                for k, v in s.items()),
                      "З'явилось: " + ("; ".join(map(env.world.show, sorted(active - was))) or "нічого"),
                      "Зникло: " + ("; ".join(map(env.world.show, sorted(was - active))) or "нічого")])


@tool("am")
def analysis(title: str, text: Text, parents: Parents = [], closes: Closes = []) -> str:
    """Клас А: записує висновок аналізу (вивід, порівняння, перевірка факту)."""
    return Env().put(ROLE, "А", title, text, None, parents, closes)


@tool("am")
def motive(title: str, text: Text, parents: Parents = [], closes: Closes = []) -> str:
    """Клас М: записує мотив - обґрунтовану ціль або вибір між альтернативами."""
    return Env().put(ROLE, "М", title, text, None, parents, closes)


# ---------------------------------------------------------------- Р–К
@tool("rk")
def forecast(choices: Choices, dims: Dims = {}) -> str:
    """Імовірнісний прогноз надійності за відкритою базою (Монте-Карло). Закритих чинників не враховує.
    Записується в журнал, який бачать усі."""
    env = Env()
    e, table, signs = env.forecast(ROLE, choices, dims)
    return f"Прогноз E={e}\n" + design_text(env, dict(table=table, signs=signs), E.FORECAST_SPECIMENS)


@tool("rk")
def decide(title: str, text: Text, choices: Choices, dims: Dims = {}, parents: Parents = [], closes: Closes = []) -> str:
    """Клас Р: фіксує нову версію виробу. Розміри мають бути вже пораховані класом А."""
    env = Env()
    i, d = env.decide(ROLE, title, text, choices, dims, parents, closes)
    if ROLE == SOLO:
        probe = ""
    elif d["probe"]:
        probe = f". Це розвідка ідеї {d['probe']}"
    else:
        probe = (". Це не розвідка: розвідка містить усі нові чинники ще не перевіреної ідеї, у якої їх найбільше "
                 f"(щонайменше {E.PROBE_MIN})")
    return f"{i}: версія {d['version']}, {d['stress']} МПа{probe}"


@tool("rk")
def control(title: str, text: Text, parents: Parents = [], closes: Closes = []) -> str:
    """Клас К: записує критику, ризики, прогноз або перевірку факту."""
    return Env().put(ROLE, "К", title, text, None, parents, closes)


# ---------------------------------------------------------------- О–Ре
@tool("ore")
def operate(version: str, text: Annotated[str, Field(description="Як виготовлено і де працює", max_length=500)],
            closes: Closes = []) -> str:
    """Клас Ре: виготовляє партію версії й повертає факти експлуатації. Повторна партія тієї самої версії
    уточнює результат (середнє за партіями), але теж забирає одну експлуатацію витка."""
    env = Env()
    i, d = env.operate(ROLE, version, text, closes)
    return f"{i}: Q={d['q']} (E={d['e']}, S={d['s']})\n" + design_text(env, d)


@tool("ore")
def add_fact(cause: str, effect: str, evidence: Parents) -> str:
    """Клас Ре: додає в базу факт-кандидат «причина -> наслідок», якого там немає."""
    return f"Кандидат Ф{Env().add_fact(ROLE, cause, effect, evidence)} записано"


@tool("ore")
def judge_fact(n: Annotated[int, Field(description="Номер факту Ф…")],
               status: Literal["підтверджено", "спростовано"], evidence: Parents) -> str:
    """Клас О: змінює стан факту. Доказ має бути незалежним, від А–М або Р–К."""
    Env().judge_fact(ROLE, n, status, evidence)
    return f"Ф{n}: {status}"


@tool("ore")
def evaluate(version: str, title: str, text: Text, parents: Parents = [], closes: Closes = []) -> str:
    """Клас О: порівняльна оцінка випробуваних версій. Замикає виток спіралі, коли використано всі експлуатації витка."""
    i, closed = Env().evaluate(ROLE, version, title, text, parents, closes)
    return i + (": виток завершено" if closed else
                f": записано, але виток триває, бо використано не всі {E.TRIALS} експлуатації. Потрібна ще одна версія "
                "(клас Р); якщо розвідки ще не було, то саме розвідка")


if __name__ == "__main__":
    sys.stderr.reconfigure(encoding="utf-8")
    mcp.run()
