"""Windows 托盘图标（纯 ctypes，不依赖第三方库）。

单独开一个线程跑 Win32 消息循环，图标菜单里三项：
  打开主界面 / 快捷聊天 / 退出
线程里拿到点击后只做回调，真正的 Tk 操作由 App 放进自己的队列里执行
（Tk 不是线程安全的，不能在子线程里直接改界面）。
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading

WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_NULL = 0

NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2

NIF_MESSAGE = 0x01
NIF_ICON = 0x02
NIF_TIP = 0x04
NIF_INFO = 0x10

ID_SHOW = 1001
ID_QUICK = 1002
ID_QUIT = 1003

MF_STRING = 0x00000000
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
TPM_NONOTIFY = 0x0080

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0000
LR_DEFAULTSIZE = 0x0040

HWND_MESSAGE = wt.HWND(-3)


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uTimeoutOrVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT,
                             ctypes.c_size_t, ctypes.c_ssize_t)

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# 64 位下 lParam 是 64 位整数，不声明 argtypes 会被 ctypes 当成 32 位截断报错
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
user32.CreateWindowExW.restype = wt.HWND
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.LoadImageW.restype = wt.HANDLE
user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT,
                              ctypes.c_int, ctypes.c_int, wt.UINT]
shell32.Shell_NotifyIconW.restype = wt.BOOL
shell32.ExtractIconExW.restype = wt.UINT
shell32.ExtractIconExW.argtypes = [wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.HICON),
                                   ctypes.POINTER(wt.HICON), wt.UINT]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


class Tray:
    """用法：Tray(icon_path, on_show, on_quick, on_quit).start()"""

    def __init__(self, icon_path="", on_show=None, on_quick=None, on_quit=None):
        self.icon_path = icon_path
        self.on_show = on_show
        self.on_quick = on_quick
        self.on_quit = on_quit
        self.hwnd = None
        self.ready = False
        self._thread = None
        self._wndproc = None
        self._cls = None
        self._tip = "戏语"

    # ---------------- 对外 ----------------
    def start(self):
        if sys.platform != "win32":
            return False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        for _ in range(40):
            if self.ready:
                return True
            threading.Event().wait(0.05)
        return self.ready

    def stop(self):
        if self.hwnd:
            try:
                user32.PostMessageW(self.hwnd, wt.UINT(WM_APP + 3), wt.WPARAM(0), wt.LPARAM(0))
            except Exception:
                pass

    def notify(self, title, text):
        """右下角气泡提示。"""
        if not self.hwnd:
            return
        nid = self._nid(NIF_INFO)
        nid.szInfoTitle = (title or "戏语")[:63]
        nid.szInfo = (text or "")[:255]
        nid.dwInfoFlags = 0x01  # NIIF_INFO
        nid.uTimeoutOrVersion = 5000
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def update_tip(self, text):
        self._tip = (text or "戏语")[:127]
        if self.hwnd:
            nid = self._nid(NIF_TIP)
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    # ---------------- 内部 ----------------
    def _nid(self, flags):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAY
        nid.szTip = self._tip[:127]
        if flags & NIF_ICON:
            nid.hIcon = self._load_icon()
        return nid

    def _load_icon(self):
        h = None
        try:
            if self.icon_path and os.path.isfile(self.icon_path):
                h = user32.LoadImageW(None, self.icon_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
        except Exception:
            h = None
        if not h:
            # 从 exe 里取打包时嵌进去的图标
            try:
                large = wt.HICON()
                small = wt.HICON()
                n = shell32.ExtractIconExW(sys.executable, 0, ctypes.byref(large),
                                           ctypes.byref(small), 1)
                if n and large.value:
                    h = large
                elif n and small.value:
                    h = small
            except Exception:
                h = None
        if not h:
            try:
                h = user32.LoadIconW(None, wt.HANDLE(32512))  # IDI_APPLICATION
            except Exception:
                h = None
        return h

    def _menu(self):
        hmenu = user32.CreatePopupMenu()
        user32.AppendMenuW(hmenu, MF_STRING, ID_SHOW, "打开主界面")
        user32.AppendMenuW(hmenu, MF_STRING, ID_QUICK, "快捷聊天")
        user32.AppendMenuW(hmenu, MF_STRING, 0, None)
        user32.AppendMenuW(hmenu, MF_STRING, ID_QUIT, "退出")
        return hmenu

    def _wndproc_impl(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY:
            ev = int(lparam) & 0xFFFF
            if ev in (0x0201, 0x0202):        # WM_LBUTTONDOWN / UP
                self._fire(self.on_show)
            elif ev == 0x0204:                # WM_RBUTTONUP
                self._popup(hwnd)
            elif ev in (0x0207, 0x0205):      # dblclick
                self._fire(self.on_show)
            return 0
        if msg == WM_APP + 3:                 # 退出
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid(0)))
            user32.DestroyWindow(hwnd)
            user32.PostQuitMessage(0)
            return 0
        if msg == 0x0010:                     # WM_CLOSE
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _popup(self, hwnd):
        pos = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pos))
        hmenu = self._menu()
        user32.SetForegroundWindow(hwnd)
        cmd = user32.TrackPopupMenu(hmenu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                                    pos.x, pos.y, 0, hwnd, None)
        user32.PostMessageW(hwnd, wt.UINT(WM_NULL), wt.WPARAM(0), wt.LPARAM(0))
        user32.DestroyMenu(hmenu)
        if cmd == ID_SHOW:
            self._fire(self.on_show)
        elif cmd == ID_QUICK:
            self._fire(self.on_quick)
        elif cmd == ID_QUIT:
            self._fire(self.on_quit)

    @staticmethod
    def _fire(fn):
        if not fn:
            return
        try:
            fn()
        except Exception:
            pass

    def _run(self):
        try:
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = "XiyuTrayWnd%d" % os.getpid()
            self._wndproc = WNDPROC(self._wndproc_impl)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            user32.RegisterClassExW(ctypes.byref(wc))
            self._cls = wc
            self.hwnd = user32.CreateWindowExW(0, cls_name, "XiyuTray", 0,
                                               0, 0, 0, 0,
                                               HWND_MESSAGE, None, hinst, None)
            if not self.hwnd:
                return
            nid = self._nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
            if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                return
            nid.uTimeoutOrVersion = 5
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
            self.ready = True
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            self.ready = False
