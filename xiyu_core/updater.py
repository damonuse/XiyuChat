"""检查更新 / 下载新版本 / 替换文件。

考虑到大部分用户没有代理，这里所有 GitHub 请求都会依次尝试公开加速镜像，
直连放最后。镜像地址来自公开列表：gh-proxy.com、ghfast.top、ghproxy.net、gh-proxy.net。

安全约定（重要）：
  镜像只是「传输通道」，不是信任来源。同一份安装包会有两种来源——
  直连 api.github.com 拿到的元数据（可信），和经镜像拿到的（不可信，元数据可能被改）。
  因此：
    * 下载完成后一律用 sha256 校验，校验源是 Release 资产自带的 digest；
    * 只有元数据来自直连时，才允许「后台自动下载并自动替换」；
      元数据经镜像拿到时最多提示一下，让用户自己去 Release 页确认。
  另外，校验不通过的文件直接删除，不会进入替换流程。
"""
import hashlib
import json
import os
import platform
import plistlib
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

# 加速镜像：直接拼在原始链接前面即可（空字符串表示直连）。
# 这些域名随时可能挂掉或被人接手，所以它们只用来搬运字节，不用来决定「该装什么」。
MIRRORS = [
    "https://gh-proxy.com/",
    "https://ghfast.top/",
    "https://ghproxy.net/",
    "https://gh-proxy.net/",
    "",
]

UA = "XiyuChat-Updater/1.0"


def log(msg):
    """把更新相关的事件写进数据目录的 app.log（paths.LOG_FILE 之前定义了却没人用）。"""
    line = "[%s] updater: %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        from . import paths  # 延迟导入，installer 单独跑的时候也不会炸
        target = getattr(paths, "LOG_FILE", "") or ""
    except Exception:
        target = ""
    if not target:
        return
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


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


def sha256_file(path, chunk=1024 * 1024):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def fetch_via_mirrors(path, timeout=12, want_json=True, direct_timeout=5):
    """path 是完整的 https://github.com/... 或 https://api.github.com/... 地址。

    返回 (payload, trusted)：trusted 表示这份数据是不是直连 api.github.com 拿到的。
    顺序是先给直连一个短超时（拿到就算可信），不行再走镜像（能用，但不作数）。
    直连给短超时是因为国内直连 GitHub 经常要等十几秒才失败，等太久会让人以为程序卡死。
    """
    last = None
    try:
        raw = _get(path, timeout=min(timeout, direct_timeout))
        payload = json.loads(raw) if want_json else raw
        return payload, True
    except Exception as e:
        last = e
    for prefix in MIRRORS:
        if not prefix:
            continue
        try:
            raw = _get(prefix + path, timeout=timeout)
            payload = json.loads(raw) if want_json else raw
            return payload, False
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
    """返回 {version, tag, name, body, assets:[{name, url, size, digest}], html_url, trusted}。

    trusted 为 False 表示这份元数据是经第三方镜像拿到的，里面的 version/digest
    都不能作为「自动安装」的依据，调用方应当降级成「提示 + 打开发布页」。
    """
    data, trusted = fetch_via_mirrors(RELEASE_API, timeout=15)
    tag = (data.get("tag_name") or "").strip()
    assets = []
    for a in data.get("assets") or []:
        digest = (a.get("digest") or "").strip().lower()
        if digest.startswith("sha256:"):
            digest = digest[7:]
        elif not digest:
            digest = ""
        assets.append({
            "name": a.get("name") or "",
            "url": a.get("browser_download_url") or "",
            "size": int(a.get("size") or 0),
            "digest": digest,
        })
    log("latest_release -> %s assets=%d trusted=%s" % (tag, len(assets), trusted))
    return {
        "version": tag.lstrip("vV"),
        "tag": tag,
        "name": (data.get("name") or tag).strip(),
        "body": (data.get("body") or "").strip(),
        "assets": assets,
        "html_url": data.get("html_url") or RELEASES_PAGE,
        "trusted": trusted,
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
def _verify(path, asset):
    """用 Release 自带的 sha256 校验下载结果，返回 (ok, 说明)。"""
    want = (asset.get("digest") or "").lower()
    if not want:
        return False, "发布页没有提供 sha256 校验值"
    got = sha256_file(path)
    if got != want:
        return False, "sha256 不匹配（期望 %s…，实际 %s…）" % (want[:12], got[:12])
    return True, got[:12]


def download(asset, dest_dir=None, progress=None, timeout=30):
    """下载资产，返回本地文件路径。progress(done, total) 会被反复调用。

    - 已经下好的包（sha256 对得上）直接复用，不重复下。
    - 临时文件带 pid，避免两个进程写同一个 .part 撞出 WinError 32。
    - 每个镜像下完都立刻校验 sha256，不通过就删掉换下一个线路；
      全部线路都拿不到一份哈希正确的文件就报错，绝不把可疑文件交给替换流程。
    """
    if not asset.get("digest"):
        log("拒绝下载 %s：Release 没有提供 digest" % asset.get("name"))
        raise RuntimeError("这个版本没有提供校验值，为了安全不自动安装。\n"
                           "请在发布页手动下载安装包。")
    dest_dir = dest_dir or os.path.join(tempfile.gettempdir(), "XiyuUpdate")
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, asset["name"])
    want = int(asset.get("size") or 0)

    if os.path.exists(dest):
        ok, why = _verify(dest, asset)
        if ok:
            log("复用已下载的 %s（sha256 %s）" % (asset["name"], why))
            if progress:
                try:
                    n = os.path.getsize(dest)
                    progress(n, want or n)
                except Exception:
                    pass
            return dest
        log("已存在的 %s 校验失败，重新下载：%s" % (asset["name"], why))
        try:
            os.remove(dest)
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
            if want and size != want:
                raise RuntimeError("大小不符：%d / %d" % (size, want))
            ok, why = _verify(part, asset)
            if not ok:
                raise RuntimeError("校验失败：" + why)
            os.replace(part, dest)
            log("下载完成 %s（来源 %s，sha256 %s）" % (asset["name"], prefix or "直连", why))
            return dest
        except Exception as e:
            last = e
            log("线路 %s 失败：%s" % (prefix or "直连", e))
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
    """目录可写吗。更新时不只是往安装目录写，还要在同级父目录建 stage
    （.目录名.new），所以父目录也得测——以前只测安装目录，父目录只读的
    时候会把 12MB 下完才在解压那一步炸掉。"""
    for p in (path, os.path.dirname(os.path.abspath(path))):
        try:
            t = os.path.join(p, ".write_test")
            with open(t, "w", encoding="utf-8") as f:
                f.write("1")
            os.remove(t)
        except Exception:
            return False
    return True


