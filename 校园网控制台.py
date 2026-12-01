# -*- coding: utf-8 -*-
"""校园网控制台 v4 启动入口。

双击「scripts\启动托盘.bat」或执行：
    pythonw.exe 校园网控制台.py
    pythonw.exe 校园网控制台.py --tray
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from v4.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
