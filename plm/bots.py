# -*- coding: utf-8 -*-
"""Боти без мовної моделі грають у тому самому середовищі за тими самими правилами (табл. 7 статті).

    python bots.py          усі режими, поділи 1-3, близько 1 хв

Уміння в усіх ботів однакове: читають усю норму протоколів, вибирають чинники за прогнозом, розміри беруть
на межі допуску. Режими відрізняються лише строком і обміном записами. Запуски йдуть у тимчасовій папці.
"""
import os
import shutil
import statistics as st
import sys
import tempfile
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import env as E  # noqa: E402

DIMS = {"d1n": 11.685, "l2n": 16.0, "lm": 51.5, "r3n": 3.8, "r_n": 0.36}
STRESS0, STRESS = 127.74, 118.15  # МСЕ: номінальні розміри і DIMS, МПа
MODES = {("team", 2): "Команда", ("solo", 2): "Один бот, той самий строк",
         ("solo", 5): "Один бот, та сама праця", ("apart", 1): "Чотири боти без спілкування"}


def study(env, agent):
    """Читає протоколи до кінця денної норми і записує, що діє, а що ні."""
    while True:
        try:
            take, _ = env.archive(agent, E.PROTOCOLS)
        except E.Refusal:
            return
        acts, idle = [], []
        for n in take:
            for x in env.world.reports[n - 1]["rows"]:
                (acts if x["seen"] - x["control"] > 0.35 * x["of"] else idle).append(x["key"])
        env.record(agent, acts, idle)


def design(env, agent, joints):
    """Для кожного з'єднання додає по одному чиннику, поки прогноз зростає."""
    w, geometry = env.world, env.world.dims_to_nodes(DIMS, env.nominal)
    with env.tx() as db:
        strengths, proven = env.strengths(db, agent), env.proven(db, agent)
    known = [c for c in w.catalogue() if c in proven]
    pool, limit = set(), env.limit()

    def forecast(joint, choices):
        return w.trial(joint, {**dict.fromkeys(choices, 1), **geometry}, strengths, 1, 40)[0]

    for j in joints:
        chosen, candidates = [], known
        best = forecast(j, chosen)
        for _ in range(6):
            options = [(forecast(j, chosen + [x]), x) for x in candidates if x not in chosen
                       and (len(pool | set(chosen)) < limit or x in pool) and not w.check_choices(chosen + [x])]
            if not options or max(options)[0] <= best:
                break
            best, x = max(options)
            chosen.append(x)
            candidates = [x for _, x in sorted(options, reverse=True)[:25]] + [x for x in pool if x in proven]
        pool |= set(chosen)
        env.decide(agent, j, "бот", "бот", [w.show(c) for c in chosen], DIMS, [], [])


def play(task):
    mode, days, seed = task
    E.RUNS = Path(tempfile.mkdtemp(prefix="bots_"))
    try:
        env = E.Env.create(mode=mode, days=days, turns=2, seed=seed, nominal_stress=STRESS0)
        while "stop" not in (step := env.next_agents()):
            agents = [x["agent"][4:] for x in step["launch"]]
            lead = step["launch"][0]["role"] == "керівник"
            if env.meta["turn"] == 1 and env.meta["day"] == 1:  # один готовий розрахунок МСЕ на всіх
                data = dict(dims=env.check_dims(DIMS), stress=STRESS, root=0, groove=0, model_id="bot")
                env.put("am" if "am" in agents else "solo", "А", "бот", "бот", data)
            for a in agents:
                study(env, a)
            last = env.meta["day"] == env.meta["days"]
            for a in agents:
                if last:
                    design(env, a, env.scope(a, lead))
                    if lead:
                        env.operate(a)
                        env.evaluate(a, "бот", "бот", [], [])
                env.finish(a, "бот")
        with env.tx() as db:
            return task, list(env.family(db).values()), db.execute("SELECT COUNT(DISTINCT protocol) FROM reads").fetchone()[0]
    finally:
        shutil.rmtree(E.RUNS, ignore_errors=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with Pool(min(12, os.cpu_count() or 1)) as pool:
        results = pool.map(play, [(*m, seed) for m in MODES for seed in (1, 2, 3)], chunksize=1)
    print("Режим | протоколів | серійні | виток 1 | виток 2 | виток 2 на поділах 1 / 2 / 3")
    for m, name in MODES.items():
        rows = [r for r in results if r[0][:2] == m]
        q = [st.mean(r[1][t] for r in rows) for t in range(3)]
        print(name, round(st.mean(r[2] for r in rows)), *(f"{x:.1f}" for x in q), " / ".join(f"{r[1][2]:.1f}" for r in rows), sep=" | ")
