#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""彩色示意图 / 化学结构渲染（云笔记排版用）。

为什么单独一个模块
------------------
`send_text.py` 只负责「文字怎么排」，题目里的**图形**是另一件事：
坐标系、圆、切线、受力箭头，笔画位置算错一点就全歪。放这里可以单独跑：

    python viz.py fig  图.txt  _out/图.png
    python viz.py mol  "c1ccccc1"  _out/苯.png

两个入口都给 `render_only()` 用：
    render_figure(spec, max_w, max_h, scale) -> (PIL.Image, 逻辑宽, 逻辑高) | None
    render_molecule(smiles, max_w, max_h, scale) -> (PIL.Image, 逻辑宽, 逻辑高) | None
返回的图已经按 scale 倍分辨率画好（与整页 SS 超采样一致），尺寸单位是**逻辑像素**。

图形 DSL
--------
一个 ```figure 代码块 = 若干行命令，一行一条，`#` 开头的**整行**是注释
（颜色也以 # 开头，所以只认行首）：

    canvas -6 6 -4 4          画布范围（不给就按图形自动取）
    axes                      坐标轴 + 刻度 + 箭头
    grid                      淡网格
    aspect fill               拉伸填满（函数图用；默认等比，保证圆是圆）
    circle 0 0 2 #2563EB | O  圆心 半径 颜色 标签
    point 1 2 #DC2626 | P     空心点 + 标签
    dot 1 1 #111827 6         实心点（最后一个数是半径 px，可省）
    seg 0 0 2 1 #111827       线段
    line -3 0 3 0 #94A3B8     无限长直线（画到画布边）
    arrow 0 0 2 1 #EF4444 | F 带箭头的向量（力、速度）
    poly 0 0 2 0 2 3 #10B981 fill
    rect 0 0 3 2 #0EA5E9 fill
    arc 0 0 2 0 90 #7C3AED    圆心 半径 起始角 终止角（度，逆时针）
    angle 2 0 0 1 1 #F59E0B   A 点、顶点 B、C 点 → 画 ∠ABC 的弧
    func x^2 -2 2 #8B5CF6     表达式 起点 终点
    text 1 2 #111827 | 图 1    纯标注

颜色写 `#RRGGBB` 或 red/blue/green/orange/purple/teal/gray/ink。
标签一律写在 `|` 后面，可以带空格；不写就是没有标签。
"""
import io
import math
import os
import re

from PIL import Image, ImageChops, ImageDraw, ImageFont

# 字体：跟正文同一套（雅黑），标签才不会有"外挂"感
FONT_CN = "C:/Windows/Fonts/msyhbd.ttc"
FONT_CN_R = "C:/Windows/Fonts/msyh.ttc"

INK = (23, 31, 45)
AXIS = (148, 163, 184)
GRID = (228, 234, 244)
LABEL = (110, 124, 146)

COLORS = {
    "ink": "#17202D", "black": "#17202D",
    "red": "#DC2626", "blue": "#2563EB", "green": "#059669",
    "orange": "#EA580C", "purple": "#7C3AED", "teal": "#0D9488",
    "gray": "#94A3B8", "grey": "#94A3B8", "yellow": "#CA8A04",
    "pink": "#DB2777", "cyan": "#0891B2", "brown": "#92400E",
}


def _hex(c, default=INK):
    """颜色 token → RGBA。认 #RRGGBB / #RGB / 英文名。"""
    s = str(c or "").strip().lower()
    if not s:
        return default
    s = COLORS.get(s, s)
    m = re.fullmatch(r"#([0-9a-f]{6})", s)
    if m:
        v = m.group(1)
        return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4)) + (255,)
    m = re.fullmatch(r"#([0-9a-f]{3})", s)
    if m:
        v = m.group(1)
        return tuple(int(v[i] * 2, 16) for i in range(3)) + (255,)
    return default


def _like_color(tok):
    t = str(tok or "").strip().lower()
    return bool(re.fullmatch(r"#[0-9a-fA-F]{3,8}", t) or t in COLORS)


