# -*- coding: utf-8 -*-
"""База знань про надійність різьбових з'єднань і «прихована експлуатація».

База (kb/assertedFacts.csv, https://github.com/vkopey/TreadsKB) ділиться на дві частини:
- відкриту, яку агенти читають і доповнюють;
- закриту, яку знає лише «світ»: вона діє під час експлуатації, але агентам не показується.

Експлуатація: рішення (вибрані чинники й розміри) разом з умовами роботи поширюється по
графу «причина -> наслідок» на групі віртуальних зразків. Кожен зв'язок спрацьовує в зразку
з імовірністю P_EDGE. Вузол діє, якщо причин «за» більше, ніж за протилежний йому вузол.
"""
import json
import random
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
P_EDGE = 0.8  # імовірність, що причина спричинить наслідок в окремому зразку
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


class World:
    def __init__(self, scenario, seed=1, hidden_share=0.4, coded=False):
        self.sc = json.loads((HERE / "scenarios" / f"{scenario}.json").read_text(encoding="utf-8"))
        self.causes, self.opposite, self.parents, self.conj = load_kb()
        # дзеркальні факти («великий -> високе», «малий -> низьке») потрапляють в одну частину,
        # інакше закритий факт легко вгадати за відкритим
        groups = defaultdict(list)
        for f in sorted(self.causes):
            groups[tuple(base_name(x) for x in f)].append(f)
        keys = sorted(groups)
        random.Random(seed).shuffle(keys)
        self.hidden = {f for k in keys[:round(len(keys) * hidden_share)] for f in groups[k]}
        self.visible = self.causes - self.hidden
        self.nodes = sorted({x for f in self.causes for x in f})
        self.outcomes = self.sc["outcomes"]
        self.dim_nodes = self.sc["dim_nodes"]
        self.coded = coded
        shown = {n for o in self.outcomes for n in o["bad"] + o["good"]}
        order = list(self.nodes)
        random.Random(seed + 1000).shuffle(order)
        self._code = {n: n if not coded or n in shown else f"Чинник {i + 1}" for i, n in enumerate(order)}
        self._node = {c: n for n, c in self._code.items()}

    # --- назви (у знеособленому режимі агент бачить «Чинник 17») ---
    def show(self, node):
        return self._code.get(node, node)

    def node(self, name):
        name = name.strip().replace("/", "\\")
        if name not in self._node:
            raise KeyError(name)
        return self._node[name]

    # --- що може вибрати конструктор ---
    def catalogue(self):
        """Чинники, які можна свідомо вибрати в цьому завданні."""
        sources = {s for s, _ in self.causes}
        return [n for n in self.nodes if n in sources
                and any(n == p or n.startswith(p + "\\") for p in self.sc["choices"])
                and not any(n == p or n.startswith(p + "\\") for p in self.sc["not_choices"])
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
            same = [c for c in choices if any(c == p or c.startswith(p + "\\") for p in group)]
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
    def _spread(self, given, facts, rnd=None):
        """Один зразок: множина чинних вузлів. rnd=None - усі зв'язки спрацьовують (формальний вивід).

        given - {вузол: частка зразків, на які він діє}."""
        out = defaultdict(list)
        for s, o in sorted(facts):  # порядок сталий, щоб результат залежав лише від seed
            if rnd is None or rnd.random() < P_EDGE:
                out[s].append(o)
        for s, o in self.parents:
            out[s].append(o)
        # схильності діють, доки їм не протидіють
        tendency = {n for n, share in sorted(self.sc["tendencies"].items()) if rnd is None or rnd.random() < share}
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
                if v > max((votes.get(o, 0) + (o in given) for o in self.opposite.get(n, ())), default=0):
                    new.add(n)
            new |= {n for n, parts in self.conj.items() if parts <= new}
            if new == active:
                break
            active = new
        return active

    def _given(self, choices):
        """Умови роботи, вибір і загальніші вузли вибору: «Покриття\\Мідне» - це теж «Покриття»."""
        up = {n for c in choices for n in self.nodes if c.startswith(n + "\\")
              and any(n == p or n.startswith(p + "\\") for p in self.sc["choices"])}
        choices = choices if isinstance(choices, dict) else dict.fromkeys(choices, 1)
        return {**self.sc["conditions"], **dict.fromkeys(up, 1), **choices}

    def _score(self, active):
        """-> {показник: 1 добре, 0.5 нейтрально, 0 погано}"""
        out = {}
        for o in self.outcomes:
            bad, good = (any(n in active for n in o[k]) for k in ("bad", "good"))
            out[o["name"]] = 0.0 if bad else 1.0 if good else 0.5
        return out

    def infer(self, choices, facts=None):
        """Формальний вивід за відкритою частиною бази: чинні вузли, крім заданих."""
        given = self._given(choices)
        return self._spread(given, self.visible if facts is None else facts) - set(given)

    def trial(self, choices, facts, seed, specimens=SPECIMENS):
        """Група зразків -> (E 0..100, частоти показників, частоти ознак)"""
        rnd = random.Random(seed)
        given = self._given(choices)
        facts = sorted(facts)
        bad, good, signs = defaultdict(int), defaultdict(int), defaultdict(int)
        total = 0.0
        weights = {o["name"]: o["weight"] for o in self.outcomes}
        known = {n for o in self.outcomes for n in o["bad"] + o["good"]} | set(given)
        for _ in range(specimens):
            active = self._spread(given, facts, rnd)
            s = self._score(active)
            total += sum(weights[k] * v for k, v in s.items()) / sum(weights.values())
            for k, v in s.items():
                bad[k] += v == 0
                good[k] += v == 1
            for n in active - known:
                signs[n] += 1
        table = {k: {"відмов_%": round(100 * bad[k] / specimens), "підвищено_%": round(100 * good[k] / specimens)}
                 for k in weights}
        signs = {self.show(n): round(100 * c / specimens) for n, c in sorted(signs.items(), key=lambda x: -x[1])
                 if c / specimens >= 0.1}
        return round(100 * total / specimens, 1), table, signs

    def operate(self, choices, seed):
        """Справжня експлуатація: діє вся база, разом із закритою частиною."""
        return self.trial(choices, self.causes, seed)
