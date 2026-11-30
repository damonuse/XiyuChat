"""检查更新 / 下载新版本 / 替换文件。

考虑到大部分用户没有代理，这里所有 GitHub 请求都会依次尝试公开加速镜像，
直连放最后。镜像地址来自公开列表：gh-proxy.com、ghfast.top、ghproxy.net、gh-proxy.net。
用户可以在设置里关掉自动检查，也可以限定「只跟大版本」。
"""
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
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


def _arch():
    a = platform.machine().lower()
    if a in ("arm64", "aarch64"):
        return "arm64"
    if a in ("i386", "i686", "x86"):
        return "x86"
    return "x64"


def pick_asset(info, kind="update"):
    """按当前系统挑更新包：

    Windows → 绿色包 zip（installer 档挑 Setup exe）
    Linux   → linux-x64 / linux-arm64 的 tar.gz
    macOS   → macos-arm64 / macos-x64 的 dmg
    """
    assets = info.get("assets") or []
    arch = _arch()
    if sys.platform == "win32":
        for a in assets:
            n = a["name"].lower()
            if kind == "installer" and n.endswith(".exe") and "setup" in n and arch in n:
                return a
        for a in assets:
            n = a["name"].lower()
            if n.endswith(".zip") and "windows-%s" % arch in n:
                return a
        for a in assets:
            n = a["name"].lower()
            if n.endswith(".zip") and "windows" in n:
                return a
        if kind == "installer":
            for a in assets:
                if a["name"].lower().endswith(".exe"):
                    return a
        return None
    if sys.platform.startswith("linux"):
        for a in assets:
            n = a["name"].lower()
            if n.endswith(".tar.gz") and ("linux-%s" % arch) in n:
                return a
        for a in assets:
            n = a["name"].lower()
            if n.endswith(".tar.gz") and "linux" in n:
                return a
        return None
    if sys.platform == "darwin":
        for a in assets:
            n = a["name"].lower()
            if n.endswith(".dmg") and ("macos-%s" % arch) in n:
                return a
        for a in assets:
            n = a["name"].lower()
            if n.endswith(".dmg"):
                return a
        return None
    return None


# ---------------- 下载 ----------------
def download(asset, dest_dir=None, progress=None, timeout=30):
    """下载资产，返回本地文件路径。progress(done, total) 会被反复调用。

    - 已经下好的包（大小对得上）直接复用，不重复下：多开几个窗口时不会再一起去抢同一个文件。
    - 临时文件带 pid，避免两个进程写同一个 .part 撞出 WinError 32。
    """
    dest_dir = dest_dir or os.path.join(tempfile.gettempdir(), "XiyuUpdate")
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, asset["name"])
    want = int(asset.get("size") or 0)
    try:
        if os.path.exists(dest) and (not want or os.path.getsize(dest) >= want * 0.98):
            if progress:
                try:
                    progress(os.path.getsize(dest), want or os.path.getsize(dest))
                except Exception:
                    pass
            return dest
    except Exception:
        pass
    part = dest + ".%d.part" % os.getpid()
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
            if getattr(e, "winerror", 0) == 32 or isinstance(e, PermissionError):
                part = dest + ".%d.%d.part" % (os.getpid(), int(time.time()) % 1000)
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


APPLY_MARK = os.path.join(tempfile.gettempdir(), "XiyuUpdate", "last_apply.txt")


def note_apply(version):
    """替换脚本已经拉起来了，记一笔；换成功了版本号会变，下次启动就对不上了。"""
    try:
        os.makedirs(os.path.dirname(APPLY_MARK), exist_ok=True)
        with open(APPLY_MARK, "w", encoding="utf-8") as f:
            f.write("%s|%d" % (version, int(time.time())))
    except Exception:
        pass


def clear_apply_mark():
    try:
        os.remove(APPLY_MARK)
    except Exception:
        pass


def pending_apply_retry(current_version, within=1800):
    """上次拉起了替换、但半小时内还是同一个版本号 → 那次没换成功。

    这时候别一启动又自动更新，否则旧实例每次开机失败一次，日志里能看到
    一轮接一轮的 apply，永远修不好。
    """
    try:
        with open(APPLY_MARK, encoding="utf-8") as f:
            ver, ts = f.read().strip().split("|")
        ts = int(ts)
    except Exception:
        return False
    if ver != str(current_version):
        clear_apply_mark()
        return False
    if time.time() - ts > within:
        clear_apply_mark()
        return False
    return True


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


