"""检查更新 / 下载新版本 / 替换文件。

考虑到大部分用户没有代理，这里所有 GitHub 请求都会依次尝试公开加速镜像，
直连放最后。镜像地址来自公开列表：gh-proxy.com、ghfast.top、ghproxy.net、gh-proxy.net。
用户可以在设置里关掉自动检查，也可以限定「只跟大版本」。
"""
import json
import os
import platform
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

REPO = "damonuse/XiyuChat"
RELEASE_API = "https://api.github.com/repos/%s/releases/latest" % REPO
RELEASES_PAGE = "https://github.com/%s/releases/latest" % REPO

# 加速镜像：直接拼在原始链接前面即可（空字符串表示直连）
MIRRORS = [
    "https://gh-proxy.com/",
    "https://ghfast.top/",
    "https://ghproxy.net/",
    "https://gh-proxy.net/",
    "",
]

UA = "XiyuChat-Updater/1.0"


# ---------------- 基础 ----------------
def _ssl_ctx():
    try:
        return ssl.create_default_context()
    except Exception:
        return None


def _get(url, timeout=12, binary=False):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    ctx = _ssl_ctx()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        return r.read() if binary else r.read().decode("utf-8", "replace")


def fetch_via_mirrors(path, timeout=12, want_json=True):
    """path 是完整的 https://github.com/... 或 https://api.github.com/... 地址。"""
    last = None
    for prefix in MIRRORS:
        url = prefix + path
        try:
            raw = _get(url, timeout=timeout)
            if want_json:
                return json.loads(raw)
            return raw
        except Exception as e:
            last = e
            continue
    raise RuntimeError("所有线路都连不上（最后一条：%s）" % last)


def parse_version(text):
    """把 v1.0.0 / 1.2 / 1.0.0-beta 变成可比较的元组。"""
    if not text:
        return ()
    nums = re.findall(r"\d+", str(text).split("-")[0])
    return tuple(int(n) for n in nums[:4])


def is_newer(remote, local):
    a, b = parse_version(remote), parse_version(local)
    if not a or not b:
        return False
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return a > b


def is_major(remote, local):
    a, b = parse_version(remote), parse_version(local)
    return bool(a and b) and a[0] > b[0]


# ---------------- 检查 ----------------
def latest_release():
    """返回 {version, tag, name, body, assets:[{name, url, size}], html_url}。"""
    data = fetch_via_mirrors(RELEASE_API, timeout=15)
    tag = (data.get("tag_name") or "").strip()
    assets = []
    for a in data.get("assets") or []:
        assets.append({
            "name": a.get("name") or "",
            "url": a.get("browser_download_url") or "",
            "size": int(a.get("size") or 0),
        })
    return {
        "version": tag.lstrip("vV"),
        "tag": tag,
        "name": (data.get("name") or tag).strip(),
        "body": (data.get("body") or "").strip(),
        "assets": assets,
        "html_url": data.get("html_url") or RELEASES_PAGE,
    }


def should_update(info, current, policy="all"):
    """policy: off / major / all"""
    if policy == "off" or not info:
        return False
    if not is_newer(info["version"], current):
        return False
    if policy == "major":
        if is_major(info["version"], current):
            return True
        # 大版本之外，允许发布说明里明确标了「重要」的修复
        return "[重要]" in (info.get("body") or "") or "严重" in (info.get("body") or "")
    return True


def pick_asset(info, kind="update"):
    """update → 绿色包 zip；installer → 安装向导 exe。"""
    names = [a["name"] for a in info.get("assets") or []]
    arch = platform.machine().lower()
    if arch in ("arm64", "aarch64"):
        abi = "arm64"
    elif sys.maxsize <= 2 ** 32:
        abi = "x86"
    else:
        abi = "x64"
    key = "windows-%s" % abi
    for a in info.get("assets") or []:
        n = a["name"].lower()
        if kind == "installer" and n.endswith(".exe") and "setup" in n and abi in n:
            return a
    for a in info.get("assets") or []:
        n = a["name"].lower()
        if n.endswith(".zip") and key in n:
            return a
    for a in info.get("assets") or []:
        n = a["name"].lower()
        if n.endswith(".zip") and "windows" in n:
            return a
    if kind == "installer":
        for a in info.get("assets") or []:
            if a["name"].lower().endswith(".exe"):
                return a
    return None


# ---------------- 下载 ----------------
def download(asset, dest_dir=None, progress=None, timeout=30):
    """下载资产，返回本地文件路径。progress(done, total) 会被反复调用。"""
    dest_dir = dest_dir or os.path.join(tempfile.gettempdir(), "XiyuUpdate")
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, asset["name"])
    part = dest + ".part"
    last = None
    for prefix in MIRRORS:
        url = prefix + asset["url"]
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            ctx = _ssl_ctx()
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r, \
                    open(part, "wb") as f:
                total = int(r.headers.get("Content-Length") or asset.get("size") or 0)
                done = 0
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress:
                        try:
                            progress(done, total)
                        except Exception:
                            pass
            size = os.path.getsize(part)
            if asset.get("size") and size < asset["size"] * 0.98:
                raise RuntimeError("下载不完整：%d / %d" % (size, asset["size"]))
            os.replace(part, dest)
            return dest
        except Exception as e:
            last = e
            try:
                if os.path.exists(part):
                    os.remove(part)
            except Exception:
                pass
            continue
    raise RuntimeError("下载失败（最后一条：%s）" % last)