APPLY_MARK = os.path.join(tempfile.gettempdir(), "XiyuUpdate", "last_apply.txt")


def _read_mark():
    """返回 (version, ts, fails)；文件不存在或坏了返回 None。"""
    try:
        with open(APPLY_MARK, encoding="utf-8") as f:
            parts = f.read().strip().split("|")
        ver, ts = parts[0], int(parts[1])
        fails = int(parts[2]) if len(parts) > 2 else 0
        return ver, ts, fails
    except Exception:
        return None


def _write_mark(ver, ts, fails):
    try:
        os.makedirs(os.path.dirname(APPLY_MARK), exist_ok=True)
        with open(APPLY_MARK, "w", encoding="utf-8") as f:
            f.write("%s|%d|%d" % (ver, int(ts), int(fails)))
    except Exception:
        pass


def note_apply(version):
    """替换脚本已经拉起来了，记一笔。换成功了版本号就会变，下次启动记录自动作废。"""
    prev = _read_mark()
    fails = 0
    if prev and prev[0] == str(version):
        fails = prev[2]        # 同一版再来一次，保留之前的失败次数
    _write_mark(str(version), time.time(), fails)


def clear_apply_mark():
    try:
        os.remove(APPLY_MARK)
    except Exception:
        pass


def pending_apply_retry(current_version, within=30, limit=3):
    """上次拉起了替换、但版本号还是没变 → 那次没换成功。

    返回已经连续失败的次数（0 表示没有待处理的记录）。
    within 只用来排除"脚本刚拉起来还没跑完"的几十秒，过了这个点还同版本就是真失败。
    连续到 limit 次就不再自动重试：以前只记「版本|时间」，30 分钟后重来一遍，
    用户开机一轮又一轮失败，日志里全是 apply，永远好不了。
    """
    mark = _read_mark()
    if not mark:
        return 0
    ver, ts, fails = mark
    if ver != str(current_version):
        clear_apply_mark()          # 成功换过版了，记录作废
        return 0
    if time.time() - ts < within:
        return fails                 # 刚拉起，等这一轮结果
    fails += 1
    _write_mark(ver, time.time(), fails)
    if fails >= limit:
        log("同一版本已连续 %d 次替换失败，停止自动重试（%s）" % (fails, ver))
    return fails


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
        # 只解压普通文件/目录，挡掉 ../ 之类的路径穿越（包是第三方镜像搬来的）
        for info in z.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                raise RuntimeError("安装包里出现了可疑路径：%s" % info.filename)
        z.extractall(stage)
    root = zip_root(zip_path)
    src = os.path.join(stage, root) if root else stage
    size = os.path.getsize(os.path.join(src, "Xiyu.exe"))
    return stage, src, size