def _num(tok):
    """宽容地取一个数：允许 (1,2) 这种坐标写法、允许末尾逗号。"""
    s = str(tok or "").strip().strip("()[]").replace(",", " ").split()
    if len(s) != 1:
        raise ValueError("not a number: %r" % (tok,))
    return float(s[0])


def _is_num(tok):
    try:
        _num(tok)
        return True
    except Exception:
        return False


def _font(size, bold=True):
    path = FONT_CN if bold else FONT_CN_R
    if not os.path.exists(path):
        path = FONT_CN_R if os.path.exists(FONT_CN_R) else None
    try:
        return ImageFont.truetype(path, int(size)) if path else ImageFont.load_default()
    except Exception:
        return ImageFont.load_default()


def _split_label(line):
    """`... | 标签` → (前半, 标签)。标签里可以再有竖线，全都留着。"""
    if "|" not in line:
        return line, ""
    a, b = line.split("|", 1)
    return a, b.strip()


# ------------------------------------------------------------------ 解析

KNOWN = ("circle", "point", "dot", "seg", "line", "arrow", "poly",
         "rect", "arc", "angle", "func", "text")


class _Spec:
    """把 DSL 解析成一条条 (cmd, args, color, label)。"""

    def __init__(self, text):
        self.items = []
        self.canvas = None
        self.axes = False
        self.grid = False
        self.fill_aspect = False
        for raw in str(text or "").replace("\t", "    ").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("//"):
                continue
            head, label = _split_label(line)
            tok = head.split()
            if not tok:
                continue
            cmd = tok[0].lower()
            args = tok[1:]
            if cmd in ("canvas", "range"):
                try:
                    nums = [_num(x) for x in args[:4]]
                except Exception:
                    continue
                if len(nums) == 4:
                    self.canvas = nums
                continue
            if cmd == "axes":
                self.axes = True
                continue
            if cmd == "grid":
                self.grid = True
                continue
            if cmd == "aspect":
                self.fill_aspect = (args and args[0].lower() in ("fill", "stretch"))
                continue
            if cmd in KNOWN:            # 不认识的命令直接丢掉，别画一张空图
                self.items.append((cmd, args, label))

    # -- 自动取范围 -------------------------------------------------
    def bounds(self):
        xs, ys = [], []

        def add(x, y):
            xs.append(x)
            ys.append(y)

        for cmd, args, _lab in self.items:
            try:
                if cmd == "circle":
                    cx, cy, r = (_num(a) for a in args[:3])
                    add(cx - r, cy - r)
                    add(cx + r, cy + r)
                elif cmd in ("point", "dot"):
                    add(_num(args[0]), _num(args[1]))
                elif cmd in ("seg", "line", "arrow"):
                    add(_num(args[0]), _num(args[1]))
                    add(_num(args[2]), _num(args[3]))
                elif cmd == "poly":
                    n = [a for a in args if _is_num(a)]
                    for i in range(0, len(n) - 1, 2):
                        add(_num(n[i]), _num(n[i + 1]))
                elif cmd == "rect":
                    x0, y0, x1, y1 = (_num(a) for a in args[:4])
                    add(x0, y0)
                    add(x1, y1)
                elif cmd == "arc":
                    cx, cy, r = (_num(a) for a in args[:3])
                    add(cx - r, cy - r)
                    add(cx + r, cy + r)
                elif cmd == "angle":
                    for i in (0, 2, 4):
                        add(_num(args[i]), _num(args[i + 1]))
                elif cmd == "text":
                    add(_num(args[0]), _num(args[1]))
                elif cmd == "func":
                    add(_num(args[1]), 0.0)
                    add(_num(args[2]), 0.0)
                    for t in range(0, 61):
                        x = _num(args[1]) + (_num(args[2]) - _num(args[1])) * t / 60.0
                        try:
                            y = _eval(args[0], x)
                        except Exception:
                            continue
                        if math.isfinite(y) and abs(y) < 1e4:
                            add(x, y)
            except Exception:
                continue
        if not xs:
            return (-5.0, 5.0, -5.0, 5.0)
        if self.canvas:
            return tuple(self.canvas)
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        if self.axes:                     # 有坐标轴就把原点框进来
            x0, x1 = min(x0, 0.0), max(x1, 0.0)
            y0, y1 = min(y0, 0.0), max(y1, 0.0)
        dx = (x1 - x0) or 1.0
        dy = (y1 - y0) or 1.0
        pad = 0.10
        return (x0 - dx * pad, x1 + dx * pad, y0 - dy * pad, y1 + dy * pad)


