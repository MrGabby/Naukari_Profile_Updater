@echo off
set DIR=%~dp0
if exist "%DIR%.venv\Scripts\python.exe" (
    "%DIR%.venv\Scripts\python.exe" "%DIR%test_ollama.py" %*
) else (
    python "%DIR%test_ollama.py" %*
)
