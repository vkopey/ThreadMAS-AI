# -*- coding: utf-8 -*-
"""MCP-сервер багатоагентної PLM-системи.

    python plm_server.py --role medium|iv|am|rk|ore|solo

Роль задано під час запуску сервера, тому агент не може діяти від імені іншого. medium - «нервова
система» (головна сесія): запускає названих агентів, але нічого не вирішує. Читати архів і вести свої
з'єднання вміють усі пари; розрахунок МСЕ має лише А–М, джерела з Інтернету записують І–В і О–Ре.
solo - один агент з усіма інструментами, для порівняння.
"""
import argparse
import functools
import inspect
import json
import sys
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

import env as E  # noqa: E402
import server as threadmas  # noqa: E402  геометрія і МСЕ
from env import APART, CLASSES, NAMES, OPPOSITE, OWN, PAIRS, SOLO, TEAM, Env, Refusal  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("--role", choices=["medium", *PAIRS, SOLO], required=True)
ROLE = parser.parse_args().role
mcp = MCPServer(f"plm-{ROLE}")

# за абеткою, щоб порядок переліку не підказував агентам порядок життєвого циклу
Agent = Literal["am", "iv", "ore", "rk"]
Cls = Literal["А", "В", "І", "К", "М", "О", "Р", "Ре"]
Joint = Literal["З1", "З2", "З3", "З4", "З5", "З6", "З7", "З8"]
Text = Annotated[str, Field(description=f"Суть, до {E.TEXT_MAX} символів")]
Parents = Annotated[list[str], Field(description="id результатів, на які ви спираєтесь, напр. [\"В3\",\"А7\"]")]
Closes = Annotated[list[int], Field(description="Номери ваших відкритих потреб, які цим виконано")]
Choices = Annotated[list[str], Field(description="Точні назви чинників із каталогу")]
Dims = Annotated[dict[str, float], Field(description="Лише змінені розміри, мм, напр. {\"r_n\": 0.36}. "
                                                     "Радіальні розміри - радіуси, lm - половина муфти")]
Keys = Annotated[list[str], Field(description="Ключі спостережень, напр. [\"5а\", \"17б\"]")]


class Link(BaseModel):
    cause: str = Field(description="Чинник каталогу")
    effect: str = Field(description="Наслідок, точна назва з links або протоколу")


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
    turns: Annotated[int, Field(ge=1, le=20, description="Скільки витків спіралі пройти")] = 2,
    mode: Annotated[Literal["team", "solo", "apart"], Field(
        description="Команда зі змінним керівником, один агент або чотири агенти без спілкування")] = TEAM,
    days: Annotated[int, Field(ge=1, le=10, description="Лише для solo: днів на виток. 2 - той самий строк, що в команди, "
                                                        "5 - стільки ж праці, скільки в команди")] = 2,
    coded: Annotated[bool, Field(description="Знеособлені назви чинників: перевірка взаємодії без знань моделі, "
                                             "Інтернет вимкнено")] = False,
    seed: Annotated[int, Field(description="Поділ: які заходи не діють, що закрито, який архів")] = 1,
) -> str:
    """Починає новий запуск системи. Попередні запуски зберігаються."""
    g = await threadmas.build_geometry()
    s = await threadmas.compute_stress(g.model_id)
    stress = s.max_seqv_mpa
    env = Env.create(mode=mode, turns=turns, days=days, coded=coded, seed=seed, nominal_stress=stress,
                     zones=[s.root_seqv_mpa, s.groove_seqv_mpa, s.root_y_mm])
    return f"Запуск {env.dir.name} створено. Номінальне напруження {stress} МПа. Далі next_agents."


@tool("medium")
def next_agents() -> str:
    """Кого запустити зараз: список агентів (усіх паралельно) або причина зупинки."""
    return dump(Env().next_agents())


@tool("medium")
def extend_run(turns: Annotated[int, Field(ge=1, le=20)] = 1) -> str:
    """Додає до поточного запуску витки, щоб продовжити спіраль."""
    env = Env()
    with env.tx() as db:
        env._set(db, turns=max(env.meta["turns"], env.meta["turn"] - 1) + turns)
        return dump({k: env.meta[k] for k in ("turn", "turns")})


