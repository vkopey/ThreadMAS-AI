# -*- coding: utf-8 -*-
"""Віртуальний світ: база знань, архів протоколів і «експлуатація» з'єднань без затягування.

Література (kb/assertedFacts.csv, https://github.com/vkopey/TreadsKB) описує з'єднання взагалі. Зв'язки
умов і пошкоджень агенти отримують готовими. Які ж із заходів діють після втрати зусилля згвинчування,
з літератури не видно, тому світ для кожного поділу (seed) призначає це ВИПАДКОВО. Дізнатися про це можна лише з архіву протоколів і з експлуатації. Отже, протоколи
й частоти відмов - випробувальний полігон для агентів, а не дані про справжні з'єднання.

Експлуатація: рішення разом з умовами роботи поширюється по графу «причина -> наслідок» на групі
віртуальних зразків. Кожен зв'язок спрацьовує в зразку зі своєю імовірністю. Вузол діє, якщо причин
«за» більше, ніж за протилежний йому вузол.
"""
import json
import random
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
P_EDGE = 0.8  # імовірність, що причина спричинить наслідок в окремому зразку
P_IDLE = 0.1  # те саме для заходу, який без затягування не діє
IDLE_SHARE = 0.4  # частка зв'язків заходів, які без затягування не діють
HIDDEN_SHARE = 0.15  # частка зв'язків заходів, яких немає ні в літературі, ні в архіві
COPIES, WRONG = 3, 0.2  # протоколів на кожен зв'язок; імовірність, що протокол помилковий
SPECIMENS = 200  # зразків в одній експлуатації
ROOT = "Base\\Фактор\\"
# кінцівки назв, що означають лише знак тієї самої властивості (для поділу бази на частини)
SIGNS = {"Висока", "Низька", "Низьке", "Велике", "Мале", "Велика", "Мала", "Великий", "Малий",
         "Зменшення", "Збільшення", "Добра", "Погана", "Запобігання", "Захист"}


def load_kb(path=HERE / "kb" / "assertedFacts.csv"):
    """-> (причини {(причина, наслідок)}, протилежності {вузол: {вузли}}, підкласи, кон'юнкції)"""
    causes, opposite, parents, conj = set(), defaultdict(set), set(), defaultdict(set)
    for line in path.read_text(encoding="cp1251").splitlines():
        if not line.strip():
            continue
        s, p, o = (x.strip().replace(ROOT, "") for x in line.split(";"))
        if p == "isCause":
            causes.add((s, o))
        elif p == "isEffect":
            causes.add((o, s))
        elif p == "Not":
            opposite[s].add(o)
            opposite[o].add(s)
        elif p == "SubClassOf":
            parents.add((s, o))
        elif p == "And":
            conj[s].add(o)
    return causes, dict(opposite), parents, dict(conj)


def base_name(node):
    parts = node.split("\\")
    while len(parts) > 1 and parts[-1] in SIGNS:
        parts.pop()
    return "\\".join(parts)


def under(node, roots):
    return any(node == p or node.startswith(p + "\\") for p in roots)


def belief(acts, idle):
    """Оцінка сили зв'язку за кількістю протоколів «діє» і «не діє»; без протоколів - посередині."""
    return P_IDLE + (P_EDGE - P_IDLE) * (acts + 0.5) / (acts + idle + 1)


