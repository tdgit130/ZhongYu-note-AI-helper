#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
云笔记【写入】模块 —— 把一页图片作为新笔记上传回中育云。

⚠️ 这是本项目第一个会**写数据**的模块：调用成功会在用户账号里创建一本新笔记。
   默认带 `--dry-run`（只换 STS 凭证、不上传），需要显式加 `--go` 才真正写。

流程（1:1 复刻 `src/utils/oss.ts` + `src/api/pdfNote.ts`）：

    1. 取 userId（JWT 的 sub，与资源里的 userId 一致，实测 690）
    2. POST ObjectStorage/GenerateTokenV2Async 换 STS 临时凭证
         sign = MD5("{userId}+note_v2+res+2++0+{nonce}+{ts}").upper()
    3. OSS V1 签名 PUT 上传模板 bin 与页面图
         Authorization: OSS {ak}:{base64(HMAC-SHA1(sk, stringToSign))}
         + x-oss-security-token
    4. POST Resources/AddOrUpdate 写资源清单（每页 9 条）
    5. POST Notes/AddOrUpdate 建笔记（type=12）

关键认知：**云笔记存的不是 PDF，而是「每页一张图 + 8 条固定模板资源」**。
所以这里直接把渲染好的 PNG 当页面图上传，不经过 PDF 那一层。
"""

import argparse
import remote_profile as RP

import base64
import datetime
import hashlib
import hmac
import json
import os
import random
import re
import sys
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import zy_client  # noqa: E402
import page_geom  # noqa: E402

# 本模块只负责把现成的页面图字节传上去，不依赖 Pillow 渲染。

TEMPLATE_UUID = "a888b5fb-e65d-4611-a3af-1f80a0fb6ced"
# 「页面总览图」在模板里的相对路径 —— 这个位置放的就是"整页长什么样"。
# 官方笔记里它由 App 渲染生成，我们按 1920×1080 预先渲染好直接放进去。
SCREENSHOT_REL = TEMPLATE_UUID + "/screenshot.png"

# ⚠️ 正文图必须用这个**固定文件名**（不要改成随机 UUID）：
#   模板里的 `file.bin`（页面清单）**硬编码了这个名字**，换了名字 App 就找不到正文图，
#   编辑时会报「获取页面数据错误」。2026-10-01 实测：用固定名 = 实验E，**可正常编辑**。
IMG_FILENAME = ("B466246B6F67160E63431159941CD9A9"
                "screenCaptureb59d24b6-00fa-4f53-bc4f-1df255a5101a.webp")


# ------------------------------------------------- 本地渲染图：用完自动进回收站
#
# 用户 2026-10-01 指定：回复时在本地生成的页面图（都放在工作区 `_out/` 下）
# 属于临时产物，上传成功后**自动移入回收站**，不要越攒越多。
# ⚠️ 只对 `_out/` 目录里的文件生效 —— 别处的文件一律不动（避免误伤用户的文件）。
OUT_DIR = RP.output_dir(os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_out"))


def _is_in_out_dir(path):
    """path 是否在工作区 `_out/` 目录内（含子目录）。"""
    try:
        p = os.path.abspath(path)
        return os.path.commonpath([p, OUT_DIR]) == os.path.abspath(OUT_DIR)
    except Exception:
        return False


def recycle_paths(paths):
    """
    把本地文件移入**回收站**（不直接删除），失败静默忽略。仅 Windows 有效。

    走 shell32.SHFileOperationW（wFunc=FO_DELETE + FOF_ALLOWUNDO）。
    注意：wFunc 必须是 0x3，0x10 是 FOF_NOCONFIRMATION 的标志位，绝不能与它混用。
    """
    if not sys.platform.startswith("win"):
        return []
    import ctypes
    from ctypes import wintypes

    FO_DELETE, FOF_ALLOWUNDO = 0x3, 0x40
    FOF_NOCONFIRMATION, FOF_SILENT, FOF_NOERRORUI = 0x10, 0x4, 0x400

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", ctypes.c_uint),
            ("pFrom", ctypes.c_wchar_p),
            ("pTo", ctypes.c_wchar_p),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_wchar_p),
        ]

    shell32 = ctypes.windll.shell32
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]

    done = []
    for p in paths:
        if not p:
            continue
        p = os.path.abspath(p)
        if not os.path.exists(p):
            continue
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = ctypes.c_wchar_p(p.rstrip("\\/") + "\0")
        op.fFlags = (FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI)
        op.fAnyOperationsAborted = False
        try:
            shell32.SHFileOperationW(ctypes.byref(op))
        except BaseException:
            # ⚠️ 某些环境（IDE 沙箱、企业安全软件）会给"批量删除"套一层保护，
            #    直接在 ctypes 调用处 raise SystemExit(1)。它会把调用它的线程
            #    一起带走 —— 巡检因此每 6 秒崩一次，连崩 4200 多次（2026-11-26 实测）。
            #    清临时图本来就是"尽力而为"，失败就当没删，绝不能让上层线程死掉。
            continue
        done.append(p)
    return done
TEMPLATE_BASE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "ZhongYuToolBox_Rev", "public", "example")

# 每页 8 条固定模板资源（相对路径 / 固定 md5 / resourceType）
TEMPLATE_RESOURCES = [
    ("page_router.bin", "C6FFAEB070ADBEC6B886BE63587CB0F8", 1),
    (TEMPLATE_UUID + "/059848e4-1971-47fb-9e47-517266cdef05_matrix.bin",
     "5D03C5A75809ED20D24C18388BB8AB63", 1),
    (TEMPLATE_UUID + "/a2b4fb47-3623-45be-9fe9-57fc62e66651_file.bin",
     "5924B6262213683E6A4A2AFD3E4A270B", 1),
    (TEMPLATE_UUID + "/e339e39b-64d9-4de0-bfaa-dace2a3f8e7d_command.bin",
     "FEC4C90827E797E54126BB996BF0AF05", 1),
    (TEMPLATE_UUID + "/header.bin", "A929A287A521818CA4E56A9E643866AE", 1),
    (TEMPLATE_UUID + "/router.bin", "053971527BD9F3D4E3F9B2A1A4D2023F", 1),
    (TEMPLATE_UUID + "/screenshot.png", "538BC7AC54289E9EAA758C50A006AE59", 2),
    (TEMPLATE_UUID + "/snapshot.bin", "9A26C2CA8A7C8731602497EA578C994F", 1),
]

# 注：`pdfNote.ts` 的 md5 表**不准**（模板 screenshot 真实 md5 是 2454A8F5…，
# 不是它写的 538BC7AC…），所以本模块的 md5 一律用**实际内容值**；
# 但它的正文图**固定文件名**是对的，必须照用（见上面 IMG_FILENAME）。


# ------------------------------------------------- 为什么**不上传** page_mdb（画布数据库）
#
# ⚠️⚠️ 一段弯路的结论（2026-10-01，别再走回头路）：
#   · 曾以为「9 条资源缺 page_mdb → 所以打不开编辑」，于是从官方笔记借 `data.mdb`
#     做等长字节替换后一起上传。**这是错的**：借来的画布库和内容对不上，
#     会让笔记点进去直接变空白，比不传还糟。
#   · 真相：`page_mdb` / `snapshot.bin` / `screenshot.png` 都是 **App 首次打开该页时
#     自己生成**的；上传只需给「8 模板 + 1 正文图」共 9 条，App 会自己补画布。
#   · 真正导致「能预览、一进编辑就报错」的元凶是**模板文件被 git 的 CRLF 污染**
#     （`page_router.bin` / `file.bin` 里的 \n 被 core.autocrlf 换成 \r\n）。
#     已在 `load_templates()` 做 LF 归一化，并在仓库加了 `.gitattributes` 防复发。


# ------------------------------------------------------------------ 基础工具


def get_user_id(cli):
    """userId 取自 JWT 的 sub（实测 690，与资源条目里的 userId 一致）。"""
    tok = cli.token or ""
    try:
        payload = tok.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        pl = json.loads(base64.urlsafe_b64decode(payload))
        return str(pl.get("sub") or "")
    except Exception:
        return ""


def generate_nonce():
    """复刻 generateNonce —— 就是标准 UUID v4。"""
    return str(uuid.uuid4())


def generate_custom_file_id(prefix="h", length=32):
    """
    复刻 generateCustomFileId：`h` + 32 位 **0-9a-z 三十六进制**随机串。

    ⚠️ 这里踩过坑：最初用 `uuid4().hex` 生成，那是**纯十六进制（0-9a-f）**，
    永远不含 g-z。而官方实现刻意重试到出现 g-z 为止，可见服务端/客户端
    对 ID 的字符集是有期待的（实测官方 fileId 形如
    `h08yneq62udrp6ikiopr1dfnlgsqg2h0u`，含 y/n/q/k/o/l/g）。
    """
    all_chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    while True:
        body = "".join(random.choice(all_chars) for _ in range(length))
        if any("g" <= c <= "z" for c in body):
            return prefix + body


def md5_upper(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest().upper()


def build_note_name(title=None, full_name=None, now=None):
    """
    生成云笔记名：`Codex回复-{标题}-{月日}-{时分}`。

    为什么要带标题：光靠时间戳（旧格式 `Codex回复-0930-2158`），
    事后翻列表根本想不起那条回复在讲什么。
    为什么还要带时间：同一个标题可能回复很多次，得能区分。

    例：`Codex回复-问候-0930-2216`

    · 给了 full_name 就原样返回（留个后门）
    · title 为空则退化成只有时间：`Codex回复-0930-2216`
    """
    if full_name:
        return full_name
    now = now or datetime.datetime.now()
    stamp = now.strftime("%m%d-%H%M")
    if not title:
        return "Codex回复-%s" % stamp
    bad = '\\/:*?"<>|\r\n\t'
    t = "".join("_" if c in bad else c for c in str(title)).strip()
    t = t[:24].rstrip(". ") or "回复"
    return "Codex回复-%s-%s" % (t, stamp)


# ------------------------------------------------------------------ STS 凭证


def generate_sts_token(cli, user_id, fc="note_v2", fr="res", ft=2, fe="", fo="0",
                       nonce=None, ts=None):
    """
    换 STS 临时凭证。复刻 oss.ts 的 generateStsToken。

    注意 sign 与 body 的不一致（照抄官方，别"修"）：
      · sign 里的 fc 是**字符串** "note_v2"
      · body 里的 fc 是**数字** 1（V_MAP["note_v2"] = 1）
    """
    nonce = nonce or generate_nonce()
    ts = ts or int(datetime.datetime.now().timestamp() * 1000)

    raw = "%s+%s+%s+%s+%s+%s+%s+%s" % (user_id, fc, fr, ft, fe, fo, nonce, ts)
    sign = md5_upper(raw)

    V_MAP = {"note_v2": 1}
    G_MAP = {"res": 1}
    body = {
        "fc": V_MAP.get(fc, 1),
        "fr": G_MAP.get(fr, 1),
        "ft": ft,
        "fe": fe,
        "fo": fo,
        "nonce": nonce,
        "ts": ts,
        "sign": sign,
    }
    status, text = cli.authenticated(lambda headers: cli._request(
        cli.api_base + "/api/services/app/ObjectStorage/GenerateTokenV2Async",
        method="POST", body=body, headers=headers, timeout=60))
    if status != 200:
        raise zy_client.ZhongYuError("换 STS 失败 HTTP %s：%s" % (status, text[:300]))
    data = json.loads(text)
    if not data.get("result"):
        raise zy_client.ZhongYuError("换 STS 失败：" + text[:300])
    return data["result"], nonce


# ------------------------------------------------------------------ OSS 上传


def oss_put(sts, remote_file, data, content_type="application/octet-stream",
            timeout=180, debug=False):
    """
    用 OSS V1 签名直传一个对象。

    stringToSign =
        VERB \\n Content-MD5 \\n Content-Type \\n Date \\n
        CanonicalizedOSSHeaders \\n CanonicalizedResource

    这里**刻意不发任何多余的 x-oss-* 头**（除了必须的 security-token），
    因为所有 x-oss-* 头都会被服务端算进签名 —— 多发一个就得同步签一个，
    少一事不如少一事。
    """
    ak = sts["accessKeyId"]
    sk = sts["accessKeySecret"]
    token = sts["securityToken"]
    bucket = sts["bucket"]
    endpoint = (sts.get("endpoint") or
                "https://%s.oss-cn-hangzhou.aliyuncs.com" % bucket).rstrip("/")

    url = endpoint + "/" + remote_file
    date = datetime.datetime.utcnow().strftime("%a, %d %b %Y %H:%M:%S GMT")

    string_to_sign = "\n".join([
        "PUT",
        "",                      # Content-MD5 空
        content_type,
        date,
        "x-oss-security-token:" + token,
        "/%s/%s" % (bucket, remote_file),
    ])
    sig = base64.b64encode(
        hmac.new(sk.encode("utf-8"), string_to_sign.encode("utf-8"),
                 hashlib.sha1).digest()).decode()

    if debug:
        sys.stderr.write("[oss] PUT %s\n%s\n" % (url, string_to_sign))

    req = urllib.request.Request(url, data=data, method="PUT", headers={
        "Date": date,
        "Content-Type": content_type,
        "Content-Length": str(len(data)),
        "x-oss-security-token": token,
        "Authorization": "OSS %s:%s" % (ak, sig),
    })
    try:
        with zy_client.open_request(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise zy_client.ZhongYuError(
            "OSS 上传失败 HTTP %s：%s\n对象：%s" % (e.code, body[:400], remote_file))
    except (urllib.error.URLError, OSError) as e:
        raise zy_client.ZhongYuError(
            "OSS 上传网络失败：%s\n对象：%s"
            % (zy_client.describe_error(e), remote_file)) from e


# ------------------------------------------------------------------ 写数据


def _post_raw(cli, path, raw_body, timeout=90):
    """POST 一段**已经是密文**的原始字符串（AddOrUpdate 要求 body 就是密文）。

    2026-10-18：加了 401 自动重登 —— 现在 token 会缓存 2 小时，
    过期后第一发必然是 401，不重试的话上传会直接失败。
    """
    def post(headers):
        req = urllib.request.Request(
            cli.api_base + path, data=raw_body.encode("utf-8"), method="POST",
            headers={**headers, "Content-Type": "application/json; charset=UTF-8"})
        try:
            with cli.open(req, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as e:
            raise zy_client.ZhongYuError(
                "写入请求网络失败：%s\n%s"
                % (cli.api_base + path, zy_client.describe_error(e))) from e

    return cli.authenticated(post)


def save_resource_list(cli, resource_list):
    raw = cli.enc(json.dumps(resource_list, ensure_ascii=False))
    status, text = _post_raw(cli, "/CloudNotes/api/Resources/AddOrUpdate", raw)
    try:
        data = json.loads(text)
    except Exception:
        raise zy_client.ZhongYuError("保存资源返回非 JSON HTTP %s：%s" % (status, text[:300]))
    if data.get("code") != 0:
        raise zy_client.ZhongYuError("保存资源失败：" + text[:400])
    return data


def _oss_day():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y%m%d")


def save_note(cli, user_id, file_id, file_name, oss_root, parent_id="0", *, today=None):
    today = today or _oss_day()
    file_url = "%snote_v2/res/%s/%s/%s/" % (oss_root, user_id, today, file_id)
    payload = {
        "fileId": file_id,
        "fileName": file_name,
        "parentId": parent_id,
        "type": "12",
        "fileUrl": file_url,
    }
    raw = cli.enc(json.dumps(payload, ensure_ascii=False))
    status, text = _post_raw(cli, "/CloudNotes/api/Notes/AddOrUpdate", raw)
    try:
        data = json.loads(text)
    except Exception:
        raise zy_client.ZhongYuError("保存笔记返回非 JSON HTTP %s：%s" % (status, text[:300]))
    if data.get("code") != 0:
        raise zy_client.ZhongYuError("保存笔记失败：" + text[:400])
    return data


def create_folder(cli, name, parent_id="0"):
    """在 parent 下新建一个文件夹（type=0），返回新文件夹的 fileId。

    ⚠️ 这是**写操作**：成功会在用户账号里真的建出一个文件夹。
       只在「按名字找不到目标文件夹」时由目录初始化调用；
       失败就直接把异常抛给上层（上层的处理是跳过本轮，不会乱读别的目录）。
    """
    fid = str(uuid.uuid4())
    payload = {
        "fileId": fid,
        "fileName": name,
        "fileUrl": "",          # 平板 App 靠这个字段渲染文件夹，缺了网页能看但 App 不显示
        "parentId": str(parent_id or "0"),
        "type": "0",
    }
    raw = cli.enc(json.dumps(payload, ensure_ascii=False))
    status, text = _post_raw(cli, "/CloudNotes/api/Notes/AddOrUpdate", raw)
    try:
        data = json.loads(text)
    except Exception:
        raise zy_client.ZhongYuError(
            "建文件夹返回非 JSON HTTP %s：%s" % (status, text[:300]))
    if data.get("code") != 0:
        raise zy_client.ZhongYuError("建文件夹失败：" + text[:400])
    return fid


def move_note(cli, note, target):
    payload = {key: note[key] for key in ('fileId', 'fileName', 'type', 'fileUrl')}
    payload['parentId'] = target
    raw = cli.enc(json.dumps(payload, ensure_ascii=False))
    status, text = _post_raw(cli, '/CloudNotes/api/Notes/AddOrUpdate', raw)
    if status != 200 or json.loads(text).get('code') != 0:
        raise zy_client.ZhongYuError('归档接口未确认成功')


def rename_note(cli, file_id, new_name, *, expected=None):
    """
    给已有笔记改名（`Notes/AddOrUpdate` 覆盖 fileName）。

    ⚠️ 必须把原有的 `parentId` / `fileUrl` **一起回传** ——
    这个接口是"整套覆盖"，漏字段可能把笔记改成空壳。
    """
    cur = next((n for n in cli.get_all_notes() if n.get("fileId") == file_id), None)
    if not cur:
        raise zy_client.ZhongYuError("找不到笔记：" + file_id)
    if expected is not None:
        from archive_index import snapshot
        from archive_folders import active
        if not active(cur) or snapshot(cur) != snapshot(expected) or str(cur.get('type')) != '12':
            raise zy_client.ZhongYuError('回执版本或位置已改变，取消改名')
    payload = {
        "fileId": file_id,
        "fileName": new_name,
        "parentId": cur.get("parentId") or "0",
        "type": "12",
        "fileUrl": cur.get("fileUrl") or "",
    }
    raw = cli.enc(json.dumps(payload, ensure_ascii=False))
    status, text = _post_raw(cli, "/CloudNotes/api/Notes/AddOrUpdate", raw)
    try:
        data = json.loads(text)
    except Exception:
        raise zy_client.ZhongYuError("改名返回非 JSON HTTP %s：%s" % (status, text[:300]))
    if data.get("code") != 0:
        raise zy_client.ZhongYuError("改名失败：" + text[:400])
    return cur.get("fileName")


# ------------------------------------------------------------------ 主流程


def load_templates():
    """读本地模板文件（来自 ZhongYuToolBox_Rev/public/example/）。"""
    out = {}
    for rel, _, _ in TEMPLATE_RESOURCES:
        p = os.path.join(TEMPLATE_BASE, rel.replace("/", os.sep))
        if not os.path.exists(p):
            raise zy_client.ZhongYuError("模板文件缺失：" + p)
        with open(p, "rb") as f:
            data = f.read()
        # ⚠️ 防御性归一化：模板里的路由表（`page_router.bin` / `file.bin`）**对行尾敏感**，
        # git 的 core.autocrlf=true 会把 \n 换成 \r\n，App 解析时直接报
        # 「获取页面数据错误」。2026-10-01 踩过（只差 2 字节，极隐蔽）。
        # 对本身不含 CRLF 的模板是空操作，安全。
        if rel.endswith(".bin"):
            data = data.replace(b"\r\n", b"\n")
        out[rel] = data
    return out


def _bind_page_image(templates, page_templates, body_bytes):
    """Bind the final page bytes to the file manifest and its three router entries."""
    file_rel, = (rel for rel in templates if rel.endswith('_file.bin'))
    router_rel = TEMPLATE_UUID + '/router.bin'
    hashes = re.findall(rb'[0-9a-f]{64}', templates[file_rel])
    if len(hashes) != 1:
        raise zy_client.ZhongYuError('file.bin 图片摘要结构不符')
    page_templates[file_rel] = templates[file_rel].replace(
        hashes[0], hashlib.sha256(body_bytes).hexdigest().encode('ascii'))
    router = templates[router_rel]
    for rel, original in templates.items():
        if rel.endswith(('_file.bin', '_matrix.bin', '_command.bin')):
            old = hashlib.sha256(original).hexdigest().encode('ascii')
            if router.count(old) != 1:
                raise zy_client.ZhongYuError('router.bin 摘要不匹配：' + rel)
            router = router.replace(old, hashlib.sha256(page_templates[rel]).hexdigest().encode('ascii'))
    page_templates[router_rel] = router


def _committed_delivery(cli, parent_id, file_id):
    note = next((row for row in cli.folder_notes(parent_id) if row.get('fileId') == file_id), None)
    if note is None:
        return None
    groups = {}
    for row in cli.get_resources(file_id):
        if row.get('fileId') != file_id or row.get('wasDeleted') is True:
            continue
        index = int(row['pageIndex'])
        page = groups.setdefault(index, {'pageIndex': index})
        kind = int(row['resourceType'])
        if kind in (0, 2):
            page['pageImage' if kind == 0 else 'screenshot'] = row['ossImageUrl']
    pages = [groups[index] for index in sorted(groups)]
    if not pages or any(page['pageIndex'] != index or not page.get('pageImage') or not page.get('screenshot')
                        for index, page in enumerate(pages)):
        raise zy_client.ZhongYuError('笔记已保存，资源清单尚未完整，稍后重试')
    return dict(fileId=file_id, fileName=note['fileName'], fileUrl=note['fileUrl'],
                uploadedObjects=0, pageCount=len(pages), pages=pages, pageImage=pages[0]['pageImage'],
                screenshot=pages[0]['screenshot'], recycledLocal=[])


def delivery_digest(user_id, delivery_id):
    return hashlib.sha256(f'{user_id}/{delivery_id}'.encode()).hexdigest()


def delivery_file_id(digest):
    return 'hz' + digest[:31]


def upload_note_pages(cli, pages, note_name, parent_id="0", progress=print,
                      keep_source=False, *, delivery_id=None):
    """
    把一个或多个页面图上传成**同一本笔记**（多页 PDF 笔记结构）。

    pages —— [(总览图路径, 正文图路径或 None), ...]

    云笔记一本笔记可以有多页，页由资源清单里的 `pageIndex` 决定：
    每页各自一个 page_hash 目录、各自带 8 条模板资源 + 1 张正文图，
    pageIndex 依次 0、1、2…。App 按页翻看，每页都是标准 1920×1080 ——
    既不用把几页拼成一张长图（会长图被整页缩放、字发糊），
    也不用拆成好几本笔记。

    返回 dict：fileId / fileName / fileUrl / pageCount / pages / 已上传对象数
    """
    user_id = get_user_id(cli)
    if not user_id:
        raise zy_client.ZhongYuError("拿不到 userId（JWT 里没有 sub）")

    pages = list(pages or [])
    if not pages:
        raise zy_client.ZhongYuError("没有要上传的页面图")

    today = _oss_day()
    custom_file_id = generate_custom_file_id()
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    base_ms = int(datetime.datetime.now().timestamp() * 1000)
    if delivery_id:
        digest = delivery_digest(user_id, delivery_id)
        custom_file_id = delivery_file_id(digest)
        committed = _committed_delivery(cli, parent_id, custom_file_id)
        if committed:
            if not keep_source:
                paths = [path for item in pages for path in
                         ((item,) if isinstance(item, (str, bytes, os.PathLike)) else item) if path and _is_in_out_dir(path)]
                committed['recycledLocal'] = recycle_paths(list(dict.fromkeys(paths)))
            return committed
        base_ms = 10**12 + int(digest[31:43], 16) % (8 * 10**12)

    progress("1/5 换 STS 凭证 …")
    sts, nonce = generate_sts_token(cli, user_id, "note_v2", nonce=custom_file_id)
    progress("     桶=%s  region=%s  endpoint=%s"
             % (sts.get("bucket"), sts.get("region"), sts.get("endpoint")))

    # 用服务端返回的 endpoint **原样**拼接。
    # 实测官方笔记里存的是 `http://...`，别自作主张升级成 https ——
    # 客户端拿 fileUrl / ossImageUrl 去取图，scheme 保持一致最稳。
    oss_root = (sts.get("endpoint")
                or "https://%s.%s.aliyuncs.com" % (sts["bucket"], sts.get("region"))
                ).rstrip("/") + "/"

    progress("2/5 上传模板文件（%d 页）…" % len(pages))
    templates = load_templates()
    resource_list = []
    page_infos = []
    uploaded = 0
    local_paths = []

    for k, item in enumerate(pages):
        if isinstance(item, (str, bytes)):
            image_path, body_image_path = item, None
        else:
            image_path, body_image_path = item
        with open(image_path, "rb") as f:
            page_shot = f.read()
        if body_image_path and os.path.exists(body_image_path):
            with open(body_image_path, "rb") as f:
                body_bytes = f.read()
        else:
            body_bytes = page_shot
        local_paths += [p for p in (image_path, body_image_path) if p]

        # 每页一个 page_hash（毫秒时间戳 + 页序），App 按目录区分页面
        page_hash = str(base_ms + k)

        # ⭐ 把「页面总览图」screenshot.png 换成我方渲染好的整页图。
        #   官方笔记的 screenshot.png 就是 App 渲染出的整页画面（本项目为 1920×1080 PNG），
        #   我们预先渲染好直接放进去，打开即见内容。
        #
        # ⚠️ 只换图不够：模板里的**画布尺寸**（header.bin 2200×1309）和
        #    **图片框**（snapshot/command/matrix 1675×1047）还是官方样张的横版尺寸。
        #    外观走的是 screenshot，所以看着没问题；一旦进编辑，App 按那套横版
        #    画布和图框摆图，竖版图就被裁掉上下 —— 用户 2026-11-26 报的
        #    「文档一进入编辑就把照片截断」就是这个。这里按本页图片真实尺寸改一遍。
        try:
            iw, ih = page_geom.image_size(page_shot)
            page_templates = page_geom.patch_templates(templates, iw, ih)
        except Exception:
            page_templates = dict(templates)
        _bind_page_image(templates, page_templates, body_bytes)
        page_templates[SCREENSHOT_REL] = page_shot
        for rel, blob in page_templates.items():
            remote = "note_v2/res/%s/%s/%s/%s/%s" % (user_id, today, custom_file_id,
                                                     page_hash, rel)
            oss_put(sts, remote, blob)
            uploaded += 1

        # 正文图（页内图片素材）。文件名必须固定，模板 `file.bin` 里硬编码了它，
        # 换了名字 App 会找不到正文图，编辑时报「获取页面数据错误」（2026-10-01 实测）。
        img_bytes = body_bytes
        img_filename = IMG_FILENAME
        img_md5 = hashlib.md5(img_bytes).hexdigest().upper()
        img_remote = "note_v2/res/%s/%s/%s/%s/%s" % (user_id, today, custom_file_id,
                                                     page_hash, img_filename)
        ctype = "image/jpeg" if img_bytes[:2] == b"\xff\xd8" else "image/png"
        oss_put(sts, img_remote, img_bytes, content_type=ctype)
        uploaded += 1

        page_base = ("/storage/emulated/0/Android/data/com.friday.cloudsnote/userNote/"
                     "%s/note/%s/%s" % (user_id, custom_file_id, page_hash))
        base_oss = "%snote_v2/res/%s/%s/%s/%s" % (oss_root, user_id, today,
                                                  custom_file_id, page_hash)
        for rel, md5v, rtype in TEMPLATE_RESOURCES:
            blob = page_templates[rel]
            resource_list.append({
                "id": "%s/%s" % (page_base, rel),
                "fileId": custom_file_id,
                "pageName": page_base,
                "pageIndex": k,
                # 用**实际内容的 md5**（模板里那份硬编码值有 3 条对不上，
                #  服务端反正会重算，但传真值更不容易让客户端误判"文件损坏"）
                "md5": hashlib.md5(blob).hexdigest().upper(),
                "resourceType": rtype,
                "ossImageUrl": "%s/%s" % (base_oss, rel),
                "createTimeStamp": stamp,
                "updateTimeStamp": stamp,
                "toBeUploaded": False,
                "wasDeleted": False,
            })
        resource_list.append({
            "id": "%s/res/image/%s" % (page_base, img_filename),
            "fileId": custom_file_id,
            "pageName": page_base,
            "pageIndex": k,
            "md5": img_md5,
            "resourceType": 0,
            "ossImageUrl": "%s/%s" % (base_oss, img_filename),
            "createTimeStamp": stamp,
            "updateTimeStamp": stamp,
            "toBeUploaded": False,
            "wasDeleted": False,
        })
        page_infos.append({
            "pageIndex": k,
            "pageImage": "%s/%s" % (base_oss, img_filename),
            "screenshot": "%s/%s" % (base_oss, SCREENSHOT_REL),
        })
        progress("     第 %d/%d 页已上传" % (k + 1, len(pages)))

    # 共 9 条/页 = 8 模板 + 1 正文图。**不含 page_mdb**（App 打开时会自己补）。
    progress("3/5 写资源清单 …（%d 页 / %d 条）" % (len(pages), len(resource_list)))
    save_resource_list(cli, resource_list)

    progress("4/5 建笔记 …")
    save_note(cli, user_id, custom_file_id, note_name, oss_root, parent_id, today=today)

    # 本地渲染图用完自动进回收站（只处理 `_out/` 下的，见文件上方说明）
    recycled = []
    if not keep_source:
        recycled = recycle_paths([p for p in dict.fromkeys(local_paths)
                                  if p and _is_in_out_dir(p)])
        if recycled:
            progress("     本地渲染图已移入回收站：%s"
                     % "、".join(os.path.basename(x) for x in recycled))

    progress("5/5 完成：%s（%d 页）" % (note_name, len(pages)))
    return {
        "fileId": custom_file_id,
        "fileName": note_name,
        "fileUrl": "%snote_v2/res/%s/%s/%s/" % (oss_root, user_id, today, custom_file_id),
        "uploadedObjects": uploaded,
        "pageCount": len(pages),
        "pages": page_infos,
        "pageImage": page_infos[0]["pageImage"],
        "screenshot": page_infos[0]["screenshot"],
        "recycledLocal": recycled,
    }


def upload_note_page(cli, image_path, note_name, parent_id="0", progress=print,
                     body_image_path=None, keep_source=False, *, delivery_id=None):
    """单页版本的薄封装（老调用方不用改）。"""
    return upload_note_pages(cli, [(image_path, body_image_path)], note_name,
                             parent_id=parent_id, progress=progress,
                             keep_source=keep_source, delivery_id=delivery_id)


def _main():
    ap = argparse.ArgumentParser(description="把一页图片上传成中育云笔记（写操作）")
    ap.add_argument("--image", required=True, help="页面图路径")
    ap.add_argument("--body-image",
                    help="页内图片素材（建议 JPEG）；不传则复用 --image")
    ap.add_argument("--name", default=None,
                    help="完整笔记名（给了就原样用，覆盖 --title 规则）")
    ap.add_argument("--title", default=None,
                    help="回复标题。命名规则：Codex回复-{标题}-{月日}-{时分}，"
                         "例如「Codex回复-问候-0930-2216」")
    ap.add_argument("--parent", default="0", help="父文件夹 fileId，默认放根目录")
    ap.add_argument("--dry-run", action="store_true", help="只换 STS，不上传（安全）")
    ap.add_argument("--keep-source", action="store_true",
                    help="保留本地渲染图（默认上传成功后自动移入回收站）")
    ap.add_argument("--rename", metavar="FILE_ID",
                    help="只给已有笔记改名（配合 --title），不做上传")
    ap.add_argument("--go", action="store_true", help="真的写进云笔记")
    ap.add_argument("--debug", action="store_true", help="打印签名原文")
    args = ap.parse_args()

    cli = zy_client.build_client()
    uid = get_user_id(cli)
    print("已登录：%s   userId=%s   服务器=%s" % (cli.whoami() or "?", uid, cli.api_base))

    if args.rename:
        new_name = build_note_name(args.title, args.name)
        old_name = rename_note(cli, args.rename, new_name)
        print("\n改名完成：\n  旧名  %s\n  新名  %s" % (old_name, new_name))
        return

    if args.dry_run or not args.go:
        print("\n[DRY-RUN] 只验证 STS 凭证获取，不上传任何东西。")
        sts, nonce = generate_sts_token(cli, uid, "note_v2")
        print("  凭证获取成功：")
        print("    bucket        = %s" % sts.get("bucket"))
        print("    region        = %s" % sts.get("region"))
        print("    endpoint      = %s" % sts.get("endpoint"))
        print("    accessKeyId   = %s…" % str(sts.get("accessKeyId"))[:8])
        print("    securityToken = %s…" % str(sts.get("securityToken"))[:24])
        if not args.go:
            print("\n没有加 --go，到此为止（未写任何数据）。")
        return

    # 准备页面图
    image = args.image
    if not os.path.exists(image):
        raise zy_client.ZhongYuError("找不到页面图：" + image)

    # 命名规则：Codex回复-{标题}-{月日}-{时分}
    #   标题：一眼看出这条回复在讲什么（2~6 字，从内容里提炼）
    #   时间：区分「同一个标题的多次回复」
    # 例：Codex回复-问候-0930-2216
    name = build_note_name(args.title, args.name)
    print("\n准备上传：%s\n笔记名：%s" % (image, name))
    print("-" * 60)
    r = upload_note_page(cli, image, name, parent_id=args.parent, progress=print,
                         body_image_path=args.body_image,
                         keep_source=args.keep_source)
    print("-" * 60)
    print("上传完成：")
    for k, v in r.items():
        print("  %-16s %s" % (k, v))


if __name__ == "__main__":
    try:
        _main()
    except zy_client.ZhongYuError as e:
        print("[出错] " + str(e))
        sys.exit(1)