@tool("medium")
def status() -> str:
    """Стан запуску: виток, керівники, версії. Для користувача, не для агентів."""
    env = Env()
    with env.tx() as db:
        lines = [f"Запуск {env.dir.name}, режим {env.meta['mode']}, виток {env.meta['turn']} з {env.meta['turns']}, "
                 f"день {env.meta['day']} з {env.meta['days']}"]
        for r in db.execute("SELECT * FROM activations ORDER BY step"):
            lines.append(f"{r['step']}. Виток {r['turn']}, день {r['day']}: {NAMES[r['agent']]} "
                         f"{'керівник' if r['lead'] else 'виконавець'} ({r['why']})"
                         f"{': ' + (r['reason'] or '') if r['done'] else ' - працює'}")
        lines.append("Q сімейства за витками (0 - серійні): " + ", ".join(f"{t}: {q}" for t, q in env.family(db).items()))
        return "\n".join(lines + family_table(env, db, None, list(env.world.joints)))


@tool("medium")
def compare_runs() -> str:
    """Порівняння всіх запусків: режим, витрачена праця, якість за витками."""
    import report
    return report.compare()


@tool("medium")
def make_report() -> str:
    """Створює report.html поточного запуску і повертає шлях до нього."""
    import report
    return str(report.build(Env()))


# ---------------------------------------------------------------- тексти для агентів
def zones_text(root, groove, y):
    return f"западини різьби {root} МПа (найбільше на {y} мм від торця ніпеля), зарізьбова канавка {groove} МПа"


def goal_text(env):
    """Мета, однакова для всіх."""
    drop = round(E.W_S * 50 * 10 / env.meta["stress0"], 1)
    return (f"Спільна мета: якнайвища Q сімейства - середнє Q восьми з'єднань. Q = {E.W_E}·E + {E.W_S}·S. "
            "E - середнє за показниками (підвищено 100, без відмови 50, відмова 0) з вагами з'єднання. "
            f"S = 100·(1 − 0,5·σ/σ₀): мінус 10 МПа додає до Q лише {drop}. "
            "МСЕ рахує саме аварійний стан: стик розкрито, контакту в ньому немає, навантаження йде через різьбу."
            + (f" Номінал: {zones_text(*env.meta['zones0'])}." if env.meta.get("zones0") else ""))


def joints_text(env, joints):
    return [f"  {j['id']} {j['name']} ({j['where']}). Ваги: "
            + ", ".join(f"{k} {v}" for k, v in j["weights"].items() if v) for j in (env.world.joints[i] for i in joints)]


def family_table(env, db, agent, joints):
    """Чинні версії та останнє випробування кожного з'єднання."""
    count = len(env.parts(db, agent))
    out = [f"Сімейство. Різних чинників {count}, межа {env.limit()}{' на ваші з’єднання' if env.meta['mode'] == APART else ''}. "
           "Розкид випробувань (95 %): Q одного з'єднання ±1, Q сімейства ±0,5."]
    for j, d in env.current(db, joints).items():
        rows = db.execute("SELECT * FROM history WHERE joint=? ORDER BY turn", (j,)).fetchall()
        out.append(f"  {j}, чинна {d['version']}: {'; '.join(map(env.world.show, d['choices'])) or 'без змін'}; розміри "
                   f"{d['dims'] or 'номінальні'}. Випробувано: " + ", ".join(f"{r['version']} Q={r['q']} (E={r['e']}, S={r['s']})" for r in rows))
    return out


def trials_text(env, db, joints):
    """Показники й ознаки останнього випробування."""
    turn = db.execute("SELECT MAX(turn) FROM history").fetchone()[0]
    out = [f"Останнє випробування (виток {turn}{', серійні' if turn == 0 else ''}), відмов %/підвищено %:"]
    for r in db.execute("SELECT * FROM history WHERE turn=? ORDER BY joint", (turn,)):
        if r["joint"] in joints:
            d = json.loads(r["data"])
            out.append(f"  {r['joint']} {r['version']}: " + ", ".join(f"{k} {v['відмов_%']}/{v['підвищено_%']}" for k, v in d["table"].items())
                       + "\n    ознаки: " + "; ".join(f"{k} {v}" for k, v in list(d["signs"].items())[:14]))
    return out


