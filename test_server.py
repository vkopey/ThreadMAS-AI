# -*- coding: utf-8 -*-
"""Перевірка сервера через справжній MCP-клієнт (stdio). Триває близько 30 с."""
import os
import sys
from pathlib import Path

import anyio
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

SERVER = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).with_name("server.py"))],
                               env=dict(os.environ))


async def main():
    async with Client(stdio_client(SERVER)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == {"build_geometry", "compute_stress"}, names

        # розміри, на яких початкова програма зупинялась (37.123, 50.777) або давала 302 МПа (37.113);
        # r3n=3.8 - залишок зрізаного витка не повинен зливатися з муфтою (було 98 МПа)
        cases = [({}, 127.7), ({"l1n": 37.113}, 129.4), ({"l1n": 37.123}, 129.5), ({"lm": 50.777, "dm": 20.333}, 127.4),
                 ({"r3n": 3.8}, 129.4)]

        async def check(args, expected):
            r = await client.call_tool("build_geometry", args)
            assert not r.is_error, r.content
            r = await client.call_tool("compute_stress", {"model_id": r.structured_content["model_id"]})
            assert not r.is_error, r.content
            s = r.structured_content
            print(args, {k: v for k, v in s.items() if k.endswith(("mpa", "mm", "_s"))})
            assert abs(s["max_seqv_mpa"] / expected - 1) < 0.01, s

        async with anyio.create_task_group() as tg:
            for case in cases:
                tg.start_soon(check, *case)

        # помилки мають доходити до агента, а не перетворюватись на 0.0
        for tool, args in [("build_geometry", {"r3n": 9}), ("build_geometry", {"r_n": 0.9}), ("build_geometry", {"dm": -1}),
                           ("compute_stress", {"model_id": "000000000000"}),
                           ("compute_stress", {"model_id": "../threadmas"})]:
            r = await client.call_tool(tool, args)
            assert r.is_error, (tool, args)
            print("очікувана помилка:", r.content[0].text.splitlines()[0])
    print("OK")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    anyio.run(main)