_FUNCS = {k: getattr(math, k) for k in
          ("sin", "cos", "tan", "asin", "acos", "atan", "sqrt",
           "exp", "log", "log10", "fabs", "floor", "ceil")}
_FUNCS.update({"abs": abs, "pi": math.pi, "e": math.e,
               "ln": math.log, "arctan": math.atan})


def _eval(expr, x):
    """函数表达式求值：只让算术和几个数学函数过，别把 eval 当后门。"""
    s = str(expr or "").strip()
    s = s.replace("^", "**").replace("²", "**2").replace("³", "**3")
    s = re.sub(r"[^0-9a-zA-Z_+\-*/().,\s]", "", s)
    # 隐含乘号：`2x`、`3sin(x)`、`2(x+1)` 是数学写法，Python 不认，补上 *
    s = re.sub(r"(\d)\s*([a-zA-Z(])", r"\1*\2", s)
    s = re.sub(r"\)\s*(\d|[a-zA-Z(])", r")*\1", s)
    # 函数名白名单：出现别的名字直接拒绝
    for name in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", s):
        if name not in _FUNCS and name != "x":
            raise ValueError("bad name " + name)
    return float(eval(s, {"__builtins__": {}}, dict(_FUNCS, x=x)))  # noqa: S307


# ------------------------------------------------------------------ 画图

class _Pen:
    def __init__(self, img, box, scale, fill_aspect=False):
        self.img = img
        self.d = ImageDraw.Draw(img)
        self.scale = float(scale)
        self.box = box                       # (x0, x1, y0, y1) 数据范围
        self.W, self.H = img.size
        x0, x1, y0, y1 = box
        self.xr = max(1e-9, x1 - x0)
        self.yr = max(1e-9, y1 - y0)
        pad = 40.0 * self.scale
        sx = (self.W - 2 * pad) / self.xr
        sy = (self.H - 2 * pad) / self.yr
        s = min(sx, sy) if not fill_aspect else None
        self.sx = sx if fill_aspect else s
        self.sy = sy if fill_aspect else s
        # 等比模式下内容居中
        self.ox = (self.W - self.xr * self.sx) / 2.0
        self.oy = (self.H + self.yr * self.sy) / 2.0
        self.u = max(13.0 * self.scale, self.H / 26.0)     # 字号基准

    def X(self, x):
        return self.ox + (float(x) - self.box[0]) * self.sx

    def Y(self, y):
        return self.oy - (float(y) - self.box[2]) * self.sy

    def px(self, n):
        """逻辑像素 → 本图像素（缩放随图像尺寸走）。"""
        return max(1, int(round(n * self.scale)))

    def lw(self, n=2.2):
        return max(2, int(round(n * self.scale)))

    def line(self, a, b, color, width=2.2):
        self.d.line([a, b], fill=color, width=self.lw(width))

    def arrow_head(self, a, b, color, width=2.2, head=None):
        """在 b 端画箭头尖。"""
        ang = math.atan2(b[1] - a[1], b[0] - a[0])
        hl = head or (self.u * 0.48)
        spread = 0.42
        p1 = (b[0] - hl * math.cos(ang - spread), b[1] - hl * math.sin(ang - spread))
        p2 = (b[0] - hl * math.cos(ang + spread), b[1] - hl * math.sin(ang + spread))
        self.d.polygon([b, p1, p2], fill=color)
        # 箭头颈部补一段，避免细线在尖部断开
        self.line((b[0] - hl * 0.5 * math.cos(ang),
                   b[1] - hl * 0.5 * math.sin(ang)), b, color, width)

    def text(self, xy, s, color=LABEL, size=None, anchor="la"):
        """文字一律加白色描边：标签压在坐标轴/圆周上时还能看清（教材也这么印）。

        超出右/左边界时自动换锚点：图注贴着画布边缘被切掉一半，比没写还糟。
        """
        f = _font(size or self.u, bold=False)
        x, y = xy
        try:
            w = f.getlength(s)
            if anchor.startswith("l") and x + w > self.W - 4:
                anchor = "r" + anchor[1:]
                x = min(x, self.W - 4)
            elif anchor.startswith("r") and x - w < 4:
                anchor = "l" + anchor[1:]
                x = max(x, 4)
        except Exception:
            pass
        self.d.text((x, y), s, font=f, fill=color, anchor=anchor,
                    stroke_width=max(1, int(round(2.2 * self.scale))),
                    stroke_fill=(255, 255, 255, 255))


