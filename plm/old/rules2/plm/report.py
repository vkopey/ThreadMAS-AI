# -*- coding: utf-8 -*-
"""Звіт про запуск для дослідника (не для агентів): report.html у папці запуску.

    python report.py [запуск]
    python report.py compare
"""
import json
import sys
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from env import NAMES, NEAR, PAIRS, RUNS, SOLO, Env, results  # noqa: E402

MODES = {"rotating": "змінний керівник", "fixed": "постійний керівник", SOLO: "один агент"}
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
    """Хто працював на кожному кроці; лінія з'єднує керівників. Для одинака - класи його результатів."""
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


def bars(hist):
    out = [f"<svg viewBox='0 0 560 {30 * len(hist) + 6}' width=560 role=img aria-label='Якість версій'>"]
    for i, h in enumerate(hist):
        w = 4.4 * h["q"]
        out.append(f"<text x=0 y={22 + 30 * i}>{h['version']}</text><path class=bar d='M40 {8 + 30 * i}h{w - 4:.1f}a4 4 0 0 1 4 4v12a4 4 0 0 1-4 4h-{w - 4:.1f}z'>"
                   f"<title>{h['version']}: E={h['e']}, S={h['s']}</title></path><text class=v x={48 + w:.1f} y={22 + 30 * i}>{h['q']}</text>")
    return "".join(out) + "</svg>"


def cycle(leaders):
    """Переходи керівництва відносно кільця ЖЦ: +1 вперед, -1 назад, 2 - до протилежної пари, 0 - те саме."""
    kinds = {0: "той самий", 1: "вперед по ЖЦ", 2: "до протилежної пари", 3: "назад по ЖЦ"}
    count = dict.fromkeys(kinds.values(), 0)
    for a, b in zip(leaders, leaders[1:]):
        count[kinds[(RING.index(b) - RING.index(a)) % 4]] += 1
    return count


