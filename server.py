# -*- coding: utf-8 -*-
"""MCP-сервер ThreadMAS: геометрія і напруження різьбового з'єднання насосних штанг.

Сервер працює на Python 3.11 (пакет mcp 2.x), а розрахунки - на Python 3.8
(cadquery, pycalculix), тому кожен розрахунок виконується окремим процесом worker.py.
Кожен виклик має власну папку, тож агенти можуть рахувати паралельно.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Annotated, Any

import anyio
from pydantic import BaseModel, Field

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "threadmas"))
import gost13877  # noqa: E402  номінальні значення параметрів (чистий Python)

LOCAL = HERE / "local.json"  # шляхи до програм на цьому комп'ютері, зразок - local.example.json
PATHS = json.loads(LOCAL.read_text(encoding="utf-8")) if LOCAL.is_file() else {}


def program(name: str, default: str) -> str:
    """Шлях до програми: змінна середовища THREADMAS_<NAME>, потім local.json, потім default."""
    return os.environ.get(f"THREADMAS_{name.upper()}") or PATHS.get(name) or default


WORKER_PYTHON = program("python", sys.executable)
MODELS_DIR = Path(os.environ.get("THREADMAS_MODELS", HERE / "models"))
TIMEOUT = float(os.environ.get("THREADMAS_TIMEOUT", 200))  # с, на один розрахунок
MAX_JOBS = int(os.environ.get("THREADMAS_MAX_JOBS", 6))  # одночасних розрахунків

jobs = anyio.Semaphore(MAX_JOBS)

# повідомлення ccx у worker.log -> пояснення для агента
CCX_HINTS = {
    "nonpositive jacobian": (
        "gmsh створив вироджений скінченний елемент, напруження для цих розмірів невідоме. "
        "Спробуйте трохи інші розміри"),
}

mcp = MCPServer(
    "threadmas",
    title="ThreadMAS",
    instructions=(
        "Аналіз муфтового різьбового з'єднання насосних штанг (ГОСТ 13877-96) в аварійному випадку: зусилля "
        "згвинчування втрачено, стик між буртом і муфтою розкритий, навантаження передає лише різьба. "
        "Спочатку викличте build_geometry і отримайте model_id, потім передайте його в "
        "compute_stress. Радіальні розміри задаються РАДІУСАМИ, а не діаметрами, усе в мм. "
        "Виклики незалежні, їх можна виконувати паралельно."),
)


class Geometry(BaseModel):
    model_id: str = Field(description="Ідентифікатор моделі для compute_stress")
    dxf_path: str = Field(description="Файл DXF з осьовим перерізом з'єднання")
    parameters: dict[str, float] = Field(description="Усі використані розміри, мм")
    elapsed_s: float


class Stress(BaseModel):
    model_id: str
    max_seqv_mpa: float = Field(description="Максимальне еквівалентне напруження за Мізесом у ніпелі "
                                            "(більше з root і groove), МПа. Основний результат")
    root_seqv_mpa: float = Field(description="Максимум у западинах різьби ніпеля (радіус r_n), МПа")
    root_y_mm: float = Field(description="Осьова координата цієї западини, мм (0 - вільний торець ніпеля)")
    groove_seqv_mpa: float = Field(description="Максимум у зарізьбовій канавці ніпеля (радіус r3n), МПа")
    model_seqv_mpa: float = Field(description="Максимум у всій моделі разом із гострими кутами муфти, МПа. "
                                              "Залежить від сітки, для порівняння варіантів не придатний")
    parameters: dict[str, float] = Field(description="Розміри моделі, мм")
    results_dir: str = Field(description="Папка з файлами CalculiX (model.inp, model.frd) і worker.log")
    elapsed_s: float


async def run_worker(task: str, job_dir: Path) -> dict[str, Any]:
    """Запускає worker.py і повертає його result.json або піднімає ToolError."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH")}
    env["PYTHONIOENCODING"] = "utf-8"
    env.update({f"THREADMAS_{name.upper()}": program(name, name) for name in ("gmsh", "ccx", "cgx")})
    log_path = job_dir / "worker.log"
    async with jobs:
        with open(log_path, "wb") as log:
            # stdin/stdout сервера зайняті протоколом MCP, тому дочірній процес їх не успадковує
            process = await anyio.open_process(
                [WORKER_PYTHON, str(HERE / "worker.py"), task, str(job_dir)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env,
                creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                with anyio.fail_after(TIMEOUT):
                    await process.wait()
            except TimeoutError:
                raise ToolError(f"Розрахунок перевищив {TIMEOUT:g} с і був зупинений. Журнал: {log_path}")
            finally:
                if process.returncode is None:  # тайм-аут або скасування клієнтом
                    # разом із gmsh і ccx, які запустив worker
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                                   stdin=subprocess.DEVNULL, capture_output=True)
    try:
        result = json.loads((job_dir / "result.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ToolError(f"Процес розрахунку аварійно завершився (код {process.returncode}). Журнал: {log_path}")
    if not result["ok"]:
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        error = next((hint for text, hint in CCX_HINTS.items() if text in log_text), result["error"])
        raise ToolError(f"{error}. Журнал: {log_path}")
    return result


def dim(name: str, text: str) -> Any:
    return Field(default=None, gt=0, description=f"{text}, мм. За замовчуванням {getattr(gost13877, name):g}")


@mcp.tool(title="Побудувати геометрію з'єднання",
          annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False))
async def build_geometry(
    r_n: Annotated[float | None, dim("r_n", "Радіус западин різьби ніпеля")] = None,
    r3n: Annotated[float | None, dim("r3n", "Радіус скруглень зарізьбової канавки ніпеля")] = None,
    dm: Annotated[float | None, dim("dm", "Зовнішній РАДІУС муфти")] = None,
    dn: Annotated[float | None, dim("dn", "РАДІУС бурта ніпеля")] = None,
    d1n: Annotated[float | None, dim("d1n", "РАДІУС зарізьбової канавки ніпеля")] = None,
    l1n: Annotated[float | None, dim("l1n", "Довжина ніпеля")] = None,
    l2n: Annotated[float | None, dim("l2n", "Довжина зарізьбової канавки")] = None,
    l4n: Annotated[float | None, dim("l4n", "Довжина ніпеля з буртом")] = None,
    d_n: Annotated[float | None, dim("d_n", "Зовнішній РАДІУС різьби ніпеля")] = None,
    d2_n: Annotated[float | None, dim("d2_n", "Середній РАДІУС різьби ніпеля")] = None,
    d1_n: Annotated[float | None, dim("d1_n", "Внутрішній РАДІУС різьби ніпеля")] = None,
    p_n: Annotated[float | None, dim("p_n", "Крок різьби ніпеля")] = None,
    d_m: Annotated[float | None, dim("d_m", "Зовнішній РАДІУС різьби муфти")] = None,
    d2_m: Annotated[float | None, dim("d2_m", "Середній РАДІУС різьби муфти")] = None,
    d1_m: Annotated[float | None, dim("d1_m", "Внутрішній РАДІУС різьби муфти")] = None,
    d1m: Annotated[float | None, dim("d1m", "Внутрішній РАДІУС опорної поверхні муфти")] = None,
    p_m: Annotated[float | None, dim("p_m", "Крок різьби муфти")] = None,
    lm: Annotated[float | None, dim("lm", "ПОЛОВИНА довжини муфти")] = None,
) -> Geometry:
    """Будує в CadQuery осьовий переріз муфтового різьбового з'єднання насосних штанг
    і зберігає його у DXF. Кут профілю різьби 60 градусів.
    Незадані розміри беруться з ГОСТ 13877-96 (штанга 19 мм).
    Повертає model_id для compute_stress. Триває кілька секунд."""
    given = dict(r_n=r_n, r3n=r3n, dm=dm, dn=dn, d1n=d1n, l1n=l1n, l2n=l2n, l4n=l4n, d_n=d_n, d2_n=d2_n, d1_n=d1_n,
                 p_n=p_n, d_m=d_m, d2_m=d2_m, d1_m=d1_m, d1m=d1m, p_m=p_m, lm=lm)
    params = {k: getattr(gost13877, k) if v is None else v for k, v in given.items()}
    start = time.monotonic()
    model_id = uuid.uuid4().hex[:12]
    model_dir = MODELS_DIR / model_id
    model_dir.mkdir(parents=True)
    (model_dir / "params.json").write_text(json.dumps(params), encoding="utf-8")
    await run_worker("geometry", model_dir)
    return Geometry(model_id=model_id, dxf_path=str(model_dir / "model.dxf"), parameters=params,
                    elapsed_s=round(time.monotonic() - start, 1))


@mcp.tool(title="Обчислити напруження",
          annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False))
async def compute_stress(
    model_id: Annotated[str, Field(pattern=r"^[0-9a-f]{12}$", description="model_id, отриманий від build_geometry")],
) -> Stress:
    """Обчислює методом скінченних елементів (pycalculix, CalculiX) максимальні еквівалентні
    напруження за Мізесом у ніпелі моделі, створеної build_geometry: у западинах різьби і в
    зарізьбовій канавці. Модель відповідає аварійному випадку - втраті зусилля
    згвинчування: між буртом ніпеля і торцем муфти зазор 0,1 мм, контакту в стику немає, усе навантаження
    йде через різьбу. Модель осесиметрична, лінійно-пружна (сталь); на торець ніпеля діє тиск 10 МПа,
    середній переріз муфти закріплено. Похибка сітки близько 1 %. Зазвичай триває 20-30 с."""
    model_dir = MODELS_DIR / model_id
    if not (model_dir / "model.dxf").is_file():
        raise ToolError(f"Модель {model_id} не знайдено. Спочатку викличте build_geometry.")
    start = time.monotonic()
    job_dir = model_dir / f"stress_{uuid.uuid4().hex[:8]}"
    job_dir.mkdir()
    for name in ("params.json", "model.dxf"):
        shutil.copy(model_dir / name, job_dir)
    result = await run_worker("stress", job_dir)
    params = json.loads((job_dir / "params.json").read_text(encoding="utf-8"))
    root, groove, model = (round(result[k]["seqv"] / 1e6, 2) for k in ("root", "groove", "model"))
    return Stress(model_id=model_id, max_seqv_mpa=max(root, groove), root_seqv_mpa=root,
                  root_y_mm=round(result["root"]["y"], 2), groove_seqv_mpa=groove, model_seqv_mpa=model, parameters=params,
                  results_dir=str(job_dir), elapsed_s=round(time.monotonic() - start, 1))


if __name__ == "__main__":
    sys.stderr.reconfigure(encoding="utf-8")  # журнал сервера
    mcp.run()  # stdio
