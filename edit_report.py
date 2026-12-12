"""可编辑报告页命令行入口：python edit_report.py [选项]。"""

from __future__ import annotations

import sys

from report_editor import main

if __name__ == "__main__":
    sys.exit(main())
