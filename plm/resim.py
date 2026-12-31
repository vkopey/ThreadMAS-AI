# -*- coding: utf-8 -*-
"""Повторне випробування готових версій на нових партіях зразків (табл. 5 і розділи 4.4, 4.5 статті).

    python resim.py [партій]     за замовчуванням 40, близько 1 хв

Для кожного запуску за правилами 3: середня Q сімейства на нових партіях, її розкид від партії до партії і Q,
якби без затягування діяли всі заходи з літератури (на половині партій).
"""
import json
import os
import sqlite3
import statistics as st
import sys
from functools import lru_cache
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from env import RULES, RUNS, W_E, W_S  # noqa: E402
from world import P_EDGE, World  # noqa: E402


def meta(path):
    db = sqlite3.connect(path)
    try:
        return {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM meta")}
    finally:
        db.close()


@lru_cache(maxsize=2)
def world(scenario, seed):
    w = World(scenario, seed)
    return w, {k: v[0] for k, v in w.sc["dims"].items()}, dict.fromkeys(w.causes, P_EDGE)


def batch(task):
    """Q сімейства на партії k: (справжній світ, усі заходи діють або None)."""
    scenario, seed, versions, k, book = task
    w, nominal, every = world(scenario, seed)
    q = q_book = 0
    for joint, choices, dims, s in versions:
        given, n = {**dict.fromkeys(choices, 1), **w.dims_to_nodes(dims, nominal)}, int(joint[1])
        q += W_E * w.operate(joint, given, 900000 + 17 * k + n)[0] + W_S * s
        if book:
            q_book += W_E * w.trial(joint, given, every, 700000 + 17 * k + n)[0] + W_S * s
    return q / len(versions), q_book / len(versions) if book else None


def versions(path, turn):
    """[(з'єднання, чинники, розміри, S)] - що випробовували на цьому витку."""
    db = sqlite3.connect(path)
    try:
        rows = db.execute("SELECT joint,data,s FROM history WHERE turn=? ORDER BY joint", (turn,)).fetchall()
    finally:
        db.close()
    return [(j, d["choices"], d["dims"], s) for j, d, s in ((j, json.loads(d), s) for j, d, s in rows)]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    batches = int(sys.argv[1]) if sys.argv[1:] else 40
    jobs = [(p, m, t) for p in sorted(RUNS.glob("*/plm.db")) if (m := meta(p)).get("rules") == RULES and not m["coded"]
            for t in range(1, m["turns"] + 1)]
    tasks = [(m["scenario"], m["seed"], versions(p, t), k, k < batches // 2) for p, m, t in jobs for k in range(batches)]
    print("Запуск | режим | поділ | виток | Q на нових партіях | розкид | Q, якби діяли всі заходи")
    with Pool(min(12, os.cpu_count() or 1)) as pool:
        results = pool.map(batch, tasks, chunksize=4)
    for i, (p, m, t) in enumerate(jobs):
        rows = results[i * batches:(i + 1) * batches]
        real, book = [r[0] for r in rows], [r[1] for r in rows if r[1] is not None]
        print(p.parent.name, m["mode"], m["seed"], t, *(f"{x:.2f}" for x in (st.mean(real), st.stdev(real), st.mean(book))), sep=" | ")
