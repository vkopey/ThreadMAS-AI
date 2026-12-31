# -*- coding: utf-8 -*-
"""Спільне середовище чотирьох агентів-пар моделі 8.2 і правила зміни керівника.

Увесь стан зберігається в runs/<запуск>/plm.db, тому виток можна продовжити в іншій сесії.
Порядок роботи агентів тут не задано: його визначають потреби, які агенти залишають один
одному, та рішення тимчасових керівників.
"""
import json
import os
import random
import sqlite3
import time
from contextlib import contextmanager
from itertools import combinations
from pathlib import Path

from world import SPECIMENS, World

HERE = Path(__file__).resolve().parent
RUNS = Path(os.environ.get("PLM_RUNS", HERE / "runs"))

PAIRS = {"iv": ("І", "В"), "am": ("А", "М"), "rk": ("Р", "К"), "ore": ("О", "Ре")}
NAMES = {k: "–".join(v) for k, v in PAIRS.items()}
STAGES = {"iv": (8, 1), "am": (2, 3), "rk": (4, 5), "ore": (6, 7)}
OPPOSITE = {"iv": "rk", "rk": "iv", "am": "ore", "ore": "am"}  # антипослідовність, табл. 8
CLASSES = {"І": "Ідея", "В": "Вимога", "А": "Аналіз", "М": "Мотив",
           "Р": "Рішення", "К": "Контроль", "О": "Оцінка", "Ре": "Реалізація"}
SOLO = "solo"  # один агент з усіма класами та інструментами, для порівняння з командою
OWN = {**PAIRS, SOLO: tuple(CLASSES)}  # класи, за які відповідає агент
NAMES[SOLO] = "Одинак"

# сектори кільця ЖЦ (рис. 2 статті): коло, чотири поділи навпіл, два поділи на пари
SECTORS = [set(range(1, 9))] + [{(s + i) % 8 + 1 for i in range(4)} for s in range(8)] + \
          [{s + 1, (s + 1) % 8 + 1} for s in range(8)]

FATIGUE, REST = 0.4, 0.6  # втома за крок керування; частка втоми, що лишається після відпочинку
MARGIN = 0.25  # перевага названого наступника, у частках найбільшої напруги
NOVELTY = 0.5  # внесок одного непрочитаного результату в напругу
CALCS, TRIALS = 8, 2  # розрахунків МСЕ і експлуатацій за один виток
W_E, W_S = 0.7, 0.3  # частки експлуатації і напружень у якості Q
Q_ERR = 1.4  # похибка Q однієї партії (±, 95 %), виміряна повторними партіями
GROWTH = 2  # менший приріст найкращої Q за виток - застій: його не відрізнити від розкиду партій
PROBE_MIN = 3  # менше нових чинників - це поліпшення, а не розвідка
FORECAST_SPECIMENS = 1000  # прогноз дешевий, тому зразків більше, ніж в експлуатації
RULES = 2  # версія правил: 1 - одна експлуатація замикала виток, 2 - дві, друга з них розвідка
TEXT_MAX = 1500


class Refusal(Exception):
    """Відмова середовища з поясненням для агента."""


def synergy(stages):
    """SR зі статті: сума спільних секторів кільця для кожної пари етапів."""
    return sum(sum(a in s and b in s for s in SECTORS) for a, b in combinations(stages, 2))


def closeness():
    """Близькість пар агентів за SR, 1 - найбільша. Симетрична: напрям циклу не задає."""
    raw = {(i, j): sum(synergy((a, b)) for a in STAGES[i] for b in STAGES[j])
           for i in PAIRS for j in PAIRS if i != j}
    top = max(raw.values())
    return {k: v / top for k, v in raw.items()}


NEAR = closeness()

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE agents(name TEXT PRIMARY KEY, trust REAL, fatigue REAL, claim TEXT);
CREATE TABLE activations(step INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, lead INTEGER, turn INTEGER, why TEXT,
    done INTEGER DEFAULT 0, tries INTEGER DEFAULT 0, reason TEXT, started REAL, finished REAL);
CREATE TABLE artifacts(n INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE, cls TEXT, author TEXT, step INTEGER,
    turn INTEGER, title TEXT, text TEXT, data TEXT, parents TEXT);