def _nice_step(rng):
    for step in (0.5, 1, 2, 5, 10, 20, 50, 100):
        if rng / step <= 9:
            return step
    return max(1.0, rng / 8.0)


def _labeled_point_at(spec, x, y):
    """有没有一个带名字的点正好落在 (x, y)。"""
    for cmd, args, label in spec.items:
        if cmd in ("point", "dot") and label:
            try:
                if (abs(_num(args[0]) - x) < 1e-6
                        and abs(_num(args[1]) - y) < 1e-6):
                    return True
            except Exception:
                pass
    return False


def _draw_axes(p, box, scale, origin_label=True):
    x0, x1, y0, y1 = box
    ax = p.Y(0) if y0 <= 0 <= y1 else p.Y(y0)
    ay = p.X(0) if x0 <= 0 <= x1 else p.X(x0)
    w = p.lw(2.0)
    # 轴线
    p.d.line([(p.X(x0), ax), (p.X(x1), ax)], fill=AXIS, width=w)
    p.d.line([(ay, p.Y(y0)), (ay, p.Y(y1))], fill=AXIS, width=w)
    # 轴端箭头
    p.arrow_head((p.X(x1) - 30 * scale, ax), (p.X(x1), ax), AXIS, width=2.0)
    p.arrow_head((ay, p.Y(y1) + 30 * scale), (ay, p.Y(y1)), AXIS, width=2.0)
    # 刻度
    sx = _nice_step(x1 - x0)
    t = math.ceil(x0 / sx) * sx
    while t <= x1 + 1e-9:
        px = p.X(t)
        if abs(t) > 1e-9:
            p.d.line([(px, ax - 4 * scale), (px, ax + 4 * scale)],
                     fill=AXIS, width=p.lw(1.6))
            p.text((px, ax + 7 * scale), ("%g" % round(t, 4)),
                   size=p.u * 0.66, anchor="ma")
        t += sx
    sy = _nice_step(y1 - y0)
    t = math.ceil(y0 / sy) * sy
    while t <= y1 + 1e-9:
        py = p.Y(t)
        if abs(t) > 1e-9:
            p.d.line([(ay - 4 * scale, py), (ay + 4 * scale, py)],
                     fill=AXIS, width=p.lw(1.6))
            p.text((ay - 8 * scale, py), ("%g" % round(t, 4)),
                   size=p.u * 0.66, anchor="rm")
        t += sy
    # 原点 / 轴名。原点已经有一个带名字的点（比如 C(0,0)）时不再写 O，
    # 否则「C」和「O」挤在一起，读图的人会以为有两个点。
    if origin_label:
        p.text((ay - 8 * scale, ax + 6 * scale), "O", size=p.u * 0.7, anchor="ra")
    p.text((p.X(x1) - 2 * scale, ax - 10 * scale), "x", size=p.u * 0.85, anchor="rb")
    p.text((ay + 9 * scale, p.Y(y1) + 2 * scale), "y", size=p.u * 0.85, anchor="lt")


def _draw_grid(p, box):
    x0, x1, y0, y1 = box
    sx = _nice_step(x1 - x0)
    sy = _nice_step(y1 - y0)
    w = p.lw(1.2)
    t = math.ceil(x0 / sx) * sx
    while t <= x1 + 1e-9:
        x = p.X(t)
        p.d.line([(x, p.Y(y0)), (x, p.Y(y1))], fill=GRID, width=w)
        t += sx
    t = math.ceil(y0 / sy) * sy
    while t <= y1 + 1e-9:
        y = p.Y(t)
        p.d.line([(p.X(x0), y), (p.X(x1), y)], fill=GRID, width=w)
        t += sy