def mark(v):
    """Стислий запис доказів одного зв'язку."""
    return "; ".join(f"{k}: {', '.join(v[k])}" for k in ("діє", "не діє", "інтернет") if v[k])


def disputed(env, db, agent):
    return [(k, v) for k, v in sorted(env.votes(db, agent).items()) if v["не діє"] and (v["діє"] or v["інтернет"])]


def full(env, r):
    d = json.loads(r["data"])
    parents, extra = ", ".join(json.loads(r["parents"])), ""
    if "choices" in d:
        extra = "\n   чинники: " + ("; ".join(map(env.world.show, d["choices"])) or "немає") + f"; розміри: {d['dims'] or 'номінальні'}"
    if "stress" in d:
        extra += f"; напруження {d['stress']} МПа"
    if "url" in d:
        extra = f"\n   джерело: {d['url']} «{d['quote']}»" + "".join(f"\n   {env.world.show(a)} -> {env.world.show(b)}" for a, b in d["links"])
    return f"[{r['id']}] {CLASSES[r['cls']]}, крок {r['step']}: {r['title']}{' <- ' + parents if parents else ''}\n   {r['text']}{extra}"


# ---------------------------------------------------------------- спільне для агентів
@tool(*PAIRS)
def look() -> str:
    """Стан середовища для вас: завдання, ваші з'єднання, база, нові результати. Викличте першим і ще раз
    після читання архіву: колеги працюють одночасно з вами."""
    env = Env()
    with env.tx() as db:
        act = env._active(db, ROLE)
        lead, m, team = bool(act["lead"]), env.meta, env.meta["mode"] == TEAM
        joints = env.scope(ROLE, lead)
        who = {TEAM: "КЕРІВНИК" if lead else "виконавець", SOLO: "один агент", APART: "працюєте самі, колег немає"}[m["mode"]]
        out = [f"Виток {m['turn']} з {m['turns']}, день {m['day']} з {m['days']}. Ви - {NAMES[ROLE]}, {who} ({act['why']}).",
               env.world.sc["brief"], goal_text(env), "Ваші з'єднання:" if not lead or not team else "Ви керуєте всім сімейством:",
               *joints_text(env, joints)]
        if env.closing(act):
            out.append("Сьогодні останній день витка: узгодьте версії з межею чинників (decide), випробуйте сімейство (operate) "
                       "і запишіть висновок про аварійний випадок (evaluate).")
        protocols, calcs, sources = env.left(db, ROLE)
        votes, bad = env.votes(db, ROLE), disputed(env, db, ROLE)
        read_n = len({r["protocol"] for r in env.rows(db, "reads", ROLE, "step", "agent")})
        out.append(f"Лишилось на сьогодні: протоколів {protocols}, розрахунків МСЕ {calcs}, джерел з Інтернету {sources}"
                   + (" (Інтернет вимкнено: назви знеособлено)." if m["coded"] else "."))
        out.append(f"Архів: прочитано {read_n} з {len(env.world.reports)} протоколів. Приблизно кожен п'ятий протокол помилковий. "
                   f"У базі {len(votes)} зв'язків заходів, спірних {len(bad)}" + (": " if bad else ".")
                   + " | ".join(f"{env.world.show(a)} -> {env.world.show(b)} ({mark(v)})" for (a, b), v in bad[:12]))
        if env.stagnant(db) and team:
            out.append(f"ЗАСТІЙ: за попередній виток Q сімейства змінилась лише на {env.growth(db)}. Дрібні зміни вже не допомагають.")
        mine = env.needs(db, ROLE)
        out.append("Ваші відкриті потреби:" if mine else "Відкритих потреб до вас немає.")
        out += [f"  {n['n']} [{n['cls']}, терміновість {n['urgency']}, від {NAMES[n['author']]}] {n['text']}" for n in mine]
        if lead and team:
            other = [n for a in PAIRS if a != ROLE for n in env.needs(db, a)]
            out += [f"  до інших: {n['n']} [{n['cls']}, {n['urgency']}] {n['text'][:160]}" for n in other]
        seen = {r["id"] for r in db.execute("SELECT id FROM seen WHERE agent=?", (ROLE,))}
        old, new = [], []
        for r in env.rows(db, "artifacts", ROLE):
            if r["id"] in seen or (r["author"] == ROLE and ROLE != SOLO):
                old.append(f"{r['id']} {r['title']}")
            elif r["author"] == OPPOSITE.get(ROLE) and not lead:  # антипослідовність: лише заголовок
                new.append(f"[{r['id']}] {CLASSES[r['cls']]}: {r['title']} (протилежна пара; повний текст - read)")
            elif r["cls"] != "Ре":
                new.append(full(env, r))
            db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)", (ROLE, r["id"]))
        out += ["Нові результати:" if new else "Нових результатів немає.", *new]
        if old:
            out.append("Раніше: " + " | ".join(old[-30:]))
        if stress := env.stresses(db):
            out.append(f"МСЕ, МПа (номінал {m['stress0']}): " + "; ".join(f"{d} {s}: западини {a}, канавка {b}" for d, s, a, b in stress))
        out += family_table(env, db, ROLE, joints) + trials_text(env, db, joints)
        return "\n".join(out)