def _same_file(a, b):
    """判断两个文件内容是否一致。

    以前只比大小，「改一个数字、大小不变」就会被当成「已是最新」静默跳过，
    最后只校验 Xiyu.exe 的字节数，于是装出来的是新旧混合的代码。
    现在先比大小（便宜），再比 sha256（准）。
    """
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        return sha256_file(a) == sha256_file(b)
    except Exception:
        return False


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
            if os.path.exists(dst) and _same_file(full, dst):
                continue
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


def _safe_extract_tar(t, dest):
    """解 tar 前逐个成员检查路径。

    3.9/3.10 上没有 filter="data"，以前那个 except TypeError 直接回退成裸
    extractall，等于没设防——恶意 tar 里的 ../../.bashrc 或者指向 /etc 的软链接
    照样写出去。这里自己校验：绝对路径、.. 逃逸、设备/管道、指向外面的链接，
    一律拒绝。3.12+ 再叠一层 filter="data"。
    """
    dest_abs = os.path.abspath(dest)
    for m in t.getmembers():
        name = m.name.replace("\\", "/")
        if name.startswith("/") or ".." in name.split("/"):
            raise RuntimeError("安装包里有可疑路径：%s" % m.name)
        if m.isdev() or m.isfifo():
            raise RuntimeError("安装包里有设备文件：%s" % m.name)
        if m.issym() or m.islnk():
            link = os.path.abspath(os.path.join(dest_abs, m.linkname))
            if not (link == dest_abs or link.startswith(dest_abs + os.sep)):
                raise RuntimeError("安装包里有指向外部的链接：%s -> %s" % (m.name, m.linkname))
    try:
        t.extractall(dest, filter="data")
    except TypeError:
        t.extractall(dest)


def _bundle_version(app_path):
    """读 .app 的 CFBundleShortVersionString，用来确认 dmg 里真的是要装的那一版。"""
    try:
        with open(os.path.join(app_path, "Contents", "Info.plist"), "rb") as f:
            data = plistlib.load(f)
        return str(data.get("CFBundleShortVersionString") or "")
    except Exception:
        return ""


def apply_update_posix(archive_path, target=None, launch=True, pid=None, launch_args=None,
                       digest="", version=""):
    """Linux / macOS 上的自动替换，思路和 Windows 一样：

    程序还活着的时候先把除本体可执行文件以外的内容换掉，退出后由一个 shell 脚本
    等进程结束、补写剩下的文件（Linux 就一个 onefile 的 Xiyu，macOS 是整个 .app），
    校验字节数一致后删包、重启。全程写日志到 $TMPDIR/XiyuUpdate/apply_update.log。

    digest 非空时会在动手前再核一次哈希：从「下载完」到「真正替换」中间隔了几分钟，
    这段时间里文件完全可能被别的东西改掉。
    """
    if digest:
        ok, why = _verify(archive_path, {"digest": digest})
        if not ok:
            log("拒绝替换 %s：%s" % (archive_path, why))
            raise RuntimeError("安装包校验没通过（%s），已中止更新。" % why)
    target = os.path.abspath(target or install_dir())
    pid = pid or os.getpid()
    base = os.path.join(tempfile.gettempdir(), "XiyuUpdate")
    os.makedirs(base, exist_ok=True)
    log_path = os.path.join(base, "apply_update.log")     # 注意别叫 log，会盖住模块里的 log()
    script = os.path.join(base, "apply_update.sh")
    pending = os.path.join(base, "pending.txt")
    exe = exe_path() or os.path.join(target, "Xiyu")
    exe_name = os.path.basename(exe)
    is_mac = sys.platform == "darwin" or archive_path.lower().endswith(".dmg")

    if is_mac:
        # 以前这里是 src_dir = app_root，也就是"拿旧的 .app 覆盖它自己"：
        # dmg 从头到尾没挂载，expected 取自旧 app 自己 → 永远对得上 →
        # 每个启动周期都"更新成功"一次，版本号一动不动。
        # 现在真的挂载 dmg、取出里面的 .app、核对版本，再整包换。
        app_root = os.path.abspath(os.path.join(target, "..", ".."))
        mnt = os.path.join(base, "mnt-%d" % int(time.time()))
        stage = os.path.join(os.path.dirname(app_root), "." + os.path.basename(app_root) + ".new")
        if os.path.isdir(stage):
            shutil.rmtree(stage, ignore_errors=True)
        os.makedirs(mnt, exist_ok=True)
        try:
            subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly",
                            "-mountpoint", mnt, archive_path],
                           check=True, capture_output=True)
            names = [n for n in os.listdir(mnt) if n.endswith(".app")]
            if not names:
                raise RuntimeError("dmg 里没有找到 .app")
            src_app = os.path.join(mnt, names[0])
            got = _bundle_version(src_app)
            if version and got and got != version:
                raise RuntimeError("dmg 里的版本是 %s，不是要装的 %s" % (got, version))
            # ditto 会保留符号链接和扩展属性，比 cp -R 靠谱；也不用先关程序
            subprocess.run(["ditto", src_app, stage], check=True, capture_output=True)
        except Exception as e:
            shutil.rmtree(stage, ignore_errors=True)
            try:
                subprocess.run(["hdiutil", "detach", mnt, "-force"], capture_output=True)
            except Exception:
                pass
            log("macOS 准备新版本失败：%s" % e)
            raise RuntimeError("准备新版本失败：%s" % e)
        finally:
            try:
                subprocess.run(["hdiutil", "detach", mnt, "-force"], capture_output=True)
            except Exception:
                pass
            shutil.rmtree(mnt, ignore_errors=True)
        src_dir = stage
        rels = []
        expected_rel = "Contents/MacOS/" + exe_name
        try:
            expected = os.path.getsize(os.path.join(stage, expected_rel))
        except Exception:
            expected = 0
        if not expected:
            shutil.rmtree(stage, ignore_errors=True)
            raise RuntimeError("新版本里没有可执行文件，放弃替换")
    else:
        stage = os.path.join(os.path.dirname(target), "." + os.path.basename(target) + ".new")
        if os.path.isdir(stage):
            shutil.rmtree(stage, ignore_errors=True)
        with tarfile.open(archive_path) as t:
            _safe_extract_tar(t, stage)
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
STAGE=%s
EXE=%s
EXPECTED=%s
PID=%s
IS_MAC=%s
say() { echo "[$(date +%%H:%%M:%%S)] $*" >> "$LOG"; }
say "start, waiting for pid $PID"
i=0
while kill -0 "$PID" 2>/dev/null; do
  sleep 1
  i=$((i+1))
  if [ "$i" -gt 20 ]; then say "pid still alive, kill -9"; kill -9 "$PID" 2>/dev/null; break; fi
