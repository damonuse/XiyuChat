"""API Key 的安全存储。

Windows 上优先使用 DPAPI（CryptProtectData），密文与当前用户账户绑定，
拷到别的机器或别的账户都解不开。

macOS / Linux 没有等价的标准库接口，退化为「本机派生密钥 + HMAC 校验」的
对称加密（PBKDF2 派生，配合 0600 文件权限），仍然不是明文落盘，但强度低于
DPAPI，换机器或换用户后需要重新填写 Key。
"""
import base64
import ctypes
import getpass
import hashlib
import hmac
import os
import platform
import sys
import time

try:
    from ctypes import wintypes
except Exception:  # 非 Windows 平台的兜底
    class wintypes:  # type: ignore
        DWORD = ctypes.c_ulong


_MAGIC = b"XIYU1"
_PBKDF2_ROUNDS = 200000
# DPAPI 的附加熵：加上它以后，任何"以当前用户身份跑的通用 DPAPI 解密工具"
# 直接拿 secret.bin 去解都会失败，得先知道这串字节。它不是密钥（在源码里），
# 但把攻击门槛从"随便找个工具"抬到"得逆一下程序"。
_DPAPI_ENTROPY = b"XiyuChat/secret.bin/v1"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _to_blob(data: bytes):
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    blob = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_in, _buf = _to_blob(data)
    ent, _ebuf = _to_blob(_DPAPI_ENTROPY)
    blob_out = _Blob()
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(blob_in), None, ctypes.byref(ent),
                                      None, None, 0, ctypes.byref(blob_out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, ctypes.byref(ent),
                                        None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI 调用失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _dpapi_legacy(data: bytes) -> bytes:
    """老版本存的密文（没有附加熵），只用来做一次性迁移。"""
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_in, _buf = _to_blob(data)
    blob_out = _Blob()
    ok = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0,
                                    ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI 调用失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _local_key() -> bytes:
    """用本机用户与主机信息派生一个仅供本机使用的密钥。"""
    try:
        user = getpass.getuser()
    except Exception:
        user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    seed = "|".join((sys.platform, user, platform.node(),
                     os.path.expanduser("~"), "xiyu-local-fallback"))
    return hashlib.pbkdf2_hmac("sha256", seed.encode("utf-8"),
                               b"xiyu-salt-v1", _PBKDF2_ROUNDS, 32)


def _fallback_encrypt(data: bytes) -> bytes:
    key = _local_key()
    stream = b"".join(hashlib.sha256(key + bytes([i])).digest() for i in range(4))
    ct = bytes(b ^ stream[i % len(stream)] for i, b in enumerate(data))
    return hmac.new(key, ct, hashlib.sha256).digest() + ct


def _fallback_decrypt(payload: bytes) -> bytes:
    key = _local_key()
    mac, ct = payload[:32], payload[32:]
    if not hmac.compare_digest(mac, hmac.new(key, ct, hashlib.sha256).digest()):
        raise OSError("密钥校验失败，配置可能被外部修改")
    stream = b"".join(hashlib.sha256(key + bytes([i])).digest() for i in range(4))
    return bytes(b ^ stream[i % len(stream)] for i, b in enumerate(ct))


def _encrypt(text: str) -> bytes:
    raw = text.encode("utf-8")
    if sys.platform == "win32":
        try:
            return _MAGIC + b"D" + _dpapi(raw, True)
        except Exception:
            pass
    return _MAGIC + b"F" + _fallback_encrypt(raw)


def _decrypt(blob: bytes) -> str:
    if not blob.startswith(_MAGIC) or len(blob) < 6:
        raise OSError("密钥文件格式异常")
    mode, payload = blob[5:6], blob[6:]
    if mode == b"D":
        try:
            return _dpapi(payload, False).decode("utf-8")
        except Exception:
            # 1.1.12 之前的密文没带附加熵；能解开就说明是老文件，交给调用方重存
            return _dpapi_legacy(payload).decode("utf-8")
    if mode == b"F":
        return _fallback_decrypt(payload).decode("utf-8")
    raise OSError("密钥文件格式异常")


def _write_private(path: str, blob: bytes) -> None:
    """先以 0600 建临时文件再改名。原来的写法是 open 出来（默认 0644）写完
    才 chmod，中间那一小段时间别的东西能读到密文。"""
    tmp = path + ".tmp"
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except Exception:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise
    os.replace(tmp, path)


def save_api_key(path: str, api_key: str) -> None:
    blob = _encrypt(api_key or "")
    _write_private(path, blob)
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import subprocess
            subprocess.run(["attrib", "+H", path], shell=False,
                           capture_output=True, check=False)
        except Exception:
            pass


def load_api_key(path: str) -> str:
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "rb") as f:
            blob = f.read()
    except Exception:
        return ""
    try:
        text = _decrypt(blob)
    except Exception:
        # 解不开 ≠ 没填过。以前这里直接吞成 ""，界面就会把用户弹回设置页，
        # 用户一重填就把旧密文覆盖掉，原来那把 Key 永久消失。
        # 现在把坏文件改名留着，并给调用方一个明确的失败结果。
        try:
            os.replace(path, path + ".unreadable-%d" % int(time.time()))
        except Exception:
            pass
        raise
    if blob[5:6] == b"D" and _needs_rewrite(blob):
        try:
            save_api_key(path, text)
        except Exception:
            pass
    return text


def _needs_rewrite(blob: bytes) -> bool:
    """老格式（无附加熵）能解开时返回 True，顺手用新格式重存一遍。"""
    try:
        _dpapi(blob[6:], False)
        return False
    except Exception:
        return True


def has_api_key(path: str) -> bool:
    try:
        return bool(load_api_key(path))
    except Exception:
        return False
