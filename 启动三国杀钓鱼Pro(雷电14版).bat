@echo off
title 三国杀钓鱼Pro (雷电模拟器14版)
cd /d "C:\Users\Administrator\.gemini\antigravity\scratch\sgs-pro-fisher"
set "VENV_DIR=C:\Users\Administrator\.gemini\antigravity\scratch\sgs-auto-fish\.venv\Scripts"

:: 无参数双击启动时：使用 pythonw.exe 直接弹出可视化前端 UI，不残留命令行黑框
if "%~1"=="" (
    if exist "%VENV_DIR%\pythonw.exe" (
        start "" "%VENV_DIR%\pythonw.exe" main.py
        exit /b 0
    )
)

:: 带命令行参数（如 --cli / --self-test / --env-check）时在控制台运行
if exist "%VENV_DIR%\python.exe" (
    "%VENV_DIR%\python.exe" main.py %*
) else (
    python main.py %*
)
echo.
echo 程序已退出，错误码: %errorlevel%
pause