done
# 只按进程名精确匹配，别用 pgrep -f "$DST"：
# 那样只要命令行里出现安装路径（编辑器、终端里 grep 一下）就会被一起 kill -9。
OTHER=$(pgrep -x "$EXE" 2>/dev/null | grep -v "^$PID$")
if [ -n "$OTHER" ]; then say "stopping other instances: $OTHER"; kill $OTHER 2>/dev/null; sleep 2; fi
OK=0
if [ "$IS_MAC" = "1" ]; then
  # macOS：新 .app 在程序还活着的时候已经 ditto 到同卷的 STAGE 里，
  # 这里只做两次目录改名——旧的重命名成 .old，新的改到正式名，失败就换回来。
  if [ -d "$STAGE" ]; then
    BAK="$DST.old-$(date +%%s)"
    if mv "$DST" "$BAK" 2>/dev/null; then
      if mv "$STAGE" "$DST" 2>/dev/null; then
        OK=1; say "swapped app bundle"
        rm -rf "$BAK" 2>/dev/null
      else
        say "swap failed, rolling back"
        mv "$BAK" "$DST" 2>/dev/null
      fi
    else
      say "cannot move old bundle"
    fi
  else
    say "stage missing: $STAGE"
  fi
else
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
fi
if [ "$OK" = "1" ]; then
  [ "$IS_MAC" = "1" ] || chmod +x "$DST/$EXE" 2>/dev/null
  rm -f %s
  rm -rf %s
  say "restarting"
  %s
else
  say "UPDATE FAILED, archive kept"; echo "1" > "$LOG.failed"
fi
rm -f "$0"
""" % (_sh_quote(log_path), _sh_quote(pending),
       _sh_quote(app_root if is_mac else target), _sh_quote(src_dir),
       _sh_quote(stage), _sh_quote(exe_name), expected, pid,
       "1" if is_mac else "0",
       _sh_quote(archive_path), _sh_quote(stage), launch_line)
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


def apply_update(zip_path, target=None, launch=True, pid=None, launch_args=None,
                 digest="", version=""):
    """等当前进程退出后把新目录换进去，再重新启动。返回脚本路径。

    当前实现是「先在程序开着的时候逐文件覆盖，退出后再由脚本补写被占用的几个文件」。
    （原来的双目录改名对调已经不存在了，见 docs/PROJECT_NOTES.md，
      这里是分两批替换、失败时会保留原有安装包并写日志。）
    """
    if digest:
        ok, why = _verify(zip_path, {"digest": digest})
        if not ok:
            log("拒绝替换 %s：%s" % (zip_path, why))
            raise RuntimeError("安装包校验没通过（%s），已中止更新。" % why)
    if sys.platform != "win32":
        return apply_update_posix(zip_path, target=target, launch=launch,
                                  pid=pid, launch_args=launch_args,
                                  digest=digest, version=version)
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