class World:
    def __init__(self, scenario="avar", seed=1, coded=False):
        self.sc = json.loads((HERE / "scenarios" / f"{scenario}.json").read_text(encoding="utf-8"))
        self.causes, self.opposite, self.parents, self.conj = load_kb()
        self.nodes = sorted({x for f in self.causes for x in f})
        self.outcomes = self.sc["outcomes"]
        self.dim_nodes = self.sc["dim_nodes"]
        self.joints = {j["id"]: j for j in self.sc["joints"]}
        self.coded = coded
        # дзеркальні факти («великий -> високе», «малий -> низьке») мають одну долю,
        # інакше закритий факт легко вгадати за відкритим
        measures, groups = set(self.catalogue()), defaultdict(list)
        for f in sorted(self.causes):
            if f[0] in measures:
                groups[tuple(base_name(x) for x in f)].append(f)
        rnd, keys = random.Random(seed), sorted(groups)
        rnd.shuffle(keys)
        self.hidden = {f for k in keys[:round(len(keys) * HIDDEN_SHARE)] for f in groups[k]}
        self.common = {f for f in self.causes if f[0] not in measures}  # умови -> пошкодження, відомо з літератури
        rnd.shuffle(keys)
        self.idle = {f for k in keys[:round(len(keys) * IDLE_SHARE)] for f in groups[k]}
        self.truth = {f: P_IDLE if f in self.idle else P_EDGE for f in self.causes}
        shown = {n for o in self.outcomes for n in o["bad"] + o["good"]}
        order = list(self.nodes)
        random.Random(seed + 1000).shuffle(order)
        self._code = {n: n if not coded or n in shown else f"Чинник {i + 1}" for i, n in enumerate(order)}
        self._node = {c: n for n, c in self._code.items()}
        self.reports = self._archive([f for k in sorted(groups) for f in groups[k] if f not in self.hidden], seed)

    # --- назви (у знеособленому режимі агент бачить «Чинник 17») ---
    def show(self, node):
        return self._code.get(node, node)

    def node(self, name):
        name = name.strip().replace("/", "\\")
        if name not in self._node:
            raise KeyError(name)
        return self._node[name]

    # --- архів протоколів ---
    def _archive(self, links, seed):
        """[{n, year, place, joint, cause, rows: [{key, link, seen, control, of}]}]: кожен зв'язок у COPIES протоколах,
        у кожному протоколі 1-2 зв'язки одного чинника. Помилковий протокол показує протилежне."""
        rnd, out = random.Random(seed + 2000), []
        for _ in range(COPIES):
            by = defaultdict(list)
            for f in links:
                by[f[0]].append(f)
            for cause, fs in by.items():
                rnd.shuffle(fs)
                while fs:
                    part, fs = fs[:2], fs[2:]
                    of, rows = rnd.randrange(20, 41, 5), []
                    for f in part:
                        p = self.truth[f] if rnd.random() > WRONG else P_EDGE + P_IDLE - self.truth[f]
                        base = rnd.uniform(0.05, 0.25)  # частота ознаки без чинника
                        hits = [sum(rnd.random() < q for _ in range(of)) for q in (base + (1 - base) * p, base)]
                        rows.append(dict(link=f, seen=hits[0], control=hits[1], of=of))
                    out.append(dict(cause=cause, rows=rows, year=rnd.randrange(1988, 2021), joint=rnd.choice(list(self.joints)),
                                    place=rnd.choice(["стенд втоми", "корозійна камера", "промисел", "розривна машина", "вібростенд"]),
                                    cycles=rnd.randrange(2, 60)))
        rnd.shuffle(out)
        for n, r in enumerate(out, 1):
            r["n"] = n
            for k, row in zip("аб", r["rows"]):
                row["key"] = f"{n}{k}"
        return out

    def report_text(self, n):
        r = self.reports[n - 1]
        rows = "\n".join(f"  {w['key']}) ознака «{self.show(w['link'][1])}»: із чинником {w['seen']} з {w['of']}, "
                         f"без нього {w['control']} з {w['of']}." for w in r["rows"])
        return (f"Протокол {n} (віртуальний), {r['year']} р., {r['place']}, умови {r['joint']}. З'єднання без зусилля "
                f"згвинчування, стик розкрито, {r['cycles']}0 тис. циклів. Чинник: «{self.show(r['cause'])}». Спостереження:\n{rows}")

    # --- що може вибрати конструктор ---
    def catalogue(self):
        """Чинники, які можна свідомо вибрати в цьому завданні."""
        sources = {s for s, _ in self.causes}
        return [n for n in self.nodes if n in sources and under(n, self.sc["choices"]) and not under(n, self.sc["not_choices"])
                and n not in self.dim_nodes.values() and n not in self.sc["abstract"]]

    def check_choices(self, choices):
        """Повертає текст помилки або None."""
        allowed = set(self.catalogue())
        for c in choices:
            if c not in allowed:
                return f"«{self.show(c)}» не можна вибрати в цьому завданні, див. catalogue"
        if len(set(choices)) > self.sc["max_choices"]:
            return f"Забагато чинників: {len(set(choices))}, межа {self.sc['max_choices']} (складність і вартість)"
        for group in self.sc["exclusive"]:
            same = [c for c in choices if under(c, group)]
            if len(same) > 1:
                return "Ці чинники взаємно виключні: " + "; ".join(map(self.show, same))
        for c in choices:
            for o in self.opposite.get(c, ()):
                if o in choices:
                    return f"Протилежні чинники разом: {self.show(c)}; {self.show(o)}"
        return None

    def dims_to_nodes(self, dims, nominal):
        """Відхилення розмірів від номіналу -> {вузол бази: частка використаного допуску}.

        Частка - це частка зразків, на які вузол діє: мізерна зміна не вважається «великою»."""
        out = {}
        for k, v in dims.items():
            if abs(v - nominal[k]) > 1e-6:
                n = self.dim_nodes.get(k + ("+" if v > nominal[k] else "-"))
                if n:
                    out[n] = min(1, abs(v - nominal[k]) / abs(self.sc["dims"][k][1] - nominal[k]))
        return out

    # --- поширення причин ---
    def _prepare(self, facts, given):
        """Незмінна для всіх зразків частина розрахунку: лише зв'язки, досяжні від заданих вузлів."""
        nexts, reach = defaultdict(set), set()
        for s, o in [*facts, *self.parents, *((p, n) for n, parts in self.conj.items() for p in parts)]:
            nexts[s].add(o)
        front = set(given) | set(self.sc["tendencies"])
        while front:
            reach |= front
            front = {o for s in front for o in nexts[s]} - reach
        # порядок сталий: результат залежить лише від seed
        return ([(s, o, p) for (s, o), p in sorted(facts.items()) if s in reach],
                sorted(x for x in self.parents if x[0] in reach), sorted(self.sc["tendencies"].items()),
                {n: o for n, o in self.opposite.items() if n in reach}, {n: p for n, p in self.conj.items() if p <= reach})

    def _spread(self, given, ready, rnd=None):
        """Один зразок: множина чинних вузлів. rnd=None - усі зв'язки, сильніші за 0.5, спрацьовують (формальний вивід).

        given - {вузол: частка зразків, на які він діє}."""
        soft, parents, tendencies, opposite, conj = ready
        out = defaultdict(list)
        for s, o, p in soft:
            if p > 0.5 if rnd is None else rnd.random() < p:
                out[s].append(o)
        for s, o in parents:
            out[s].append(o)
        # схильності діють, доки їм не протидіють
        tendency = {n for n, share in tendencies if rnd is None or rnd.random() < share}
        given = {n for n, share in sorted(given.items()) if rnd is None or rnd.random() < share}
        active = given | tendency
        for _ in range(12):
            votes = defaultdict(int)
            for n in tendency:
                votes[n] = 1
            for s in active:
                for o in out.get(s, ()):
                    votes[o] += 1
            new = set(given)
            for n, v in votes.items():
                if v > max((votes.get(o, 0) + (o in given) for o in opposite.get(n, ())), default=0):
                    new.add(n)
            new |= {n for n, parts in conj.items() if parts <= new}
            if new == active:
                break
            active = new
        return active

    def _given(self, joint, choices, emergency=True):
        """Умови роботи, вибір і загальніші вузли вибору: «Покриття\\Мідне» - це теж «Покриття»."""
        up = {n for c in choices for n in self.nodes if c.startswith(n + "\\") and under(n, self.sc["choices"])}
        choices = choices if isinstance(choices, dict) else dict.fromkeys(choices, 1)
        state = self.sc["emergency"] if emergency else {"Складання\\Момент згвинчування\\Оптимальний": 1,
                                                        "Конструкційні елементи\\Зарізьбова канавка": 1}
        return {**state, **self.joints[joint]["conditions"], **dict.fromkeys(up, 1), **choices}

    def _score(self, active):
        """-> {показник: 1 добре, 0.5 нейтрально, 0 погано}"""
        out = {}
        for o in self.outcomes:
            bad, good = (any(n in active for n in o[k]) for k in ("bad", "good"))
            out[o["name"]] = 0.0 if bad else 1.0 if good else 0.5
        return out

    def infer(self, joint, choices, facts):
        """Формальний вивід за відомими зв'язками: чинні вузли, крім заданих."""
        given = self._given(joint, choices)
        return self._spread(given, self._prepare(facts, given)) - set(given)

    def trial(self, joint, choices, facts, seed, specimens=SPECIMENS, emergency=True):
        """Група зразків -> (E 0..100, частоти показників, частоти ознак). facts - {зв'язок: сила}"""
        given, weights = self._given(joint, choices, emergency), self.joints[joint]["weights"]
        rnd, ready = random.Random(seed), self._prepare(facts, given)
        bad, good, signs = defaultdict(int), defaultdict(int), defaultdict(int)
        total = 0.0
        known = {n for o in self.outcomes for n in o["bad"] + o["good"]} | set(given)
        for _ in range(specimens):
            active = self._spread(given, ready, rnd)
            s = self._score(active)
            total += sum(weights[k] * v for k, v in s.items()) / sum(weights.values())
            for k, v in s.items():
                bad[k] += v == 0
                good[k] += v == 1
            for n in active - known:
                signs[n] += 1
        table = {k: {"відмов_%": round(100 * bad[k] / specimens), "підвищено_%": round(100 * good[k] / specimens)}
                 for k in weights if weights[k]}
        signs = {self.show(n): round(100 * c / specimens) for n, c in sorted(signs.items(), key=lambda x: (-x[1], x[0]))
                 if c / specimens >= 0.1}
        return round(100 * total / specimens, 1), table, signs

    def operate(self, joint, choices, seed, emergency=True):
        """Справжня експлуатація: діє вся база, разом із закритою частиною. emergency=False - зі справним затягуванням,
        де діють усі заходи (лише для звіту дослідникові)."""
        return self.trial(joint, choices, self.truth if emergency else dict.fromkeys(self.causes, P_EDGE), seed, emergency=emergency)
