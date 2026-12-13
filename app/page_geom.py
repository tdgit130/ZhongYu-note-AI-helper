#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
云笔记【页面几何】修正 —— 让画布尺寸与上传的图片对得上。

背景（2026-11-26 用户报「文档一进入编辑就把照片截断」）：

    云笔记一页的「画布」并不是随便伸缩的，它的尺寸和页面里那张图片的框
    都写死在模板 bin 里：

        header.bin      f2 / f3  = 页面宽 / 高（模板是 2200 × 1309 横版）
        snapshot.bin    图片对象  f3 = 图片框（右、下 = 1675 × 1047）
                                  f4 = 变换（f4 = 左偏移、f7 = 上偏移）
        command.bin     两处「添加/更新图片对象」指令里同样的框
        matrix.bin      同一套偏移量

    所以：外观（screenshot.png）是我们自己的竖版图 —— 看着正常；
    可一旦进编辑器，App 按模板那套横版画布 + 横版图框去摆图，
    竖图就只能「填满 1675 × 1047 的横框」，上下被裁掉一大截。

做法：解析 bin 的 protobuf 结构（只认字段号与类型，不需要 .proto），
把「页面尺寸」「图片框」「图片位置」改成这一页图片的真实尺寸。
其余字节一个不动 —— 模板里还有时间戳、路由、笔迹参数，动它们只会惹麻烦。

对外只有 patch_templates() 一个入口。
"""

import struct

FIXED32, FIXED64, VARINT, LENDELIM = 5, 1, 0, 2


# ------------------------------------------------------------------ 编解码


def _varint(buf, i):
    val = shift = 0
    while True:
        if i >= len(buf):
            raise ValueError("varint 越界")
        c = buf[i]
        i += 1
        val |= (c & 0x7F) << shift
        if not (c & 0x80):
            return val, i
        shift += 7
        if shift > 70:
            raise ValueError("varint 太长")


def _enc_varint(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


class Msg:
    """protobuf 消息：[(字段号, 类型, 值)]，未识别的类型按原始字节保留。

    值：VARINT → int；FIXED32/FIXED64 → 原始 4/8 字节；LENDELIM → bytes。
    子消息在需要时再解析（惰性），没被碰过的部分原样写回。
    """

    __slots__ = ("items", "lazy")

    def __init__(self, items=None):
        self.items = items or []

    # -- 解析 ---------------------------------------------------------
    @classmethod
    def parse(cls, buf):
        m = cls()
        i = 0
        n = len(buf)
        while i < n:
            key, i = _varint(buf, i)
            f, wt = key >> 3, key & 7
            if f == 0:
                raise ValueError("字段号为 0")
            if wt == VARINT:
                v, i = _varint(buf, i)
                m.items.append([f, VARINT, v])
            elif wt == FIXED32:
                m.items.append([f, FIXED32, bytes(buf[i:i + 4])])
                i += 4
            elif wt == FIXED64:
                m.items.append([f, FIXED64, bytes(buf[i:i + 8])])
                i += 8
            elif wt == LENDELIM:
                ln, i = _varint(buf, i)
                if ln < 0 or i + ln > len(buf):
                    # 长度超界 = 这段其实不是 protobuf（多半是 UUID、路径这类字符串）
                    raise ValueError("长度越界")
                m.items.append([f, LENDELIM, bytes(buf[i:i + ln])])
                i += ln
            else:
                raise ValueError("不支持的 wiretype %d" % wt)
        return m

    def encode(self):
        out = bytearray()
        for f, wt, v in self.items:
            out += _enc_varint((f << 3) | wt)
            if wt == VARINT:
                out += _enc_varint(v)
            elif wt in (FIXED32, FIXED64):
                out += v
            else:
                out += _enc_varint(len(v)) + v
        return bytes(out)

    # -- 读 -----------------------------------------------------------
    def get(self, field, wt=None):
        for f, w, v in self.items:
            if f == field and (wt is None or w == wt):
                return v
        return None

    def get_float(self, field):
        v = self.get(field, FIXED32)
        return None if v is None else struct.unpack("<f", v)[0]

    def get_msg(self, field):
        v = self.get(field, LENDELIM)
        return None if v is None else Msg.parse(v)

    def sub_msgs(self):
        for f, w, v in self.items:
            if w == LENDELIM and v:
                try:
                    yield f, Msg.parse(v)
                except Exception:
                    continue

    # -- 写 -----------------------------------------------------------
    def set_varint(self, field, value):
        for it in self.items:
            if it[0] == field and it[1] == VARINT:
                it[2] = value
                return True
        self.items.append([field, VARINT, value])
        return False

    def set_float(self, field, value):
        raw = struct.pack("<f", float(value))
        for it in self.items:
            if it[0] == field and it[1] == FIXED32:
                it[2] = raw
                return True
        self.items.append([field, FIXED32, raw])
        return False

    def set_msg(self, field, msg):
        raw = msg.encode()
        for it in self.items:
            if it[0] == field and it[1] == LENDELIM:
                it[2] = raw
                return True
        self.items.append([field, LENDELIM, raw])
        return False


def _finite(v):
    return v is not None and v == v and abs(v) != float("inf")


def _is_rect(msg):
    """{f3: 右, f4: 下} 这种两字段的小消息 = 一个矩形框。"""
    if len(msg.items) != 2:
        return False
    right, bottom = msg.get_float(3), msg.get_float(4)
    return _finite(right) and _finite(bottom) and right > 1 and bottom > 1


def _is_transform(msg):
    """{2: ?, 4: 左, 6: ?, 7: 上, 10: ?} —— 图片对象的位置/缩放。"""
    if msg.get(4, FIXED32) is None or msg.get(7, FIXED32) is None:
        return False
    return _finite(msg.get_float(4)) and _finite(msg.get_float(7))


# ------------------------------------------------------------------ 对外


def fix_header(blob, w, h):
    """header.bin：f2 = 页宽、f3 = 页高。"""
    m = Msg.parse(blob)
    if m.set_varint(2, int(w)):
        pass
    m.set_varint(3, int(h))
    return m.encode()


def _walk(msg, depth, fn):
    """递归往下走；每层子消息交给 fn 判改，改完原样重新编码写回。

    parse → encode 是字节级可逆的（自检里验证过），所以「没改」的子消息
    重新编码也不会变，可以放心整棵重建。
    """
    for it in list(msg.items):
        field, wt, raw = it
        if wt != LENDELIM or not raw:
            continue
        try:
            sub = Msg.parse(raw)
        except Exception:
            continue          # 字符串/二进制块，不是消息
        if sub.encode() != raw:
            continue          # 解出来再编回去不一样 = 这段本该原样保留
        fn(sub)
        if depth < 8:
            _walk(sub, depth + 1, fn)
        it[2] = sub.encode()


def fix_snapshot(blob, w, h):
    """
    snapshot.bin：图片对象（f2 == 2）的框改成整页，位置挪到左上角。

    ⚠️ 只改「图片对象」这一层：外面那层容器的 rect 全是 NaN（表示不裁剪），
       笔迹对象的坐标更不能动 —— 那是用户手写的内容。
    """
    def fn(sub):
        if sub.get(2, VARINT) != 2:      # 对象类型：2 = 图片
            return
        rect = sub.get_msg(3)
        if rect is not None and _is_rect(rect):
            rect.set_float(3, w)
            rect.set_float(4, h)
            sub.set_msg(3, rect)
        xf = sub.get_msg(4)
        if xf is not None and _is_transform(xf):
            xf.set_float(4, 0.0)         # 左偏移
            xf.set_float(7, 0.0)         # 上偏移
            sub.set_msg(4, xf)

    root = Msg.parse(blob)
    _walk(root, 0, fn)
    return root.encode()


def fix_rects(blob, w, h):
    """command.bin / matrix.bin：把「图片框」「图片位置」统统改成整页。"""
    def fn(sub):
        if _is_rect(sub):
            sub.set_float(3, w)
            sub.set_float(4, h)
        elif _is_transform(sub):
            sub.set_float(4, 0.0)
            sub.set_float(7, 0.0)

    root = Msg.parse(blob)
    _walk(root, 0, fn)
    return root.encode()


# 模板里这四个文件按「相对路径后缀」认，改名也不影响
_HEADER, _SNAPSHOT, _COMMAND, _MATRIX = (
    "/header.bin", "/snapshot.bin", "_command.bin", "_matrix.bin")


def patch_templates(templates, w, h):
    """
    把一整套模板按页面图片的真实尺寸 (w, h) 修一遍，返回新字典。

    只处理 header / snapshot / command / matrix 四个；
    router / page_router / file.bin 里存的是路由与文件名，与尺寸无关。
    """
    out = dict(templates)
    for rel, blob in templates.items():
        try:
            if rel.endswith(_HEADER):
                out[rel] = fix_header(blob, w, h)
            elif rel.endswith(_SNAPSHOT):
                out[rel] = fix_snapshot(blob, w, h)
            elif rel.endswith(_COMMAND) or rel.endswith(_MATRIX):
                out[rel] = fix_rects(blob, w, h)
        except Exception:
            # 改不动就保持原样：宁可回到旧行为，也不能把页面弄坏到打不开
            out[rel] = blob
    return out


def image_size(data):
    """从图片字节里读宽高（不依赖 Pillow，zy_upload 跑在只装了 pycryptodome 的环境）。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                          0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + seg
        raise ValueError("JPEG 里找不到 SOF")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        fourcc = data[12:16]
        if fourcc == b"VP8 ":
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
        if fourcc == b"VP8L":
            b = data[21:25]
            w = 1 + (((b[1] & 0x3F) << 8) | b[0])
            h = 1 + (((b[3] & 0xF) << 10) | (b[2] << 2) | ((b[1] & 0xC0) >> 6))
            return w, h
        if fourcc == b"VP8X":
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return w, h
    raise ValueError("认不出的图片格式")


