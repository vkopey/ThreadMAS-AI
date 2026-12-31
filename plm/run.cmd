@echo off
rem MCP server launcher: run.cmd medium, iv, am, rk, ore or solo
rem PLM_PYTHON: Python 3.11+ with the mcp package; default is python from PATH
if not defined PLM_PYTHON set "PLM_PYTHON=python"
"%PLM_PYTHON%" "%~dp0plm_server.py" --role %1
