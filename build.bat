@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [build] 未找到 .venv，正在用 Python 3.10 创建虚拟环境...
    py -3.10 -m venv .venv
    if errorlevel 1 goto :fail
    echo [build] 安装依赖...
    ".venv\Scripts\python.exe" -m pip install -i https://pypi.org/simple -r requirements-build.txt
    if errorlevel 1 goto :fail
)

".venv\Scripts\python.exe" build.py %*
if errorlevel 1 goto :fail
exit /b 0

:fail
echo [build] 打包失败
exit /b 1