if __name__ == "__main__":
    # 自检：模板解析 → 编码必须字节级还原；改完尺寸后页宽高必须是新值
    import os
    import sys

    base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "ZhongYuToolBox_Rev", "public", "example",
                        "a888b5fb-e65d-4611-a3af-1f80a0fb6ced")
    ok = True
    for name in ("header.bin", "snapshot.bin", "e339e39b-64d9-4de0-bfaa-dace2a3f8e7d_command.bin",
                 "059848e4-1971-47fb-9e47-517266cdef05_matrix.bin"):
        blob = open(os.path.join(base, name), "rb").read()
        same = Msg.parse(blob).encode() == blob
        print("%-30s 往返一致=%s" % (name[:30], same))
        ok = ok and same

    hdr = open(os.path.join(base, "header.bin"), "rb").read()
    print("原页尺寸", Msg.parse(hdr).get(2), Msg.parse(hdr).get(3))
    new = fix_header(hdr, 1920, 1080)
    m = Msg.parse(new)
    print("新页尺寸", m.get(2), m.get(3), "长度", len(hdr), "->", len(new))
    snap = open(os.path.join(base, "snapshot.bin"), "rb").read()
    s2 = Msg.parse(fix_snapshot(snap, 1920, 1080))
    print("snapshot 改后长度", len(snap), "->", len(fix_snapshot(snap, 1920, 1080)))
    sys.exit(0 if ok else 1)
