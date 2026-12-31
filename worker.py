# -*- coding: utf-8 -*-
"""Виконує один розрахунок ThreadMAS в окремому процесі (Python 3.8 з cadquery і pycalculix).

Запускається сервером server.py:
    python.exe worker.py geometry|stress <папка завдання>

Читає <папка>/params.json, пише <папка>/result.json:
    {"ok": true, ...} або {"ok": false, "error": "..."}
"""
import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "threadmas"))
NAME = "model"  # файли model.dxf, model.inp, model.frd ...


def load_params():
    import gost13877 as p
    with open("params.json", encoding="utf-8") as f:
        for key, value in json.load(f).items():
            setattr(p, key, value)
    return p


def geometry(p):
    import run_cq2
    try:
        run_cq2.run(p, NAME)
    except Exception as e:
        raise RuntimeError(
            "cadquery не змогла побудувати геометрію: розміри несумісні між собою "
            "(наприклад, завеликий r3n чи r_n або замалий dm, невідповідні радіуси різьби). Причина: %s" % e) from e
    if not os.path.isfile(NAME + ".dxf"):
        raise RuntimeError("cadquery не створив файл DXF")
    return {}


def stress(p):
    import run_pyccx3
    r = run_pyccx3.analyze(p, NAME)
    r["max_seqv_pa"] = max(r["root"]["seqv"], r["groove"]["seqv"])  # як run_pyccx3.run()
    return r


if __name__ == "__main__":
    task, job_dir = sys.argv[1:]
    os.chdir(job_dir)
    try:
        result = dict({"geometry": geometry, "stress": stress}[task](load_params()), ok=True)
    except Exception as e:
        traceback.print_exc()
        result = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    with open("result.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)