def _layout(target):
    target = os.path.abspath(target)
    parent, leaf = os.path.split(target)
    return parent, leaf, os.path.join(parent, "." + leaf + ".new"), os.path.join(parent, "." + leaf + ".old_")


def extract_to_stage(zip_path, target=None):
    """把新版本解压到安装目录同级的隐藏目录，返回 (stage, src, exe 大小)。

    解压放在 Python 里做：以前交给 PowerShell 的 Expand-Archive，正常窗口里跑没事，
    但被 CREATE_NO_WINDOW 拉起的无控制台进程解压中文文件名会报"找不到路径"，
    整次更新直接死在这一步。zipfile 走 Unicode API，不受这个影响。
    """
    target = target or install_dir()
    parent, leaf, stage, _bak = _layout(target)
    if os.path.isdir(stage):
        shutil.rmtree(stage, ignore_errors=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(stage)
    root = zip_root(zip_path)
    src = os.path.join(stage, root) if root else stage
    size = os.path.getsize(os.path.join(src, "Xiyu.exe"))
    return stage, src, size


def copy_tree_now(src, target, skip=("Xiyu.exe",)):
    """在程序自己还开着的时候，先把能换的文件都换掉（Xiyu.exe 除外，它被自己锁着）。

    Python 的 shutil 走 Unicode API，也不会因为一个文件失败就放弃整批；
    换不动的（比如正在用的 dll）记下来交给退出后的脚本再试一次。
    """
    failed = []
    for dirpath, _dirs, files in os.walk(src):
        for name in files:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, src)
            if rel in skip:
                continue
            dst = os.path.join(target, rel)
            try:
                if os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(full):
                    continue
            except Exception:
                pass
            d = os.path.dirname(dst)
            try:
                if d and not os.path.isdir(d):
                    os.makedirs(d)
                shutil.copy2(full, dst)
            except Exception:
                failed.append(rel)
    return failed


def cleanup_old_versions(target=None):
    """清掉上次更新留下的备份目录（.XiyuChat.old_*/旧的 .new）。"""
    try:
        target = target or install_dir()
        parent, leaf, stage, bak = _layout(target)
        tag_old, tag_new = os.path.basename(bak), os.path.basename(stage)
        for name in os.listdir(parent):
            full = os.path.join(parent, name)
            if not os.path.isdir(full):
                continue
            if name.startswith(tag_old):
                shutil.rmtree(full, ignore_errors=True)
            elif name == tag_new and time.time() - os.path.getmtime(full) > 600:
                shutil.rmtree(full, ignore_errors=True)
    except Exception:
        pass


def _sh_quote(s):
    return "'" + str(s).replace("'", "'\\''") + "'"


