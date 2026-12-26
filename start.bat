@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 外墙精修大师（调试模式）

set "PY_EXE="
if exist "%~dp0.python_path" (
    for /f "usebackq delims=" %%P in ("%~dp0.python_path") do (
        if not defined PY_EXE if exist "%%P" set "PY_EXE=%%P"
    )
)
if defined PY_EXE (
    for %%F in ("%PY_EXE%") do (
        if /i "%%~nxF"=="pythonw.exe" if exist "%%~dpFpython.exe" set "PY_EXE=%%~dpFpython.exe"
    )
)
if not defined PY_EXE if exist "%~dp0.venv\Scripts\python.exe" set "PY_EXE=%~dp0.venv\Scripts\python.exe"
if not defined PY_EXE (
    for /f "delims=" %%I in ('where python.exe 2^>nul') do (
        if not defined PY_EXE set "PY_EXE=%%I"
    )
)

if not defined PY_EXE (
    echo [错误] 未找到可用的 Python 运行环境。
    echo 请先安装 Python 3.10+，并在当前目录运行：
    echo   python -m venv .venv
    echo   .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

if not exist "%~dp0app.py" (
    echo [错误] 未找到主程序 app.py：%cd%\app.py
    pause
    exit /b 1
)

"%PY_EXE%" "%~dp0app.py"
pause