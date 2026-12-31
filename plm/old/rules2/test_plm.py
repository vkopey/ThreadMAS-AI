# -*- coding: utf-8 -*-
"""Перевірка багатоагентної PLM-системи без ШІ: дії агентів задано сценарієм. Триває близько 1 хв."""
import json
import os
import shutil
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
from env import PAIRS, Env, Refusal, error, results  # noqa: E402

COMMON = {"look", "read", "need", "finish", "kb_facts"}
TOOLS = {
    "medium": {"start_run", "next_agents", "extend_run", "status", "make_report", "compare_runs"},
    "iv": COMMON | {"catalogue", "requirement", "idea"},
    "am": COMMON | {"calculate", "infer", "analysis", "motive"},
    "rk": COMMON | {"catalogue", "forecast", "decide", "control"},
    "ore": COMMON | {"operate", "add_fact", "judge_fact", "evaluate"},
}
TOOLS["solo"] = set().union(*(TOOLS[r] for r in PAIRS))  # одинак може все, що й команда
said = []  # усе, що побачили агенти


def server(role):
    return StdioServerParameters(command=sys.executable, args=[str(HERE / "plm" / "plm_server.py"), "--role", role],
                                 env={**os.environ, "PLM_RUNS": TMP})


async def play():
    """Один виток через справжні сервери всіх ролей."""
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
        Env.create(nominal_stress=127.74, seed=1)
        await turn("iv")  # перша потреба - вимоги, тож починає І-В, хоча порядок ніде не задано
        await turn("iv")  # повторний виклик не будить іншого
        await refused("am", "look", "не ваш крок")
        text = await ok("iv", "look")
        assert "Технічне завдання" in text and "Спільна мета" in text and "Опір втомі 3" in text
        assert "0 з 2" in text and "Розвідки ще не було" in text
        await ok("iv", "catalogue")
        await ok("iv", "kb_facts", words=["Накатування"])
        await ok("iv", "requirement", title="Опір втомі", text="Відмов менше 30 %", closes=[1])
        ch = ["Технологія\\Метод виготовлення\\Накатування", "Стопоріння", "Змащення"]
        await refused("iv", "idea", "взаємно виключні", title="x", text="x", choices=["Покриття\\Мідне", "Покриття\\Цинкове"])
        await refused("iv", "idea", "поза допуском", title="x", text="x", choices=ch, dims={"r_n": 0.5})
        await ok("iv", "idea", title="Накатка і стопоріння", text="Стиск у западинах", choices=ch, dims={"r_n": 0.36}, parents=["В3"])
        await refused("iv", "finish", "немає жодної відкритої потреби", reason="-", wake=["am"])
        await ok("iv", "need", cls="А", text="Порахувати r_n=0.36", urgency=3)
        await ok("iv", "finish", reason="Потрібен аналіз", successor="am")
        await turn("am")
        await ok("am", "look")
        assert "117.2" in await ok("am", "calculate", dims={"r_n": 0.36}, hypothesis="Нижче на 8 %", parents=["І4"], closes=[2])
        await refused("am", "calculate", "уже відомо", dims={"r_n": 0.36}, hypothesis="-")
        await ok("am", "infer", choices=ch, dims={"r_n": 0.36})
        await ok("am", "motive", title="Обрати накатку", text="Краще за напруженнями", parents=["А5"])
        await ok("am", "need", cls="Р", text="Зафіксувати версію", urgency=2)
        await ok("am", "need", cls="Ре", text="Випробувати версію", urgency=3)
        await ok("am", "finish", reason="Час вирішувати", wake=["rk"], successor="ore")
        await turn("rk")  # виконавець, керує досі А-М
        await ok("rk", "look")
        assert "Прогноз E=" in await ok("rk", "forecast", choices=ch, dims={"r_n": 0.36})
        await refused("rk", "decide", "немає розрахунку", title="x", text="x", choices=ch, dims={"r_n": 0.3})
        await refused("rk", "finish", "лише керівник", reason="-", successor="rk")
        assert "розвідка ідеї І4" in await ok("rk", "decide", title="Накатка", text="За А5", choices=ch, dims={"r_n": 0.36}, parents=["А5"], closes=[3])
        await ok("rk", "finish", reason="Готово")
        await turn("ore")
        text = await ok("ore", "look")
        assert "Прогнози цього витка" in text and "розвідка І4" in text  # прогноз Р-К видно й протилежній парі
        await refused("ore", "evaluate", "ще не експлуатувалась", version="v1", title="x", text="x")
        assert "Q=" in await ok("ore", "operate", version="v1", text="Партія 200 шт.", closes=[4])
        await refused("ore", "operate", "уже експлуатувалась", version="v0", text="ще раз")
        await ok("ore", "add_fact", cause="Стопоріння", effect="Пошкодження\\Знос\\Зменшення", evidence=["Ре8"])
        env = Env()
        with env.tx() as db:
            n = db.execute("SELECT n FROM facts WHERE status='кандидат'").fetchone()["n"]
        await refused("ore", "judge_fact", "незалежний доказ", n=n, status="підтверджено", evidence=["Ре8"])
        await ok("ore", "judge_fact", n=n, status="спростовано", evidence=["А5"])
        assert "виток триває" in await ok("ore", "evaluate", version="v1", title="Краще за серійне", text="Q зросло", parents=["Ре8", "Р7"])
        await refused("ore", "evaluate", "уже оцінено", version="v1", title="x", text="x")
        assert "±" in await ok("ore", "operate", version="v1", text="Повторна партія")
        await refused("ore", "operate", "вже було 2 експлуатації", version="v1", text="Третя партія")
        assert "(партій 2)" in await ok("ore", "look")
        assert "виток завершено" in await ok("ore", "evaluate", version="v1", title="Підтверджено", text="Дві партії")
        await ok("ore", "finish", reason="Виток завершено")
        assert "Завершено витків: 1" in await ok("medium", "next_agents")
        assert "виток 2 з 1" in await ok("medium", "status")
        path = Path((await ok("medium", "make_report")).strip())
        assert path.stat().st_size > 3000

        # одинак: той самий цикл без керівників і потреб до інших
        Env.create(nominal_stress=127.74, seed=1, mode="solo")
        await turn("solo")
        await refused("iv", "look", "не ваш крок")
        assert "Технічне завдання" in await ok("solo", "look")
        await ok("solo", "requirement", title="Втома", text="Менше відмов", closes=[1])
        await ok("solo", "need", cls="Р", text="Собі на наступний крок")
        await ok("solo", "finish", reason="Далі рішення")
        await turn("solo")
        text = await ok("solo", "look")
        assert "Собі на наступний крок" in text and "[В3]" in text  # власні результати видно повністю
        await ok("solo", "decide", title="Накатка", text="-", choices=ch, closes=[2])
        await ok("solo", "operate", version="v1", text="Партія")
        await refused("solo", "judge_fact", "незалежний доказ", n=1, status="спростовано", evidence=["Ре5"])
        await ok("solo", "evaluate", version="v1", title="Оцінка", text="-")
        await ok("solo", "finish", reason="Готово")
        assert "Завершено витків: 1" in await ok("medium", "next_agents")
        assert "один агент" in Path((await ok("medium", "make_report")).strip()).read_text(encoding="utf-8")
        env = stagnation()
        assert env.next_agents()["launch"][0]["agent"] == "plm-iv"
        text = await ok("iv", "look")
        assert "ЗАСТІЙ" in text and "Прогноз E -> справжня E: v1" in text, text
        table = await ok("medium", "compare_runs")
        assert "змінний керівник" in table and "| один агент | справжні | 1 | 2 | 0 | 1 |" in table, table

    # закрита частина бази ніде не показана
    w = Env().world
    text = "\n".join(said)
    assert not [f for f in w.hidden if f"{f[0]} -> {f[1]}" in text]
    assert [f for f in w.visible if f"{f[0]} -> {f[1]}" in text]


