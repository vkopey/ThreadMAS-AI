# -*- coding: utf-8 -*-
"""Перевірка багатоагентної PLM-системи без ШІ: дії агентів задано сценарієм.

Дві незалежні частини йдуть одночасно; окремо: test_plm.py сервери або test_plm.py правила."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import anyio

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "plm"))
os.environ["PLM_RUNS"] = TMP = tempfile.mkdtemp(prefix="plm_test_")
os.environ["THREADMAS_MODELS"] = os.path.join(TMP, "models")
from mcp.client import Client  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402

import env as E  # noqa: E402
from env import PAIRS, Env, Refusal  # noqa: E402
from world import World  # noqa: E402

COMMON = {"look", "read", "need", "finish", "archive", "record", "links", "catalogue", "forecast", "decide", "note", "operate", "evaluate"}
TOOLS = {
    "medium": {"start_run", "next_agents", "extend_run", "status", "make_report", "compare_runs"},
    "iv": COMMON | {"source"}, "am": COMMON | {"calculate"}, "rk": COMMON, "ore": COMMON | {"source"},
}
TOOLS["solo"] = set().union(*(TOOLS[r] for r in PAIRS))  # одинак може все, що й команда
said = []  # усе, що побачили агенти


def server(role):
    return StdioServerParameters(command=sys.executable, args=[str(HERE / "plm" / "plm_server.py"), "--role", role],
                                 env={**os.environ, "PLM_RUNS": TMP})


def judge(text):
    """Читає протокол так, як мав би агент: (діє, не діє)."""
    acts, idle = [], []
    for key, seen, of, control in re.findall(r"(\d+[аб])\) .*?із чинником (\d+) з (\d+), без нього (\d+) з", text):
        (acts if int(seen) - int(control) > 0.35 * int(of) else idle).append(key)
    return acts, idle


def no(part, f, *a, **k):
    """Середовище має відмовити і назвати причину."""
    try:
        f(*a, **k)
    except Refusal as e:
        assert part in str(e), str(e)
    else:
        raise AssertionError(f"немає відмови: {part}")


async def play():
    """Виток команди і день одинака через справжні сервери всіх ролей."""
    clients = {r: Client(stdio_client(server(r))) for r in TOOLS}
    async with clients["medium"] as med, clients["iv"] as iv, clients["am"] as am, clients["rk"] as rk, clients["ore"] as ore, \
            clients["solo"] as one:
        by = dict(medium=med, iv=iv, am=am, rk=rk, ore=ore, solo=one)
        for role, c in by.items():
            names = {t.name for t in (await c.list_tools()).tools}
            assert names == TOOLS[role], (role, names ^ TOOLS[role])

        async def ok(role, name, **args):
            r = await by[role].call_tool(name, args)
            assert not r.is_error, (role, name, r.content[0].text)
            if role != "medium":
                said.append(r.content[0].text)
            return r.content[0].text

        async def refused(role, name, part, **args):
            r = await by[role].call_tool(name, args)
            assert r.is_error and part in r.content[0].text, (role, name, r.content[0].text)

        async def turn(*expected):
            got = [a["agent"][4:] for a in json.loads(await ok("medium", "next_agents"))["launch"]]
            assert got == list(expected), (got, expected)

        await refused("medium", "next_agents", "Запуск не створено")
        env = Env.create(nominal_stress=127.74, seed=1, turns=1)
        await turn(*PAIRS)  # перший день - усі чотири одночасно
        await turn(*PAIRS)  # повторний виклик нікого не додає
        await refused("solo", "look", "не ваш крок")
        text = await ok("iv", "look")
        for part in ("втратило зусилля згвинчування", "Спільна мета", "стик розкрито", f"протоколів {E.PROTOCOLS}", "джерел з Інтернету 4", *env.joints["iv"]):
            assert part in text, part

        async def study(role):
            acts, idle = judge(await ok(role, "archive"))
            await ok(role, "record", acts=acts, idle=idle)

        async with anyio.create_task_group() as g:  # справжня одночасна робота чотирьох процесів
            for role in PAIRS:
                g.start_soon(study, role)
        await refused("iv", "archive", "більше за день не встигнути")
        await refused("iv", "record", "ви не читали", acts=["261а"])
        with env.tx() as db:
            assert db.execute("SELECT COUNT(*), COUNT(DISTINCT protocol) FROM reads").fetchone()[:] == (4 * E.PROTOCOLS,) * 2  # без повторів

        # Інтернет: зв'язок, якого немає в архіві, стає відомим усім
        cause, effect = sorted(env.world.hidden)[0]
        web = dict(cls="О", title="Стандарт", text="Критерій", quote="loss of displacement")
        await refused("ore", "source", "не може бути джерелом", url="https://github.com/vkopey/TreadsKB", **web)
        await refused("ore", "source", "повною адресою", url="API 11BR", **web)
        await refused("ore", "source", "Ваші класи", url="https://example.org/a", **{**web, "cls": "І"})
        await refused("ore", "source", "немає вузла", url="https://example.org/a", links=[dict(cause="Диво", effect=effect)], **web)
        await ok("ore", "source", url="https://example.org/a", links=[dict(cause=cause, effect=effect)], **web)
        assert "інтернет: О" in await ok("rk", "links", words=[cause], side="cause")

        text = await ok("am", "calculate", dims={"r_n": 0.36}, hypothesis="Западини менш напружені")
        assert "117.2" in text and "канавка" in text
        await refused("am", "calculate", "уже відомо", dims={"r_n": 0.36}, hypothesis="-")
        await refused("am", "calculate", "поза допуском", dims={"r_n": 0.5}, hypothesis="-")
        assert "0.36" in await ok("rk", "look")  # розрахунок А-М бачать інші

        with env.tx() as db:
            proven = sorted(env.proven(db, "rk"))
        mine, other = env.joints["rk"][0], env.joints["iv"][0]
        unknown = next(c for c in env.world.catalogue() if c not in proven)
        assert "З доказами" in await ok("rk", "catalogue")
        assert "Варіант 2" in await ok("rk", "forecast", joints=env.joints["rk"], variants=[[], proven[:1]])
        assert "ознаки" in await ok("rk", "forecast", joints=[mine], variants=[proven[:1]])
        await refused("rk", "decide", "Немає доказу", joint=mine, title="x", text="x", choices=[unknown])
        await refused("rk", "decide", "немає розрахунку", joint=mine, title="x", text="x", choices=proven[:1], dims={"r_n": 0.3})
        await refused("rk", "decide", "Ви ведете", joint=other, title="x", text="x", choices=proven[:1])
        assert f"{mine}.1" in await ok("rk", "decide", joint=mine, title="Перша", text="За доказами", choices=proven[:1], dims={"r_n": 0.36})
        await refused("rk", "note", "Ваші класи", cls="І", title="x", text="x")
        await ok("rk", "need", cls="В", text="Яка межа зносу?", urgency=3)
        await refused("rk", "operate", "робить це керівник")
        await refused("rk", "finish", "лише керівник", reason="-", successor="am")
        for role in PAIRS:
            await ok(role, "finish", reason="День завершено")

        got = json.loads(await ok("medium", "next_agents"))["launch"]
        lead = got[0]["agent"][4:]
        assert len(got) == 1 and lead == "iv", got  # потреба до класу В дала І-В найбільшу напругу
        text = await ok(lead, "look")
        assert "КЕРІВНИК" in text and "Яка межа зносу?" in text and "останній день" in text
        await refused(lead, "finish", "не випробувано", reason="-")
        await refused(lead, "evaluate", "після operate", title="x", text="x")
        await ok(lead, "decide", joint=mine, title="Змінив чужу версію", text="Керівник може", choices=proven[-1:])
        assert "Q сімейства" in await ok(lead, "operate")
        await refused(lead, "operate", "вже випробувано")
        await refused(lead, "decide", "вже випробувано", joint=mine, title="x", text="x", choices=proven[:1])
        await refused(lead, "finish", "Запишіть висновок", reason="-")
        await ok(lead, "evaluate", title="Без затягування", text="Що діє")
        await ok(lead, "finish", reason="Виток завершено", successor="ore")
        assert "Завершено витків: 1" in await ok("medium", "next_agents")
        assert "виток 2 з 1" in await ok("medium", "status")
        page = Path((await ok("medium", "make_report")).strip()).read_text(encoding="utf-8")
        for part in ("справжні дані", "example.org", "Западини", "Вибори керівника", "Закритих зв'язків, знайдених через Інтернет: 1"):
            assert part in page, part

        # одинак зі справжнім розрахунком номіналу
        assert "127.7" in await ok("medium", "start_run", mode="solo", turns=1)
        await turn("solo")
        text = await ok("solo", "look")
        assert "один агент" in text and "від торця ніпеля" in text  # зони номінальної моделі
        await study("solo")
        await ok("solo", "finish", reason="Далі рішення")
        await turn("solo")
        assert f"протоколів {E.PROTOCOLS}" in await ok("solo", "look")  # новий день - нова норма
        await ok("solo", "operate")
        await ok("solo", "evaluate", title="Висновок", text="Серійне без затягування")
        await ok("solo", "finish", reason="Готово")
        await ok("medium", "make_report")
        assert "один агент" in await ok("medium", "compare_runs")


def rules():
    """Строк, межа чинників, запуск без спілкування, застій, сталість і різниця світів."""
    # строк настав, а керівник зник: сімейство випробовується саме, зайві чинники відкидаються
    env = Env.create(nominal_stress=127.74, turns=3)
    env.next_agents()
    cat = [c for c in env.world.catalogue() if c.startswith(("Покриття", "Конструкційні"))]
    with env.tx() as db:  # докази для всього, щоб перевірити саму межу
        db.executemany("INSERT INTO records(agent,step,ref,cause,effect,verdict) VALUES('am',1,?,?,?,'діє')",
                       [(f"т{i}", c, next(b for a, b in sorted(env.world.causes) if a == c)) for i, c in enumerate(env.world.catalogue())])
    k = iter(c for c in cat if c.startswith("Конструкційні") and "\\Крок\\" not in c)
    paint = iter(c for c in cat if c.startswith("Покриття"))
    count = 0
    for a in PAIRS:
        for j in env.joints[a]:
            pick = [next(paint)] + [x for x in (next(k, None), next(k, None)) if x]
            _, d, count = env.decide(a, j, "x", "x", [env.world.show(c) for c in pick], {}, [], [])
        env.finish(a, "готово")
    assert count > env.limit(), count
    lead = env.next_agents()["launch"][0]["agent"][4:]
    no("межа 16", env.operate, lead)
    for _ in range(3):
        env.next_agents()  # керівник тричі не завершив крок
    with env.tx() as db:
        made = [json.loads(r["data"])["choices"] for r in db.execute("SELECT data FROM history WHERE turn=1")]
    assert env.meta["turn"] == 2 and len(made) == 8 and len({c for x in made for c in x}) == 16

    # застій віддає керування І-В, хоч названо іншого
    with env.tx() as db:
        db.execute("UPDATE history SET q=(SELECT AVG(q) FROM history WHERE turn=0) WHERE turn=1")
        env._set(db, named="am")
    for a in PAIRS:
        env.finish(a, "готово")
    got = env.next_agents()["launch"]
    assert got[0]["agent"] == "plm-iv" and "застій" in got[0]["why"], got

    # без спілкування: чужих записів не видно, межа поділена, колег просити нема кого
    env = Env.create(nominal_stress=127.74, mode="apart", turns=1)
    assert env.limit() == 4 and len(env.next_agents()["launch"]) == 4
    take, _ = env.archive("iv", 13)
    keys = [w["key"] for n in take for w in env.world.reports[n - 1]["rows"]]
    env.record("iv", keys, [])
    with env.tx() as db:
        assert env.votes(db, "iv") and not env.votes(db, "am") and env.votes(db, None)
    no("Колег немає", env.need, "iv", "А", "x", 1)
    env.record("iv", [], keys[:1])  # повторний запис замінює попередній
    with env.tx() as db:
        assert sum(len(v["не діє"]) for v in env.votes(db, "iv").values()) == 1
    for a in PAIRS:
        env.finish(a, "готово")
    assert "stop" in env.next_agents()

    # знеособлений запуск: Інтернет вимкнено, назв заходів не видно
    env = Env.create(nominal_stress=127.74, coded=True)
    env.next_agents()
    no("Інтернет вимкнено", env.source, "iv", "І", "x", "x", "https://example.org", "x", [], [], [])
    assert not any(c in env.world.report_text(r["n"]) for r in env.world.reports for c in env.world.catalogue() if "\\" in c)

    # світ: сталий для поділу, різний між поділами; закритих зв'язків немає в архіві; аварія погіршує роботу
    a, b, c = World(seed=1), World(seed=1), World(seed=2)
    assert a.reports == b.reports and a.idle != c.idle
    told = {w["link"] for r in a.reports for w in r["rows"]}
    assert not told & a.hidden and a.idle and a.hidden
    e = {x: sum(a.operate(j, [], 1, x)[0] for j in a.joints) for x in (True, False)}
    assert e[True] < e[False], e


def secrets():
    """Агенти не повинні бачити, що закрито і які заходи насправді не діють."""
    w = World(seed=1)
    text = "\n".join(said)
    leaked = [f for f in w.hidden if f"{f[0]} -> {f[1]}" in text]
    assert len(leaked) <= 1, leaked  # один зв'язок агент сам записав з Інтернету
    assert "idle" not in text and "не діє в аварійному" not in text


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if sys.argv[1:] == ["сервери"]:
            anyio.run(play)
            secrets()
        elif sys.argv[1:] == ["правила"]:
            rules()
        elif sys.argv[1:]:
            sys.exit("Частини: сервери, правила")
        else:  # кожна частина - окремий процес із власною тимчасовою папкою
            jobs = {p: subprocess.Popen([sys.executable, __file__, p]) for p in ("сервери", "правила")}
            failed = [p for p, j in jobs.items() if j.wait()]
            if failed:
                sys.exit("Не пройшли: " + ", ".join(failed))
        print(*sys.argv[1:], "OK", flush=True)
    except BaseExceptionGroup as e:  # показати саму помилку, а не вкладені групи anyio
        while isinstance(e, BaseExceptionGroup):
            e = e.exceptions[0]
        raise e from None
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