def build(env):
    show = env.world.show
    with env.tx() as db:
        hist = list(results(db).values())
        acts, elect, facts = (db.execute(q).fetchall() for q in (
            "SELECT * FROM activations ORDER BY step",
            "SELECT * FROM elections ORDER BY step", "SELECT * FROM facts WHERE author!='література' OR status!='стверджено'"))
        solo = env.meta["mode"] == SOLO
        arts = {r["id"]: r for r in db.execute("SELECT * FROM artifacts ORDER BY n")}
        agents = db.execute("SELECT * FROM agents").fetchall()
    data = {i: json.loads(r["data"]) for i, r in arts.items()}
    if solo:  # замість агентів показуємо, у якому порядку одинак проходив класи
        marks = [dict(step=i, agent=next(a for a in PAIRS if r["cls"] in PAIRS[a]), lead=1, reason=r["title"])
                 for i, r in enumerate((r for r in arts.values() if r["step"]), 1)]
    else:
        marks = acts
    leaders = [r["agent"] for r in marks if r["lead"]]
    best = max(hist, key=lambda h: h["q"])
    versions = {d["version"]: d for i, d in data.items() if arts[i]["cls"] == "Р"}
    ops = {d["version"]: d for i, d in data.items() if arts[i]["cls"] == "Ре" and "table" in d}

    flow = {}
    for r in arts.values():
        for p in json.loads(r["parents"]):
            if arts[p]["author"] in PAIRS and r["author"] in PAIRS and arts[p]["author"] != r["author"]:
                k = (arts[p]["author"], r["author"])
                flow[k] = flow.get(k, 0) + 1

    m = env.meta
    out = [f"<!DOCTYPE html><html lang=uk><meta charset=utf-8><meta name=viewport content='width=device-width'><title>PLM: запуск {env.dir.name}</title><style>{CSS}</style>",
           f"<h1>{escape(env.world.sc['title'])}</h1><p class=m>Запуск {env.dir.name}, "
           f"{MODES[m['mode']]}{', знеособлені назви' if m['coded'] else ''}, поділ бази {m['seed']}</p>",
           "<div class=tiles>" + "".join(f"<div><b>{v}</b>{t}</div>" for v, t in (
               (f"{hist[0]['q']} → {best['q']}", f"якість Q, найкраща {best['version']}"), (m["turn"] - 1, "завершених витків"),
               (len(acts), "запусків агентів"), *([] if solo else [(len(set(leaders)), "пар побували керівниками")]))) + "</div>",
           ("<h2>У якому порядку працював одинак</h2><p class=m>Точка - один результат, рядок - пара класів, до якої він належить.</p>" if solo else
            "<h2>Хто працював і хто керував</h2><p class=m>Велика точка - керівник, мала порожня - виконавець. Лінія з'єднує керівників. Рядки йдуть у порядку життєвого циклу; агентам його не задано.</p>"),
           f"<div class=w>{lanes(marks)}</div>",
           "<p>Переходи: " + ", ".join(f"{k} - {v}" for k, v in cycle(leaders).items()) + ".</p>",
           "<h2>Якість версій Q</h2><p class=m>Q = 0,7·E (експлуатація) + 0,3·S (напруження), від 0 до 100. v0 - серійне з'єднання. Різниця Q до 2 - у межах розкиду партій.</p>", bars(hist),
           table(["Версія", "Призначення", "Партій", "Чинники", "Розміри, мм", "Напруження, МПа", "E", "S"], [
               (h["version"], f"розвідка {p}" if (p := versions[h["version"]].get("probe")) and not solo else "-", h["n"],
                "<br>".join(escape(show(c)) for c in versions[h["version"]]["choices"]) or "-",
                "<br>".join(f"{k} = {v}" for k, v in versions[h["version"]]["dims"].items()) or "номінальні",
                versions[h["version"]]["stress"], h["e"], h["s"]) for h in hist])]
    last = ops[best["version"]]["table"]
    out += [f"<h2>Відмови зразків, %: серійне і {best['version']}</h2>",
            table(["Показник", "v0", best["version"]], [(k, v["відмов_%"], last[k]["відмов_%"]) for k, v in ops["v0"]["table"].items()]),
            *([] if solo else [
            "<h2>Вибори керівника</h2><p class=m>Напруга = довіра × (потреби + новини) × (1 − втома), на момент вибору.</p>",
            table(["Крок", *map(NAMES.get, RING), "Названо", "Керує", "Чому"], [
                (e["step"], *(json.loads(e["drives"])[a] for a in RING), NAMES.get(e["named"], "-"), NAMES[e["winner"]], escape(e["why"])) for e in elect]),
            "<h2>Обмін результатами</h2><p class=m>Скільки разів результат однієї пари став основою для результату іншої. У дужках - близькість пар за SR.</p>",
            table(["Від \\ до", *map(NAMES.get, RING)], [
                (NAMES[a], *("-" if a == b else f"{flow.get((a, b), 0)} ({NEAR[a, b]:.2f})" for b in RING)) for a in RING]),
            table(["Пара", "Довіра", "Втома"], [(NAMES[a["name"]], round(a["trust"], 2), round(a["fatigue"], 2)) for a in agents])]),
            "<h2>Нові та змінені факти бази знань</h2>",
            table(["Факт", "Стан", "Доказ", "Чи є в закритій частині"], [
                (f"{escape(show(f['cause']))} → {escape(show(f['effect']))}", f["status"], ", ".join(json.loads(f["evidence"])),
                 "так" if (f["cause"], f["effect"]) in env.world.hidden else "ні") for f in facts]) if facts else "<p>Немає.</p>",
            "<h2>Усі результати</h2>",
            table(["", "Крок", "Зміст", "На основі"], [
                (i, r["step"], f"<b>{escape(r['title'])}</b><br>{escape(r['text'])}", ", ".join(json.loads(r["parents"]))) for i, r in arts.items()])]
    path = env.dir / "report.html"
    path.write_text("\n".join(out), encoding="utf-8")
    return path


def compare():
    """Текстова таблиця всіх запусків. Порівнювати можна лише запуски з однаковими поділом бази і правилами."""
    lines = ["Запуск | режим | назви | поділ бази | кроків | МСЕ | експлуатацій | Q серійного -> найкраще Q після кожного витка | фактів додано | правила"]
    for path in sorted(RUNS.glob("*/plm.db")):
        env = Env(path.parent.name)
        with env.tx() as db:
            one = lambda q: db.execute(q).fetchone()[0]
            turns = [f"{max(h['q'] for h in results(db, t).values())}" for t in range(1, env.meta["turn"])]
            lines.append(" | ".join(map(str, (
                path.parent.name, MODES[env.meta["mode"]], "знеособлені" if env.meta["coded"] else "справжні", env.meta["seed"],
                one("SELECT COUNT(*) FROM activations"), one("SELECT COUNT(*) FROM artifacts WHERE cls='А' AND data LIKE '%model_id%'"),
                one("SELECT COUNT(*) FROM history WHERE version!='v0'"), f"{results(db)['v0']['q']} -> {', '.join(turns) or 'виток не завершено'}",
                one("SELECT COUNT(*) FROM facts WHERE author!='література'"), env.meta.get("rules", 1)))))
    return "\n".join(lines)


if __name__ == "__main__":
    if sys.argv[1:] == ["compare"]:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.exit(print(compare()))
    print(build(Env(sys.argv[1] if len(sys.argv) > 1 else None)))