def leaders():
    """Правила керівництва: втома, оскарження, постійний керівник, збій агента."""
    env = Env.create(nominal_stress=127.74)
    who = env.next_agents()["launch"][0]["agent"][4:]
    assert who == "iv"
    for cls in ("І", "А", "Р", "О"):
        env.need(who, cls, "робота", 2)
    line = []
    for _ in range(8):  # кожен хоче керувати вічно, але втомлюється
        line.append(who)
        env.finish(who, "лишаюсь", successor=who)
        who = env.next_agents()["launch"][0]["agent"][4:]
    assert len(set(line)) >= 3, line
    print("кожен називає себе, але керують:", " ".join(line))

    env = Env.create(nominal_stress=127.74, seed=2)
    env.next_agents()
    env.need("iv", "К", "терміново", 3), env.need("iv", "К", "терміново", 3), env.need("iv", "О", "дрібниця", 1)
    env.need("iv", "А", "аналіз", 1)
    env.finish("iv", "далі О-Ре", wake=["rk"], successor="iv")
    assert env.next_agents()["launch"][0]["agent"] == "plm-rk"
    env.finish("rk", "керівник не бачить ризику", claim=True)
    assert env.next_agents()["launch"][0]["agent"] == "plm-rk"  # І-В втомився, у Р-К більша напруга

    env = Env.create(nominal_stress=127.74, mode="fixed", seed=3)
    for _ in range(3):
        assert env.next_agents()["launch"][0]["agent"] == "plm-rk"
        env.finish("rk", "далі", successor="am")

    env = Env.create(nominal_stress=127.74, seed=4)
    for _ in range(3):
        assert env.next_agents()["launch"][0]["agent"] == "plm-iv"
    assert env.next_agents()["launch"][0]["agent"] != "plm-iv"  # тричі не завершив - керує інший
    try:
        env.finish("iv", "запізнився")
        raise AssertionError("мав відмовити")
    except Refusal:
        pass


