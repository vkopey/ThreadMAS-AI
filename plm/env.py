# -*- coding: utf-8 -*-
"""Спільне середовище чотирьох агентів-пар моделі 8.2: сімейство з'єднань, архів, база знань, вибори керівника.

Увесь стан зберігається в runs/<запуск>/plm.db, тому виток можна продовжити в іншій сесії.
Виток команди має два дні. Першого дня всі чотири пари працюють одночасно: кожна читає свою чверть
архіву і веде свої два з'єднання. Другого дня тимчасовий керівник узгоджує сімейство й випробовує його.
"""
import json
import os
import random
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager
from itertools import combinations
from pathlib import Path

from world import P_EDGE, World, belief

HERE = Path(__file__).resolve().parent
RUNS = Path(os.environ.get("PLM_RUNS", HERE / "runs"))

PAIRS = {"iv": ("І", "В"), "am": ("А", "М"), "rk": ("Р", "К"), "ore": ("О", "Ре")}
NAMES = {k: "–".join(v) for k, v in PAIRS.items()}
STAGES = {"iv": (8, 1), "am": (2, 3), "rk": (4, 5), "ore": (6, 7)}
OPPOSITE = {"iv": "rk", "rk": "iv", "am": "ore", "ore": "am"}  # антипослідовність, табл. 8
CLASSES = {"І": "Ідея", "В": "Вимога", "А": "Аналіз", "М": "Мотив",
           "Р": "Рішення", "К": "Контроль", "О": "Оцінка", "Ре": "Реалізація"}
WEB = {"І": "ідеї", "В": "вимоги", "О": "стандарти"}  # класи, що шукають в Інтернеті
SOLO, TEAM, APART = "solo", "team", "apart"  # один агент; команда; чотири агенти без спілкування
OWN = {**PAIRS, SOLO: tuple(CLASSES)}  # класи, за які відповідає агент
NAMES[SOLO] = "Одинак"

# сектори кільця ЖЦ (рис. 2 статті): коло, чотири поділи навпіл, два поділи на пари
SECTORS = [set(range(1, 9))] + [{(s + i) % 8 + 1 for i in range(4)} for s in range(8)] + \
          [{s + 1, (s + 1) % 8 + 1} for s in range(8)]

FATIGUE, REST = 0.4, 0.6  # втома за день керування; частка втоми, що лишається після відпочинку
MARGIN = 0.25  # перевага названого наступника, у частках найбільшої напруги
NOVELTY = 0.5  # внесок одного непрочитаного результату в напругу
PROTOCOLS, CALCS, SOURCES = 13, 5, 4  # протоколів, розрахунків МСЕ і джерел з Інтернету на агента за день
WEB_VOTE = 0.5  # вага джерела з Інтернету проти протоколу: література здебільшого про затягнуті з'єднання
W_E, W_S = 0.7, 0.3  # частки експлуатації і напружень у якості Q
GROWTH = 1  # менший приріст Q сімейства за виток - застій
FORECAST_SPECIMENS = 300
RULES = 3  # 1, 2 - одне з'єднання і готова база (old/rules2), 3 - сімейство й архів
TEXT_MAX, QUOTE_MAX = 1500, 120
LEAK = "treadskb"  # з цієї бази побудовано світ, тому вона не джерело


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
CREATE TABLE activations(step INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, lead INTEGER, turn INTEGER, day INTEGER,
    why TEXT, done INTEGER DEFAULT 0, tries INTEGER DEFAULT 0, reason TEXT, started REAL, finished REAL);
CREATE TABLE artifacts(n INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE, cls TEXT, author TEXT, step INTEGER,
    turn INTEGER, title TEXT, text TEXT, data TEXT, parents TEXT);
CREATE TABLE seen(agent TEXT, id TEXT, PRIMARY KEY(agent, id));
CREATE TABLE needs(n INTEGER PRIMARY KEY AUTOINCREMENT, cls TEXT, text TEXT, urgency INTEGER, author TEXT,
    step INTEGER, closed_by TEXT);