def _dash(p, a, b, color, width=2.0, dash=10, gap=7):
    x0, y0 = a
    x1, y1 = b
    L = math.hypot(x1 - x0, y1 - y0)
    if L <= 0:
        return
    ux, uy = (x1 - x0) / L, (y1 - y0) / L
    t = 0.0
    while t < L:
        e = min(L, t + dash * p.scale)
        p.d.line([(x0 + ux * t, y0 + uy * t),
                  (x0 + ux * e, y0 + uy * e)], fill=color, width=p.lw(width))
        t = e + gap * p.scale


def _extend(p, a, b, box):
    """把线段延长到画布外：取参数 t 让点跑出范围 2 倍。"""
    x0, x1, y0, y1 = box
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy) or 1.0
    k = 2.0 * max(x1 - x0, y1 - y0) / L
    return (a[0] - dx * k, a[1] - dy * k), (b[0] + dx * k, b[1] + dy * k)


def _render(spec, max_w, max_h, scale=2):
    box = spec.bounds()
    pad = 40.0 * scale
    W = max(200, int(round(max_w * scale)))
    H = max(120, int(round(max_h * scale)))
    p0 = _Pen(Image.new("RGBA", (W, H), (0, 0, 0, 0)), box, scale,
              spec.fill_aspect)
    # 等比模式下按内容真实占比收窄画布，不然一张小图会漂在大片空白里
    if not spec.fill_aspect:
        use_w = box[1] - box[0]
        use_h = box[3] - box[2]
        s = min((W - 2 * pad) / max(1e-9, use_w),
                (H - 2 * pad) / max(1e-9, use_h))
        W = max(200, min(W, int(round(use_w * s + 2 * pad))))
        H = max(120, min(H, int(round(use_h * s + 2 * pad))))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    p = _Pen(img, box, scale, spec.fill_aspect)
    if spec.grid:
        _draw_grid(p, box)
    if spec.axes:
        _draw_axes(p, box, scale,
                   origin_label=not _labeled_point_at(spec, 0.0, 0.0))

    for cmd, args, label in spec.items:
        try:
            if cmd == "circle":
                cx, cy, r = (_num(a) for a in args[:3])
                color = _hex(next((a for a in args[3:] if _like_color(a)), None))
                bb = [p.X(cx - r), p.Y(cy + r), p.X(cx + r), p.Y(cy - r)]
                p.d.ellipse(bb, outline=color, width=p.lw(2.6))
                # 圆心已经有一个带名字的点了（模型常写 point cx cy | C），
                # 圆再标一次就会和它叠在一起 —— 这种情况直接不标
                dup = False
                for c2, a2, _l2 in spec.items:
                    if c2 in ("point", "dot"):
                        try:
                            if (abs(_num(a2[0]) - cx) < 1e-6
                                    and abs(_num(a2[1]) - cy) < 1e-6):
                                dup = True
                                break
                        except Exception:
                            pass
                if label and not dup:
                    # 标签放在圆心右上、离原点标号有距离的位置（教材里 ⊙C 就标在圆心旁）
                    p.text((p.X(cx + r * 0.20), p.Y(cy + r * 0.24)),
                           label, color=color, size=p.u)
            elif cmd == "point":
                x, y = _num(args[0]), _num(args[1])
                color = _hex(next((a for a in args[2:] if _like_color(a)), None))
                r = p.u * 0.17
                p.d.ellipse([p.X(x) - r, p.Y(y) - r, p.X(x) + r, p.Y(y) + r],
                            fill=(255, 255, 255, 255), outline=color, width=p.lw(2.4))
                if label:
                    # 标签离点远一点：直角小方块就画在点旁边，贴太近会压在一起
                    p.text((p.X(x) + p.u * 0.34, p.Y(y) - p.u * 1.02),
                           label, size=p.u)
            elif cmd == "dot":
                x, y = _num(args[0]), _num(args[1])
                color = _hex(next((a for a in args[2:] if _like_color(a)), None))
                rr = next((_num(a) for a in args[2:] if _is_num(a)), None) or 4.0
                r = rr * scale
                p.d.ellipse([p.X(x) - r, p.Y(y) - r, p.X(x) + r, p.Y(y) + r],
                            fill=color)
                if label:
                    p.text((p.X(x) + r * 1.4, p.Y(y) - r * 1.4), label, size=p.u)
            elif cmd in ("seg", "arrow", "line"):
                pa = (_num(args[0]), _num(args[1]))
                pb = (_num(args[2]), _num(args[3]))
                color = _hex(next((a2 for a2 in args[4:] if _like_color(a2)), None))
                if cmd == "line":
                    # 无限长直线：先在数据坐标里延长，再映射到屏幕，缩放才不会被拉歪
                    pa, pb = _extend(p, pa, pb, box)
                    a, b = (p.X(pa[0]), p.Y(pa[1])), (p.X(pb[0]), p.Y(pb[1]))
                    p.d.line([a, b], fill=color, width=p.lw(1.8))
                else:
                    a = (p.X(pa[0]), p.Y(pa[1]))
                    b = (p.X(pb[0]), p.Y(pb[1]))
                    p.d.line([a, b], fill=color, width=p.lw(2.2))
                if cmd == "arrow":
                    p.arrow_head(a, b, color)
                    if label:
                        # 标签放箭尖外侧：放中点会压在箭杆和别的标注上
                        # （受力图里「N：支持力」「f：静摩擦力」全挤在物块旁边）
                        dx, dy = b[0] - a[0], b[1] - a[1]
                        L = math.hypot(dx, dy) or 1.0
                        ux, uy = dx / L, dy / L
                        lx = b[0] + ux * p.u * 0.28 - uy * p.u * 0.10
                        ly = b[1] + uy * p.u * 0.30 + ux * p.u * 0.10 - p.u * 0.35
                        p.text((lx, ly), label, color=color, size=p.u * 0.95,
                               anchor=("ra" if ux < -0.25 else "la"))
                elif label:
                    # 线段/直线：标在末端旁边，不占中间
                    p.text((b[0] + p.u * 0.18, b[1] - p.u * 0.95), label,
                           size=p.u * 0.95)
            elif cmd == "poly":
                nums = [_num(a) for a in args if _is_num(a)]
                fill = any(a.lower() == "fill" for a in args)
                color = _hex(next((a for a in args if _like_color(a)), None))
                pts = [(p.X(nums[i]), p.Y(nums[i + 1]))
                       for i in range(0, len(nums) - 1, 2)]
                if len(pts) >= 2:
                    if fill:
                        p.d.polygon(pts, fill=color[:3] + (46,))
                    p.d.line(pts + [pts[0]], fill=color, width=p.lw(2.2),
                             joint="curve")
            elif cmd == "rect":
                x0, y0, x1, y1 = (_num(a) for a in args[:4])
                fill = any(a.lower() == "fill" for a in args)
                color = _hex(next((a for a in args[4:] if _like_color(a)), None))
                bb = [p.X(min(x0, x1)), p.Y(max(y0, y1)),
                      p.X(max(x0, x1)), p.Y(min(y0, y1))]
                if fill:
                    p.d.rectangle(bb, fill=color[:3] + (46,))
                p.d.rectangle(bb, outline=color, width=p.lw(2.2))
                if label:
                    p.text((bb[0] + 6 * scale, bb[1] + 4 * scale), label, size=p.u)
            elif cmd == "arc":
                cx, cy, r = (_num(a) for a in args[:3])
                a0, a1 = _num(args[3]), _num(args[4])
                color = _hex(next((a for a in args[5:] if _like_color(a)), None))
                bb = [p.X(cx - r), p.Y(cy + r), p.X(cx + r), p.Y(cy - r)]
                # PIL 的角度是顺时针、0 在 3 点方向；数学坐标是逆时针
                p.d.arc(bb, -a1, -a0, fill=color, width=p.lw(2.2))
            elif cmd == "angle":
                pts = [(_num(args[i]), _num(args[i + 1])) for i in (0, 2, 4)]
                a, b, c = pts
                color = _hex(next((a2 for a2 in args[6:] if _like_color(a2)), None))
                a1 = math.degrees(math.atan2(a[1] - b[1], a[0] - b[0]))
                a2 = math.degrees(math.atan2(c[1] - b[1], c[0] - b[0]))
                if a2 < a1:
                    a1, a2 = a2, a1
                if a2 - a1 > 180:            # 取小于平角的那个
                    a1, a2 = a2, a1 + 360
                if abs((a2 - a1) - 90) < 3:
                    # 直角画小方块，是教材的标准画法，比一段弧好认
                    side = p.u * 0.95
                    bx, by = p.X(b[0]), p.Y(b[1])
                    ax, ay = p.X(a[0]), p.Y(a[1])
                    cx2, cy2 = p.X(c[0]), p.Y(c[1])
                    la = math.hypot(ax - bx, ay - by) or 1.0
                    lc = math.hypot(cx2 - bx, cy2 - by) or 1.0
                    p1 = (bx + (ax - bx) / la * side, by + (ay - by) / la * side)
                    p3 = (bx + (cx2 - bx) / lc * side, by + (cy2 - by) / lc * side)
                    p2 = (p1[0] + (p3[0] - bx), p1[1] + (p3[1] - by))
                    p.d.line([p1, p2, p3], fill=color, width=p.lw(2.0),
                             joint="curve")
                else:
                    r = p.u * 1.8 / max(p.sx, 1e-6)
                    bb = [p.X(b[0] - r), p.Y(b[1] + r),
                          p.X(b[0] + r), p.Y(b[1] - r)]
                    p.d.arc(bb, -a2, -a1, fill=color, width=p.lw(2.0))
                if label:
                    mid = math.radians((a1 + a2) / 2.0)
                    rr = p.u * 2.6 / max(p.sx, 1e-6)
                    p.text((p.X(b[0] + rr * math.cos(mid)),
                            p.Y(b[1] + rr * math.sin(mid))), label,
                           color=color, size=p.u * 0.85)
            elif cmd == "func":
                expr, xa, xb = args[0], _num(args[1]), _num(args[2])
                color = _hex(next((a for a in args[3:] if _like_color(a)), None))
                pts = []
                n = 420
                for k in range(n + 1):
                    x = xa + (xb - xa) * k / float(n)
                    try:
                        y = _eval(expr, x)
                    except Exception:
                        continue
                    if not math.isfinite(y) or abs(y) > 1e4:
                        if pts:
                            p.d.line(pts, fill=color, width=p.lw(2.4), joint="curve")
                            pts = []
                        continue
                    pts.append((p.X(x), p.Y(y)))
                if len(pts) > 1:
                    p.d.line(pts, fill=color, width=p.lw(2.4), joint="curve")
                if label:
                    p.text((p.X(xb) + 4 * scale, p.Y(_eval(expr, xb)) - p.u),
                           label, color=color, size=p.u)
            elif cmd == "text":
                x, y = _num(args[0]), _num(args[1])
                color = _hex(next((a for a in args[2:] if _like_color(a)), LABEL))
                p.text((p.X(x), p.Y(y)), label, color=color, size=p.u)
        except Exception:
            continue
    return img


