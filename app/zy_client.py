#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中育云笔记客户端（只读）

以 下载云笔记.py 为基础，三处关键差异：

  1. HTTP 走标准库 urllib，并【显式禁用代理】。
     urllib 默认会读取 HTTP_PROXY / HTTPS_PROXY 环境变量，把请求交给代理；
     明明能直连的服务器会因此返回 502，看着像"必须先挂代理"。这里用
     ProxyHandler({}) 强制直连，不吃环境变量的亏。

  2. 资源列表返回【完整原始字段】。
     保留 md5 / updateTimeStamp / pageIndex 等，供上层判断"内容有没有变"，
     而不只是数页数。

  3. 密钥按【当天日期】动态生成，并带跨天自动重建。
     原脚本在 __init__ 里一次性建好 cipher；常驻进程跨过午夜后密钥就错了。

只读：本模块不调用任何 AddOrUpdate / 上传 / 写入接口。
"""

import remote_profile as RP

import argparse
import base64
import datetime
import http.client
import json
import logging
import os
import socket
import ssl
import sys
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

# 2026-10-17：不再硬编码服务地址。开源项目不该绑定某个特定服务，
# 由用户在设置界面填写，存在凭据文件里。
DEFAULT_API_BASE = ""
OSS_FALLBACK = "http://friday-note.oss-cn-hangzhou.aliyuncs.com/"

_LOG = logging.getLogger(__name__)
_OPENER_LOCK = threading.RLock()
_OPENER_GENERATION = 0
_FALLBACK_WARNED = set()
_PREFER_IPV4_HOSTS = set()


def _create_connection(address, timeout, source_address=None):
    """本机配置的 API 主机优先 IPv4，避开错误的 AAAA 记录。"""
    host, port = address
    if host.casefold() not in _PREFER_IPV4_HOSTS:
        return socket.create_connection(address, timeout, source_address)
    infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    if not infos:
        return socket.create_connection(address, timeout, source_address)
    error = None
    for family, socktype, proto, _, sockaddr in infos:
        sock = socket.socket(family, socktype, proto)
        try:
            if timeout is not None:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            error = exc
            sock.close()
    raise error or OSError("没有可连接的 IPv4 地址")


class _PreferIPv4HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _create_connection


class _PreferIPv4HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PreferIPv4HTTPSConnection, req, context=self._context)


def _verified_opener():
    """强制直连，同时保留 Python 默认的证书与主机名校验。"""
    context = ssl.create_default_context()
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _PreferIPv4HTTPSHandler(context=context),
    )


def _unverified_fallback_opener():
    """只供已确认的云笔记 API 主机在证书验证失败时使用。"""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _PreferIPv4HTTPSHandler(context=context),
    )


# 兼容既有调用方：上传模块和测试仍会读取这个名字。
_DIRECT_OPENER = _verified_opener()
_FALLBACK_OPENER = None


def reset_http_state():
    """丢弃当前 urllib opener，下一轮重新建立验证连接。"""
    global _DIRECT_OPENER, _FALLBACK_OPENER, _OPENER_GENERATION
    with _OPENER_LOCK:
        _DIRECT_OPENER = _verified_opener()
        _FALLBACK_OPENER = None
        _OPENER_GENERATION += 1
        _FALLBACK_WARNED.clear()


def _fallback_opener():
    global _FALLBACK_OPENER
    with _OPENER_LOCK:
        if _FALLBACK_OPENER is None:
            _FALLBACK_OPENER = _unverified_fallback_opener()
        return _FALLBACK_OPENER


def _api_host(api_base):
    try:
        host = urlsplit(str(api_base or "")).hostname
    except ValueError:
        return ""
    return (host or "").casefold()


def _exception_chain(exc):
    """按 reason/cause/context 展开异常，供分类和日志使用。"""
    current = exc
    seen = set()
    while isinstance(current, BaseException) and id(current) not in seen:
        seen.add(id(current))
        yield current
        nested = getattr(current, "reason", None)
        if isinstance(nested, BaseException):
            current = nested
            continue
        current = current.__cause__ or current.__context__


def _certificate_error(exc):
    """返回证书错误摘要；不是证书问题则返回 None。"""
    markers = (
        "certificate_verify_failed",
        "certificate verify failed",
        "self-signed certificate",
        "self signed certificate",
        "unable to get local issuer certificate",
        "unable to get certificate crl",
        "certificate has expired",
        "certificate is not yet valid",
        "hostname mismatch",
        "ip address mismatch",
        "certificate is not trusted",
        "doesn't match",
    )
    for item in _exception_chain(exc):
        if isinstance(item, ssl.SSLCertVerificationError):
            return str(item) or type(item).__name__
        if isinstance(item, ssl.CertificateError):
            return str(item) or type(item).__name__
        text = str(item or "")
        lowered = text.casefold()
        if any(marker in lowered for marker in markers):
            return text
    return None


def is_network_error(exc):
    """判断异常是否属于可重试的网络、证书或服务端瞬时故障。"""
    for item in _exception_chain(exc):
        if isinstance(item, (urllib.error.URLError, ssl.SSLError, TimeoutError,
                             ConnectionError, socket.gaierror)):
            return True
        text = str(item or "")
        lowered = text.casefold()
        if any(marker in lowered for marker in (
                "网络不可达", "timed out", "timeout", "connection reset",
                "connection aborted", "temporary failure", "name or service not known",
                "getaddrinfo failed", "certificate_verify_failed")):
            return True
        if "http 5" in lowered or "http 429" in lowered:
            return True
    return False


def describe_error(exc, limit=1200):
    """把底层 reason/cause 写进巡检日志，避免只看到异常类名。"""
    parts = []
    for item in _exception_chain(exc):
        text = str(item or "").strip()
        part = type(item).__name__ + (": " + text if text else "")
        if part not in parts:
            parts.append(part)
    return " <- ".join(parts)[:limit]


def _certificate_fallback_allowed(req, fallback_host):
    if not fallback_host:
        return False
    try:
        target = urlsplit(req.full_url)
    except ValueError:
        return False
    return (target.scheme.casefold() == "https"
            and (target.hostname or "").casefold() == fallback_host.casefold())


def open_request(req, timeout=30, *, fallback_host=""):
    """默认验证证书；仅本机配置的 API 主机证书失败时降级一次。"""
    try:
        with _OPENER_LOCK:
            opener = _DIRECT_OPENER
        return opener.open(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, ssl.SSLError, OSError) as exc:
        reason = _certificate_error(exc)
        if reason is None or not _certificate_fallback_allowed(req, fallback_host):
            raise
        host = fallback_host.casefold()
        with _OPENER_LOCK:
            warning_key = (_OPENER_GENERATION, host, reason[:240])
            should_log = warning_key not in _FALLBACK_WARNED
            if should_log:
                _FALLBACK_WARNED.add(warning_key)
        if should_log:
            _LOG.warning(
                "云笔记 API 主机 %s 证书验证失败，已临时降级为不校验证书；"
                "仅限本次请求且不会影响其他域名：%s", host, reason)
        return _fallback_opener().open(req, timeout=timeout)


class NetworkSession:
    """常驻监听器共用：连续失败后重建 opener/client，并记录恢复。"""

    def __init__(self, factory=None, threshold=3, label="云笔记"):
        self.factory = factory or build_client
        self.threshold = max(1, int(threshold))
        self.label = label
        self.client = None
        self.consecutive_failures = 0
        self.rebuilds = 0

    def get(self):
        if self.client is None:
            self.client = self.factory()
        return self.client

    def success(self):
        previous = self.consecutive_failures
        rebuilt = self.rebuilds
        self.consecutive_failures = 0
        if previous:
            print(f"{self.label}网络/证书已恢复（失败 {previous} 次，重建 {rebuilt} 次）。",
                  flush=True)

    def failure(self, exc):
        if not is_network_error(exc):
            return False
        self.consecutive_failures += 1
        if self.consecutive_failures < self.threshold:
            return False
        reset_http_state()
        old, self.client = self.client, None
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        self.rebuilds += 1
        print(f"{self.label}连续 {self.consecutive_failures} 次网络/证书失败，"
              f"已重建连接并重新登录（第 {self.rebuilds} 次）。", flush=True)
        self.client = self.factory(force_login=True)
        return True

    def delay(self, base=30, cap=120):
        if not self.consecutive_failures:
            return base
        return min(cap, base * (2 ** min(self.consecutive_failures - 1, 4)))

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


class ZhongYuError(RuntimeError):
    """本模块统一抛出的业务异常。"""


def creds_path() -> str:
    """凭据文件位置：%LOCALAPPDATA%\\ZhongYuToolBox\\zy_credentials.json"""
    return os.path.join(RP.base_dir(), "zy_credentials.json")


def state_path() -> str:
    """快照文件位置（供增量比对用）。"""
    return os.path.join(RP.base_dir(), "zy_snapshot.json")


def load_credentials() -> dict:
    p = creds_path()
    if not os.path.exists(p):
        raise ZhongYuError(
            "找不到凭据文件：" + p +
            "\n请把 zy_credentials.example.json 复制到该位置并填好账号密码。"
        )
    with open(p, "r", encoding="utf-8") as f:
        creds = json.load(f)
    if not creds.get("userName") or not creds.get("password"):
        raise ZhongYuError("凭据文件里的 userName / password 还没填：" + p)
    # 服务地址：凭据文件优先，其次 config.json，再其次环境变量 ZY_API_BASE。
    # 这样即使凭据文件被重置，也不会因为少一个字段就整个罢工。
    if not creds.get("apiBase"):
        try:
            cfgp = os.path.join(os.path.dirname(p), "config.json")
            with open(cfgp, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if cfg.get("apiBase"):
                creds["apiBase"] = cfg["apiBase"]
        except Exception:
            pass
    if not creds.get("apiBase"):
        creds["apiBase"] = os.environ.get("ZY_API_BASE", "").strip()
    if not creds.get("apiBase"):
        raise ZhongYuError(
            "没有服务器地址（apiBase）。三处都没有：凭据文件、config.json、环境变量 ZY_API_BASE。\n"
            "请在设置界面里填写，或运行：set ZY_API_BASE=https://你的地址")
    return creds


# ------------------------------------------------------------------ token 缓存
# 2026-10-18：服务端发的 accessToken 是 JWT，实测有效期 **2 小时**。
# 以前每轮巡检都重新登录（1 分钟频率 = 1440 次/天），完全是浪费，也很容易撞风控。
# 现在把 token 存本地，2 小时内复用，登录次数降到 ~12 次/天。
# 过期的兜底：_authed_get() 遇到 401 会自动 login() 再试一次，不会卡死。

TOKEN_CACHE = os.path.join(os.path.dirname(creds_path()), "token_cache.json")


def jwt_exp(tok):
    """从 JWT 里取 exp（Unix 秒）；解析失败返回 0"""
    try:
        p = str(tok).split(".")[1]
        p += "=" * (-len(p) % 4)
        return int(json.loads(base64.urlsafe_b64decode(p)).get("exp") or 0)
    except Exception:
        return 0


def load_cached_token(user_name, api_base):
    """读缓存的 accessToken；账号或服务器不匹配、或者快过期了，就返回 None"""
    try:
        with open(TOKEN_CACHE, encoding="utf-8") as f:
            d = json.load(f)
        if (d.get("userName") != user_name) or (d.get("apiBase") != api_base):
            return None
        tok = d.get("token") or ""
        exp = int(d.get("exp") or jwt_exp(tok))
        # 留 10 分钟余量，别用着用着正好过期
        if tok and exp - int(datetime.datetime.now().timestamp()) > 600:
            return tok
    except Exception:
        pass
    return None


def save_cached_token(user_name, api_base, tok):
    temporary = ""
    try:
        os.makedirs(os.path.dirname(TOKEN_CACHE), exist_ok=True)
        temporary = f"{TOKEN_CACHE}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump({"userName": user_name, "apiBase": api_base,
                       "token": tok, "exp": jwt_exp(tok),
                       "savedAt": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")},
                      f, ensure_ascii=False, indent=2)
        os.replace(temporary, TOKEN_CACHE)
    except Exception:
        if temporary:
            try:
                os.remove(temporary)
            except OSError:
                pass


def aes_key(now=None) -> bytes:
    """
    复刻网页端 generateAesKey：按当天日期动态生成 16 位密钥。

    原式：head(1) + 按日期旋转后取 14 位 + 当日字符(1) = 16 位
    """
    e = ":F0wKU!Qg3}UkbW+w[:9|D3-5h=:T;7t#_GZ4#G;~ZNSq{8;}QIP>'{q.lje"
    t = now or datetime.datetime.now()
    y, m, d = t.year, t.month, t.day
    c = (y * m * d) % len(e)
    head = chr((33 + d * m * 33) % 94 + 33)
    tail = e[d + m]
    return (head + (e[c:] + e[:c])[:14] + tail).encode()


class ZhongYuClient:
    """中育云笔记只读客户端。"""

    def __init__(self, api_base: str = "", user_name: str = "",
                 password: str = ""):
        self.api_base = (api_base or DEFAULT_API_BASE or "").rstrip("/")
        if not self.api_base:
            raise ZhongYuError("还没配置服务器地址（apiBase），请运行设置界面填写")
        self.user_name = user_name
        self.password = password
        self.api_host = _api_host(self.api_base)
        if self.api_host:
            with _OPENER_LOCK:
                _PREFER_IPV4_HOSTS.add(self.api_host)
        self.token = None
        self.real_name = ""
        self._cipher_day = None
        self._cipher = None

    # ------------------------------------------------------------------ 加解密

    def _get_cipher(self):
        """当天的 AES-ECB cipher，跨天自动重建。"""
        today = datetime.date.today()
        if self._cipher_day != today or self._cipher is None:
            self._cipher_day = today
            self._cipher = AES.new(aes_key(), AES.MODE_ECB)
        return self._cipher

    def enc(self, s: str) -> str:
        ct = self._get_cipher().encrypt(pad(s.encode("utf-8"), 16))
        return base64.b64encode(ct).decode()

    def dec(self, s: str) -> str:
        pt = self._get_cipher().decrypt(base64.b64decode(s))
        return unpad(pt, 16).decode("utf-8")

    # ------------------------------------------------------------------ HTTP

    def _request(self, url, method="GET", body=None, headers=None, timeout=30):
        h = {"User-Agent": _UA, "Accept": "application/json, text/plain, */*"}
        if headers:
            h.update(headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json; charset=UTF-8"
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with open_request(req, timeout=timeout, fallback_host=self.api_host) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except (urllib.error.URLError, ssl.SSLError, OSError) as e:
            raise ZhongYuError("网络不可达（已强制直连、未走代理）：%s\n%s"
                               % (url, describe_error(e))) from e

    def open(self, request, timeout=30):
        """供上传模块复用同一证书策略和连接重建状态。"""
        return open_request(request, timeout=timeout, fallback_host=self.api_host)

    def close(self):
        self.token = None
        self._cipher = None

    def _auth_headers(self):
        return {"Authorization": "Bearer " + (self.token or "")}

    def _renew_session(self):
        self.login()
        save_cached_token(self.user_name, self.api_base, self.token)

    def authenticated(self, request):
        """Refresh near expiry, and retry an explicitly rejected request once."""
        expires = jwt_exp(self.token)
        if expires and expires <= datetime.datetime.now().timestamp() + 60:
            self._renew_session()
        status, text = request(self._auth_headers())
        if status == 401:
            self._renew_session()
            status, text = request(self._auth_headers())
        return status, text

    def _authed_get(self, url, timeout=60):
        status, text = self.authenticated(lambda headers: self._request(url, headers=headers, timeout=timeout))
        if status != 200:
            raise ZhongYuError("请求失败 HTTP %s：%s" % (status, text[:200]))
        return text

    # ------------------------------------------------------------------ 业务

    def login(self):
        status, text = self._request(
            self.api_base + "/api/TokenAuth/Login",
            method="POST",
            body={"userName": self.user_name,
                  "password": self.password,
                  "clientType": 1},
            timeout=30,
        )
        try:
            data = json.loads(text)
        except Exception:
            raise ZhongYuError("登录返回不是 JSON（HTTP %s）：%s" % (status, text[:200]))
        if not data.get("result"):
            err = data.get("error") or {}
            raise ZhongYuError("登录失败：" + (err.get("message") or text[:200]))
        self.token = data["result"]["accessToken"]
        self.real_name = (
            data["result"].get("user", {}).get("name")
            or data["result"].get("realName") or ""
        )
        return data["result"]

    def whoami(self):
        """取一次真实姓名（可选，失败不影响主流程）。"""
        try:
            text = self._authed_get(
                self.api_base + "/api/services/app/User/GetInfoAsync", timeout=30)
            self.real_name = (json.loads(text).get("result") or {}).get("realName", "")
        except Exception:
            pass
        return self.real_name

    def get_all_notes(self):
        """全部云笔记。返回 noteList（原始字段）。"""
        text = self._authed_get(
            self.api_base + "/CloudNotes/api/Notes/GetAll", timeout=90)
        raw = json.loads(text).get("data")
        if raw is None:
            raise ZhongYuError("GetAll 未返回 data：" + text[:200])
        inner = json.loads(self.dec(raw))
        if not isinstance(inner.get('noteList'), list):
            raise ZhongYuError('云端笔记列表不完整')
        return inner['noteList']

    def folder_notes(self, parent_id):
        query = self.enc(f'parentid={parent_id}&isNoteNode=true')
        text = self._authed_get(self.api_base + '/CloudNotes/api/Notes/GetByParentId?' + query)
        data = json.loads(text).get('data')
        if not data:
            raise ZhongYuError('目标文件夹读取失败，稍后重试')
        notes = json.loads(self.dec(data)).get('noteList')
        if not isinstance(notes, list):
            raise ZhongYuError('读取目标文件夹失败')
        return notes

    def get_resources(self, file_id: str):
        """
        某本笔记的【完整】资源列表。

        这里刻意不做任何字段裁剪——md5 / updateTimeStamp / resourceType 全留着，
        上层要靠它们判断"这页有没有被改过"，而不只是"页数有没有变"。
        """
        q = self.enc("fileId=" + file_id)
        text = self._authed_get(
            self.api_base + "/CloudNotes/api/Resources/GetByFileId?" + q, timeout=60)
        raw = json.loads(text).get("data")
        if raw is None:
            raise ZhongYuError("GetByFileId 未返回 data：" + text[:200])
        inner = json.loads(self.dec(raw))
        return inner.get("resourceList", []) or []


def build_client(creds: dict = None, do_login: bool = True,
                 force_login: bool = False) -> ZhongYuClient:
    """按凭据文件建客户端。

    do_login=True 时的策略（2026-10-18 改）：
      1. 本地有还没过期的 token（JWT 有效期 2 小时）→ 直接用，**不登录**
      2. 没有才登录，登录完把 token 存下来
    过期的兜底交给 _authed_get()：遇到 401 会自动重登一次。
    force_login=True 时忽略缓存，供连续网络/证书失败后的会话重建使用。
    """
    creds = creds or load_credentials()
    cli = ZhongYuClient(creds.get("apiBase", DEFAULT_API_BASE),
                        creds.get("userName", ""), creds.get("password", ""))
    if do_login:
        tok = None if force_login else load_cached_token(cli.user_name, cli.api_base)
        if tok:
            cli.token = tok
        else:
            cli.login()
            save_cached_token(cli.user_name, cli.api_base, cli.token)
    return cli


def notes_of_interest(notes):
    """只保留云笔记本体（type 1/12），过滤掉文件夹等。"""
    return [n for n in notes if n.get("type") in (1, 12)]


_BAD_CHARS = '\\/:*?"<>|\r\n\t'


def safe_name(s) -> str:
    """把笔记名净化为合法的文件夹名（Windows 保留字符全部替换）。"""
    s = "".join("_" if c in _BAD_CHARS else c for c in str(s or "")).strip()
    s = s.rstrip(". ") or "未命名"
    return s[:80]


# ====================================================================== 自测


def _selftest():
    """离线自测：验证密钥长度、AES 往返、跨天重建。不需要账号和网络。"""
    k = aes_key()
    assert len(k) == 16, "密钥长度应为 16，实际 %d" % len(k)

    cli = ZhongYuClient()
    s = "笔记fileId=abc123&页数=3"
    assert cli.dec(cli.enc(s)) == s, "AES 往返失败"

    # 跨天：人为把 cipher 的日期改旧，下一次取用应触发重建
    cli._cipher_day = datetime.date(2000, 1, 1)
    cli._get_cipher()
    assert cli._cipher_day == datetime.date.today(), "跨天重建失败"

    # 不同日期密钥应当不同
    a = aes_key(datetime.datetime(2026, 9, 30))
    b = aes_key(datetime.datetime(2026, 10, 1))
    assert a != b, "不同日期密钥不应相同"

    # 同一日期密钥应当稳定
    assert aes_key(datetime.datetime(2026, 9, 30)) == a, "同日密钥应稳定"

    print("[自测通过] 密钥长度 16 / AES 往返正常 / 跨天自动重建 / 同日密钥稳定")
    print("          今天(%s)的密钥前 4 字节: %r" % (datetime.date.today(), k[:4]))


def _main():
    ap = argparse.ArgumentParser(description="中育云笔记只读客户端")
    ap.add_argument("--selftest", action="store_true", help="离线自测，不需要账号")
    ap.add_argument("--whoami", action="store_true", help="登录并打印身份")
    ap.add_argument("--notes", action="store_true", help="列出全部云笔记")
    ap.add_argument("--resources", metavar="FILE_ID", help="打印某本笔记的完整资源字段")
    ap.add_argument("--creds", help="凭据文件路径（默认 %%LOCALAPPDATA%%\\ZhongYuToolBox\\zy_credentials.json）")
    args = ap.parse_args()

    if args.selftest:
        _selftest()
        return

    credentials = None
    if args.creds:
        with open(args.creds, encoding="utf-8") as stream:
            credentials = json.load(stream)
        # 显式外部凭据不复用当前账号的令牌缓存。
        cli = ZhongYuClient(credentials.get("apiBase", ""),
                            credentials.get("userName", ""), credentials.get("password", ""))
        cli.login()
    else:
        cli = build_client()
    print("已登录：%s（%s）" % (cli.whoami() or "未知", cli.api_base))

    if args.whoami:
        return

    if args.notes or args.resources:
        notes = notes_of_interest(cli.get_all_notes())
        print("共 %d 本云笔记" % len(notes))
        for i, n in enumerate(notes, 1):
            print("  %3d. %s  fileId=%s  type=%s  create=%s"
                  % (i, n.get("fileName"), n.get("fileId"),
                     n.get("type"), n.get("createTime")))

    if args.resources:
        res = cli.get_resources(args.resources)
        print("\n资源条数：%d" % len(res))
        if res:
            print("单条资源的全部字段（用于确认 md5 / 时间戳是否存在）：")
            print(json.dumps(res[0], ensure_ascii=False, indent=2))
            keys = set()
            for r in res:
                keys |= set(r.keys())
            print("\n所有条目出现过的字段全集：")
            print("  " + ", ".join(sorted(keys)))


if __name__ == "__main__":
    try:
        _main()
    except ZhongYuError as e:
        print("[出错] " + str(e))
        sys.exit(1)
