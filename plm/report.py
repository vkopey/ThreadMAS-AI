# -*- coding: utf-8 -*-
"""Звіт про запуск для дослідника (не для агентів): report.html у папці запуску.

    python report.py [запуск]
    python report.py compare
"""
import json
import sqlite3
import sys
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from env import APART, NAMES, PAIRS, RULES, RUNS, SOLO, TEAM, WEB, Env  # noqa: E402

MODES = {TEAM: "команда", SOLO: "один агент", APART: "чотири агенти без спілкування",
         "rotating": "змінний керівник", "fixed": "постійний керівник"}
RING = list(PAIRS)  # порядок пар на кільці ЖЦ; агентам не повідомляється, потрібен лише для порівняння

CSS = """
:root{color-scheme:light;--bg:#fff;--ink:#191919;--ink2:#666;--grid:#e6e6e6;--s1:#257de0}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#191919;--ink:#efefef;--ink2:#9c9c9c;--grid:#383838;--s1:#338ced}}
body{background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,sans-serif;max-width:920px;margin:32px auto;padding:0 20px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:36px 0 6px}p{margin:4px 0 12px}.m{color:var(--ink2)}
.tiles{display:flex;flex-wrap:wrap;gap:12px 40px;margin:20px 0}.tiles b{display:block;font-size:26px;font-weight:600}
.w{overflow-x:auto}table{border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}
th,td{text-align:left;vertical-align:top;padding:5px 14px 5px 0;border-bottom:1px solid var(--grid)}th{color:var(--ink2);font-weight:500}
svg{display:block;max-width:100%;height:auto}svg text{fill:var(--ink2);font-size:13px}svg .v{fill:var(--ink)}
.grid{stroke:var(--grid)}.line{fill:none;stroke:var(--s1);stroke-width:2;stroke-linejoin:round}
.lead{fill:var(--s1);stroke:var(--bg);stroke-width:2}.exec{fill:var(--bg);stroke:var(--s1);stroke-width:2}.bar{fill:var(--s1)}
@media(forced-colors:active){svg text,svg .v{fill:CanvasText}.grid{stroke:GrayText}}
"""


def table(head, rows):
    return ("<div class=w><table><tr>" + "".join(f"<th>{h}</th>" for h in head) + "</tr>" +
            "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table></div>")