def render_figure(spec, max_w=1808, max_h=430, scale=2):
    """返回 (RGBA 图, 逻辑宽, 逻辑高)。解析失败返回 None。"""
    s = _Spec(spec)
    if not s.items:
        return None
    img = _render(s, max_w, max_h, scale)
    if img is None:
        return None
    return img, img.size[0] / float(scale), img.size[1] / float(scale)


# ------------------------------------------------------------------ 化学结构

def render_molecule(smiles, max_w=760, max_h=430, scale=2):
    """用 RDKit 画结构式（苯环、取代基、官能团都能画）。

    返回 (RGBA 图, 逻辑宽, 逻辑高)；没装 rdkit 或 SMILES 写错返回 None，
    调用方退回一行纯文本，绝不因为一个结构式把整页渲染搞挂。
    """
    smi = str(smiles or "").strip()
    if not smi:
        return None
    try:
        from rdkit import Chem
        # 新版 rdkit 把绘图模块挪到了 rdkit.Chem.Draw 下，两处都试一次
        try:
            from rdkit.Chem.Draw import rdMolDraw2D
        except Exception:
            from rdkit.Chem import rdMolDraw2D
    except Exception:
        return None

    # 允许一行写多个（用 . 分隔的盐/混合物），也允许写名字注释
    smi = smi.split()[0] if " " in smi and ">" not in smi else smi
    mol = Chem.MolFromSmiles(smi)
    if mol is None:
        return None
    # 键线式里碳是隐含的：C=O 只有一根双键连着红色 O，画面上像两条悬空的线，
    # 看不出碳在哪 —— 用户实测反馈「甲醛键线式画错了」（2026-11-27）。
    # 对重原子很少的分子显式补氢，让 C/H 真正画出来；苯环这类保持键线式。
    try:
        if mol.GetNumAtoms() <= 3 and not any(
                a.GetIsAromatic() for a in mol.GetAtoms()) and not mol.GetRingInfo().NumRings():
            mol = Chem.AddHs(mol, addCoords=True)
    except Exception:
        pass
    try:
        from rdkit.Chem import rdDepictor
        rdDepictor.Compute2DCoords(mol, clearConfs=True)
    except Exception:
        pass

    W = int(round(max_w * scale))
    H = int(round(max_h * scale))
    try:
        d = rdMolDraw2D.MolDraw2DCairo(W, H)
        o = d.drawOptions()
        o.bondLineWidth = max(2, int(round(2.0 * scale)))
        o.minFontSize = int(round(12 * scale))
        o.maxFontSize = int(round(21 * scale))
        o.padding = 0.08
        o.additionalAtomLabelPadding = 0.06
        o.clearBackground = False
        try:
            o.backgroundColour = (1, 1, 1, 0)
        except Exception:
            pass
        d.DrawMolecule(mol)
        d.FinishDrawing()
        raw = d.GetDrawingText()
    except Exception:
        return None

    try:
        im = Image.open(io.BytesIO(raw)).convert("RGBA")
    except Exception:
        return None
    # 去掉四周空白：结构式小的时候不要留一大块白
    if im.getextrema()[3][0] == 255:          # 不透明：按白底裁
        bg = Image.new("RGB", im.size, (255, 255, 255))
        diff = ImageChops.difference(im.convert("RGB"), bg)
        bb = diff.getbbox()
    else:
        bb = im.getbbox()
    if bb:
        pad = int(6 * scale)
        bb = (max(0, bb[0] - pad), max(0, bb[1] - pad),
              min(im.size[0], bb[2] + pad), min(im.size[1], bb[3] + pad))
        im = im.crop(bb)
    # 白底改成透明，贴在卡片上才没有一块白方块。
    # 逐像素在 Python 里跑 130 万次太慢（结构式一多就明显卡），用 numpy 一次算完。
    try:
        import numpy as np
        arr = np.array(im)
        white = ((arr[..., 0] > 246) & (arr[..., 1] > 246)
                 & (arr[..., 2] > 246) & (arr[..., 3] > 0))
        arr[..., 3][white] = 0
        im = Image.fromarray(arr, "RGBA")
    except Exception:
        px = im.load()
        for yy in range(im.size[1]):
            for xx in range(im.size[0]):
                r, g, b, a = px[xx, yy]
                if a and r > 246 and g > 246 and b > 246:
                    px[xx, yy] = (r, g, b, 0)
    return im, im.size[0] / float(scale), im.size[1] / float(scale)


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 4:
        print("用法：viz.py fig|mol 输入 输出.png")
        raise SystemExit(2)
    kind, src, out = sys.argv[1], sys.argv[2], sys.argv[3]
    if kind == "mol":
        r = render_molecule(src, 760, 430, 2)
    else:
        text = open(src, "r", encoding="utf-8").read() if os.path.exists(src) else src
        r = render_figure(text, 1808, 430, 2)
    if not r:
        print("渲染失败")
        raise SystemExit(1)
    im, w, h = r
    bg = Image.new("RGB", im.size, (255, 255, 255))
    bg.paste(im, (0, 0), im)
    bg.save(out)
    print("ok %s %dx%d 逻辑 %.0fx%.0f" % (out, im.size[0], im.size[1], w, h))