# ---------------- 替换 ----------------
def install_dir():
    """当前程序所在目录（绿色包就是解压后的目录，安装版就是安装目录）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.abspath(os.path.dirname(os.path.dirname(__file__)))


def exe_path():
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    return ""


def writable(path):
    try:
        t = os.path.join(path, ".write_test")
        with open(t, "w", encoding="utf-8") as f:
            f.write("1")
        os.remove(t)
        return True
    except Exception:
        return False


def zip_root(zip_path):
    """看压缩包里是不是套了一层目录。"""
    try:
        with zipfile.ZipFile(zip_path) as z:
            tops = {n.split("/")[0] for n in z.namelist() if n and not n.startswith("__MACOSX")}
        if len(tops) == 1:
            only = next(iter(tops))
            for n in z.namelist():
                if n.startswith(only + "/") and n.count("/") >= 2:
                    return only
    except Exception:
        pass
    return ""


def apply_update(zip_path, target=None, launch=True, pid=None, launch_args=None):
    """退出当前进程，等文件释放后解压覆盖，再重新启动。返回脚本路径。"""
    target = target or install_dir()
    exe = exe_path() or os.path.join(target, "Xiyu.exe")
    exe_name = os.path.basename(exe) or "Xiyu.exe"
    pid = pid or os.getpid()
    root = zip_root(zip_path)
    tmp = os.path.join(tempfile.gettempdir(), "XiyuUpdate", "unpack_%d" % int(time.time()))
    script = os.path.join(tempfile.gettempdir(), "XiyuUpdate", "apply_update.cmd")
    os.makedirs(os.path.dirname(script), exist_ok=True)
    src = os.path.join(tmp, root) if root else tmp
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        ":wait",
        'tasklist /FI "PID eq %d" /NH 2>nul | find /I "%s" >nul' % (pid, exe_name),
        "if not errorlevel 1 (",
        "  timeout /t 1 /nobreak >nul",
        "  goto wait",
        ")",
        "timeout /t 1 /nobreak >nul",
        'mkdir "%s" 2>nul' % tmp,
        'tar -xf "%s" -C "%s"' % (zip_path, tmp),
        'xcopy /E /Y /Q "%s\\*" "%s\\" >nul' % (src, target),
        'rd /s /q "%s" >nul 2>nul' % tmp,
        'del /f /q "%s" >nul 2>nul' % zip_path,
    ]
    if launch:
        args = (" " + launch_args) if launch_args else ""
        lines.append('start "" "%s"%s' % (exe, args))
    lines.append('del /f /q "%%~f0" >nul 2>nul')
    with open(script, "w", encoding="utf-8") as f:
        f.write("\r\n".join(lines) + "\r\n")
    subprocess.Popen(["cmd", "/c", script], cwd=os.path.dirname(script),
                     creationflags=0x00000008)  # DETACHED_PROCESS
    return script


def open_release_page():
    import webbrowser
    try:
        webbrowser.open(RELEASES_PAGE)
    except Exception:
        pass


# ---------------- 开机自启 ----------------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "XiyuChat"


def _run_key_path():
    return RUN_KEY


def autostart_enabled():
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            v, _ = winreg.QueryValueEx(k, RUN_NAME)
        return bool(v)
    except Exception:
        return False


def set_autostart(on):
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            if on:
                exe = exe_path()
                if not exe:
                    return False
                winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, '"%s" --tray' % exe)
            else:
                try:
                    winreg.DeleteValue(k, RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


# ---------------- 安装位置记录 ----------------
APP_KEY = r"Software\XiyuChat"


def remember_paths(install=None, data=None):
    if sys.platform != "win32":
        return
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, APP_KEY) as k:
            if install:
                winreg.SetValueEx(k, "InstallPath", 0, winreg.REG_SZ, install)
            if data:
                winreg.SetValueEx(k, "DataDir", 0, winreg.REG_SZ, data)
    except Exception:
        pass


def remembered_paths():
    """返回 (install_dir, data_dir)，读不到就是 (None, None)。"""
    if sys.platform != "win32":
        return None, None
    install = data = None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_KEY) as k:
            try:
                install, _ = winreg.QueryValueEx(k, "InstallPath")
            except Exception:
                pass
            try:
                data, _ = winreg.QueryValueEx(k, "DataDir")
            except Exception:
                pass
    except Exception:
        pass
    return install, data