@tool(*PAIRS)
def read(ids: Annotated[list[str], Field(max_length=8)]) -> str:
    """Повний текст результатів за id."""
    env = Env()
    with env.tx() as db:
        rows = {r["id"]: r for r in env.rows(db, "artifacts", ROLE)}
        return "\n".join(full(env, rows[i]) if i in rows else f"немає {i}" for i in ids)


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
    """Завершує ваш день. Обов'язковий останній виклик."""
    Env().finish(ROLE, reason)
    return "День завершено. Більше нічого не робіть, поверніть одне речення підсумку."


@tool(*PAIRS, solo=False)
def finish(
    reason: Annotated[str, Field(description="Одне речення: що зроблено і що далі найважливіше")],
    successor: Annotated[Agent | None, Field(description="Лише керівник: хто керує наступним витком (можна себе)")] = None,
    claim: Annotated[bool, Field(description="Виконавець: претендую на керівництво")] = False,
) -> str:
    """Завершує ваш день. Обов'язковий останній виклик."""
    Env().finish(ROLE, reason, successor, claim)
    return "День завершено. Більше нічого не робіть, поверніть одне речення підсумку."


# ---------------------------------------------------------------- архів і база знань
@tool(*PAIRS)
def archive(count: Annotated[int, Field(ge=1, le=13, description="Скільки протоколів відкрити")] = 13) -> str:
    """Відкриває наступні непрочитані протоколи випробувань з'єднань без затягування. За день можна прочитати
    обмежену кількість. Прочитане запишіть через record, інакше воно нікому не допоможе."""
    env = Env()
    take, left = env.archive(ROLE, count)
    return "\n".join(map(env.world.report_text, take)) + f"\nСьогодні можна прочитати ще {left}."


@tool(*PAIRS)
def record(acts: Keys = [], idle: Keys = []) -> str:
    """Записує в базу прочитані спостереження: acts - захід діє (ознака помітно частіша, ніж без чинника),
    idle - не діє (різниця випадкова). Можна багато за раз. Повторний запис замінює попередній."""
    return f"Записано спостережень: {Env().record(ROLE, acts, idle)}"


