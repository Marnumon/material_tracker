"""洛克王国材料统计器 - 程序入口。

阶段1.5：手动多截图调试模式。
- Ctrl+Alt+S      截一张
- Ctrl+Alt+Enter  结束本次截图，打印总数，并自动开启新一轮
- Ctrl+C          退出程序
"""

import time

from modules import capture


def main() -> None:
    """程序主入口。"""
    print("洛克王国材料统计器 - 阶段1.5（手动多截图）")
    print("使用说明：")
    print("  Ctrl+Alt+S      截一张")
    print("  Ctrl+Alt+Enter  结束本次截图，打印总数")
    print("  Ctrl+C          退出程序")
    print()

    listener, _session = capture.start_manual_capture_hotkey()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n正在退出...")
    finally:
        try:
            listener.stop()
        except Exception:
            pass
        print("已退出")


if __name__ == "__main__":
    main()