CREATE TABLE reads(agent TEXT, protocol INTEGER, step INTEGER, PRIMARY KEY(agent, protocol));
CREATE TABLE records(n INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, step INTEGER, ref TEXT, cause TEXT, effect TEXT,
    verdict TEXT);
CREATE TABLE elections(step INTEGER, named TEXT, winner TEXT, why TEXT, drives TEXT);
CREATE TABLE history(turn INTEGER, joint TEXT, version TEXT, e REAL, s REAL, q REAL, data TEXT);
CREATE TABLE forecasts(n INTEGER PRIMARY KEY AUTOINCREMENT, step INTEGER, turn INTEGER, agent TEXT, joint TEXT,
    choices TEXT, dims TEXT, e REAL);
"""


class Env:
    """Один запуск системи. Кожна дія - окрема транзакція, бо агенти працюють у різних процесах."""

    def __init__(self, run=None):
        pointer = RUNS / "current.txt"
        run = run or (pointer.read_text(encoding="utf-8").strip() if pointer.is_file() else "-")
        self.dir = RUNS / run
        if not (self.dir / "plm.db").is_file():
            raise Refusal("Запуск не створено. Спочатку start_run.")
        m = self.meta = self._meta()
        if m.get("rules") != RULES:
            raise Refusal(f"Запуск {run} створено за правилами {m.get('rules', 1)}, для іншої задачі. Потрібен новий: start_run")
        self.world = World(m["scenario"], m["seed"], m["coded"])
        self.nominal = {k: v[0] for k, v in self.world.sc["dims"].items()}
        ids = list(self.world.joints)
        random.Random(m["seed"]).shuffle(ids)
        self.joints = {SOLO: sorted(ids)} if m["mode"] == SOLO else {a: sorted(ids[i::4]) for i, a in enumerate(PAIRS)}

    # --- створення ---
    @classmethod
    def create(cls, scenario="avar", mode=TEAM, turns=2, days=2, coded=False, seed=1, nominal_stress=None, zones=None):
        """zones - напруження номінальної моделі за зонами: западини, канавка, координата западини."""
        if mode not in (TEAM, SOLO, APART):
            raise Refusal("mode: team (команда), solo (один агент) або apart (чотири агенти без спілкування)")
        days = {TEAM: 2, APART: 1}.get(mode, days)
        World(scenario, seed, coded)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        run = next(r for r in (stamp, *(f"{stamp}-{i}" for i in range(2, 100))) if not (RUNS / r).exists())
        (RUNS / run).mkdir(parents=True)
        db = sqlite3.connect(RUNS / run / "plm.db")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        meta = dict(scenario=scenario, mode=mode, turns=turns, days=days, coded=coded, seed=seed, turn=1, day=1,
                    leader=None, named=None, stress0=nominal_stress, zones0=zones, rules=RULES)
        db.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
        db.executemany("INSERT INTO agents VALUES(?,1,0,NULL)", [(a,) for a in ([SOLO] if mode == SOLO else PAIRS)])
        db.commit()
        db.close()
        (RUNS / "current.txt").write_text(run, encoding="utf-8")
        env = cls(run)
        with env.tx() as db:  # вихідна точка спіралі: серійні з'єднання, що втратили зусилля згвинчування
            env._trial(db, 0)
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

    # --- хто що бачить ---
    def sees(self, agent, author):
        """Без спілкування агент бачить лише власні результати. agent=None - дослідник, бачить усе."""
        return self.meta["mode"] != APART or agent is None or author in (agent, "world")

    def rows(self, db, table, agent, order="n", who="author"):
        return [r for r in db.execute(f"SELECT * FROM {table} ORDER BY {order}") if self.sees(agent, r[who])]

    def scope(self, agent, lead=False):
        """З'єднання, за які агент відповідає зараз: керівник - за все сімейство."""
        return list(self.world.joints) if lead or agent == SOLO else self.joints[agent]

    def limit(self):
        """Межа кількості різних чинників. Без спілкування її доводиться поділити наперед."""
        return self.world.sc["family_max"] // (len(PAIRS) if self.meta["mode"] == APART else 1)

    # --- напруга і вибори керівника ---
    def needs(self, db, agent):
        """Відкриті потреби до класів агента, термінові першими."""
        rows = [r for r in self.rows(db, "needs", agent) if r["closed_by"] is None and r["cls"] in OWN[agent]]
        return sorted(rows, key=lambda r: -r["urgency"])

    def drives(self, db):
        """Напруга = довіра * (1 + потреби + новини) * (1 - втома)."""
        out = {}
        for a in db.execute("SELECT * FROM agents").fetchall():
            name = a["name"]
            need = sum(r["urgency"] for r in self.needs(db, name))
            news = sum(NEAR.get((r["author"], name), 0) for r in db.execute(
                "SELECT author FROM artifacts WHERE author!=? AND id NOT IN (SELECT id FROM seen WHERE agent=?)", (name, name)))
            out[name] = round(a["trust"] * (1 + need + NOVELTY * news) * (1 - a["fatigue"]), 3)
        return out

    def family(self, db):
        """{виток: середня Q сімейства}; 0 - серійні з'єднання."""
        return {r[0]: round(r[1], 1) for r in db.execute("SELECT turn, AVG(q) FROM history GROUP BY turn ORDER BY turn")}

    def growth(self, db):
        """Приріст найкращої Q сімейства за попередній виток; None на першому витку."""
        q = list(self.family(db).values())
        return round(max(q) - max(q[:-1]), 1) if len(q) > 1 else None

    def stagnant(self, db):
        g = self.growth(db)
        return g is not None and g <= GROWTH

    def _elect(self, db, step):
        d, named, old = self.drives(db), self.meta["named"], self.meta["leader"]
        claims = {r["name"] for r in db.execute("SELECT name FROM agents WHERE claim IS NOT NULL")}
        if self.stagnant(db):
            winner, why = "iv", f"застій: за виток Q сімейства змінилась лише на {self.growth(db)}"
        elif named is None:
            winner = max((a for a in d if a != old), key=lambda a: d[a])
            why = "найбільша напруга" + (", попередній керівник нікого не назвав" if old else "")
        else:
            rivals = [a for a in d if a != named] if named == old else [OPPOSITE[named]] if OPPOSITE[named] in claims else []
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
                self._close(db, r, "крок не завершено після трьох запусків", None, False)
            todo = db.execute("SELECT * FROM activations WHERE done=0").fetchall()
            if not todo:
                turn, day, mode = (self.meta[k] for k in ("turn", "day", "mode"))
                if turn > self.meta["turns"]:
                    return {"stop": f"Завершено витків: {turn - 1}"}
                step = db.execute("SELECT COALESCE(MAX(step),0) FROM activations").fetchone()[0] + 1
                if mode == SOLO:
                    who = [(SOLO, 1, "один агент")]
                elif day == 1:
                    who = [(a, 0, "спільна робота" if mode == TEAM else "самостійна робота") for a in PAIRS]
                else:
                    winner, why = self._elect(db, step)
                    who = [(winner, 1, why)]
                db.executemany("INSERT INTO activations(agent,lead,turn,day,why,started) VALUES(?,?,?,?,?,?)",
                               [(a, lead, turn, day, why, time.time()) for a, lead, why in who])
                todo = db.execute("SELECT * FROM activations WHERE done=0").fetchall()
            db.execute("UPDATE activations SET tries=tries+1 WHERE done=0")
            return {"launch": [{"agent": f"plm-{r['agent']}", "step": r["step"],
                                "role": "керівник" if r["lead"] else "виконавець", "why": r["why"]} for r in todo]}

    def _active(self, db, agent):
        r = db.execute("SELECT * FROM activations WHERE agent=? AND done=0", (agent,)).fetchone()
        if not r:
            raise Refusal("Зараз не ваш крок. Завершіть роботу без подальших дій.")
        return r

    def closing(self, r):
        """Чи має цей агент сьогодні випробувати сімейство."""
        return bool(r["lead"]) and self.meta["day"] == self.meta["days"]

    def finish(self, agent, reason, successor=None, claim=False):
        with self.tx() as db:
            r = self._active(db, agent)
            if successor and (not r["lead"] or agent == SOLO):
                raise Refusal("Наступника називає лише керівник. Ви можете заявити claim")
            if successor and successor not in PAIRS:
                raise Refusal(f"Немає агента {successor}. Є: {', '.join(sorted(PAIRS))}")
            if self.closing(r):
                if not self.tested(db):
                    raise Refusal("Строк витка минає, а сімейство не випробувано. Викличте operate, потім evaluate")
                if not db.execute("SELECT 1 FROM artifacts WHERE cls='О' AND step=? AND data LIKE '%conclusion%'", (r["step"],)).fetchone():
                    raise Refusal("Запишіть висновок про аварійний випадок: evaluate")
            self._close(db, r, reason, successor, claim)

    def _close(self, db, r, reason, successor, claim):
        agent = r["agent"]
        db.execute("UPDATE activations SET done=1, reason=?, finished=? WHERE step=?", (reason, time.time(), r["step"]))
        if claim:
            db.execute("UPDATE agents SET claim=? WHERE name=?", (reason, agent))
        if r["lead"] and agent != SOLO:
            db.execute("UPDATE agents SET fatigue=fatigue*? WHERE name!=?", (REST, agent))
            db.execute("UPDATE agents SET fatigue=fatigue+?*(1-fatigue) WHERE name=?", (FATIGUE, agent))
            self._set(db, named=successor)
        if db.execute("SELECT 1 FROM activations WHERE done=0").fetchone():
            return
        if self.meta["day"] < self.meta["days"]:
            return self._set(db, day=self.meta["day"] + 1)
        if not self.tested(db):  # строк настав: випробовується те, що є
            self._trial(db, self.meta["turn"])
        self._set(db, turn=self.meta["turn"] + 1, day=1)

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
        if cls not in OWN[agent] and "version" not in (data or {}) and "conclusion" not in (data or {}):
            raise Refusal(f"Ваші класи: {', '.join(OWN[agent])}. Для іншого класу залиште потребу")
        if len(text) > TEXT_MAX:
            raise Refusal(f"Текст {len(text)} символів, межа {TEXT_MAX}. Залиште головне")
        known = {x["id"] for x in self.rows(db, "artifacts", agent)}
        for p in parents:
            if p not in known:
                raise Refusal(f"Немає результату {p}")
        i = self._put(db, agent, cls, title, text, data or {}, list(parents), r["step"])
        mine = {x["n"] for x in self.needs(db, agent)}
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
            if self.meta["mode"] == APART and cls not in OWN[agent]:
                raise Refusal("Колег немає: у цьому запуску кожен агент працює сам")
            return db.execute("INSERT INTO needs(cls,text,urgency,author,step) VALUES(?,?,?,?,?)",
                              (cls, text, urgency, agent, r["step"])).lastrowid

    # --- архів і база знань ---
    def shelf(self, db, agent):
        """Непрочитані протоколи агента. Команда ділить архів на чверті, а з чужої чверті бере лише ніким не прочитане.
        Без спілкування ніхто не знає, що читають інші."""
        every = [r["n"] for r in self.world.reports]
        if self.meta["mode"] == APART:
            random.Random(f"{self.meta['seed']}{agent}").shuffle(every)
        elif self.meta["mode"] == TEAM:
            every.sort(key=lambda n: ((n - 1) % 4 != list(PAIRS).index(agent), n))
        done = {r["protocol"] for r in self.rows(db, "reads", agent, "step", "agent")}
        return [n for n in every if n not in done]

    def left(self, db, agent):
        """Скільки сьогодні лишилось: (протоколів, розрахунків МСЕ, джерел з Інтернету)."""
        step = self._active(db, agent)["step"]
        one = lambda q: db.execute(q, (step,)).fetchone()[0]
        return (PROTOCOLS - one("SELECT COUNT(*) FROM reads WHERE step=?"),
                CALCS - one("SELECT COUNT(*) FROM artifacts WHERE step=? AND data LIKE '%\"model_id\"%'"),
                0 if self.meta["coded"] else SOURCES - one("SELECT COUNT(*) FROM artifacts WHERE step=? AND data LIKE '%\"url\"%'"))

    def archive(self, agent, count):
        with self.tx() as db:
            step, free = self._active(db, agent)["step"], self.left(db, agent)[0]
            if free <= 0:
                raise Refusal(f"Сьогодні ви вже прочитали {PROTOCOLS} протоколів, більше за день не встигнути")
            take = self.shelf(db, agent)[:min(count, free)]
            if not take:
                raise Refusal("Непрочитаних протоколів немає: архів вичерпано")
            db.executemany("INSERT INTO reads VALUES(?,?,?)", [(agent, n, step) for n in take])
            return take, free - len(take)

    def record(self, agent, acts, idle):
        """Записує в базу, що показали спостереження протоколів: захід діє чи не діє."""
        acts, idle = ([k.strip().lower().replace("a", "а") for k in x] for x in (acts, idle))
        if both := set(acts) & set(idle):
            raise Refusal(f"Спостереження одночасно «діє» і «не діє»: {', '.join(sorted(both))}")
        rows = {w["key"]: w for r in self.world.reports for w in r["rows"]}
        with self.tx() as db:
            step = self._active(db, agent)["step"]
            mine = {r["protocol"] for r in db.execute("SELECT protocol FROM reads WHERE agent=?", (agent,))}
            for k in acts + idle:
                if k not in rows or int(k[:-1]) not in mine:
                    raise Refusal(f"Спостереження {k} ви не читали. Ключ - номер протоколу і літера, напр. 5а")
            db.executemany("INSERT INTO records(agent,step,ref,cause,effect,verdict) VALUES(?,?,?,?,?,?)",
                           [(agent, step, k, *rows[k]["link"], "діє" if k in acts else "не діє") for k in acts + idle])
        return len(acts) + len(idle)

    def votes(self, db, agent):
        """{зв'язок заходу: {"діє": [протоколи], "не діє": [...], "інтернет": [джерела]}}; повторний запис замінює попередній."""
        last = {(r["ref"], r["cause"], r["effect"]): r["verdict"] for r in self.rows(db, "records", agent, who="agent")}
        out = {}
        for (ref, cause, effect), verdict in last.items():
            out.setdefault((cause, effect), {"діє": [], "не діє": [], "інтернет": []})[verdict].append(ref)
        return out

    def strengths(self, db, agent):
        """Відомі агентові зв'язки з оцінкою сили - те, за чим рахується прогноз."""
        return {**dict.fromkeys(self.world.common, P_EDGE),
                **{k: belief(len(v["діє"]) + WEB_VOTE * len(v["інтернет"]), len(v["не діє"])) for k, v in self.votes(db, agent).items()}}

    def proven(self, db, agent):
        """Чинники, для яких є хоч один доказ дії."""
        return {k[0] for k, v in self.votes(db, agent).items() if v["діє"] or v["інтернет"]}

    def source(self, agent, cls, title, text, url, quote, links, parents, closes):
        """Записує знання з Інтернету; links - зв'язки «захід -> наслідок», які джерело підтверджує."""
        if self.meta["coded"]:
            raise Refusal("Назви в цьому запуску знеособлені, тому Інтернет вимкнено")
        if cls not in WEB:
            raise Refusal(f"З Інтернету беруть: {', '.join(f'{k} - {v}' for k, v in WEB.items())}")
        if not url.startswith(("http://", "https://")):
            raise Refusal("url має бути повною адресою сторінки, яку ви відкривали")
        if LEAK in url.lower():
            raise Refusal("Із цієї бази побудовано віртуальний світ, вона не може бути джерелом")
        if len(quote) > QUOTE_MAX:
            raise Refusal(f"Цитата до {QUOTE_MAX} символів: коротка опора, щоб знайти місце на сторінці")
        measures, nodes = set(self.world.catalogue()), []
        for cause, effect in links:
            try:
                pair = self.world.node(cause), self.world.node(effect)
            except KeyError as e:
                raise Refusal(f"У базі немає вузла {e}. Назви дають catalogue і links")
            if pair[0] not in measures:
                raise Refusal(f"«{cause}» не є чинником каталогу")
            nodes.append(pair)
        with self.tx() as db:
            step = self._active(db, agent)["step"]
            if self.left(db, agent)[2] <= 0:
                raise Refusal(f"Сьогодні ви вже записали {SOURCES} джерела")
            i = self._add(db, agent, cls, title, text, dict(url=url, quote=quote, links=nodes), parents, closes)
            db.executemany("INSERT INTO records(agent,step,ref,cause,effect,verdict) VALUES(?,?,?,?,?,'інтернет')",
                           [(agent, step, i, *p) for p in nodes])
            return i

    # --- розміри і версії ---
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

    def stresses(self, db):
        """[(розміри, напруження, западини, канавка)]: результати МСЕ бачать усі, також без спілкування."""
        data = (json.loads(r["data"]) for r in db.execute("SELECT data FROM artifacts WHERE cls='А' ORDER BY n"))
        return [(d["dims"], d["stress"], d["root"], d["groove"]) for d in data if "model_id" in d]

    def stress_of(self, db, dims):
        return next((s for d, s, _, _ in self.stresses(db) if d == dims), None) if dims else self.meta["stress0"]

    def versions(self, db, joint):
        """Усі рішення щодо з'єднання; нульове - серійне."""
        zero = dict(joint=joint, version=f"{joint}.0", choices=[], dims={}, stress=self.meta["stress0"])
        return [zero] + [d for d in (json.loads(r["data"]) for r in db.execute(
            "SELECT data FROM artifacts WHERE cls='Р' ORDER BY n")) if d.get("joint") == joint]

    def current(self, db, joints=None):
        """{з'єднання: чинна версія} - остання зафіксована."""
        return {j: self.versions(db, j)[-1] for j in joints or self.world.joints}

    def parts(self, db, agent=None):
        """Скільки з'єднань використовує кожен чинник чинних версій."""
        joints = self.joints[agent] if self.meta["mode"] == APART and agent else None
        return Counter(c for d in self.current(db, joints).values() for c in d["choices"])

    def decide(self, agent, joint, title, text, choices, dims, parents, closes):
        choices, dims = self.parse(choices, dims)
        with self.tx() as db:
            r = self._active(db, agent)
            if joint not in self.scope(agent, r["lead"]):
                raise Refusal(f"Ви ведете {', '.join(self.scope(agent, r['lead']))}. Пропозицію щодо {joint} залиште через need")
            if self.tested(db):
                raise Refusal("Сімейство в цьому витку вже випробувано, нові версії - у наступному")
            if missing := [c for c in choices if c not in self.proven(db, agent)]:
                raise Refusal("Немає доказу, що без затягування діє: " + "; ".join(map(self.world.show, missing))
                              + ". Потрібен протокол із записом «діє» або джерело з Інтернету")
            stress = self.stress_of(db, dims)
            if stress is None:
                raise Refusal(f"Для розмірів {dims} немає розрахунку напружень. Пораховано: "
                              f"{'; '.join(f'{d} - {s} МПа' for d, s, _, _ in self.stresses(db)) or 'лише номінальні'}. Інші рахує клас А")
            old = self.versions(db, joint)
            same = next((d["version"] for d in old if (d["choices"], d["dims"]) == (choices, dims)), None)
            name = same or f"{joint}.{len({d['version'] for d in old})}"
            data = dict(joint=joint, version=name, choices=choices, dims=dims, stress=stress)
            i = self._add(db, agent, "Р", f"{name}: {title}", text, data, parents, closes)
            return i, data, len(self.parts(db, agent))

    # --- експлуатація ---
    def tested(self, db):
        return bool(db.execute("SELECT 1 FROM history WHERE turn=?", (self.meta["turn"],)).fetchone())

    def _trial(self, db, turn, author="world", step=0):
        """Випробовує чинні версії всіх з'єднань. Зайві понад межу чинники виробництво не виконує: лишає найуживаніші."""
        groups = self.joints.values() if self.meta["mode"] == APART else [list(self.world.joints)]
        made = {}
        for joints in groups:
            now = self.current(db, joints)
            count = Counter(c for d in now.values() for c in d["choices"])
            keep = {c for c, _ in sorted(count.items(), key=lambda x: (-x[1], x[0]))[:self.limit()]}
            made.update({j: {**d, "choices": [c for c in d["choices"] if c in keep]} for j, d in now.items()})
        before = self.family(db)
        for j, d in sorted(made.items()):
            seed = random.Random(f"{self.meta['seed']}-{turn}-{j}-{d['choices']}-{d['dims']}").randrange(10 ** 9)
            e, table, signs = self.world.operate(j, self.given(d["choices"], d["dims"]), seed)
            s = round(100 * (1 - 0.5 * d["stress"] / self.meta["stress0"]), 1)
            db.execute("INSERT INTO history VALUES(?,?,?,?,?,?,?)", (turn, j, d["version"], e, s, round(W_E * e + W_S * s, 1),
                       json.dumps(dict(choices=d["choices"], dims=d["dims"], stress=d["stress"], table=table, signs=signs), ensure_ascii=False)))
        q = self.family(db)[turn]
        if before:  # довіра до керівника цього витка залежить від результату сімейства
            rate = 1.1 if q > max(before.values()) + GROWTH else 0.95
            for r in db.execute("SELECT DISTINCT agent FROM activations WHERE lead=1 AND turn=?", (turn,)).fetchall():
                db.execute("UPDATE agents SET trust=MAX(0.5,MIN(1.5,trust*?)) WHERE name=?", (rate, r["agent"]))
        name = "Серійні з'єднання після втрати зусилля згвинчування" if turn == 0 else f"Експлуатація сімейства, виток {turn}"
        return self._put(db, author, "Ре", name, "Віртуальна експлуатація з розкритим стиком.", dict(turn=turn), [], step), q

    def operate(self, agent):
        with self.tx() as db:
            r = self._active(db, agent)
            if not self.closing(r):
                raise Refusal("Сімейство випробовують останнього дня витка, і робить це керівник")
            if self.tested(db):
                raise Refusal("Сімейство в цьому витку вже випробувано")
            if (n := len(self.parts(db))) > self.limit():
                raise Refusal(f"Різних чинників у сімействі {n}, межа {self.limit()}. Спершу узгодьте версії (decide)")
            return self._trial(db, self.meta["turn"], "world", r["step"])

    def evaluate(self, agent, title, text, parents, closes):
        """Висновок про аварійний випадок після випробування сімейства."""
        with self.tx() as db:
            if not self.closing(self._active(db, agent)) or not self.tested(db):
                raise Refusal("Висновок записує керівник після operate")
            return self._add(db, agent, "О", title, text, dict(conclusion=self.meta["turn"]), parents, closes)

    # --- прогнози ---
    def forecast(self, agent, joints, variants, dims):
        """[(з'єднання, варіант, E, показники, ознаки)] за зв'язками, відомими агентові; записується в журнал."""
        parsed = [self.parse(v, dims) for v in variants]
        for j in joints:
            if j not in self.world.joints:
                raise Refusal(f"З'єднання: {', '.join(self.world.joints)}")
        with self.tx() as db:
            step, facts = self._active(db, agent)["step"], self.strengths(db, agent)
        out = [(j, c, d, *self.world.trial(j, self.given(c, d), facts, 1, FORECAST_SPECIMENS)) for c, d in parsed for j in joints]
        with self.tx() as db:
            db.executemany("INSERT INTO forecasts(step,turn,agent,joint,choices,dims,e) VALUES(?,?,?,?,?,?,?)",
                           [(step, self.meta["turn"], agent, j, json.dumps(c), json.dumps(d), e) for j, c, d, e, _, _ in out])
        return out