@tool(*PAIRS)
def links(
    words: Annotated[list[str], Field(description="Частини назв; зв'язок підходить, якщо містить хоч одну")],
    side: Annotated[Literal["cause", "effect", "any"], Field(description="Де шукати")] = "any",
) -> str:
    """Зв'язки «причина -> наслідок» у базі. Для заходів указано докази: номери спостережень або джерела."""
    env = Env()
    show, out = env.world.show, []
    with env.tx() as db:
        env._active(db, ROLE)
        votes = env.votes(db, ROLE)
        for (a, b), p in sorted(env.strengths(db, ROLE).items()):
            a_, b_ = show(a), show(b)
            if any(w.lower() in {"cause": a_, "effect": b_, "any": a_ + " " + b_}[side].lower() for w in words):
                out.append(f"{a_} -> {b_}" + (f" [{mark(votes[a, b])}; сила {p:.2f}]" if (a, b) in votes else ""))
    more = len(out) - 60
    return "\n".join(out[:60]) + (f"\n... ще {more}, уточніть запит" if more > 0 else "") or "Нічого не знайдено"


@tool(*PAIRS)
def catalogue() -> str:
    """Чинники, які можна вибрати: з доказами дії без затягування і без них, обмеження, допустимі розміри."""
    env = Env()
    w = env.world
    with env.tx() as db:
        env._active(db, ROLE)
        votes, proven, power = env.votes(db, ROLE), env.proven(db, ROLE), env.strengths(db, ROLE)
    lines = [f"Не більше {w.sc['max_choices']} чинників на з'єднання, {env.limit()} різних разом. Лише один із кожної групи: "
             + "; ".join("/".join(g) for g in w.sc["exclusive"]) if not w.coded else
             f"Не більше {w.sc['max_choices']} чинників на з'єднання, {env.limit()} різних разом. Деякі чинники взаємно виключні.",
             "З доказами (у дужках сила зв'язку за протоколами, 0.8 - діє, 0.1 - ні):"]
    for c in w.catalogue():
        if c in proven:
            lines.append(f"  {w.show(c)} -> " + ", ".join(f"{w.show(b)} ({power[a, b]:.2f})" for a, b in sorted(votes) if a == c))
    idle = [w.show(c) for c in w.catalogue() if c not in proven and any(a == c for a, _ in votes)]
    lines.append("За протоколами не діють: " + ("; ".join(idle) or "поки невідомо"))
    lines.append("Без доказів, вибрати не можна: " + "; ".join(w.show(c) for c in w.catalogue() if not any(a == c for a, _ in votes)))
    return "\n".join(lines + ["Розміри, мм [номінал, межа допуску]: " + dump(w.sc["dims"])])


@tool("iv", "ore")
def source(
    cls: Annotated[Literal["І", "В", "О"], Field(description="І - ідея, В - вимога, О - стандарт або критерій оцінки")],
    title: str, text: Text,
    url: Annotated[str, Field(description="Повна адреса сторінки, яку ви справді відкривали")],
    quote: Annotated[str, Field(description=f"Коротка дослівна опора зі сторінки, до {E.QUOTE_MAX} символів")],
    links: Annotated[list[Link], Field(max_length=3, description="Які заходи каталогу джерело підтверджує, якщо підтверджує")] = [],
    parents: Parents = [], closes: Closes = [],
) -> str:
    """Записує знання з Інтернету, якого немає в середовищі: справжнє джерело з адресою."""
    return Env().source(ROLE, cls, title, text, url, quote, [(x.cause, x.effect) for x in links], parents, closes)


# ---------------------------------------------------------------- проєктування
@tool(*PAIRS)
def forecast(
    joints: Annotated[list[Joint], Field(min_length=1, max_length=8)],
    variants: Annotated[list[Choices], Field(min_length=1, max_length=8, description="Набори чинників, які порівняти")],
    dims: Dims = {},
) -> str:
    """Прогноз E за зв'язками, що вже є в базі (Монте-Карло, розкид ±1). Записується в журнал. Про незаписані
    зв'язки прогноз не знає. Для одного з'єднання й одного варіанта показує також показники та ознаки."""
    env = Env()
    rows = env.forecast(ROLE, joints, variants, dims)
    if len(rows) == 1:
        _, _, _, e, table, signs = rows[0]
        return (f"E={e}\nвідмов %/підвищено %: " + ", ".join(f"{k} {v['відмов_%']}/{v['підвищено_%']}" for k, v in table.items())
                + "\nознаки, %: " + "; ".join(f"{k} {v}" for k, v in signs.items()))
    n = len(joints)
    return "\n".join(f"Варіант {i + 1}: " + ", ".join(f"{r[0]} E={r[3]}" for r in rows[i * n:(i + 1) * n]) for i in range(len(variants)))