def no(part, f, *a, **k):
    try:
        f(*a, **k)
    except Refusal as e:
        assert part in str(e), e
    else:
        raise AssertionError(f"мав відмовити: {part}")


ROLL, STOP, GREASE = "Технологія\\Метод виготовлення\\Накатування", "Стопоріння", "Змащення"
FRESH = ["Покриття\\Мідне", "Конструкційні елементи\\Центруючі елементи", "Матеріал\\Протекторний захист", "Конструкційні елементи\\Різьба\\Збіг"]


def two_trials():
    """Виток: дві експлуатації, одна з них - розвідка; О-Ре не будять без роботи."""
    env = Env.create(nominal_stress=127.74, seed=1)
    env.next_agents()  # починає І-В
    env.put("iv", "І", "звична", "-", dict(choices=[GREASE, ROLL, STOP], dims={}))
    fresh = env.put("iv", "І", "нова", "-", dict(choices=FRESH, dims={}))
    env.need("iv", "Ре", "випробувати", 3), env.need("iv", "Р", "зафіксувати", 3)
    no("немає версії", env.finish, "iv", "-", ["ore"], "rk")
    no("немає версії", env.finish, "iv", "-", [], "ore")
    env.finish("iv", "спершу версія, потім випробування", ["rk"], "ore")
    env.finish("rk", "нічого не зафіксував")
    got = env.next_agents()["launch"][0]  # названа О-Ре досі без версії, тож керує інший
    assert got["agent"] != "plm-ore" and "ще не має версії" in got["why"], got
    env.finish(got["agent"][4:], "-", [], "rk")
    assert env.next_agents()["launch"][0]["agent"] == "plm-rk"
    plan = [[ROLL, STOP], [ROLL, *FRESH], [ROLL, GREASE]]
    probes = [env.decide("rk", "x", "x", c, {}, [], [])[1]["probe"] for c in plan]
    assert probes == [None, fresh, None], probes
    env.finish("rk", "версії готові", [], "ore")
    assert env.next_agents()["launch"][0]["agent"] == "plm-ore"
    env.operate("ore", "v1", "-", [])
    assert not env.evaluate("ore", "v1", "x", "x", [], [])[1]  # виток триває
    no("призначена для розвідки", env.operate, "ore", "v3", "-", [])
    no("призначена для розвідки", env.operate, "ore", "v1", "повторна партія", [])
    with env.tx() as db:
        db.execute("UPDATE history SET q=99 WHERE version='v1'")
        trust = [r["trust"] for r in db.execute("SELECT trust FROM agents ORDER BY name")]
    env.operate("ore", "v2", "-", [])
    no("вже було 2 експлуатації", env.operate, "ore", "v3", "-", [])
    with env.tx() as db:  # невдала розвідка довіри не зменшує
        assert trust == [r["trust"] for r in db.execute("SELECT trust FROM agents ORDER BY name")]
    assert env.evaluate("ore", "v2", "x", "x", [], [])[1]


