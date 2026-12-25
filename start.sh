#!/bin/sh
cd "$(dirname "$0")"
echo "正在启动校园自习室预约管理系统..."
python3 app.py --port 8000