@tool(*PAIRS)
def decide(joint: Joint, title: str, text: Text, choices: Choices, dims: Dims = {}, parents: Parents = [], closes: Closes = []) -> str:
    """Клас Р: фіксує версію з'єднання, вона стає чинною. Кожен чинник мусить мати доказ дії, розміри - розрахунок МСЕ.
    Щоб повернутись до попередньої версії, повторіть її чинники й розміри."""
    env = Env()
    i, d, n = env.decide(ROLE, joint, title, text, choices, dims, parents, closes)
    return (f"{i}: чинна версія {d['version']}, {d['stress']} МПа. Різних чинників {n}, межа {env.limit()}"
            + (". Забагато: до випробування треба узгодити" if n > env.limit() else ""))


@tool("am")
async def calculate(dims: Dims, hypothesis: Annotated[str, Field(description="Що очікуєте побачити", max_length=300)],
                    parents: Parents = [], closes: Closes = []) -> str:
    """Клас А: МСЕ-розрахунок ніпеля в аварійному стані (стик розкрито), близько 30 с. Результат бачать усі."""
    env = Env()
    dims = env.check_dims(dims)
    with env.tx() as db:
        env._active(db, ROLE)
        if (known := env.stress_of(db, dims)) is not None:
            raise Refusal(f"Для {dims or 'номінальних розмірів'} уже відомо: {known} МПа")
        if env.left(db, ROLE)[1] <= 0:
            raise Refusal("Ліміт розрахунків на сьогодні вичерпано")
    g = await threadmas.build_geometry(**dims)
    s = await threadmas.compute_stress(g.model_id)
    data = dict(dims=dims, stress=s.max_seqv_mpa, root=s.root_seqv_mpa, groove=s.groove_seqv_mpa, model_id=g.model_id)
    zones = zones_text(s.root_seqv_mpa, s.groove_seqv_mpa, s.root_y_mm)
    i = env.put(ROLE, "А", f"МСЕ {dims}: {s.max_seqv_mpa} МПа", f"Гіпотеза: {hypothesis}. Результат: {zones}", data, parents, closes)
    return f"{i}: {zones}; номінал {env.meta['stress0']} МПа"


@tool(*PAIRS)
def note(cls: Annotated[Cls, Field(description=f"Один із ваших класів: {', '.join(sorted(OWN.get(ROLE, ())))}")],
         title: str, text: Text, parents: Parents = [], closes: Closes = []) -> str:
    """Записує результат вашого класу без джерела з Інтернету: ідею, вимогу, аналіз, мотив, критику, оцінку."""
    if cls == "Ре":
        raise Refusal("Експлуатацію записує operate")
    return Env().put(ROLE, cls, title, text, None, parents, closes)


@tool(*PAIRS)
def operate() -> str:
    """Клас Ре: виготовляє й випробовує чинні версії всіх восьми з'єднань. Лише керівник, останнього дня витка, один раз."""
    env = Env()
    i, q = env.operate(ROLE)
    with env.tx() as db:
        joints = list(env.world.joints)
        return "\n".join([f"{i}: Q сімейства {q}. За витками: {env.family(db)}", *family_table(env, db, ROLE, joints), *trials_text(env, db, joints)])


@tool(*PAIRS)
def evaluate(title: str, text: Annotated[str, Field(description="Що дізнались про роботу з'єднання без затягування: де руйнується, що діє, "
             f"що не діє, що лишилось невідомим. До {E.TEXT_MAX} символів")], parents: Parents = [], closes: Closes = []) -> str:
    """Клас О: висновок про аварійний випадок після operate."""
    return f"{Env().evaluate(ROLE, title, text, parents, closes)}: висновок записано"


if __name__ == "__main__":
    sys.stderr.reconfigure(encoding="utf-8")
    mcp.run()