def stagnation():
    """Застій: Q за виток не зросла, тож керує І-В, хоч названо іншого. Повторна партія усереднюється."""
    env = Env.create(nominal_stress=127.74, seed=1)
    env.next_agents()  # починає І-В
    env.put("iv", "І", "ідея", "-", dict(choices=[ROLL, STOP, GREASE], dims={}))
    env.finish("iv", "-", [], "rk")
    assert env.next_agents()["launch"][0]["agent"] == "plm-rk"
    env.forecast("rk", [ROLL, STOP, GREASE], {})
    env.decide("rk", "x", "x", [ROLL, STOP, GREASE], {}, [], [])
    env.finish("rk", "-", [], "ore")
    assert env.next_agents()["launch"][0]["agent"] == "plm-ore"
    for _ in range(2):
        env.operate("ore", "v1", "-", [])
    with env.tx() as db:
        rows = [r["q"] for r in db.execute("SELECT q FROM history WHERE version='v1'")]
        assert len(rows) == 2 and rows[0] != rows[1], rows  # різні зразки
        assert abs(results(db)["v1"]["q"] - sum(rows) / 2) < 0.06 and results(db)["v1"]["n"] == 2
    assert env.evaluate("ore", "v1", "x", "x", [], [])[1]
    with env.tx() as db:
        assert env.growth(db) > E.GROWTH and not env.stagnant(db)
        db.execute("UPDATE history SET q=(SELECT q FROM history WHERE version='v0')+1 WHERE version='v1'")
        assert env.stagnant(db)
        env._set(db, turns=2)
    env.finish("ore", "-", [], "rk")
    got = env.next_agents()["launch"][0]
    assert got["agent"] == "plm-iv" and got["why"].startswith("застій"), got
    return env


def dims():
    """Дія розміру пропорційна використаному допуску."""
    env = Env.create(nominal_stress=127.74, seed=6)
    node = env.world.dim_nodes["d1n+"]
    share = [env.given([], {"d1n": d})[node] for d in (11.556, 11.62, 11.685)]
    assert share[0] < 0.01 and abs(share[1] - 0.5) < 0.01 and share[2] == 1, share
    e = [env.world.trial(env.given([], {"d1n": d}), env.world.causes, 1)[1]["Статична міцність"]["відмов_%"] for d in (11.556, 11.685)]
    assert e[0] > e[1] + 20, e


def coded():
    env = Env.create(nominal_stress=127.74, coded=True, seed=5)
    names = [env.world.show(c) for c in env.world.catalogue()]
    assert all(n.startswith("Чинник ") for n in names), names[:5]
    assert env.parse([names[0]], {})[0] == [env.world.node(names[0])]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    assert [E.synergy(x) for x in ((1, 5), (1, 4), (2, 3), (1, 2, 5), (1, 2, 3, 4))] == [1, 2, 5, 8, 23]  # приклади зі статті
    try:
        leaders()
        coded()
        dims()
        two_trials()
        env = stagnation()
        env.finish("iv", "-", [], "am")
        assert env.next_agents()["launch"][0]["agent"] == "plm-am"  # далі у витку знову діє названий наступник
        assert error(50) == 7 and error(0) > 0 and error(50, 800) < error(50)
        os.unlink(Path(TMP) / "current.txt")
        anyio.run(play)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print("OK")
