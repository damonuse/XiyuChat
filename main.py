"""戏语 · 启动入口。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _enable_x11_threads():
    """Linux 下先初始化 X11 线程，避免 Tk 在部分桌面环境里多线程崩溃。"""
    if not sys.platform.startswith("linux"):
        return
    try:
        import ctypes
        ctypes.CDLL("libX11.so.6").XInitThreads()
    except Exception:
        pass


def _args():
    """Windows 托盘相关启动参数：--tray（开机自启，直接进托盘）/ --update（更新后静默拉起）。"""
    argv = sys.argv[1:]
    hidden = "--tray" in argv or "--minimized" in argv or "--update" in argv
    if "--update" in argv:
        try:
            # 更新完成后自动清掉临时包
            import glob
            import tempfile
            for p in glob.glob(os.path.join(tempfile.gettempdir(), "XiyuUpdate", "*.zip")):
                try:
                    os.remove(p)
                except Exception:
                    pass
        except Exception:
            pass
    return hidden


_enable_x11_threads()

from xiyu_ui import terms
from xiyu_ui.app import main

if __name__ == "__main__":
    hidden = _args()
    terms.gate()
    main(start_hidden=hidden)