def lanes(acts):
    """Хто працював на кожному кроці; лінія з'єднує керівників."""
    dx = max(26, min(60, 760 // max(1, len(acts))))
    y = {a: 24 + 40 * i for i, a in enumerate(RING)}
    out = [f"<svg viewBox='0 0 {90 + dx * len(acts)} 190' width='{90 + dx * len(acts)}' role=img aria-label='Хід роботи за кроками'>"]
    for a in RING:
        out.append(f"<line class=grid x1=60 x2={70 + dx * len(acts)} y1={y[a]} y2={y[a]} /><text x=0 y={y[a] + 4}>{NAMES[a]}</text>")
    pos = [(60 + dx * (i + .5), r) for i, r in enumerate(acts)]
    out.append("<polyline class=line points='" + " ".join(f"{x:.0f},{y[r['agent']]}" for x, r in pos if r["lead"]) + "'/>")
    for x, r in pos:
        out.append(f"<circle class={'lead' if r['lead'] else 'exec'} cx={x:.0f} cy={y[r['agent']]} r={8 if r['lead'] else 5}>"
                   f"<title>Крок {r['step']}: {NAMES[r['agent']]}, {'керівник' if r['lead'] else 'виконавець'}. {escape(r['reason'] or '')}</title></circle>"
                   f"<text x={x:.0f} y=178 text-anchor=middle>{r['step']}</text>")
    return "".join(out) + "</svg>"


def bars(rows):
    """rows: [(підпис, Q)]"""
    out = [f"<svg viewBox='0 0 640 {30 * len(rows) + 6}' width=640 role=img aria-label='Якість сімейства'>"]
    for i, (name, q) in enumerate(rows):
        w = max(6, 6 * q)
        out.append(f"<text x=0 y={22 + 30 * i}>{name}</text><path class=bar d='M80 {8 + 30 * i}h{w - 4:.1f}a4 4 0 0 1 4 4v12a4 4 0 0 1-4 4h-{w - 4:.1f}z'/>"
                   f"<text class=v x={88 + w:.1f} y={22 + 30 * i}>{q}</text>")
    return "".join(out) + "</svg>"


def accuracy(env, db):
    """Скільки записів збігаються з тим, що показує сам протокол: (збіглось, усього)."""
    seen = {w["key"]: (w["seen"] - w["control"]) / w["of"] > 0.35 for r in env.world.reports for w in r["rows"]}
    rows = [(r["verdict"] == "діє") == seen[r["ref"]] for r in db.execute("SELECT * FROM records") if r["verdict"] != "інтернет"]
    return sum(rows), len(rows)


def tightened(env, joint, d):
    """E того самого рішення, якби затягування збереглося."""
    return env.world.operate(joint, env.given(d["choices"], d["dims"]), 1, emergency=False)[0]


def build(env):
    show, m = env.world.show, env.meta
    with env.tx() as db:
        fam = env.family(db)
        acts, elect, agents, arts = (db.execute(q).fetchall() for q in (
            "SELECT * FROM activations ORDER BY step", "SELECT * FROM elections ORDER BY step", "SELECT * FROM agents",
            "SELECT * FROM artifacts ORDER BY n"))
        hist = {(r["turn"], r["joint"]): r for r in db.execute("SELECT * FROM history")}
        stress, votes = env.stresses(db), env.votes(db, None)
        read_n = db.execute("SELECT COUNT(DISTINCT protocol) FROM reads").fetchone()[0]
        right, total = accuracy(env, db)
    best = max(fam, key=fam.get)
    web = [(r, json.loads(r["data"])) for r in arts if "url" in json.loads(r["data"])]
    ends = [r for r in arts if "conclusion" in json.loads(r["data"])]
    out = [f"<!DOCTYPE html><html lang=uk><meta charset=utf-8><meta name=viewport content='width=device-width'><title>PLM: запуск {env.dir.name}</title><style>{CSS}</style>",
           f"<h1>{escape(env.world.sc['title'])}</h1><p class=m>Запуск {env.dir.name}, {MODES[m['mode']]}"
           f"{', знеособлені назви' if m['coded'] else ''}, поділ {m['seed']}, днів на виток {m['days']}</p>",
           "<div class=tiles>" + "".join(f"<div><b>{v}</b>{t}</div>" for v, t in (
               (f"{fam[0]} → {fam[best]}", f"Q сімейства, найкраща на витку {best}"), (m["turn"] - 1, "завершених витків"),
               (len(acts), "робочих днів агентів"), (f"{read_n} з {len(env.world.reports)}", "протоколів прочитано"),
               (len(web), "джерел з Інтернету"))) + "</div>",
           "<h2>Аварійний випадок: справжні дані</h2><p>Розрахунки МСЕ і джерела з Інтернету. Модель МСЕ відповідає втраті "
           "зусилля згвинчування: між буртом і муфтою зазор 0,1 мм, контакту в стику немає, навантаження йде через різьбу.</p>",
           table(["Розміри, мм", "Найбільше, МПа", "Западини різьби", "Зарізьбова канавка", "Де небезпечніше"],
                 [("номінальні", m["stress0"], *(z[:2] if (z := m.get("zones0")) else ("-", "-")), "-" if not z else "западини" if z[0] >= z[1] else "канавка")] + [
                     (", ".join(f"{k} = {v}" for k, v in d.items()), s, a, b, "западини" if a >= b else "канавка") for d, s, a, b in stress]),
           table(["", "Що взято", "Зміст", "Джерело"], [
               (r["id"], WEB[r["cls"]], f"<b>{escape(r['title'])}</b><br>{escape(r['text'])}",
                f"<a href='{escape(d['url'], quote=True)}'>{escape(d['url'].split('/')[2])}</a><br>«{escape(d['quote'])}»") for r, d in web])
           if web else "<p>Джерел з Інтернету не записано.</p>",
           "<h2>Висновки агентів</h2><p class=m>Спираються також на віртуальні протоколи, тому самі по собі не є доказом для справжніх з'єднань.</p>",
           *(f"<p><b>Виток {json.loads(r['data'])['conclusion']}. {escape(r['title'])}</b><br>{escape(r['text'])}</p>" for r in ends),
           "<h2>Віртуальні випробування сімейства</h2><p class=m>Q = 0,7·E (експлуатація) + 0,3·S (напруження). Які заходи діють без затягування, "
           "для кожного поділу призначено випадково: ці числа порівнюють роботу агентів, а не справжні конструкції.</p>",
           bars([("серійні" if t == 0 else f"виток {t}", q) for t, q in fam.items()]),
           table(["З'єднання", "E серійного: затягнуте", "без затягування", f"E версії витка {best}", "Q", "Версія", "Чинники", "Розміри, мм"], [
               (f"{j} {escape(x['name'])}", tightened(env, j, json.loads(hist[0, j]["data"])), hist[0, j]["e"], h["e"], h["q"], h["version"],
                "<br>".join(escape(show(c)) for c in d["choices"]) or "-", "<br>".join(f"{k} = {v}" for k, v in d["dims"].items()) or "номінальні")
               for j, x in env.world.joints.items() for h in [hist[best, j]] for d in [json.loads(h["data"])]])]
    if m["mode"] != SOLO:
        out += ["<h2>Хто працював і хто керував</h2><p class=m>Велика точка - керівник, мала порожня - виконавець. "
                "Виконавці одного витка працюють одночасно.</p>", f"<div class=w>{lanes(acts)}</div>"]
    if elect:
        out += ["<h2>Вибори керівника</h2><p class=m>Напруга = довіра × (1 + потреби + новини) × (1 − втома), на момент вибору.</p>",
                table(["Крок", *map(NAMES.get, RING), "Названо", "Керує", "Чому"], [
                    (e["step"], *(json.loads(e["drives"])[a] for a in RING), NAMES.get(e["named"], "-"), NAMES[e["winner"]], escape(e["why"])) for e in elect]),
                table(["Пара", "Довіра", "Втома"], [(NAMES[a["name"]], round(a["trust"], 2), round(a["fatigue"], 2)) for a in agents])]
    found = [k for k in votes if k in env.world.hidden]
    out += ["<h2>База знань</h2>", f"<p>Записано зв'язків заходів: {len(votes)}. Правильно прочитано спостережень: {right} з {total}. "
            f"Закритих зв'язків, знайдених через Інтернет: {len(found)} з {len(env.world.hidden)}.</p>",
            table(["Зв'язок", "Діє", "Не діє", "Інтернет", "Насправді"], [
                (f"{escape(show(a))} → {escape(show(b))}", ", ".join(v["діє"]), ", ".join(v["не діє"]), ", ".join(v["інтернет"]),
                 "немає в базі світу" if (a, b) not in env.world.causes else "не діє" if (a, b) in env.world.idle else "діє")
                for (a, b), v in sorted(votes.items())]),
            "<h2>Усі результати</h2>",
            table(["", "Крок", "Зміст", "На основі"], [
                (r["id"], r["step"], f"<b>{escape(r['title'])}</b><br>{escape(r['text'])}", ", ".join(json.loads(r["parents"]))) for r in arts])]
    path = env.dir / "report.html"
    path.write_text("\n".join(out), encoding="utf-8")
    return path


def compare():
    """Текстова таблиця всіх запусків. Порівнювати можна лише запуски з однаковими поділом і назвами."""
    new = ["Запуск | режим | назви | поділ | днів на виток | робочих днів агентів | протоколів | джерел з Інтернету | МСЕ | "
           "Q сімейства: серійні -> після кожного витка"]
    old = ["Старі запуски (одне з'єднання, правила 1-2; з новими не порівнюються):"]
    for path in sorted(RUNS.glob("*/plm.db")):
        db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            m = {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM meta")}
            one = lambda q: db.execute(q).fetchone()[0]
            if m.get("rules") != RULES:
                old.append(f"{path.parent.name} | {MODES[m['mode']]} | поділ {m['seed']} | правила {m.get('rules', 1)} | найкраща Q {one('SELECT MAX(q) FROM history')}")
                continue
            q = [str(round(r[1], 1)) for r in db.execute("SELECT turn, AVG(q) FROM history GROUP BY turn ORDER BY turn")]
            new.append(" | ".join(map(str, (
                path.parent.name, MODES[m["mode"]], "знеособлені" if m["coded"] else "справжні", m["seed"], m["days"],
                one("SELECT COUNT(*) FROM activations"), one("SELECT COUNT(DISTINCT protocol) FROM reads"),
                one("SELECT COUNT(*) FROM artifacts WHERE data LIKE '%\"url\"%'"), one("SELECT COUNT(*) FROM artifacts WHERE data LIKE '%\"model_id\"%'"),
                f"{q[0]} -> {', '.join(q[1:]) or 'виток не завершено'}"))))
        finally:
            db.close()
    return "\n".join(new + (old if len(old) > 1 else []))


if __name__ == "__main__":
    if sys.argv[1:] == ["compare"]:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.exit(print(compare()))
    print(build(Env(sys.argv[1] if len(sys.argv) > 1 else None)))
