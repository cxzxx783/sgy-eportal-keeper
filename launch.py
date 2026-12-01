# -*- coding: utf-8 -*-
"""ASCII 名字的启动垫片。

为什么不直接用 校园网控制台.py：
.bat 里出现中文路径时，cmd 会按系统代码页解析，把中文拆成命令报错，
双击后窗口一闪就退，看起来像「点了没反应」。这个文件名全英文，
bat 里只出现它，中文路径靠 %~dp0 在运行时展开，就不会被解析坏。
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from v4.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
