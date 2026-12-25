@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动校园自习室预约管理系统...
python app.py --port 8000
pause