def apply_update_posix(archive_path, target=None, launch=True, pid=None, launch_args=None):
    """Linux / macOS 上的自动替换，思路和 Windows 一样：

    程序还活着的时候先把除本体可执行文件以外的内容换掉，退出后由一个 shell 脚本
    等进程结束、补写剩下的文件（Linux 就一个 onefile 的 Xiyu，macOS 是整个 .app），
    校验字节数一致后删包、重启。全程写日志到 $TMPDIR/XiyuUpdate/apply_update.log。
    """
    target = os.path.abspath(target or install_dir())
    pid = pid or os.getpid()
    base = os.path.join(tempfile.gettempdir(), "XiyuUpdate")
    os.makedirs(base, exist_ok=True)
    log = os.path.join(base, "apply_update.log")
    script = os.path.join(base, "apply_update.sh")
    pending = os.path.join(base, "pending.txt")
    exe = exe_path() or os.path.join(target, "Xiyu")
    exe_name = os.path.basename(exe)
    is_mac = sys.platform == "darwin" or archive_path.lower().endswith(".dmg")

    if is_mac:
        # .app 的 Contents/MacOS → 回到 .app 根
        app_root = os.path.abspath(os.path.join(target, "..", ".."))
        src_dir = app_root
        expected = 0
        rels = []
        expected_rel = "Contents/MacOS/" + exe_name
        try:
            expected = os.path.getsize(os.path.join(app_root, expected_rel))
        except Exception:
            expected = 0
        stage = ""
    else:
        stage = os.path.join(os.path.dirname(target), "." + os.path.basename(target) + ".new")
        if os.path.isdir(stage):
            shutil.rmtree(stage, ignore_errors=True)
        with tarfile.open(archive_path) as t:
            t.extractall(stage)
        entries = [n for n in os.listdir(stage) if not n.startswith(".")]
        src_dir = os.path.join(stage, entries[0]) if len(entries) == 1 and \
            os.path.isdir(os.path.join(stage, entries[0])) else stage
        failed = copy_tree_now(src_dir, target, skip=(exe_name,))
        rels = [exe_name] + [r for r in failed if r != exe_name]
        try:
            expected = os.path.getsize(os.path.join(src_dir, exe_name))
        except Exception:
            expected = 0

    with open(pending, "w", encoding="utf-8") as f:
        f.write("\n".join(rels))

    launch_line = ""
    if launch:
        args = " " + launch_args.strip() if launch_args else ""
        if is_mac:
            launch_line = 'open -a %s' % _sh_quote(app_root)
        else:
            launch_line = 'nohup %s%s >> "$LOG" 2>&1 &' % (_sh_quote(os.path.join(target, exe_name)), args)

    body = """#!/bin/sh
LOG=%s
PENDING=%s
DST=%s
SRC=%s
EXE=%s
EXPECTED=%s
PID=%s
say() { echo "[$(date +%%H:%%M:%%S)] $*" >> "$LOG"; }
say "start, waiting for pid $PID"
i=0
while kill -0 "$PID" 2>/dev/null; do
  sleep 1
  i=$((i+1))
  if [ "$i" -gt 20 ]; then say "pid still alive, kill -9"; kill -9 "$PID" 2>/dev/null; break; fi
done
# 别的实例也一起清掉，否则文件还是被锁着
OTHER=$(pgrep -f "$DST" | grep -v "$PID")
if [ -n "$OTHER" ]; then say "stopping other instances: $OTHER"; kill $OTHER 2>/dev/null; sleep 2; fi
OK=0
n=1
while [ "$n" -le 3 ]; do
  copied=0
  errs=0
  if [ -f "$PENDING" ]; then
    while IFS= read -r rel; do
      [ -z "$rel" ] && continue
      s="$SRC/$rel"; t="$DST/$rel"
      [ -f "$s" ] || continue
      mkdir -p "$(dirname "$t")"
      cp -f "$s" "$t" && copied=$((copied+1)) || { errs=$((errs+1)); say "copy error: $rel"; }
    done < "$PENDING"
  fi
  say "attempt $n: copied=$copied errors=$errs"
  size=$(wc -c < "$DST/$EXE" 2>/dev/null | tr -d ' ')
  if [ -n "$size" ] && [ "$size" = "$EXPECTED" ] && [ "$errs" = 0 ]; then OK=1; say "update verified"; break; fi
  n=$((n+1))
  sleep 2
done
if [ "$OK" = "1" ]; then
  chmod +x "$DST/$EXE" 2>/dev/null
  rm -f %s
  [ -n "%s" ] && rm -rf %s
  say "restarting"
  %s
else
  say "UPDATE FAILED, archive kept"
fi
rm -f "$0"
""" % (_sh_quote(log), _sh_quote(pending), _sh_quote(target), _sh_quote(src_dir),
       _sh_quote(exe_name), expected, pid,
       _sh_quote(archive_path), stage, _sh_quote(stage), launch_line)
    with open(script, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    try:
        os.chmod(script, 0o755)
    except Exception:
        pass
    subprocess.Popen(["/bin/sh", script], cwd=base,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return script


def apply_update(zip_path, target=None, launch=True, pid=None, launch_args=None):
    """等当前进程退出后把新目录换进去，再重新启动。返回脚本路径。

    做法是"先解压到同级隐藏目录，再两次目录改名对调"，全程不碰单个文件：
    原地覆盖一定会撞上被占用（杀软在扫、残留句柄），换目录只动目录项，几乎不会失败。
    """
    if sys.platform != "win32":
        return apply_update_posix(zip_path, target=target, launch=launch,
                                  pid=pid, launch_args=launch_args)
    target = target or install_dir()
    exe = exe_path() or os.path.join(target, "Xiyu.exe")
    pid = pid or os.getpid()
    parent, leaf, stage, _bak = _layout(target)
    stage, src, size = extract_to_stage(zip_path, target)
    failed = copy_tree_now(src, target)
    base = os.path.join(tempfile.gettempdir(), "XiyuUpdate")
    os.makedirs(base, exist_ok=True)
    tmp = os.path.join(base, "unpack_%d" % int(time.time()))
    script = os.path.join(base, "apply_update.ps1")
    log = os.path.join(base, "apply_update.log")
    pending = os.path.join(base, "pending.txt")
    rels = ["Xiyu.exe"] + [r for r in failed if r != "Xiyu.exe"]
    with open(pending, "w", encoding="utf-8") as f:
        f.write("\n".join(rels))

    def q(s):
        return s.replace("'", "''")

    launch_line = ""
    if launch:
        args = (" " + launch_args).strip(" ") if launch_args else ""
        if args:
            launch_line = "Start-Process -FilePath '%s' -ArgumentList '%s'" % (q(exe), q(args))
        else:
            launch_line = "Start-Process -FilePath '%s'" % q(exe)

    body = """$ErrorActionPreference = 'Continue'
$log = '%s'
function Say($m) { Add-Content -LiteralPath $log -Value ("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $m) -Encoding UTF8 }
Say 'start, waiting for pid %d'
$ticks = 0
while (Get-Process -Id %d -ErrorAction SilentlyContinue) {
  Start-Sleep -Milliseconds 500
  $ticks++
  if ($ticks -gt 40) { Say 'still alive after 20s, forcing stop'; Stop-Process -Id %d -Force -ErrorAction SilentlyContinue; break }
}
# 只要还有任何一个 Xiyu 实例在跑，安装目录里的文件就还是锁着的，等它们都退出（最多 15 秒，然后强杀）
$ticks = 0
while ($true) {
  $procs = Get-Process -Name 'Xiyu' -ErrorAction SilentlyContinue
  if (-not $procs) { break }
  Start-Sleep -Milliseconds 500
  $ticks++
  if ($ticks -gt 30) { Say ('forcing stop of ' + $procs.Count + ' Xiyu process(es)'); $procs | Stop-Process -Force -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2; break }
}
Start-Sleep -Seconds 1
$dstRoot = '%s'
$srcDir = '%s'
$pendingFile = '%s'
$expected = %d
$ok = $false
# 大部分文件在程序还开着的时候就已经换好了（Python 那边做，见 copy_tree_now）。
# 这里只负责收尾：等所有实例退出，把剩下这几个文件（主要是 Xiyu.exe）写进去。
for ($i = 1; $i -le 3; $i++) {
  $errs = 0
  $copied = 0
  $rels = @(Get-Content -LiteralPath $pendingFile -Encoding UTF8 -ErrorAction SilentlyContinue | Where-Object { $_ -ne '' })
  foreach ($rel in $rels) {
    $s = Join-Path $srcDir $rel
    $t = Join-Path $dstRoot $rel
    if (-not (Test-Path -LiteralPath $s)) { continue }
    $tdir = Split-Path -Parent $t
    if (-not (Test-Path -LiteralPath $tdir)) { New-Item -ItemType Directory -Force -Path $tdir | Out-Null }
    try {
      Copy-Item -LiteralPath $s -Destination $t -Force -ErrorAction Stop
      $copied++
    } catch {
      $errs++
      if ($errs -le 5) { Say ('copy error: ' + $rel + ' -> ' + $_) }
    }
  }
  Say ('attempt ' + $i + ': copied=' + $copied + ' errors=' + $errs)
  $dstLen = (Get-Item -LiteralPath (Join-Path $dstRoot 'Xiyu.exe') -ErrorAction SilentlyContinue).Length
  if ($dstLen -eq $expected -and $errs -eq 0) { $ok = $true; Say 'update verified'; break }
  Start-Sleep -Seconds 3
}
if ($ok) { Say 'copy verified' } else { Say 'COPY FAILED, keeping zip for next try' }
if ($ok) {
  Remove-Item -LiteralPath '%s' -Force -ErrorAction SilentlyContinue
  Say 'zip removed'
} else {
  Say 'zip kept'
}
%s
Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
""" % (q(log), pid, pid, pid, q(target), q(src), q(pending), size, q(zip_path), launch_line)
    with open(script, "w", encoding="utf-8", newline="\n") as f:
        f.write("\ufeff" + body)
    subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                      "-WindowStyle", "Hidden", "-File", script],
                     cwd=base, creationflags=0x08000000)  # CREATE_NO_WINDOW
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