CREATE TABLE seen(agent TEXT, id TEXT, PRIMARY KEY(agent, id));
CREATE TABLE needs(n INTEGER PRIMARY KEY AUTOINCREMENT, cls TEXT, text TEXT, urgency INTEGER, author TEXT,
    step INTEGER, closed_by TEXT);
CREATE TABLE facts(n INTEGER PRIMARY KEY AUTOINCREMENT, cause TEXT, effect TEXT, status TEXT, author TEXT, evidence TEXT);
CREATE TABLE elections(step INTEGER, named TEXT, winner TEXT, why TEXT, drives TEXT);
CREATE TABLE history(step INTEGER, turn INTEGER, version TEXT, e REAL, s REAL, q REAL, best REAL);
"""
FORECASTS = """CREATE TABLE IF NOT EXISTS forecasts(n INTEGER PRIMARY KEY AUTOINCREMENT, step INTEGER, turn INTEGER,
    agent TEXT, choices TEXT, dims TEXT, e REAL)"""  # окремо, бо в запусках за правилами 1 її немає


def open_needs(db, agent):
    """Відкриті потреби до класів агента, термінові першими."""
    rows = db.execute("SELECT * FROM needs WHERE closed_by IS NULL ORDER BY urgency DESC, n").fetchall()
    return [r for r in rows if r["cls"] in OWN[agent]]


def results(db, turn=None):
    """{версія: середнє за всіма її партіями} у порядку випробувань; turn - лише до цього витка включно."""
    rows = db.execute("SELECT version, AVG(e) AS e, AVG(s) AS s, AVG(q) AS q, COUNT(*) AS n FROM history "
                      "WHERE ? IS NULL OR turn<=? OR version='v0' GROUP BY version ORDER BY MIN(rowid)", (turn, turn))
    return {r["version"]: dict(version=r["version"], n=r["n"], **{k: round(r[k], 1) for k in "esq"}) for r in rows}


def error(percent, specimens=SPECIMENS):
    """Похибка частоти у групі зразків, пунктів (±, 95 %)."""
    p = min(max(percent / 100, 0.5 / specimens), 1 - 0.5 / specimens)
    return round(196 * (p * (1 - p) / specimens) ** 0.5)


class Env:
    """Один запуск системи. Кожна дія - окрема транзакція, бо агенти працюють у різних процесах."""

    def __init__(self, run=None):
        pointer = RUNS / "current.txt"
        run = run or (pointer.read_text(encoding="utf-8").strip() if pointer.is_file() else "-")
        self.dir = RUNS / run
        if not (self.dir / "plm.db").is_file():
            raise Refusal("Запуск не створено. Спочатку start_run.")
        m = self.meta = self._meta()
        self.world = World(m["scenario"], m["seed"], coded=m["coded"])
        self.nominal = {k: v[0] for k, v in self.world.sc["dims"].items()}

    # --- створення ---
    @classmethod
    def create(cls, scenario="shn19", mode="rotating", turns=1, max_steps=16, coded=False, seed=1,
               nominal_stress=None):
        if mode not in ("rotating", "fixed", SOLO):
            raise Refusal("mode: rotating (змінний керівник), fixed (постійний) або solo (один агент)")
        world = World(scenario, seed, coded=coded)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        run = next(r for r in (stamp, *(f"{stamp}-{i}" for i in range(2, 100))) if not (RUNS / r).exists())
        (RUNS / run).mkdir(parents=True)
        db = sqlite3.connect(RUNS / run / "plm.db")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        db.execute(FORECASTS)
        meta = dict(scenario=scenario, mode=mode, turns=turns, max_steps=max_steps, coded=coded, seed=seed,
                    turn=1, leader=None, named=None, stress0=nominal_stress, rules=RULES)
        db.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
        db.executemany("INSERT INTO agents VALUES(?,1,0,NULL)", [(a,) for a in ([SOLO] if mode == SOLO else PAIRS)])
        db.executemany("INSERT INTO facts(cause,effect,status,author,evidence) VALUES(?,?,'стверджено','література','[]')",
                       sorted(world.visible))
        db.commit()
        db.close()
        (RUNS / "current.txt").write_text(run, encoding="utf-8")
        env = cls(run)
        with env.tx() as db:
            # вихідна точка спіралі: серійне з'єднання без змін
            env._put(db, "world", "Р", "v0: серійне з'єднання ГОСТ 13877-96", "Вихідна конструкція, без змін.",
                     dict(version="v0", choices=[], dims={}, stress=nominal_stress), [])
            env._operate(db, "world", "v0", "Дані експлуатації серійних з'єднань.")
            db.execute("INSERT INTO needs(cls,text,urgency,author,step) VALUES('В',?,3,'world',0)", (world.sc["brief"],))
        return env

    def _meta(self):
        db = sqlite3.connect(self.dir / "plm.db", timeout=30)
        try:
            return {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM meta")}
        finally:
            db.close()

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.dir / "plm.db", timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        try:
            self.meta = {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM meta")}
            yield db
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def _set(self, db, **kw):
        for k, v in kw.items():
            db.execute("UPDATE meta SET value=? WHERE key=?", (json.dumps(v), k))
            self.meta[k] = v

    # --- напруга і вибори керівника ---
    def drives(self, db):
        """Напруга = довіра * (потреби + новини) * (1 - втома)."""
        out = {}
        for a in db.execute("SELECT * FROM agents").fetchall():
            name = a["name"]
            need = sum(r["urgency"] for r in open_needs(db, name))
            news = sum(NEAR.get((r["author"], name), 0) for r in db.execute(
                "SELECT author FROM artifacts WHERE author!=? AND id NOT IN (SELECT id FROM seen WHERE agent=?)",
                (name, name)))
            out[name] = round(a["trust"] * (need + NOVELTY * news) * (1 - a["fatigue"]), 3)
        return out

    def growth(self, db):
        """Приріст найкращої Q за попередній виток; None на першому витку."""
        t = self.meta["turn"]
        best = [max(r["q"] for r in results(db, k).values()) for k in (t - 2, t - 1)] if t > 1 else None
        return round(best[1] - best[0], 1) if best else None

    def stagnant(self, db):
        g = self.growth(db)
        return self.meta["mode"] != SOLO and g is not None and g <= GROWTH

    def idle(self, db, agent):
        """Чи нема О–Ре над чим працювати: ні версії, яку можна випробувати, ні неоціненого випробування.
        Решта пар завжди має свою роботу."""
        if agent != "ore":
            return False
        last = {r["cls"]: r["n"] for r in db.execute(
            "SELECT cls, MAX(n) AS n FROM artifacts WHERE author!='world' AND cls IN ('О','Ре') GROUP BY cls")}
        tested = results(db)
        return last.get("Ре", 0) <= last.get("О", 0) and not any(
            d["version"] not in tested and not self._blocked(db, d) for d in self.versions(db))

    def _elect(self, db, step):
        d, named, old = self.drives(db), self.meta["named"], self.meta["leader"]
        waiting = named is not None and self.idle(db, named)  # названо О–Ре, а версії досі немає
        busy = {a: v for a, v in d.items() if not self.idle(db, a)}
        first = not db.execute("SELECT 1 FROM activations WHERE lead=1 AND turn=?", (self.meta["turn"],)).fetchone()
        claims = {r["name"] for r in db.execute("SELECT name FROM agents WHERE claim IS NOT NULL")}
        if self.meta["mode"] == SOLO:
            winner, why = SOLO, "один агент"
        elif self.meta["mode"] == "fixed":
            # постійний керівник (для порівняння) - пара Р-К
            winner, why = "rk", "постійний керівник"
        elif first and self.stagnant(db):
            winner, why = "iv", f"застій: за виток найкраща Q змінилась лише на {self.growth(db)}"
        elif named is None or waiting:
            winner = max((a for a in busy if a != old), key=lambda a: d[a])
            why = "найбільша напруга" + (f", {NAMES[named]} ще не має версії" if waiting else
                                         ", попередній керівник нікого не назвав" if old else "")
        else:
            rivals = [a for a in busy if a != named] if named == old else [OPPOSITE[named]] if OPPOSITE[named] in claims else []
            rival = max(rivals, key=lambda a: d[a], default=None)
            if rival and d[rival] > d[named] + MARGIN * max(d.values()):
                winner = rival
                why = f"{NAMES[old]} втомився керувати" if named == old else f"оскарження: названо {NAMES[named]}"
            else:
                winner, why = named, "лишається керівником" if named == old else f"назвав {NAMES[old]}"
        db.execute("UPDATE agents SET claim=NULL")
        db.execute("INSERT INTO elections VALUES(?,?,?,?,?)", (step, named, winner, why, json.dumps(d)))
        self._set(db, leader=winner, named=None)
        return winner, why

    def next_agents(self):
        """Кого запускати зараз. Повторний виклик повертає тих, хто ще не завершив крок."""
        with self.tx() as db:
            for r in db.execute("SELECT * FROM activations WHERE done=0 AND tries>=3").fetchall():
                self._close(db, r, "крок не завершено після трьох запусків", [], None, False)
            todo = db.execute("SELECT * FROM activations WHERE done=0").fetchall()
            if not todo:
                last = db.execute("SELECT COALESCE(MAX(step),0) FROM activations").fetchone()[0]
                if self.meta["turn"] > self.meta["turns"]:
                    return {"stop": f"Завершено витків: {self.meta['turn'] - 1}"}
                if last >= self.meta["max_steps"]:
                    return {"stop": f"Вичерпано ліміт кроків ({last})"}
                winner, why = self._elect(db, last + 1)
                db.execute("INSERT INTO activations(agent,lead,turn,why,started) VALUES(?,1,?,?,?)",
                           (winner, self.meta["turn"], why, time.time()))
                todo = db.execute("SELECT * FROM activations WHERE done=0").fetchall()
            db.execute("UPDATE activations SET tries=tries+1 WHERE done=0")
            return {"launch": [{"agent": f"plm-{r['agent']}", "step": r["step"],
                                "role": "керівник" if r["lead"] else "виконавець", "why": r["why"]} for r in todo]}

    def _active(self, db, agent):
        r = db.execute("SELECT * FROM activations WHERE agent=? AND done=0", (agent,)).fetchone()
        if not r:
            raise Refusal("Зараз не ваш крок. Завершіть роботу без подальших дій.")
        return r

    def finish(self, agent, reason, wake=(), successor=None, claim=False):
        with self.tx() as db:
            r = self._active(db, agent)
            wake = list(dict.fromkeys(wake))
            for a in wake + ([successor] if successor else []):
                if a not in PAIRS:
                    raise Refusal(f"Немає агента {a}. Є: {', '.join(sorted(PAIRS))}")
            if agent in wake:
                raise Refusal("Себе будити не потрібно: виконайте роботу зараз або назвіть себе наступником")
            if not r["lead"] and (wake or successor):
                raise Refusal("Будити інших і називати наступника може лише керівник. Ви можете заявити claim")
            for a in wake:
                if not open_needs(db, a):
                    raise Refusal(f"Для {NAMES[a]} немає жодної відкритої потреби. Спершу залиште її через need")
            # Р–К може зафіксувати версію до того, як О–Ре почне керувати, але не до паралельного виконавця
            for a in wake + ([successor] if successor and "rk" not in wake else []):
                if self.idle(db, a):
                    raise Refusal(f"{NAMES[a]} зараз не має над чим працювати: немає версії, яку можна випробувати. "
                                  "Спершу її має зафіксувати Р–К")
            # наступник виконає свої потреби вже як керівник, окремо будити його не треба
            self._close(db, r, reason, [a for a in wake if a != successor], successor, claim)

    def _close(self, db, r, reason, wake, successor, claim):
        agent = r["agent"]
        db.execute("UPDATE activations SET done=1, reason=?, finished=? WHERE step=?", (reason, time.time(), r["step"]))
        if claim:
            db.execute("UPDATE agents SET claim=? WHERE name=?", (reason, agent))
        if r["lead"]:
            db.execute("UPDATE agents SET fatigue=fatigue*? WHERE name!=?", (REST, agent))
            db.execute("UPDATE agents SET fatigue=fatigue+?*(1-fatigue) WHERE name=?", (FATIGUE, agent))
            self._set(db, named=successor)
            for a in wake:
                db.execute("INSERT INTO activations(agent,lead,turn,why,started) VALUES(?,0,?,?,?)",
                           (a, self.meta["turn"], f"розбудив {NAMES[agent]}", time.time()))

    # --- результати і потреби ---
    def _put(self, db, author, cls, title, text, data, parents, step=0):
        n = db.execute("SELECT COALESCE(MAX(n),0)+1 FROM artifacts").fetchone()[0]
        db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (n, f"{cls}{n}", cls, author, step, self.meta["turn"], title, text,
                    json.dumps(data, ensure_ascii=False), json.dumps(parents)))
        return f"{cls}{n}"

    def put(self, agent, cls, title, text, data=None, parents=(), closes=()):
        """Записує результат класу cls і закриває виконані потреби."""
        with self.tx() as db:
            return self._add(db, agent, cls, title, text, data, parents, closes)

    def _add(self, db, agent, cls, title, text, data=None, parents=(), closes=()):
        r = self._active(db, agent)
        if len(text) > TEXT_MAX:
            raise Refusal(f"Текст {len(text)} символів, межа {TEXT_MAX}. Залиште головне")
        for p in parents:
            if not db.execute("SELECT 1 FROM artifacts WHERE id=?", (p,)).fetchone():
                raise Refusal(f"Немає результату {p}")
        i = self._put(db, agent, cls, title, text, data or {}, list(parents), r["step"])
        mine = {r["n"] for r in open_needs(db, agent)}
        for n in closes:
            if n not in mine:
                raise Refusal(f"Потреба {n} не існує, уже закрита або адресована не вам")
            db.execute("UPDATE needs SET closed_by=? WHERE n=?", (i, n))
        return i

    def need(self, agent, cls, text, urgency):
        with self.tx() as db:
            r = self._active(db, agent)
            if cls not in CLASSES:
                raise Refusal(f"Клас: {', '.join(sorted(CLASSES))}")
            if len(text) > 500:
                raise Refusal("Потреба має бути короткою, до 500 символів")
            return db.execute("INSERT INTO needs(cls,text,urgency,author,step) VALUES(?,?,?,?,?)",
                              (cls, text, urgency, agent, r["step"])).lastrowid

    # --- розміри, версії, експлуатація ---
    def parse(self, choices, dims):
        """Назви від агента -> вузли бази; перевірка вибору і розмірів."""
        try:
            choices = sorted({self.world.node(c) for c in choices})
        except KeyError as e:
            raise Refusal(f"Немає чинника {e}. Точні назви дає catalogue")
        if err := self.world.check_choices(choices):
            raise Refusal(err)
        return choices, self.check_dims(dims)

    def check_dims(self, dims):
        limits = self.world.sc["dims"]
        for k, v in dims.items():
            if k not in limits:
                raise Refusal(f"Розмір {k} змінювати не можна. Можна: {limits}")
            if not limits[k][0] - 1e-9 <= v <= limits[k][1] + 1e-9:
                raise Refusal(f"{k}={v} поза допуском ГОСТ {limits[k]}")
        return {k: round(v, 3) for k, v in sorted(dims.items()) if abs(v - self.nominal[k]) > 1e-6}

    def given(self, choices, dims):
        return {**dict.fromkeys(choices, 1), **self.world.dims_to_nodes(dims, self.nominal)}

    def stress_of(self, db, dims):
        if not dims:
            return self.meta["stress0"]
        for r in db.execute("SELECT data FROM artifacts WHERE cls='А' ORDER BY n DESC"):
            d = json.loads(r["data"])
            if d.get("dims") == dims and "stress" in d:
                return d["stress"]
        return None

    def calc_left(self, db):
        n = db.execute("SELECT COUNT(*) FROM artifacts WHERE cls='А' AND turn=? AND data LIKE '%\"stress\"%'",
                       (self.meta["turn"],)).fetchone()[0]
        return CALCS - n

    def version(self, db, name):
        for r in db.execute("SELECT * FROM artifacts WHERE cls='Р'"):
            d = json.loads(r["data"])
            if d.get("version") == name:
                return r, d
        raise Refusal(f"Немає версії {name}")

    def versions(self, db):
        return [json.loads(r["data"]) for r in db.execute("SELECT data FROM artifacts WHERE cls='Р' ORDER BY n")]

    def ideas(self, db):
        """Ще не перевірені ідеї [(id, назва, чинники, яких не було в жодній версії)], найновіші за складом першими."""
        done = self.versions(db)
        used, probed = {c for d in done for c in d["choices"]}, {d.get("probe") for d in done}
        out = []
        for r in db.execute("SELECT * FROM artifacts WHERE cls='І' ORDER BY n"):
            new = [c for c in json.loads(r["data"])["choices"] if c not in used]
            if new and r["id"] not in probed:
                out.append((r["id"], r["title"], new))
        return sorted(out, key=lambda x: -len(x[2]))

    def trials(self, db):
        """Версії, випробувані в цьому витку (з повторними партіями)."""
        return [r["version"] for r in db.execute("SELECT version FROM history WHERE turn=? AND version!='v0'", (self.meta["turn"],))]

    def probed(self, db):
        """Чи була в цьому витку розвідка: перша партія версії, що перевіряє нову ідею."""
        old = {r["version"] for r in db.execute("SELECT version FROM history WHERE turn<?", (self.meta["turn"],))}
        return any(self.version(db, v)[1].get("probe") for v in self.trials(db) if v not in old)

    def _blocked(self, db, d):
        """Чому версію не можна випробувати зараз; None, якщо можна."""
        done = self.trials(db)
        if len(done) >= TRIALS:
            return f"У цьому витку вже було {TRIALS} експлуатації"
        probe = d.get("probe") and d["version"] not in results(db)
        if self.meta["mode"] != SOLO and len(done) == TRIALS - 1 and not probe and not self.probed(db):
            return (f"Остання експлуатація витка призначена для розвідки, а {d['version']} нею не є. Потрібна версія з усіма "
                    f"новими чинниками ще не перевіреної ідеї (щонайменше {PROBE_MIN}). Якщо її немає, залиште потребу класу Р")

    def decide(self, agent, title, text, choices, dims, parents, closes):
        choices, dims = self.parse(choices, dims)
        with self.tx() as db:
            stress = self.stress_of(db, dims)
            if stress is None:
                raise Refusal(f"Для розмірів {dims} немає розрахунку напружень. Потрібен calculate (клас А). "
                              "Якщо його немає серед ваших інструментів, залиште потребу або візьміть пораховані розміри")
            n = sum(1 for _ in db.execute("SELECT 1 FROM artifacts WHERE cls='Р'"))
            top = self.ideas(db)
            probe = next((i for i, _, new in top if len(new) == max(PROBE_MIN, len(top[0][2])) and set(new) <= set(choices)), None)
            data = dict(version=f"v{n}", choices=choices, dims=dims, stress=stress, probe=probe)
            return self._add(db, agent, "Р", f"v{n}: {title}", text, data, parents, closes), data

    def _operate(self, db, author, version, text, step=0, closes=()):
        art, d = self.version(db, version)
        old = results(db).get(version)
        if author != "world":
            if version == "v0":
                raise Refusal("v0 уже експлуатувалась, дивіться versions")
            if why := self._blocked(db, d):
                raise Refusal(why)
        part = old["n"] + 1 if old else 1  # повторна партія - нові зразки тієї самої версії
        seed = random.Random(f"{self.meta['seed']}-{version}" + (f"-{part}" if old else "")).randrange(10 ** 9)
        e, table, signs = self.world.operate(self.given(d["choices"], d["dims"]), seed)
        s = round(100 * (1 - 0.5 * d["stress"] / self.meta["stress0"]), 1)
        q = round(W_E * e + W_S * s, 1)
        before = max((r["q"] for r in results(db).values()), default=None)
        if old:
            last = next(x for x in (json.loads(r["data"]) for r in db.execute(
                "SELECT data FROM artifacts WHERE cls='Ре' ORDER BY n DESC")) if x.get("version") == version)
            table = {k: {m: round((last["table"][k][m] * old["n"] + v[m]) / part) for m in v} for k, v in table.items()}
        db.execute("INSERT INTO history VALUES(?,?,?,?,?,?,NULL)", (step, self.meta["turn"], version, e, s, q))
        now = results(db)
        db.execute("UPDATE history SET best=? WHERE rowid=(SELECT MAX(rowid) FROM history)", (max(r["q"] for r in now.values()),))
        mean = now[version]
        data = dict(version=version, e=mean["e"], s=s, q=mean["q"], table=table, signs=signs, batches=part)
        title = f"Експлуатація {version}: Q={mean['q']} (E={mean['e']}, S={s})" + \
                (f", середнє за {part} партіями; остання Q={q}" if old else "")
        if author == "world":
            i = self._put(db, author, "Ре", title, text, data, [art["id"]])
        else:
            i = self._add(db, author, "Ре", title, text, data, [art["id"]], closes)
        if before is not None and not old:
            # довіра: керівники після попередньої експлуатації відповідають за результат;
            # за невдалу розвідку не карають, інакше ризикувати невигідно
            last = db.execute("SELECT MAX(step) FROM history WHERE version!=?", (version,)).fetchone()[0]
            rate = 1.1 if q > before + 1 else 1 if d.get("probe") else 0.95
            for r in db.execute("SELECT DISTINCT agent FROM activations WHERE lead=1 AND step>?", (last,)).fetchall():
                db.execute("UPDATE agents SET trust=MAX(0.5,MIN(1.5,trust*?)) WHERE name=?", (rate, r["agent"]))
        return i, data

    def operate(self, agent, version, text, closes):
        with self.tx() as db:
            r = self._active(db, agent)
            return self._operate(db, agent, version, text, r["step"], closes)

    def evaluate(self, agent, version, title, text, parents, closes):
        """Оцінка випробуваної версії. У команди замикає виток, коли використано обидві експлуатації.
        -> (id, чи замкнено виток)"""
        with self.tx() as db:
            if version == "v0" or version not in results(db):
                raise Refusal(f"{version} ще не експлуатувалась, оцінювати нема чого")
            last = db.execute("SELECT MAX(n) FROM artifacts WHERE cls='Ре'").fetchone()[0]
            if any(json.loads(r["data"]).get("evaluated") == version
                   for r in db.execute("SELECT data FROM artifacts WHERE cls='О' AND n>?", (last,))):
                raise Refusal(f"{version} уже оцінено, нових випробувань відтоді не було")
            i = self._add(db, agent, "О", title, text, dict(evaluated=version), parents, closes)
            done = self.trials(db)
            closed = self.meta["mode"] == SOLO or len(done) >= TRIALS and version in done
            if closed:
                self._set(db, turn=self.meta["turn"] + 1)
            return i, closed

    # --- прогнози ---
    def forecast(self, agent, choices, dims):
        """Імовірнісний прогноз за відкритою базою; записується в журнал, видимий усім."""
        choices, dims = self.parse(choices, dims)
        e, table, signs = self.world.trial(self.given(choices, dims), self.facts(), 1, FORECAST_SPECIMENS)
        with self.tx() as db:
            step = self._active(db, agent)["step"]
            db.execute(FORECASTS)
            db.execute("INSERT INTO forecasts(step,turn,agent,choices,dims,e) VALUES(?,?,?,?,?,?)",
                       (step, self.meta["turn"], agent, json.dumps(choices), json.dumps(dims), e))
        return e, table, signs

    def forecasts(self, db):
        """Журнал прогнозів [(виток, чинники, розміри, E)] без повторів, останній прогноз кожного рішення."""
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='forecasts'").fetchone():
            return []
        rows = {(r["choices"], r["dims"]): r for r in db.execute("SELECT * FROM forecasts ORDER BY n")}
        return [(r["turn"], json.loads(r["choices"]), json.loads(r["dims"]), r["e"]) for r in rows.values()]

    # --- база знань ---
    def facts(self, status=("стверджено", "підтверджено", "кандидат")):
        with self.tx() as db:
            return {(r["cause"], r["effect"]) for r in db.execute("SELECT * FROM facts") if r["status"] in status}

    def add_fact(self, agent, cause, effect, evidence):
        try:
            cause, effect = self.world.node(cause), self.world.node(effect)
        except KeyError as e:
            raise Refusal(f"У базі немає вузла {e}")
        with self.tx() as db:
            self._active(db, agent)
            if db.execute("SELECT 1 FROM facts WHERE cause=? AND effect=?", (cause, effect)).fetchone():
                raise Refusal("Такий факт уже є в базі")
            self._evidence(db, evidence, None)
            return db.execute("INSERT INTO facts(cause,effect,status,author,evidence) VALUES(?,?,'кандидат',?,?)",
                              (cause, effect, agent, json.dumps(evidence))).lastrowid

    def _evidence(self, db, ids, not_author):
        if not ids:
            raise Refusal("Потрібне посилання на результати, з яких це випливає")
        for i in ids:
            r = db.execute("SELECT author FROM artifacts WHERE id=?", (i,)).fetchone()
            if not r:
                raise Refusal(f"Немає результату {i}")
            if not_author and r["author"] == not_author:
                raise Refusal(f"{i} - ваш власний результат. Потрібен незалежний доказ від А–М або Р–К")

    def judge_fact(self, agent, n, status, evidence):
        if status not in ("підтверджено", "спростовано"):
            raise Refusal("status: підтверджено або спростовано")
        with self.tx() as db:
            self._active(db, agent)
            self._evidence(db, evidence, agent)
            if not db.execute("UPDATE facts SET status=?, evidence=? WHERE n=?",
                              (status, json.dumps(evidence), n)).rowcount:
                raise Refusal(f"Немає факту {n}")
