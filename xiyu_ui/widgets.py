"""通用小组件：Canvas 圆角按钮，以及跨线程回调队列。"""
import queue
import tkinter as tk
import tkinter.font as tkfont

from .theme import C_ACCENT, font, round_rect

# 子线程不许碰 Tk。所有"算完了要更新界面"的回调都走这个队列，
# 由主线程上的一个定时泵取出来执行——不是重试 after，是真的入队。
_UI_QUEUE = queue.Queue()
_PUMP_STARTED = False


def ui_pump_start(root, interval=40):
    """在主线程里调用一次，把界面回调泵挂到 root 上。

    App.__init__ 和安装向导的 __init__ 各调一次；同一个 root 重复调用无害。
    """
    global _PUMP_STARTED
    _PUMP_STARTED = True
    _schedule(root, interval)


def _schedule(root, interval):
    try:
        root.after(interval, lambda: _drain(root, interval))
    except Exception:
        pass


def _drain(root, interval):
    for _ in range(200):
        try:
            fn = _UI_QUEUE.get_nowait()
        except queue.Empty:
            break
        try:
            fn()
        except Exception as e:
            try:
                from xiyu_core import updater
                updater.log("界面回调出错：%r" % (e,))
            except Exception:
                pass
    _schedule(root, interval)


def ui_call(widget, fn=None, tries=None):
    """子线程把回调交给主线程执行。

    兼容两种写法：ui_call(self, fn) / ui_call(self.root, fn)。
    以前是直接调 widget.after(0, fn)，会抛 RuntimeError: main thread is not in
    main loop，重试 3 次还失败就静默丢掉——余额、测试连接的结果永远不显示，
    还没有一行日志。现在是入队，等主线程的泵来取。
    """
    if fn is None:
        fn = widget
    if not callable(fn):
        return False
    _UI_QUEUE.put(fn)
    if not _PUMP_STARTED:
        # 极端情况（泵没启动就有人要用）：退回到一次性 after，至少还有机会显示
        try:
            target = widget if hasattr(widget, "after") else None
            if target is not None:
                target.after(0, fn)
                return True
        except Exception:
            pass
        return False
    return True


def _parent_bg(master, fallback="#F5F6FA"):
    try:
        return master.cget("bg")
    except Exception:
        return fallback


class RoundButton(tk.Canvas):
    def __init__(self, master, text, command=None, bg=C_ACCENT, fg="#FFFFFF",
                 hover=None, parent_bg=None, height=34, padx=18, radius=None,
                 font_spec=None, outline=""):
        self._font = tkfont.Font(font=font_spec or font(10, bold=True))
        self._text = text
        self._cmd = command
        self._bg = bg
        self._fg = fg
        self._hover = hover or _shade(bg, -12)
        self._radius = radius if radius is not None else height / 2
        self._outline = outline
        self._enabled = True
        w = self._font.measure(text) + padx * 2
        super().__init__(master, width=w, height=height,
                         bg=parent_bg or _parent_bg(master),
                         highlightthickness=0, bd=0, cursor="hand2")
        self._draw()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    # ---------- 绘制 ----------
    def _draw(self):
        self.delete("all")
        w = int(self["width"])
        h = int(self["height"])
        if not self._enabled:
            fill, fg = "#DCE0E8", "#FFFFFF"
        elif getattr(self, "_pressed", False):
            fill, fg = _shade(self._bg, -18), self._fg
        elif getattr(self, "_active", False):
            fill, fg = self._hover, self._fg
        else:
            fill, fg = self._bg, self._fg
        round_rect(self, 0.5, 0.5, w - 0.5, h - 0.5, r=self._radius,
                   fill=fill, outline=self._outline)
        self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=self._font)

    # ---------- 状态 ----------
    def set_enabled(self, enabled: bool):
        self._enabled = bool(enabled)
        self.configure(cursor="hand2" if enabled else "arrow")
        self._draw()

    def set_text(self, text):
        self._text = text
        self._draw()

    # ---------- 事件 ----------
    def _on_enter(self, _e):
        self._active = True
        self._draw()

    def _on_leave(self, _e):
        self._active = False
        self._pressed = False
        self._draw()

    def _on_press(self, _e):
        if not self._enabled:
            return
        self._pressed = True
        self._draw()

    def _on_release(self, e):
        if not self._enabled:
            return
        self._pressed = False
        inside = 0 <= e.x <= int(self["width"]) and 0 <= e.y <= int(self["height"])
        self._draw()
        if inside and self._cmd:
            self._cmd()


def _shade(color, delta):
    try:
        color = color.lstrip("#")
        r, g, b = int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)
        r = max(0, min(255, r + delta))
        g = max(0, min(255, g + delta))
        b = max(0, min(255, b + delta))
        return "#%02X%02X%02X" % (r, g, b)
    except Exception:
        return color
