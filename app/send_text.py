#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把 Markdown 回答排版成 1920×1080 讲义页，并上传成云笔记。

原则：**一个字都不改**，只负责排版。
------------------------------------------------------------------
· 正文原样保留（标点、引号、空格都不动）。
· 只有 `**……**` 这种 markdown 粗体标记会被**当成格式**处理：文字照留，
  星号本身不画出来，改成用粗体字重渲染（它本来就是格式标记，不是正文）。
· 分页按真实 DOM 高度决定，多页放进同一篇云笔记，每页仍是 1920×1080。
· 渲染子进程只生成图片；本进程负责上传、去重和回收 `_out/` 内临时图。

用法
----
    python -B send_text.py --text-file 正文.txt \\
        --title "慎言，而非噤声" --parent 80934bc7ad4f44e69cf4c43d426cf07b

    type 正文.txt | python -B send_text.py --title "标题"

· 正文首行若写成 `# 标题`，会被拿去做页首标题。
· 渲染图先落在工作区 `_out/`，**上传成功后自动进回收站**（沿用 zy_upload 的规矩）。
· `--dry-run` 只渲染、不上传，预览图仍留在 `_out/`。
"""

import remote_profile as RP

import argparse
from contextlib import nullcontext
import datetime
import json
import os
import re
import subprocess
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

PY_WITH_PIL = sys.executable

# 云笔记「猫cat」文件夹（顶层，type=0）
# 2026-10-17：不再写死文件夹 ID（开源要让别人也能用）。
# 默认发到根目录；问答监听器会用 --parent 显式传入目标文件夹。
ROOT_FOLDER = "0"

OUT_DIR = RP.output_dir(os.path.join(os.path.dirname(HERE), "_out"))

# ------------------------------------------------------------------ 版式常量
# 页面 1920×1080 **横版（16:9）**：与平板屏幕同一比例，编辑界面里画面不变形。
#
# 2026-11-26 由竖版（1920×2184）改回横版；2026-12-10 由 2200×1309 改为 1920×1080。
#   上传时 zy_upload 会按页面图片的真实尺寸改写模板 header 的画布和图片框，
#   所以图片、页画布、图片框三者比例一致，滑动稳定也不会被裁。
# 讲义版面宽度仍是 1100 CSS 像素，高度由 654.5 收到 618.75，每页正文略少。
PAGE_W, PAGE_H = 1920, 1080
CARD_X0, CARD_X1 = 0, PAGE_W   # 卡片左右**贴死画布**（要填满，不留背景边）
TEXT_X = 64                # 标题 / 信息行 / 页脚的文字边距（卡片贴边了，文字自己留一圈）
HEAD_Y = 52                # 眉标/标题的顶端基准
BODY_TOP = 198             # 卡片顶端基准（标题区之下）
BODY_BOTTOM = PAGE_H - 196 # 卡片最低可到哪（下面留给信息行与页脚）
CARD_PAD_X = 96            # 文字到画布边的距离：卡片左右内缩 32，文字再往里 64
CARD_PAD_Y = 50
META_GAP = 38              # 卡片底部到信息行的间距
FOOT_LINE_Y = PAGE_H - 104 # 页脚分隔线
FOOT_TEXT_Y = PAGE_H - 78  # 页脚文字
LINE_RATIO = 1.68          # 行距倍数（字号收小后略放宽，页面更透气）
PARA_GAP = 0.40            # 段间距（相对行高，跟着收）
BLANK_H = 0.30             # 空行（段间）高度（相对行高）：0.28 时段挤在一起，0.6 又太散
# 2026-11-27：用户反馈「字体有点杂乱、没有中心、稍微有点大」。
# 之前标题 56 / 正文 46，只差 10 号，主次拉不开 → 页面没有视觉重心。
# 现在标题 68 / 正文 40，标题成为明确的锚点；正文缩一档，读起来不挤。
TITLE_SIZE = 60            # 标题字号（页面锚点，仍明显大于正文）
BODY_MAX, BODY_MIN = 32, 20 # 正文字号区间（2026-11-27 再收一档：35→约 31）
# 2026-11-27：用户要求恢复昨天竖屏末期的「蓝灰渐变底 + 白色卡片」风格。
# 注意：卡片左右只内缩 32px（1.5%），不是竖屏时代的 110px —— 上次"左右没贴满"
# 就是边距太大 + 底色太深造成的。这次是刻意的细边，卡片感来自上下留白 + 细边框。
BG_TOP = (232, 237, 245)   # 页面底色：淡蓝灰渐变
BG_BOT = (241, 245, 250)   # 往下略浅
CARD_BG = (255, 255, 255)  # 卡片：纯白
CARD_INSET_X = 32          # 卡片左右内缩（只剩一条细边）
INK = (23, 31, 45)         # 正文色
INK_SOFT = (124, 136, 154) # 次要文字
ACCENT = (67, 56, 202)     # 主色：靛紫
ACCENT_2 = (56, 132, 246)  # 辅色：天蓝（只用于渐变与光晕）
ACCENT_SOFT = (241, 242, 255)
ANSWER_BG = (246, 247, 255)  # 答案块的浅底色
CARD_BORDER = (210, 219, 232)
RULE = (233, 238, 245)

FONT_REG = "C:/Windows/Fonts/msyh.ttc"
FONT_BOLD = "C:/Windows/Fonts/msyhbd.ttc"
# 缺字回退用的字体：微软雅黑没给数学符号定义字形，Cambria Math 全有
#（.ttc 里第 0 个 face 是 Cambria 正文，第 1 个才是 Cambria Math，别取错）
FONT_MATH, FONT_MATH_INDEX = "C:/Windows/Fonts/cambria.ttc", 1
FONT_SYM = "C:/Windows/Fonts/seguisym.ttf"
# 代码块 / ASCII 示意图用等宽字体：只有等宽才能让「|___|」这种框对齐
FONT_MONO = "C:/Windows/Fonts/consola.ttf"

# ------------------------------------------------------------------ 超采样
# 2026-11-26：用户反馈「字迹很不清晰」。原因有两个，一个是长图在平板里被整体
# 缩放显示（这个只能靠限制页数缓解），另一个是**文字边缘只有一圈抗锯齿**：
# 1920 宽的画布上 34 号字的细笔画（α、∈、∫ 这些）一缩放就发灰。
#
# 做法：整页按 SS 倍分辨率绘制，最后 LANCZOS 降回 1920×1080。
# 等效 SSAA 2×，细笔画边缘会实一档；输出尺寸、协议完全不变，
# 所以云笔记那边看不出任何区别。SS=1 可关闭（排查问题时用）。
SS = int(os.environ.get("REPLY_SS") or 2)
SS = max(1, min(3, SS))
# 正文字重补偿：0=关闭，1=半像素，2=整像素（逻辑像素）。
# 2026-11-26 关过一段时间（当时 34/36 号字配描边会糊）；2026-11-27 用户
# 反馈「字体有点细，希望加粗」——正文收到 32 号后笔画确实偏轻。实测三档：
# 0 是原来的细体，1（半像素）几乎看不出变化，2（整像素）才叫"加粗"。
# 所以默认 2；嫌粗就 REPLY_STROKE=0，想更粗可设 3。
STROKE = int(os.environ.get("REPLY_STROKE") or 2)
# 多页是否拼成一张长图（默认关）。
# 拼图看似"一篇笔记看全"，但平板是把整张长图缩进屏幕的：
# 长图缩完高度只占屏高的一部分，字被压小 → 用户看到的"糊"就是这么来的。
# 现在默认一条笔记里放多页（pageIndex 0、1、2…），每页都是 1920×1080 的标准尺寸，
# 平板按原比例显示，清晰度和手写笔记一致。REPLY_MERGE=1 可恢复长图。
MERGE = os.environ.get("REPLY_MERGE") == "1"


class _SDFont:
    """字体的逻辑宽度视图。

    字体本身是 SS 倍大的（为了锐度），但版式计算全用逻辑像素，
    所以 getlength 要除回去，否则 34 号字的宽度会翻倍、每行只剩一半字。
    """

    __slots__ = ("_f", "_s")

    def __init__(self, f, s):
        self._f, self._s = f, s

    def getlength(self, text):
        return self._f.getlength(text) / self._s

    def __getattr__(self, name):
        return getattr(self._f, name)


class _SD:
    """ImageDraw 的缩放包装：坐标、线宽、圆角一律乘 SS。

    这样绘制代码里的 84、96、radius=40 这些像素值不用改，
    依旧是「1920 画布上的 84 像素」，只是落到 SS 倍画布上。
    """

    __slots__ = ("_d", "_s")

    def __init__(self, d, s):
        self._d, self._s = d, s

    def _p(self, xy):
        s = self._s
        if isinstance(xy[0], (int, float)):
            if len(xy) == 2:                 # 单个点 (x, y)
                return (xy[0] * s, xy[1] * s)
            # 扁平坐标表 [x1, y1, x2, y2, …]
            return [(xy[i] * s, xy[i + 1] * s)
                    for i in range(0, len(xy) - 1, 2)]
        return [self._p(p) for p in xy]

    def _w(self, w):
        return max(1, int(round(float(w) * self._s)))

    def text(self, xy, text, font=None, **kw):
        if font is not None:
            font = getattr(font, "_f", font)
        # 正文描边：默认半像素（见文件头的 STROKE 说明）。
        # 门槛从 30 降到 20：表格字（正文的 0.86 倍）、图注也要一起加粗，
        # 否则正文实、表格虚，一页上两种字重看着更乱。
        if (STROKE and font is not None
                and getattr(font, "size", 0) >= 20 * self._s
                and "stroke_width" not in kw):
            # 已经是 msyhbd 粗体的不再描边：粗体再补 1px 会把「重」「直」这种
            # 多横的字糊成一块（2026-11-27 受力图实测，笔画粘连）。
            try:
                is_bold_face = "bold" in str(font.getname()[1]).lower()
            except Exception:
                is_bold_face = False
            if not is_bold_face:
                # 正文 / 标题用整档；表格、图注这类小一号的字只用半档 ——
                # 同样 1px 描边，字号越小占比越重，表格会显得比正文还粗。
                full = font.size >= 28 * self._s
                w = STROKE * self._s / 2.0 * (1.0 if full else 0.5)
                kw["stroke_width"] = max(1, int(round(w)))
                kw.setdefault("stroke_fill", kw.get("fill"))
        return self._d.text(self._p(xy), text, font=font, **kw)

    def line(self, xy, width=1, **kw):
        return self._d.line(self._p(xy), width=self._w(width), **kw)

    def ellipse(self, xy, width=1, **kw):
        return self._d.ellipse(self._p(xy), width=self._w(width), **kw)

    def rectangle(self, xy, width=1, **kw):
        return self._d.rectangle(self._p(xy), width=self._w(width), **kw)

    def rounded_rectangle(self, xy, radius=0, width=1, **kw):
        return self._d.rounded_rectangle(
            self._p(xy), radius=radius * self._s, width=self._w(width), **kw)

    def polygon(self, xy, **kw):
        return self._d.polygon(self._p(xy), **kw)

# 缺字改用运行时探测（见 render_only 里的 glyph_ok）：拿未分配码位 U+0378
# 当"缺字样板"，比字模是否相同即可判断。以前那份手工黑名单只覆盖 31 个字符，
# 上标 ⁿ、⊂、⇌ 这些漏网的字照样画成空心方块，所以改成探测。


# ------------------------------------------------------------------ 文本处理

def split_para(line):
    """把一行按 `**` 切成 [(片段, 是否粗体), ...]。不删一个字，只认格式标记。"""
    parts = line.split("**")
    return [(parts[i], i % 2 == 1) for i in range(len(parts)) if parts[i]]


# ------------------------------------------------------------------ LaTeX → 纯文本
#
# 为什么要有这一大段：模型答题习惯输出 LaTeX，而回执是**画出来的图片**，
# 没有公式排版能力。以前只替换了 \times \frac 等几个命令，于是
#   `\sqrt{3}`、`x^{2}`、`H_{2}SO_{4}`、`\ce{2H2 + O2 -> 2H2O}`、`\alpha`
# 会连着反斜杠原样画出来 —— 用户看到的就是"乱码"。
#
# 现在的策略：能换成 Unicode 数学字符的一律换（²、₂、√、α、⇌ …），
# 换不掉的命令**直接丢掉**（宁缺勿乱），绝不让反斜杠出现在画面上。

# 上标：x^{2} → x²，10^{-3} → 10⁻³
_SUP = {
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶",
    "7": "⁷", "8": "⁸", "9": "⁹", "+": "⁺", "-": "⁻", "=": "⁼",
    "(": "⁽", ")": "⁾", "°": "°", "n": "ⁿ", "i": "ⁱ",
    "a": "ᵃ", "b": "ᵇ", "c": "ᶜ", "d": "ᵈ", "e": "ᵉ", "f": "ᶠ", "g": "ᵍ",
    "h": "ʰ", "j": "ʲ", "k": "ᵏ", "l": "ˡ", "m": "ᵐ", "o": "ᵒ", "p": "ᵖ",
    "r": "ʳ", "s": "ˢ", "t": "ᵗ", "u": "ᵘ", "v": "ᵛ", "w": "ʷ", "x": "ˣ",
    "y": "ʸ", "z": "ᶻ",
    "A": "ᴬ", "B": "ᴮ", "D": "ᴰ", "E": "ᴱ", "G": "ᴳ", "H": "ᴴ", "I": "ᴵ",
    "J": "ᴶ", "K": "ᴷ", "L": "ᴸ", "M": "ᴹ", "N": "ᴺ", "O": "ᴼ", "P": "ᴾ",
    "R": "ᴿ", "T": "ᵀ", "U": "ᵁ", "V": "ⱽ", "W": "ᵂ",
}

# 下标：H_{2}SO_{4} → H₂SO₄
_SUB = {
    "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅", "6": "₆",
    "7": "₇", "8": "₈", "9": "₉", "+": "₊", "-": "₋", "=": "₌",
    "(": "₍", ")": "₎",
    "a": "ₐ", "e": "ₑ", "h": "ₕ", "i": "ᵢ", "j": "ⱼ", "k": "ₖ", "l": "ₗ",
    "m": "ₘ", "n": "ₙ", "o": "ₒ", "p": "ₚ", "r": "ᵣ", "s": "ₛ", "t": "ₜ",
    "u": "ᵤ", "v": "ᵥ", "x": "ₓ",
}

# —— 上下标要"真排版" ——
# Unicode 的 ₂ ³ ⁿ 这些字符，字形本身就是「小号数字但位置居中偏上」，
# 画出来像浮在字中间（2026-11-26 用户反馈："右下角的数字没有放到底下，现在是居中的"）。
# 所以绘制时把它们换回普通字符，用 0.66 倍字号 + 基线偏移重画，才是真正的上下标。
_SCRIPT_PLAIN = {}
for _k, _v in _SUB.items():
    if len(_v) == 1:
        _SCRIPT_PLAIN[_v] = (_k, False)      # 下标
for _k, _v in _SUP.items():
    if len(_v) == 1 and _v != "°":           # ° 是度数，不是上标
        _SCRIPT_PLAIN[_v] = (_k, True)       # 上标
# ² ³ ¹ 是 Latin-1 里的上标（模型常直接输出），_SUP 表里没有对应键
_SCRIPT_PLAIN.update({"²": ("2", True), "³": ("3", True), "¹": ("1", True)})
SCRIPT_SCALE = 0.72                          # 上下标字号相对正文（教材上约 0.7）

# 命令 → 符号。名字长、短的都收，查表时先用长键，避免 \le 抢了 \leq。
_CMD = {
    # 希腊字母
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ",
    "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ",
    "pi": "π", "rho": "ρ", "varrho": "ϱ", "sigma": "σ", "varsigma": "ς",
    "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ", "chi": "χ",
    "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ",
    "Omega": "Ω",
    # 运算与几何
    "times": "×", "div": "÷", "cdot": "·", "pm": "±", "mp": "∓",
    "ast": "⋆", "star": "⋆", "circ": "°", "degree": "°", "bullet": "•",
    "oplus": "⊕", "otimes": "⊗", "sum": "∑", "prod": "∏", "int": "∫",
    "oint": "∮", "partial": "∂", "nabla": "∇", "infty": "∞",
    "angle": "∠", "triangle": "△", "square": "□", "prime": "′",
    # 关系
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠",
    "approx": "≈", "sim": "∼", "simeq": "≃", "cong": "≅", "equiv": "≡",
    "propto": "∝", "ll": "≪", "gg": "≫", "perp": "⊥", "parallel": "∥",
    "mid": "|", "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂",
    "subseteq": "⊆", "supset": "⊃", "supseteq": "⊇", "cup": "∪",
    "cap": "∩", "setminus": "∖", "emptyset": "∅", "varnothing": "∅",
    # 箭头（化学平衡、可逆反应靠 ⇌）
    "to": "→", "rightarrow": "→", "leftarrow": "←", "leftrightarrow": "↔",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔",
    "implies": "⇒", "iff": "⇔", "longrightarrow": "⟶", "longleftarrow": "⟵",
    "longleftrightarrow": "↔", "rightleftarrows": "⇄",
    "uparrow": "↑", "downarrow": "↓", "rightleftharpoons": "⇌",
    "nearrow": "↗", "searrow": "↘",
    # 逻辑与推导
    "forall": "∀", "exists": "∃", "neg": "¬", "land": "∧", "lor": "∨",
    "because": "∵", "therefore": "∴",
    # 省略号
    "ldots": "…", "dots": "…", "cdots": "…",
    # 函数名：删掉会让 `\cos\theta` 变成孤零零的 θ
    "sin": "sin", "cos": "cos", "tan": "tan", "cot": "cot", "sec": "sec",
    "csc": "csc", "arcsin": "arcsin", "arccos": "arccos", "arctan": "arctan",
    "log": "log", "ln": "ln", "lg": "lg", "exp": "exp", "lim": "lim",
    "max": "max", "min": "min", "det": "det", "gcd": "gcd", "lg": "lg",
}

_RE_FRAC = re.compile(r"\\(?:d|t)?frac\s*")
_RE_SQRT = re.compile(r"\\sqrt\s*")
_RE_WRAP = re.compile(r"\\(?:text|mathrm|mathbf|mathit|mathsf|texttt|"
                      r"operatorname|boxed|displaystyle|limits|nolimits)\s*")
_RE_CE = re.compile(r"\\(?:ce|chem)\s*")
# `(?![A-Za-z])` 不能省：否则 `\dots`（省略号）会被当成 `\dot` 吃掉，
# 画面上就剩一个孤零零的 `s`（2026-11-26 裂项相消那道题实测）。
_RE_ACCENT = re.compile(r"\\(vec|overrightarrow|overline|bar|hat|ddot|dot|"
                        r"tilde|underline)(?![A-Za-z])\s*")

# 私有区标记：`\vec{a}` 不画组合符号，改成「a + 标记」，由绘制层按真实宽度画线。
# 用 U+E000 起 7 个码位，雅黑没有字形，不会误画；绘制前一律拦掉。
MARK_VEC = "\ue000"      # 上方 →（向量）
MARK_BAR = "\ue001"      # 上方 一（平均值、共轭）
MARK_HAT = "\ue002"      # 上方 ^
MARK_DOT = "\ue003"      # 上方 ·
MARK_DDOT = "\ue004"     # 上方 ··
MARK_TILDE = "\ue005"    # 上方 ~
MARK_UNDER = "\ue006"    # 下方 一（下划线）
MARKS = frozenset((MARK_VEC, MARK_BAR, MARK_HAT, MARK_DOT,
                   MARK_DDOT, MARK_TILDE, MARK_UNDER))
_RE_MARKS = re.compile("[" + "".join(MARKS) + "]")


def strip_marks(s):
    """去掉私有区标记（笔记名、日志里不能带不可见字符）。

    顺带把分式占位串还原成单行 `a/b`——标题里没有上下两层的排法。
    """
    s = s or ""
    if FRAC_O in s:
        s = "".join(a + "/" + b if isf else a for isf, a, b in iter_fracs(s))
    if SQRT_O in s:                       # 根号在文件名里退回 √x 的写法
        s = s.replace(SQRT_O, "√").replace(SQRT_C, "")
    if ARROW_O in s:                      # 反应箭头只留箭头本身，条件不要进文件名
        s = _RE_ARROW_TOK.sub(lambda m: m.group(3), s)
    return _RE_MARKS.sub("", s)


# --- 真分式 ---------------------------------------------------------------
# \frac{A}{B} 以前摊成 "A / B"，数学题里一眼假。现在打进一个私有区占位串
# （U+E300 分子 U+E301 分母 U+E302），绘制层竖着排：分子 / 分数线 / 分母。
# 选私有区是因为雅黑没这些码位，绝不会和正文撞字；占位串本身也能安全穿过
# 「父进程 parse → JSON → 渲染子进程」这一趟，不需要额外传表。
FRAC_O, FRAC_M, FRAC_C = "\ue300", "\ue301", "\ue302"
FRAC_LINE = 1.62          # 含分式的行，行高倍数（分式上下都要溢出正文行）
FRAC_SCALE = 0.82         # 分子/分母字号（相对正文；0.7 太小，像缩略图）
_RE_FRAC_TOK = re.compile(
    FRAC_O + "([^" + FRAC_O + FRAC_M + FRAC_C + "]*)" + FRAC_M
    + "([^" + FRAC_O + FRAC_M + FRAC_C + "]*)" + FRAC_C)


def iter_fracs(s):
    """把串切成 (是否分式, 第一段, 第二段)；非分式的第二段为空。"""
    out, i = [], 0
    for m in _RE_FRAC_TOK.finditer(s or ""):
        if m.start() > i:
            out.append((False, s[i:m.start()], ""))
        out.append((True, m.group(1), m.group(2)))
        i = m.end()
    if i < len(s or ""):
        out.append((False, s[i:], ""))
    return out


def has_frac(s):
    return FRAC_O in (s or "")


# --- 真根号 ---------------------------------------------------------------
# 以前 \sqrt{2x+5} 画成「√(2x+5)」，那个 √ 只是个孤零零的钩子，横线根本没有
# 跨过被开方数——一眼就不像数学书。现在同样打进私有区占位串
# （U+E310 起 U+E311 止），绘制层自己画：钩子 + 一条横跨到内容末尾的横线。
SQRT_O, SQRT_C = "\ue310", "\ue311"


# --- 反应箭头 ---------------------------------------------------------------
# 化学方程式的条件（点燃、催化剂、高温高压）本该写在**箭头上面**。
# 以前摊成 `—点燃→`：条件是夹在两个符号中间的，读起来像正文里插了个词，
# 而且 `\xrightleftharpoons[催化剂]{高温高压}` 这种带可选参数的写法会直接露馅，
# 画面上留下 `[{催化剂}]{高温高压}`（2026-11-26 用户反馈"用｛｝括住"）。
#
# 现在打进私有区占位串，绘制层排两层：
#     ARROW_O 上方条件 ARROW_M 下方条件 ARROW_M2 箭头 ARROW_C
# 条件用 0.56 倍小字居中压在箭头上方（下方条件同理），箭头本身留在正文基线上。
ARROW_O, ARROW_M, ARROW_M2, ARROW_C = "\ue320", "\ue321", "\ue322", "\ue323"
ARROW_SCALE = 0.60                  # 条件字号（相对正文）
ARROW_ONE, ARROW_TWO = 1.52, 1.86   # 行高倍数：只上方条件 / 上下都有
_ARROW_STOP = ARROW_O + ARROW_M + ARROW_M2 + ARROW_C
_RE_ARROW_TOK = re.compile(
    ARROW_O + "([^" + _ARROW_STOP + "]*)" + ARROW_M
    + "([^" + _ARROW_STOP + "]*)" + ARROW_M2
    + "([^" + _ARROW_STOP + "]*)" + ARROW_C)


# --- 整串上标 / 下标 ---------------------------------------------------------
# Unicode 那套 ᵃ ᵇ ⁻ ⁽ 只是「小号字符」，遇到 `e^{-(x_0+t)}` 这种整串上标就编不出来了：
# 以前兜底成 `^(-(x₀+t))`，最后 `^` 被当残渣删掉，负号就掉回基线，
# 画面上成了 `e-(x₀+t)`（2026-11-27 用户回执第 4 页实测）。
# 现在整串包进占位符，绘制层用 0.66 倍字号 + 上抬/下沉画，内容多长都行。
SUP_O, SUP_C = "\ue335", "\ue336"
SUB_O, SUB_C = "\ue337", "\ue338"

# 集合的转义花括号 `\{` `\}` 临时寄存用（洗公式时 `{` `}` 会被当结构残渣删掉）
BRACE_O, BRACE_C = "\ue340", "\ue341"


def _arrow_cond(c):
    """条件文本：去掉 LaTeX 的间距命令（`\\ ` `\\,` `\\;`），别让空格撑歪居中。"""
    c = (c or "").strip()
    if "\\" in c:
        c = re.sub(r"\\[ ,;:!]", " ", c)
    return re.sub(r"[ \t]{2,}", " ", c).strip()


def _arrow_tok(up="", down="", sym="→"):
    """拼一个箭头占位串；没条件就退化成单个箭头符号。"""
    up = _arrow_cond(up)
    down = _arrow_cond(down)
    sym = (sym or "→").strip() or "→"
    if not up and not down:
        return sym
    return ARROW_O + up + ARROW_M + down + ARROW_M2 + sym + ARROW_C


def _sqrt_radical_w(size):
    """根号钩子占的宽度（逻辑像素）。"""
    return size * 0.62


def _flat_scripts(s):
    """把 `^{…}` / `_{…}` 的内层先"摊平"，只留一层花括号。

    为什么需要：`_RE_SUP` 写的是 `\\^\\{([^{}]*)\\}` —— 遇到
    `e^{-(x_{0}+t)}` 这种**里面还套着下标**的指数，正则根本匹配不上，
    于是 `^` 被当残渣删掉、内容原样留在基线上，画面上成了 `e-(x₀+t)`，
    读起来像"e 乘以负括号"（2026-11-27 用户回执实测）。
    这里按括号配对把内层先处理掉（`x_{0}` → `x₀`），外层就只剩一层括号，
    正则可以正常匹配，再交给 `_sup_repl` 变成整串上标占位符。
    """
    out = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch in "^_" and i + 1 < n and s[i + 1] == "{":
            j = _match_pair(s, i + 1, "{", "}")
            if j > 0:
                inner = _flat_scripts(s[i + 2:j])
                inner = _RE_SUB_LETTER.sub(
                    lambda m: m.group(1)
                    + (_map_chars(m.group(2), _SUB) or m.group(2)), inner)
                inner = _RE_SUB.sub(_sub_repl, inner)
                out.append(ch + "{" + inner + "}")
                i = j + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _match_pair(s, i, opener, closer):
    """s[i] 是 opener，返回与之配对的 closer 下标（支持嵌套）。找不到返回 -1。"""
    depth = 0
    for j in range(i, len(s)):
        if s[j] == opener:
            depth += 1
        elif s[j] == closer:
            depth -= 1
            if depth == 0:
                return j
    return -1


# 所有占位符字符。**不配对**的占位符（模型写出畸形 LaTeX 时会出现）
# 必须从普通文本里清掉：它们会留在 text 原子里，measure() 看到 FRAC_O
# 又去 iter_atoms → 拿到同一个原子 → 无限递归（2026-11-27 用户那条
# 「陡增函数」回执直接 RecursionError，图上什么都没有）。
_PLACEHOLDERS = "".join((FRAC_O, FRAC_M, FRAC_C, SQRT_O, SQRT_C,
                         ARROW_O, ARROW_M, ARROW_M2, ARROW_C,
                         SUP_O, SUP_C, SUB_O, SUB_C))
_DROP = {ord(c): None for c in _PLACEHOLDERS}


def _clean_txt(s):
    return s.translate(_DROP) if s else s


def iter_atoms(s):
    """把串切成原子：("t", 文本) / ("f", 分子, 分母) / ("s", 根号内) / ("a", 上条件, 下条件, 箭头)。

    分式、根号、箭头都是私有区占位串，而且可以互相嵌套（`\\sqrt{\\frac{1}{2}}`、
    箭头条件里带 `\\frac`），所以按字符扫、遇起始符就找配对结束符，别用正则硬切。
    """
    out, buf, i = [], "", 0
    s = s or ""
    while i < len(s):
        ch = s[i]
        if ch == FRAC_O:
            m = _RE_FRAC_TOK.match(s, i)
            if m:
                if buf:
                    out.append(("t", _clean_txt(buf)))
                    buf = ""
                out.append(("f", m.group(1), m.group(2)))
                i = m.end()
                continue
        elif ch == ARROW_O:
            m = _RE_ARROW_TOK.match(s, i)
            if m:
                if buf:
                    out.append(("t", _clean_txt(buf)))
                    buf = ""
                out.append(("a", m.group(1), m.group(2), m.group(3)))
                i = m.end()
                continue
        elif ch == SQRT_O:
            j = _match_pair(s, i, SQRT_O, SQRT_C)
            if j > 0:
                if buf:
                    out.append(("t", _clean_txt(buf)))
                    buf = ""
                out.append(("s", s[i + 1:j]))
                i = j + 1
                continue
        elif ch in (SUP_O, SUB_O):
            o, c = (SUP_O, SUP_C) if ch == SUP_O else (SUB_O, SUB_C)
            j = _match_pair(s, i, o, c)
            if j > 0:
                if buf:
                    out.append(("t", _clean_txt(buf)))
                    buf = ""
                out.append(("p", s[i + 1:j], ch == SUP_O))
                i = j + 1
                continue
        buf += ch
        i += 1
    if buf:
        out.append(("t", _clean_txt(buf)))
    return out


# \overset{+2}{Fe} / \underset{-1}{Cl}：化学价态的常见写法
_RE_STACK = re.compile(r"\\(overset|underset|stackrel)\s*")
# 反应条件写在箭头上：\xrightarrow{\Delta}、\xrightleftharpoons{催化剂}
_RE_XARROW = re.compile(r"\\(xlongrightarrow|xlongleftarrow|xrightarrow|"
                        r"xleftarrow|xleftrightarrow|xrightleftharpoons|"
                        r"xleftrightharpoons|xlongequal)\s*")
_XARROW = {"xrightarrow": "→", "xleftarrow": "←",
           "xlongrightarrow": "⟶", "xlongleftarrow": "⟵",
           "xrightleftharpoons": "⇌", "xleftrightharpoons": "⇌",
           "xlongequal": "="}
_RE_SUP = re.compile(r"\^\{([^{}]*)\}|\^([0-9+\-=()A-Za-z])")
# 下标单独一个字母只在"前面不是字母"时转，否则 file_name 这种标识符会被拆成 fileₙame
_RE_SUB = re.compile(r"_\{([^{}]*)\}|_([0-9])")
# E_k / C_n 这种：单个字母 + 单字母下标。前面还连着字母的（file_name）不动。
_RE_SUB_LETTER = re.compile(r"(?<![A-Za-z])([A-Za-z])_([A-Za-z])")
# ⚠️ 不能写成 `\\([A-Za-z]+)`：命令后面紧接大写字母时会被一起吞掉。
#    2026-11-26 实测：`\vec{AB}\cdot\vec{AC}` 里 `_accent` 先变成 `\cdotAC`，
#    贪婪匹配把名字读成 `cdotAC`，查表查不到 → 直接删成空，
#    于是「AB⃗·AC⃗」变成「AB⃗⃗」，用户看到的就是「符号莫名其妙不见了」。
#    改成按**已知命令名**做最长优先匹配，`cdot` 后面跟什么都只吃 cdot。
_CMD_ALT = "|".join(sorted(_CMD, key=len, reverse=True))
_RE_CMD = re.compile(r"\\(%s)(\s*)" % _CMD_ALT)

# 分数/根号里的分子分母：够短、没运算符就不再套括号（√3 比 √(3) 好看）
_PLAIN = re.compile(r"^[0-9A-Za-z\u0370-\u03ff\u2070-\u209c\u00b2\u00b3"
                    r"\^_]+$")


def _group(s, i, allow_bare=False):
    """取 s[i] 处的 {...} 内容。返回 (内容, 右括号之后的位置)。

    allow_bare=True 时接受 LaTeX 的「单字符无花括号」写法（`\\frac1{k+1}`、
    `\\frac12`）——原来只认花括号，`\\frac1{...}` 整条分式会被丢掉，
    只剩「1」和分母黏在一起（平板上显示成 `1x(x+d)`，2026-11-27 实测）。
    """
    if i >= len(s):
        return None, i
    if s[i] != "{":
        if allow_bare and not s[i].isspace() and s[i] not in "{}":
            return s[i], i + 1
        return None, i
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                return s[i + 1:j], j + 1
    return None, i


def _needs_parens(s):
    """顶层（不在括号里）有没有加减号——有才需要套括号。

    `a_1(1-q^n)`、`n(n+1)` 这种整体已是单个乘积项，再套一层就是多余的
    `((a1(1-qⁿ)))`，看着很业余。
    """
    depth = 0
    for i, ch in enumerate(s):
        if ch in "([{（":
            depth += 1
        elif ch in ")]}）":
            depth -= 1
        elif depth == 0 and i > 0 and ch in "+-−±":
            return True
    return False


def _bracket(part, denom=False, bare=False):
    p = part.strip()
    if not p:
        return p
    # 判断时先把 \pi 这种命令当成单个字母看，否则 \frac{\pi}{2} 会白套一层括号
    probe = _RE_CMD.sub("x", p).replace(" ", "")
    body = _RE_CMD.sub(lambda m: _CMD.get(m.group(1), ""), p)
    # bare：竖排分式的分子/分母，括号本来就由分数线表达，一个都别加
    if bare:
        return body
    # 分母只要不止一个符号就套起来：\frac{-b+\sqrt{..}}{2a} 写成 x / 2a 会被读成 (x/2)·a
    if denom and len(probe) > 1 and not (probe.startswith("(") and probe.endswith(")")):
        return "(%s)" % p
    if _PLAIN.match(probe):
        # 是简单项：顺便把命令换成符号，免得 `\Delta x` 里那个空格留在画面中间
        return body
    if not _needs_parens(probe):
        return body
    return "(%s)" % p


def _map_chars(text, table):
    out = []
    for ch in text:
        if ch not in table:
            return None
        out.append(table[ch])
    return "".join(out)


def _sup_repl(m):
    body = m.group(1) if m.group(1) is not None else m.group(2)
    body = body.replace("\\circ", "°").replace("\\degree", "°")
    if not body:
        return ""
    mapped = _map_chars(body, _SUP)
    if mapped is not None:
        return mapped
    # 转不成 Unicode 上标的长内容（`-(x_0+t)`、`\pi/2`）：整串包起来交绘制层
    # 用缩小字号 + 上抬画，这才是真的上标，而不是 `^(-(x₀+t))` 那种露馅写法
    body = _RE_CMD.sub(lambda mm: _CMD.get(mm.group(1), "")
                       + (" " if mm.group(2) else ""), body)
    return SUP_O + body + SUP_C


def _sub_repl(m):
    body = next((g for g in m.groups() if g is not None), "")
    if not body:
        return ""
    mapped = _map_chars(body, _SUB)
    if mapped is not None:
        return mapped
    # lim_{x \to 0} 这种：括号里本身就是一句小公式，先把命令换成符号再留着
    body = _RE_CMD.sub(lambda mm: _CMD.get(mm.group(1), "")
                       + (" " if mm.group(2) else ""), body)
    if len(body.strip()) > 1:
        return SUB_O + body + SUB_C
    return "_" + body


def _expand_frac(s):
    """\\frac{a}{b} → 真分式占位串（数字/数字的小分式保持单行），支持嵌套（先内后外）。"""
    # 同一行里只要有一个"符号型"分式（1/n、π/2…）要竖排，就把这一行的**所有**
    # 分式都竖排 —— 否则会出现 1/2 写斜杠、1/(n+1) 竖着排的混搭，看着就是排错了。
    n_all = len(re.findall(r"\\[dt]?frac\s*", s))
    _bare_digit = r"(?:\{\d+\}|\d)"
    n_num = len(re.findall(r"\\[dt]?frac\s*" + _bare_digit + r"\s*" + _bare_digit, s))
    allow_inline = (n_all > 0 and n_all == n_num)
    out, i = [], 0
    while i < len(s):
        m = _RE_FRAC.match(s, i)
        if m:
            num, j = _group(s, m.end(), allow_bare=True)
            if num is not None:
                den, k = _group(s, j, allow_bare=True)
                if den is not None:
                    # 只有**纯数字**的小分式（1/2、3/4）保持单行 —— 竖排会把行高翻倍，
                    # 满篇 1/2 全竖起来太浪费纵向。
                    # ⚠️ 别把 1/n 这种也放单行：同一行里 1/n 写成斜杠、1/(n+1) 却是竖排，
                    #    一个式子里两种写法，看着就是"排错了"（裂项相消那道题实测）。
                    pn = num.strip()
                    pd = den.strip()
                    if (allow_inline and pn.isdigit() and pd.isdigit()
                            and FRAC_O not in num and FRAC_O not in den):
                        out.append(num.strip() + "/" + den.strip())
                        i = k
                        continue
                    if FRAC_O in num or FRAC_O in den:
                        # 嵌套分式退回单行，占位串不值得支持递归
                        a, b = _bracket(num), _bracket(den, denom=True)
                        sep = " / " if (a[:1] == "(" or b[:1] == "("
                                       or len(a) > 3 or len(b) > 3) else "/"
                        out.append(a + sep + b)
                    else:
                        out.append(" " + FRAC_O + _bracket(num, bare=True)
                                   + FRAC_M + _bracket(den, bare=True) + FRAC_C + " ")
                    i = k
                    continue
            i = m.end()
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _expand_sqrt(s):
    """\\sqrt{x} → 真根号占位串，\\sqrt[3]{x} → ³√ 的写法。

    横线由绘制层画到内容末尾，所以括号不要了（√ 的横线本身就是括号）。
    """
    out, i = [], 0
    while i < len(s):
        m = _RE_SQRT.match(s, i)
        if m:
            j = m.end()
            idx = ""
            if j < len(s) and s[j] == "[":
                k2 = s.find("]", j)
                if k2 > 0:
                    idx = _map_chars(s[j + 1:k2], _SUP) or ""
                    j = k2 + 1
            body, k = _group(s, j)
            if body is None:                    # \sqrt 3 这种不带花括号：吃一个字符
                nxt = s[j] if j < len(s) else ""
                if nxt and (nxt.isdigit() or nxt.isalpha()):
                    out.append(idx + SQRT_O + nxt + SQRT_C)
                    i = j + 1
                    continue
                out.append(idx + "√")           # 后面什么都没有：只留根号
                i = j
                continue
            out.append("%s%s%s%s" % (idx, SQRT_O, _bracket(body, bare=True), SQRT_C))
            i = k
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _unwrap(s, regex):
    """\\text{..} / \\boxed{..} / \\vec{..} 这类"包一层"的命令：只留内容。"""
    out, i = [], 0
    while i < len(s):
        m = regex.match(s, i)
        if m:
            body, j = _group(s, m.end())
            if body is not None:
                out.append(body)
                i = j
                continue
            i = m.end()
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _accent(s):
    """\\vec{a} / \\overline{a}：输出「基字符 + 私有区标记」，由绘制层画线。

    ⚠️ 这里**不能**用组合符号（U+20D7 上箭头、U+0305 上横线）。
       2026-11-26 实测：Pillow 逐字绘制时不做 mark-to-base 定位，组合符会画在
       自己的位置上；而且基字走微软雅黑、组合符走 Cambria Math，两个字体对不齐。
       结果是箭头跑到字母右上方、横线偏到左上方 —— 用户看到的就是
       「α 的左右多出别的符号」。改成画线后位置完全由代码控制。
    """
    ACC = {"vec": MARK_VEC, "overrightarrow": MARK_VEC,
           "overline": MARK_BAR, "bar": MARK_BAR, "hat": MARK_HAT,
           "dot": MARK_DOT, "ddot": MARK_DDOT, "tilde": MARK_TILDE,
           "underline": MARK_UNDER}
    out, i = [], 0
    while i < len(s):
        m = _RE_ACCENT.match(s, i)
        if m:
            body, j = _group(s, m.end())
            if body is not None:
                mark = ACC.get(m.group(1), "")
                # 标记贴在**最后一个**字符后面：\vec{AB} 的箭头只盖住 B
                out.append(body + mark)
                i = j
                continue
            i = m.end()
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


# 箭头符号表：`\overset{条件}{→}` 里的 base 认成箭头，就不当上下标处理
_ARROW_SYMS = frozenset("→←↔⇌=⇒⇔⟶⟵↑↓⇄⇆")


def _is_arrow_base(txt):
    """`\\rightarrow` / `→` / `\\rightleftharpoons` 这类"箭头基座"返回符号，否则 None。"""
    t = _RE_CMD.sub(lambda m: _CMD.get(m.group(1), "\x00"), txt)
    t = t.replace("\\", "").replace(" ", "")
    t = t.replace("\x00", "")
    if t and all(ch in _ARROW_SYMS for ch in t):
        return t
    return None


def _stack(s):
    """\\overset{+2}{Fe} → Fe⁺²，\\underset{-1}{Cl} → Cl₋₁。

    `\\overset{点燃}{\\rightarrow}` 是"箭头上写条件"的另一种常见写法。
    以前一律按上下标处理，条件（点燃）转不成上标就被丢掉，只剩一个光秃秃的箭头。
    现在认出箭头基座就转成箭头占位串，条件排到箭头上方。
    """
    out, i = [], 0
    while i < len(s):
        m = _RE_STACK.match(s, i)
        if m:
            mark, j = _group(s, m.end())
            if mark is not None:
                base, k = _group(s, j)
                if base is not None:
                    sym = _is_arrow_base(base)
                    if sym:
                        cond = mark.strip()
                        if m.group(1) == "underset":
                            out.append(_arrow_tok("", cond, sym))
                        else:
                            out.append(_arrow_tok(cond, "", sym))
                        i = k
                        continue
                    table = _SUP if m.group(1) != "underset" else _SUB
                    mm = _map_chars(mark.strip(), table)
                    out.append(base + (mm if mm else ""))
                    i = k
                    continue
            i = m.end()
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _opt_arg(s, i):
    """取 s[i] 处的 `[...]`（方括号可选参数）。返回 (内容或 None, 之后的位置)。"""
    if i >= len(s) or s[i] != "[":
        return None, i
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "[":
            depth += 1
        elif s[j] == "]":
            depth -= 1
            if depth == 0:
                return s[i + 1:j], j + 1
    return None, i


def _xarrow(s):
    """\\xrightarrow[下]{上} → 箭头上方压小字条件（下方同理）。

    参数顺序照 amsmath：第一个 `[...]` 是**下方**条件，`{...}` 是**上方**条件。
    以前只认 `{}`、把 `[]` 原样留给后续清洗，于是画面上出现 `[{催化剂}]{高温高压}`
    —— 用户看到就是"被一堆花括号括住"（2026-11-26 反馈）。
    """
    out, i = [], 0
    while i < len(s):
        m = _RE_XARROW.match(s, i)
        if m:
            name = m.group(1)
            sym = _XARROW.get(name, "→")
            j = m.end()
            down, j = _opt_arg(s, j)
            up = None
            if j < len(s) and s[j] == "{":
                up, j = _group(s, j)
            if up is None and down is None:     # {\ } 里只有空白也算"没条件"
                out.append(sym)
                i = j
                continue
            out.append(_arrow_tok(up or "", down or "", sym))
            i = j
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _ce_formula(body):
    """\\ce{} 里的化学式：H2O → H₂O，Fe3+ → Fe³⁺，^ 标气体、v 标沉淀。"""
    # 1) mhchem 的附带条件写法：->[条件] / ->[下条件][上条件] / <=>[下][上]
    #    单个 `[]` 在 mhchem 里就是写在**箭头上方**的条件（->[点燃] 读作"点燃"）。
    #    条件一律搬到箭头上方/下方两层，不再挤在箭头中间。
    def _mh_arrow(m, sym):
        a1 = m.group(1) or ""
        a2 = m.group(2) or ""
        # mhchem 的参数顺序是 [上][下]：单个就是"箭头上方"，两个是上/下
        return _arrow_tok(a1, a2, sym)

    body = re.sub(r"<=>\[([^\]]*)\](?:\[([^\]]*)\])?",
                  lambda m: _mh_arrow(m, "⇌"), body)
    body = re.sub(r"->\[([^\]]*)\](?:\[([^\]]*)\])?",
                  lambda m: _mh_arrow(m, "→"), body)
    body = re.sub(r"<-\[([^\]]*)\](?:\[([^\]]*)\])?",
                  lambda m: _mh_arrow(m, "←"), body)
    # 2) 箭头
    body = (body.replace("<=>", "⇌").replace("<->", "⇌")
            .replace("->", "→").replace("<-", "←").replace("=>", "="))
    # 3) 电荷写在元素符号后：Fe3+ / SO4^2- 里的数字是上标
    body = re.sub(r"(?<=[A-Za-z\)])(\d+)(?=[+-])",
                  lambda m: _map_chars(m.group(1), _SUP) or m.group(1), body)
    body = re.sub(r"(?<=[A-Za-z\)])([+-])(?![A-Za-z0-9])",
                  lambda m: _map_chars(m.group(1), _SUP) or m.group(1), body)
    # 4) 其余数字是下标（H2O → H₂O）；最前面的系数不算（前面不是字母）
    body = re.sub(r"(?<=[A-Za-z\)])(\d+)",
                  lambda m: _map_chars(m.group(1), _SUB) or m.group(1), body)
    # 4.5) `Fe^{3+}` / `SO4^2-`：^ 后面跟数字+正负号是**电荷**，不是气体符号。
    #      以前一律走第 5 步的 "^"→"↑"，`Fe^3+` 就变成 `Fe↑3+`（2026-11-26 实测踩到）
    body = re.sub(r"\^\{?(\d*)([+-])\}?",
                  lambda m: (_map_chars(m.group(1), _SUP) or m.group(1))
                  + (_map_chars(m.group(2), _SUP) or m.group(2)), body)
    # 5) mhchem 的气体/沉淀号
    body = body.replace("^", "↑").replace(" v ", " ↓ ")
    return body


def _ce(s):
    """\\ce{2H2 + O2 -> 2H2O}：化学式里的箭头、上下标先换掉。"""
    out, i = [], 0
    while i < len(s):
        m = _RE_CE.match(s, i)
        if m:
            body, j = _group(s, m.end())
            if body is not None:
                out.append(_ce_formula(body))
                i = j
                continue
            i = m.end()
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


# 大号运算符带上下限：\sum_{k=1}^{n} / \prod_{i=1}^{n} / \int_{a}^{b}
# 直接摊成 ∑(k=1…n)，比把上下标挤在符号右边好读（2026-11-26 用户反馈“挤成一团”）
_BIGOPS = {"sum": "∑", "prod": "∏", "coprod": "∐", "int": "∫", "iint": "∬",
           "oint": "∮", "bigcup": "⋃", "bigcap": "⋂"}


def _bigop(s):
    def rep(m):
        sym = _BIGOPS[m.group(1)]
        lo = (m.group(2) or "").strip()
        hi = (m.group(3) or "").strip()
        if lo and hi:
            return "%s(%s…%s)" % (sym, lo, hi)
        if lo:
            return "%s(%s)" % (sym, lo)      # ∫_0^1 里的下限
        if hi:
            return "%s(…%s)" % (sym, hi)
        return sym

    name = "|".join(_BIGOPS)
    # 上下限都带花括号
    s = re.sub(r"\\(%s)\s*_\s*\{([^{}]*)\}\s*\^\s*\{([^{}]*)\}" % name, rep, s)
    s = re.sub(r"\\(%s)\s*\^\s*\{([^{}]*)\}\s*_\s*\{([^{}]*)\}" % name,
               lambda m: rep(_swap(m)), s)
    # 只有一侧（\int_0^1 这类不带花括号的写法也收）
    s = re.sub(r"\\(%s)\s*_\s*\{([^{}]*)\}" % name,
               lambda m: rep(_mk(m, m.group(2), "")), s)
    s = re.sub(r"\\(%s)\s*\^\s*\{([^{}]*)\}" % name,
               lambda m: rep(_mk(m, "", m.group(2))), s)
    return s


class _mk:
    """把 (命令, 下限, 上限) 拼成 rep() 认的 match 替身。"""

    def __init__(self, m, lo, hi):
        self._g = (m.group(1), lo, hi)

    def group(self, i):
        return self._g[i - 1]


def _swap(m):
    return _mk(m, m.group(3), m.group(2))


def latex_to_text(ln):
    s = ln
    # 0.0) 转义花括号 `\{` `\}` 是**集合的左大括号**，该画出来。
    #      但第 7.5 步会为了清结构残渣把 `{` `}` 全删掉，所以先换成占位符
    #      藏起来，最后再换回来 —— 否则 `\{t∈R\mid…\}` 只剩
    #      `t∈R| …`，集合的意思就丢了（2026-11-27 用户回执实测）。
    s = s.replace("\\{", BRACE_O).replace("\\}", BRACE_C)
    # 0) 定界符命令：\left\{ … \right. 、\bigl( 这类"弹性大括号"。
    #    纯文本画不出成对的大括号，整条命令必须去掉 —— 以前只删了 \begin{cases}，
    #    `\left\{` 里的 `\{` 会一路活到绘制层，画面上就多出一个孤零零的 `{`
    #    （2026-11-26 用户反馈："式子偶尔用一个｛｝括住然后换行截断"）。
    #    \right. 的那个点是没有形体的占位，连点一起吃掉。
    #    ⚠️ 命令名后面必须加 \b：不加的话 `\rightleftharpoons` 会被当成
    #    `\right` + `leftharpoons`，`\overset{..}{\rightarrow}` 只剩个 `arrow`
    #    （2026-11-26 实测踩到）。
    s = re.sub(r"\\(?:left|right|middle)\b\s*\.", "", s)
    s = re.sub(r"\\(?:left|right|middle)\b\s*", "", s)
    s = re.sub(r"\\(?:bigl|bigr|Bigl|Bigr|biggl|biggr|Biggl|Biggr|"
               r"big|Big|bigg|Bigg)\b\s*", "", s)
    # 1) 公式环境：\begin{aligned} … \end{aligned} 里 \\ 是换行、& 是对齐点
    #    `\begin{array}{l}` 后面那个 `{l}` 是**列格式**（l/c/r、|c|c|），
    #    只删 \begin{array} 会留下一个孤零零的 `l`（2026-11-26 实测踩到）
    s = re.sub(r"\\begin\{[^{}]*\}(?:\s*\{[^{}]*\})?|\\end\{[^{}]*\}", "", s)
    s = re.sub(r"[ \t]*\\\\[ \t]*", "；", s)      # 环境里的换行 → 分号，别留空格
    s = s.replace("&", "")
    s = re.sub(r"\\(?:quad|qquad)\s*", " ", s)
    # 旧式字体命令（\rm \bf \it）不带花括号，直接抹掉，别把它后面的空格也留下
    s = re.sub(r"\\(?:rm|bf|it|sf|tt|cal|frak)\b\s*", "", s)
    # 2) 化学
    s = _ce(s)
    s = _xarrow(s)
    # 3) 分式、根号（可能嵌套，各跑两轮）
    for _ in range(3):
        s = _expand_frac(s)
        s = _expand_sqrt(s)
    # 4) 去包裹 / 加装饰
    s = _unwrap(s, _RE_WRAP)
    s = _stack(s)
    s = _accent(s)
    # 4.5) 求和/积分上下限摊平（必须在上下标替换之前）
    s = _bigop(s)
    # 4.6) 角度：`30^\circ` 里的 ^ 不是上标，是"度数标记"，直接并成 30°
    #      （_RE_SUP 只认 ^ 后跟单个字符，^\circ 会漏下一个孤零零的 ^）
    s = re.sub(r"\^\s*(?:\\circ|\\degree)\b\s*", "°", s)
    # 5) 上标下标
    #    先摊平嵌套（`e^{-(x_{0}+t)}` 这类指数里还有下标），否则下面
    #    的正则匹配不到，整个指数会被当残渣删掉
    s = _flat_scripts(s)
    s = _RE_SUP.sub(_sup_repl, s)
    s = _RE_SUB_LETTER.sub(
        lambda m: m.group(1) + (_map_chars(m.group(2), _SUB) or "_" + m.group(2)), s)
    s = _RE_SUB.sub(_sub_repl, s)
    # 6) 命令查表；查不到的直接丢掉（绝不能让反斜杠画到图上）
    #    命令后面原本有空格就补一个回来，`\alpha + \beta` 才不会挤成 `α+β`
    s = _RE_CMD.sub(lambda m: _CMD.get(m.group(1), "")
                    + (" " if m.group(2) else ""), s)
    # 6.5) 未知命令兜底：绝不能让反斜杠出现在画面上
    s = re.sub(r"\\[A-Za-z]+", "", s)
    # 7) 剩下的转义字符与定界符
    #    \( \) 与 \[ \] 是 LaTeX 的行内/行间公式定界符，模型很爱写，
    #    漏一个就会在画面上留下 "\(5\)" 这种括号反斜杠（2026-11-26 实际踩到）
    for a, b in (("\\(", ""), ("\\)", ""), ("\\[", ""), ("\\]", ""),
                 ("\\|", "|"),
                 ("\\ ", " "), ("\\,", " "), ("\\;", " "), ("\\:", " "),
                 ("\\!", ""), ("\\{", "{"), ("\\}", "}"), ("\\%", "%"),
                 ("\\&", "&"), ("\\#", "#"), ("\\_", "_"), ("\\$", "$")):
        s = s.replace(a, b)
    s = s.replace("$", "").replace("~", " ")
    # 上下标都换完了，还留着的 ^ 一律是残渣（比如 `30^` 后面跟了个不认识的命令）
    s = s.replace("^", "")
    # 7.5) 结构性符号的兜底：花括号与反斜杠到这里一个都不该剩
    #      —— 画面上一旦出现 "{" 或 "\"，用户看到的就是"乱码"。
    s = s.replace("\\", "")
    s = s.replace("{", "").replace("}", "")
    # 集合的转义花括号换回来（第 0.0 步寄存的）
    s = s.replace(BRACE_O, "{").replace(BRACE_C, "}")
    # 公式环境末尾的换行（`a \\` 在最后一行）不该留下一个孤零零的分号
    s = s.rstrip()
    if s.endswith("；"):
        s = s[:-1]
    return s


def clean_line(ln):
    """把一行 markdown/LaTeX 洗成可以直接画的纯文本。"""
    s = latex_to_text(ln)
    # 引用块：模型爱用 `> 注意…`，那个 `>` 不是正文，画出来像乱码
    s = re.sub(r"^(?:\s*>\s*)+", "", s)
    # 代码围栏残渣：`parsed 阶段没接住的 ```text / ```python 必须消失。
    # 2026-11-27 用户贴的「几个乱码成了 test 开头的东西」就是 ```text 漏到了正文。
    s = re.sub(r"```+[A-Za-z0-9_+-]*", "", s)
    # 行首井号：`## xxx` 会被 parse_text 转成小标题吃掉，但**只有一个 #** 的
    # `# 第19题` 只有在全文第一段才当标题；后面的这类行会走正文 —— 井号就画出来了
    # （2026-11-27 用户回执里第一条正文就是 "# 第19题"）。这里统一剥掉。
    s = re.sub(r"^\s*#{1,6}\s*", "", s)
    # 行内代码 `x` 的反引号：正文里只留内容，不留符号
    s = s.replace("`", "")
    s = re.sub(r"^\s*-\s+", "• ", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    # 独占一行的 \[ \] $$ 只是公式定界符，画出来像乱码
    if s.strip() in ("\\[", "\\]", "$$", ""):
        return "" if s.strip() else s
    # 首尾空白一律去掉：公式环境的缩进留着会让这一行比别的行左移几像素
    return s.strip()

# ------------------------------------------------------------------ 表格
#
# 为什么要在解析阶段动手：markdown 表格逐行当正文画的时候，`| 物质 | 状态 |`
# 会连竖线一起画出来，分隔行 `| --- | --- |` 也照画 —— 用户看到的就是
# 「只有一行行断开的竖线」（2026-11-26 反馈）。表格必须整块认出、按列对齐、
# 画出横线才有表格的样子。
#
# 编码方式：TABLE_O + JSON + TABLE_C，一个参数穿进 JSON 交给渲染子进程。
# 表格里的格子可能含化学式/上下标，所以每个格子先过一遍 clean_line。

TABLE_O, TABLE_C = "\ue330", "\ue331"
# 图形 / 结构式 / 代码块也走同一条通道：占位串里塞 JSON，渲染子进程照着画。
# 之所以不复用 TABLE_O，是因为代码块里可能出现任意字符（包括竖线、JSON 片段），
# 只有 JSON 编码能保证原样送到绘制端。
BLOCK_O, BLOCK_C = "\ue332", "\ue333"
# 分隔线：markdown 的 `---` 以前会被原样画成三个短横，看着像乱码
HR = "\ue334"


def _is_table_sep(ln):
    """`| --- |:---:|---:|` 这种分隔行。"""
    t = (ln or "").strip().strip("|").strip()
    if not t or "-" not in t:
        return False
    cells = [c.strip() for c in t.split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells)


def _is_table_row(ln):
    """至少有一个竖线才算表格行（`| a | b |` 与 `a | b` 两种写法都收）。"""
    t = (ln or "").strip()
    return bool(t) and t.count("|") >= 1 and not t.startswith("#")


def _cell_text(c):
    """格子内容：洗公式、去掉 markdown 粗体标记（表格里不排粗体）。"""
    return clean_line((c or "").strip()).replace("**", "").strip()


def _split_cells(ln):
    """按竖线切单元格，但**公式里的竖线不算分隔符**。

    2026-11-27 实测：`| 距离 | $|OP|$ | 5 |` 里的绝对值符号被当成列分隔线，
    一行被切成 5 格，表头和内容全错位（用户看到的"表格乱码"就是这个）。
    规则：`$…$` 内部的 `|`、转义写法 `\\|` 都当普通字符。
    """
    t = (ln or "").strip()
    if t.startswith("|"):
        t = t[1:]
    if t.endswith("|"):
        t = t[:-1]
    cells, cur, in_math, esc = [], [], False, False
    for ch in t:
        if esc:
            cur.append(ch)
            esc = False
            continue
        if ch == "\\":
            esc = True
            cur.append(ch)
            continue
        if ch == "$":
            in_math = not in_math
            cur.append(ch)
            continue
        if ch == "|" and not in_math:
            cells.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    cells.append("".join(cur))
    return [_cell_text(c) for c in cells]


def _parse_aligns(ln):
    """分隔行 → 每列对齐方式：l / c / r。"""
    t = (ln or "").strip().strip("|").strip()
    out = []
    for c in t.split("|"):
        c = c.strip()
        if c.startswith(":") and c.endswith(":"):
            out.append("c")
        elif c.endswith(":"):
            out.append("r")
        else:
            out.append("l")
    return out


def table_payload(header, rows, aligns):
    return TABLE_O + json.dumps([header, rows, aligns], ensure_ascii=False) + TABLE_C


# ---------------------------------------------------------------- 独立公式块
#
# 为什么要单独认 `\[ … \]`：
# 以前这些行和正文走同一条路，`latex_to_text` 会把环境里的 `\\` 换成「；」、
# 把 `&` 直接删掉 —— 于是 `\begin{aligned}` 的三行被压成一行，
# `M(0)&=\{…\}\\&=\{…\}` 到画面上变成
# `M(0)= t∈R|… = t∈R|…`，集合的大括号也一起没了（2026-11-27 用户回执实测）。
# 公式块必须整块吃下来、逐行排、居中放，才像教材上的式子。

_MATH_ENVS = r"aligned|align\*?|alignedat|gathered|gather\*?|array|cases|split|eqnarray"
_MATH_BEGIN = re.compile(r"\\begin\{(?:%s)\}" % _MATH_ENVS)
_MATH_END = re.compile(r"\\end\{(?:%s)\}" % _MATH_ENVS)


def _take_math_block(lines, i):
    """独占一行的公式块 → (每行的 LaTeX 原文, 下一行索引)。

    认三种写法：`\\[ … \\]`、`$$ … $$`、`\\begin{aligned} … \\end{aligned}`。
    没闭合就返回 (None, i) 原样放行 —— 宁可当正文画，也别把后面半篇都吃掉。
    """
    first = (lines[i] or "").strip()
    if not first:
        return None, i
    if first.startswith("\\["):
        opener = closer = None
        open_s, close_s = "\\[", "\\]"
        beg = first.find("\\[")
    elif first.startswith("$$"):
        open_s = close_s = "$$"
        beg = first.find("$$")
    elif _MATH_BEGIN.match(first):
        open_s = close_s = None
        beg = 0
    else:
        return None, i

    buf, j, closed = [], i, False
    while j < len(lines):
        buf.append(lines[j])
        joined = "\n".join(buf)
        j += 1
        if open_s == "\\[" and "\\]" in joined:
            closed = True
            break
        if open_s == "$$" and joined.count("$$") >= 2:
            closed = True
            break
        if open_s is None and _MATH_END.search(lines[j - 1] or ""):
            closed = True
            break
    if not closed:
        return None, i

    text = "\n".join(buf)
    if open_s:
        k0 = text.find(open_s)
        text = text[k0 + len(open_s):]
        k1 = text.rfind(close_s)
        if k1 >= 0:
            text = text[:k1]
    text = _MATH_BEGIN.sub("", text)
    text = _MATH_END.sub("", text)
    # 环境里的 `\\` 才是换行（Python 里是两个反斜杠字符）
    text = text.replace("\\\\", "\n")
    # `&` 是对齐点：`M(0) &= \{…\} \\ &= \{…\}` 的两行要按 `=` 对齐，
    # 一行行各自居中会让等号错开（2026-11-27 实测）。拆成 (左, 右) 交给绘制层。
    rows = []
    for x in text.split("\n"):
        x = x.strip()
        if not x:
            continue
        if "&" in x:
            left, right = x.split("&", 1)
            rows.append([left.strip(), right.strip()])
        else:
            rows.append([None, x])
    if not rows:
        return None, i
    return rows, j


def parse_text(raw):
    """切成 (标题, 段落行列表)。

    首行 `# xxx` 是标题；正文里的 `## xxx` / `### xxx` 当小标题
    （转成整行粗体，渲染时着主色），井号不会漏到画面上。
    markdown 表格整块认出来，编成 TABLE_O…TABLE_C 占位串（里面是 JSON），
    交给渲染进程画成真表格 —— 逐行画竖线只会得到"一行行断开的竖线"。
    """
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    title, body = None, []
    i = 0
    while i < len(lines):
        ln = lines[i]
        # ---- 围栏块：```figure / ```smiles / ```其他（当代码块） ----
        # 2026-11-27：用户截图里的「```text F 盆外水面…」就是围栏没被识别、
        # 原样当正文画出来了。这里先整块吃掉，再按语言分发：
        #   figure → 彩色示意图 DSL；smiles → RDKit 结构式；其余 → 等宽代码块。
        fm = re.match(r"^\s*```+\s*([A-Za-z0-9_+\-]*)\s*$", ln)
        if fm:
            lang = (fm.group(1) or "").lower()
            buf = []
            j = i + 1
            while j < len(lines) and not re.match(r"^\s*```+\s*$", lines[j]):
                buf.append(lines[j])
                j += 1
            if lang in ("smiles", "smi", "chem", "mol", "structure"):
                body.append(BLOCK_O + json.dumps(
                    {"t": "mol", "s": "\n".join(buf).strip()},
                    ensure_ascii=False) + BLOCK_C)
            elif lang in ("figure", "fig", "diagram", "plot", "graph", "tikz"):
                body.append(BLOCK_O + json.dumps(
                    {"t": "fig", "s": "\n".join(buf)}, ensure_ascii=False) + BLOCK_C)
            else:
                body.append(BLOCK_O + json.dumps(
                    {"t": "code", "s": [x.rstrip() for x in buf]},
                    ensure_ascii=False) + BLOCK_C)
            i = j + 1
            continue
        # 只有**一个** # 才是文档标题，而且必须是**全文第一段非空内容**。
        # 2026-11-27 实测：模型会把「# 第19题」写在开头一段说明之后当章节用，
        # 以前这种行会被当成标题吃掉，正文里那一段直接消失。
        if (title is None and not any(x.strip() for x in body)
                and re.match(r"^#\s+\S", ln.strip())
                and not ln.lstrip().startswith("##")):
            # 标题里的公式也洗一遍，并且去掉私有区重音标记（不能进文件名）
            title = strip_marks(clean_line(ln.lstrip().lstrip("#").strip())).strip()
            i += 1
            continue
        m = re.match(r"^\s*#{2,6}\s+(.*\S)\s*$", ln)
        if m:
            body.append("**" + clean_line(m.group(1)).strip() + "**")
            i += 1
            continue
        # 表格：本行有竖线、下一行是 `| --- |` 分隔行 → 整块吃到表格结束
        if (_is_table_row(ln) and i + 1 < len(lines)
                and _is_table_sep(lines[i + 1])):
            header = _split_cells(ln)
            aligns = _parse_aligns(lines[i + 1])
            rows = []
            i += 2
            while i < len(lines) and _is_table_row(lines[i]):
                if not _is_table_sep(lines[i]):
                    rows.append(_split_cells(lines[i]))
                i += 1
            body.append(table_payload(header, rows, aligns))
            continue
        # 独立公式块：整块吃下来交给渲染端逐行排（见 _take_math_block 的注释）
        mrows, mnext = _take_math_block(lines, i)
        if mrows:
            flat = [x for r in mrows for x in r if x]
            deep = any(t in x for x in flat
                       for t in ("frac", "sqrt", "sum", "int", "lim", "prod"))
            if len(flat) == 1 and not deep:
                # 单行、没有分式根号的短式子：回到文字流参与合并。
                # 模型爱把 `f'(x)=2e^{2x},` 这种单独包一个 `\[ … \]`，
                # 每条都当独立块排，一篇解答能多出七八页（2026-11-27 实测：
                # 10 页变 17 页，字号被逼到 20 号）。
                body.append(clean_line(flat[0]))
            else:
                body.append(BLOCK_O + json.dumps(
                    {"t": "math", "s": mrows}, ensure_ascii=False) + BLOCK_C)
            i = mnext
            continue
        if ln.strip() in ("---", "***", "___", "————", "----"):
            body.append(HR)
            i += 1
            continue
        body.append(clean_line(ln))
        i += 1
    # 连续空行压成一个：`$$` / `\begin{cases}` / `\end{cases}` 各占一行，
    # 不合并就是三四个空段，页面上白出一大块，还容易把内容顶到第二页
    squeezed = []
    for ln in body:
        if ln == "" and squeezed and squeezed[-1] == "":
            continue
        squeezed.append(ln)
    body = squeezed
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    return title, body


# ------------------------------------------------------------------ 渲染（3.14 侧）

def render_only():
    payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    # Older callers may still pass the former preprocessed lines payload.
    if "raw" in payload:
        from lecture_render import render
        print(json.dumps(render(payload), ensure_ascii=True))
        return
    _render_legacy(payload)


def _render_legacy(payload):
    from PIL import Image, ImageDraw, ImageFont, ImageFilter

    title = payload.get("title") or "笔记"
    src_lines = payload.get("lines") or []
    png, jpg = payload["png"], payload["jpg"]

    # 版心宽度：图形/结构式按这个宽度的上限来画（比折行用的 max_w 早一步要用）
    max_w = (CARD_X1 - CARD_X0) - CARD_PAD_X * 2
    avail_c = BODY_BOTTOM - BODY_TOP - CARD_PAD_Y * 2

    # 彩色示意图 / 化学结构：模块可能缺失（例如未安装 rdkit），
    # 缺了就退回纯文字，绝不能因为一张图把整页搞挂。
    try:
        import viz as _viz
    except Exception as _e:
        _viz = None
        print("[warn] viz 模块不可用：%r" % (_e,), file=sys.stderr)

    # 把「题目：」「答案：」这类标签变成粗体，渲染时再着成主色
    LABELS = ("题目", "解题过程", "答案", "问题", "回答", "说明",
              "注意", "结论", "解析", "思路", "小结", "提示", "步骤")

    def prepare(ln):
        s = clean_line(ln)
        return re.sub(r"^(%s)([：:])" % "|".join(LABELS), r"**\1\2**", s)

    def colorize(runs):
        out = []
        for text, bold in runs:
            m = re.match(r"^(%s)([：:]\s*)(.*)$" % "|".join(LABELS), text, re.S)
            if m and not bold:
                out.append((m.group(1) + m.group(2), True, ACCENT))
                if m.group(3):
                    out.append((m.group(3), False, INK))
            else:
                out.append((text, bold, ACCENT if bold else INK))
        return out

    paras = []        # 每项：runs 列表 / None（空行） / ("table", (表头, 行, 对齐))

    def _mergeable(runs):
        """相邻普通正文行能否并成一段。

        2026-11-27：用户反馈「右半边空白太多」。根因不是折行算法，而是
        模型输出的 Markdown 每行都很短（公式、短句各占一行），渲染时
        **一行原文 = 一个独立段落块**，从不做横向合并 —— 于是每一行右侧
        都空着一大片。合并连续普通行后交给 wrap() 按 max_w 重排，就能铺满。
        小标题、分隔线仍各自独立，避免把结构行揉进正文。
        ⚠️ 公式行**也要参与合并**：2026-11-27 实测，裂项求和那篇几乎每行都有
        分式，若把公式行排除在外，就还是「一行一段、右半空白」（用户第二次反馈）。
        `wrap()` 已把分式/根号当整块 token，`draw_mixed` 也能在同一行混排，
        所以公式完全可以和普通短句并到一段里再重排。
        """
        if not runs:
            return False
        text = "".join(t for t, _, _ in runs).strip()
        if text in ("---", "——", "***", "___"):
            return False
        if runs[0][1] and runs[0][2] == ACCENT:      # 小标题 / 「题目：」标签
            return False
        # ⚠️ 列表项必须各自独立：2026-11-27 最后一页实测，六个 `- **别漏系数**：…`
        # 要点被短段合并糊成一整段，圆点挤在一起没法读。
        if text.startswith("• ") or text.startswith("● ") or text.startswith("· "):
            return False
        return True

    def _short_enough(runs):
        """空行后的这一段是否短到可以并进前一段。

        2026-11-27 第二次实测：裂项求和那篇每个空行段只有一句话或一个公式，
        光合并相邻行没用，右边照样空。以「20 个汉字当量」为阈值，短段直接
        续到前一块，由 wrap() 统一折行；长段仍独立，段落层次不丢。
        """
        units = sum((1.0 if "\u4e00" <= ch <= "\u9fff" else 0.55)
                    for t, _, _ in runs for ch in t)
        return units <= 28

    def _soft_end(runs):
        """上一段是不是"话没说完"（以逗号/冒号/所以/即 收尾）。

        2026-11-27 实测：模型解题爱写一段空一行，
        「圆心为 C(0,0)，半径 r=2，所以」↵「PC=√…=5.」。
        这种半句话后面接公式，本来就是一个自然段；只按"短不短"合并，
        会把「因为…」「所以…」「因此…」全糊成一整坨（一页全是字，没有层次）。
        现在只在上一段**确实没说完**时才跨空行合并，段落层次保住了，
        右半边也不会每行都空一大片。
        """
        t = "".join(x for x, _b, _c in runs).rstrip()
        if not t:
            return False
        if t[-1] in "，,、：:；;（(＝=＜<":
            return True
        return bool(re.search(r"(所以|因此|于是|从而|即|可得|得到|则有|"
                              r"其中|并且|而且|故)$", t))

    for ln in src_lines:
        if ln == HR:
            paras.append(("hr",))
            continue
        # 图形 / 结构式 / 代码块（parse_text 编好的 JSON）
        if ln.startswith(BLOCK_O):
            try:
                obj = json.loads(ln[len(BLOCK_O):].rstrip(BLOCK_C))
            except Exception:
                continue
            kind = obj.get("t")
            if kind == "math":
                # 独立公式块：每行 [左部, 右部]（左部 None = 整行居中）
                rows_m = []
                for x in (obj.get("s") or []):
                    if isinstance(x, (list, tuple)) and len(x) >= 2:
                        if str(x[0] or "").strip() or str(x[1] or "").strip():
                            rows_m.append([x[0], x[1]])
                    elif str(x or "").strip():
                        rows_m.append([None, str(x)])
                if rows_m:
                    paras.append(("math", rows_m))
                continue
            if kind == "code":
                lines_c = obj.get("s") or []
                if any(x.strip() for x in lines_c):
                    paras.append(("code", lines_c))
                continue
            if kind == "mol":
                smi = str(obj.get("s") or "").strip()
                got = None
                if _viz is not None and smi:
                    try:
                        got = _viz.render_molecule(smi, 560, 320, SS)
                    except Exception as e:
                        print("[warn] 结构式渲染失败 %r" % (e,), file=sys.stderr)
                if got:
                    im, iw, ih = got
                    paras.append(("img", im, iw, ih, "mol"))
                elif smi:
                    # 画不出来就把 SMILES 原样留下，至少别丢信息
                    paras.append([("结构式 " + smi, False, INK)])
                continue
            if kind == "fig":
                spec = str(obj.get("s") or "")
                got = None
                if _viz is not None and spec.strip():
                    try:
                        # 高度上限 600：正方形几何图大约能占半页，图里的标注
                        # 也才够大（430 时一张圆图只有 340 宽，字小到看不清）
                        got = _viz.render_figure(spec, max_w, 600, SS)
                    except Exception as e:
                        print("[warn] 示意图渲染失败 %r" % (e,), file=sys.stderr)
                if got:
                    im, iw, ih = got
                    paras.append(("img", im, iw, ih, "fig"))
                elif spec.strip():
                    # 语法写错时退回等宽原文，至少能看出本来想画什么
                    paras.append(("code", spec.splitlines()))
                continue
            continue
        # 表格占位串（parse_text 编好的 JSON）：不能过 clean_line，会洗坏
        if ln.startswith(TABLE_O):
            try:
                header, rows, aligns = json.loads(ln[len(TABLE_O):].rstrip(TABLE_C))
            except Exception:
                continue
            if header or rows:
                paras.append(("table", (header or [], rows or [], aligns or [])))
            continue
        ln = prepare(ln)
        if not ln.strip():
            paras.append(None)
            continue
        runs = colorize(split_para(ln))
        # 空行后的短段：不另起一段，直接续到前一块，消除右半空白
        if (paras and paras[-1] is None and _mergeable(runs)
                and _short_enough(runs) and len(paras) >= 2
                and isinstance(paras[-2], list) and _mergeable(paras[-2])
                and _soft_end(paras[-2])):
            paras.pop()                      # 丢掉那个空行块
            prev = paras[-1]
            # 原空行是语义分隔；并到同一行后必须留一个可见停顿，
            # 否则「…所以Σ」「…因此」几段话黏在一起，看着杂乱（2026-11-27 实测）。
            # 用全角空格：半角空格在 wrap 行首会被跳过，分隔会莫名消失。
            runs = [("\u3000", False, INK)] + runs
            paras[-1] = prev + runs
            continue
        if (runs and _mergeable(runs) and paras
                and isinstance(paras[-1], list) and _mergeable(paras[-1])):
            # 中英文之间补一个空格：中文直接接上，别塞进一个怪空格
            prev = paras[-1]
            a, b = prev[-1][0], runs[0][0]
            if (a and b and not a[-1].isspace()
                    and (a[-1].isascii() and b[0].isascii())):
                runs = [(" ", False, INK)] + runs
            paras[-1] = prev + runs
        else:
            paras.append(runs or None)

    _fcache = {}
    _mcache = {}

    def font(bold, size):
        k = (bool(bold), size)
        if k not in _fcache:
            # 字体按 SS 倍加载（锐度），对外用 _SDFont 把宽度换算回逻辑像素
            real = ImageFont.truetype(FONT_BOLD if bold else FONT_REG,
                                      size * SS, index=0)
            _fcache[k] = real if SS == 1 else _SDFont(real, SS)
        return _fcache[k]

    def mono(size):
        """等宽字体（代码块、ASCII 示意图）。Consolas 缺字时退回雅黑。"""
        k = int(size)
        if k not in _mcache:
            path = FONT_MONO if os.path.exists(FONT_MONO) else FONT_REG
            real = ImageFont.truetype(path, size * SS, index=0)
            _mcache[k] = real if SS == 1 else _SDFont(real, SS)
        return _mcache[k]

    # ---- 缺字回退 ----------------------------------------------------
    # 微软雅黑缺一大批数学字形（上标 ⁿ、下标 ₂、∉ ⊂ ⇒ ⇔ ⇌ ∇ 等），
    # Pillow 遇到缺字会画一个**空心方块**——这就是用户眼里的"乱码"。
    # 以前靠一份手工核对的黑名单，现在改成**运行时逐字探测**：
    # 拿「未分配码位 U+0378」当缺字样板，比字模相同就知道这个字没有字形。
    # 命中缺字就换 Cambria Math（实测算术符号全覆盖），再不行换 Segoe UI Symbol。
    _glyph_cache = {}
    _probe_fonts = {}
    _fb_cache = {}
    _NOTDEF = "\u0378"

    def _sig(f, ch):
        m = f.getmask(ch)
        return (m.size, bytes(m))

    def glyph_ok(path, index, ch):
        k = (path, index, ch)
        if k in _glyph_cache:
            return _glyph_cache[k]
        try:
            pf = _probe_fonts.get((path, index))
            if pf is None:
                pf = ImageFont.truetype(path, 40, index=index)
                _probe_fonts[(path, index)] = pf
            ok = _sig(pf, ch) != _sig(pf, _NOTDEF)
        except Exception:
            ok = True                 # 探测失败就当有字形，别乱换字体
        _glyph_cache[k] = ok
        return ok

    def sym_font(path, index, size):
        k = (path, index, size)
        if k not in _fb_cache:
            try:
                real = ImageFont.truetype(path, size * SS, index=index)
                _fb_cache[k] = real if SS == 1 else _SDFont(real, SS)
            except Exception:
                _fb_cache[k] = None
        return _fb_cache[k]

    def _combining(ch):
        """组合附加符号（v̄ 的横线、F⃗ 的箭头）。雅黑画这些会出方块，必须换字体。"""
        o = ord(ch)
        return 0x0300 <= o <= 0x036F or 0x20D0 <= o <= 0x20FF

    def char_font(ch, bold, size):
        main = FONT_BOLD if bold else FONT_REG
        if _combining(ch):
            # 实测雅黑把组合符号画成**空心方块**（探测也判不准），所以强制走数学字体
            if os.path.exists(FONT_MATH):
                return sym_font(FONT_MATH, FONT_MATH_INDEX, size)
            return None                     # 没有数学字体就干脆不画，绝不画方块
        if glyph_ok(main, 0, ch):
            return font(bold, size)
        for path, index in ((FONT_MATH, FONT_MATH_INDEX), (FONT_SYM, 0)):
            if os.path.exists(path) and glyph_ok(path, index, ch):
                f2 = sym_font(path, index, size)
                if f2 is not None:
                    return f2
        return font(bold, size)

    def glyph_font(ch, bold, size):
        """字符 → (字体, 真正要画的字)。

        上下标字符（₂ ³ ⁿ）会换成普通字符 + 缩小字号，由绘制层下沉/上抬，
        这样才是贴在右下角/右上角的真上下标，而不是字体里那种"居中小数字"。
        """
        p = _SCRIPT_PLAIN.get(ch)
        if p:
            plain, _up = p
            ss = max(8, int(round(size * SCRIPT_SCALE)))
            return char_font(plain, bold, ss), plain
        return char_font(ch, bold, size), ch

    _dy_cache = {}

    def script_dy(bold, size, up):
        """上下标的纵向偏移（逻辑像素）。用字体真实 bbox 算，不写死比例。

        2026-11-27 改成「按基线抬/沉」，不再用「上标顶对齐数字顶」：
        后者在 `e^{2x}` 这种多字符上标里会让整串贴住主字符的肩部，
        而 `e^{-(x_0+t)}` 这种长上标又会因为顶端对齐而整体下坠，
        同一页里两种上标高度不一样，看着就是「角标不协调」。
        """
        key = (bold, size, up)
        if key in _dy_cache:
            return _dy_cache[key]
        ss = max(8, int(round(size * SCRIPT_SCALE)))
        nb = [v / float(SS) for v in font(bold, size).getbbox("0")]
        sb = [v / float(SS) for v in font(bold, ss).getbbox("0")]
        if up:
            # 上标：小字基线抬到正文基线之上 0.34 字高
            dy = (nb[3] - 0.34 * size) - sb[3]
        else:
            # 下标：小字基线沉到正文基线之下 0.15 字高
            dy = (nb[3] + 0.15 * size) - sb[3]
        _dy_cache[key] = dy
        return dy

    def frac_w(num, den, bold, size):
        """分式占的宽度：分子、分母取宽的那个，左右各留一点余量。"""
        fs = max(9, int(round(size * FRAC_SCALE)))
        return max(measure(num, bold, fs), measure(den, bold, fs)) + size * 0.16

    def sqrt_w(inner, bold, size):
        """根号占的宽度：钩子 + 被开方数 + 右侧一点余量（横线要跨过整段）。"""
        return (_sqrt_radical_w(size) + measure(inner, bold, size)
                + size * 0.06)

    def arrow_w(up, down, sym, bold, size):
        """箭头块宽度：教材里的化学箭头有 1.5 个字宽，条件更宽时跟着条件走。"""
        cs = max(10, int(round(size * ARROW_SCALE)))
        w = size * 1.5
        if up:
            w = max(w, measure(up, bold, cs) + size * 0.5)
        if down:
            w = max(w, measure(down, bold, cs) + size * 0.5)
        return w

    def measure(tok, bold, size):
        """量一行字符串的像素宽。有缺字才逐字累加，全都有字形时整串量（快）。"""
        if (FRAC_O in tok or SQRT_O in tok or ARROW_O in tok
                or SUP_O in tok or SUB_O in tok):
            total = 0.0                 # 分式/根号/箭头/整串上下标：普通段 + 各块宽度
            for at in iter_atoms(tok):
                if at[0] == "f":
                    total += frac_w(at[1], at[2], bold, size)
                elif at[0] == "s":
                    total += sqrt_w(at[1], bold, size)
                elif at[0] == "a":
                    total += arrow_w(at[1], at[2], at[3], bold, size)
                elif at[0] == "p":
                    total += measure(at[1], bold,
                                     max(8, int(round(size * SCRIPT_SCALE))))
                else:
                    total += measure(at[1], bold, size)
            return total
        main = FONT_BOLD if bold else FONT_REG
        if (not any(ch in _SCRIPT_PLAIN or _combining(ch) or ch in MARKS for ch in tok)
                and all(glyph_ok(main, 0, ch) for ch in tok)):
            return font(bold, size).getlength(tok)
        total = 0.0
        for ch in tok:
            if ch in MARKS:          # 重音标记零宽，宽度算在基字符上
                continue
            f, draw_ch = glyph_font(ch, bold, size)
            if f is not None:
                total += f.getlength(draw_ch)
        return total

    def draw_mark(d, mark, x0, w, y, size, fill):
        """按基字符的真实位置画重音：箭头/横线/点/下划线。

        Pillow 没有 mark-to-base 定位，所以这里全手算：
        x0 是基字符起点，w 是它的宽度，y 是这一行的文字顶端。
        """
        if w <= 0:
            return
        lw = max(2, int(round(size / 13.0)))
        top = y + size * 0.10            # 横线的高度（字符视觉顶部再往上一点）
        if mark == MARK_UNDER:
            top = y + size * 0.98        # 下划线：往基线下面压
        mid = x0 + w / 2.0
        if mark in (MARK_BAR, MARK_UNDER):
            d.line([(x0 + 1, top), (x0 + w - 1, top)], fill=fill, width=lw)
        elif mark == MARK_VEC:
            # 一条横线 + 右侧箭头尖，整体压在字符正上方
            d.line([(x0 + 1, top), (x0 + w - 1, top)], fill=fill, width=lw)
            head = max(4.0, w * 0.28)
            hh = max(3.0, size * 0.10)
            d.line([(x0 + w - 1 - head, top - hh), (x0 + w - 1, top)],
                   fill=fill, width=lw)
            d.line([(x0 + w - 1 - head, top + hh), (x0 + w - 1, top)],
                   fill=fill, width=lw)
        elif mark == MARK_HAT:
            head = max(5.0, w * 0.3)
            hh = max(4.0, size * 0.11)
            d.line([(x0 + 1, top + hh), (mid, top - hh)], fill=fill, width=lw)
            d.line([(mid, top - hh), (x0 + w - 1, top + hh)], fill=fill, width=lw)
        elif mark == MARK_TILDE:
            # 两段折线近似波浪，比一条直线容易认出是 tilde
            q = w / 4.0
            d.line([(x0 + 1, top), (x0 + q, top - size * 0.06),
                    (mid, top), (x0 + 3 * q, top - size * 0.06),
                    (x0 + w - 1, top)], fill=fill, width=lw, joint="curve")
        elif mark in (MARK_DOT, MARK_DDOT):
            r = max(2.0, size * 0.045)
            gap = r * 2.6
            cx0 = mid - (gap / 2.0 if mark == MARK_DDOT else 0)
            d.ellipse([cx0 - r, top - r, cx0 + r, top + r], fill=fill)
            if mark == MARK_DDOT:
                cx0 = mid + gap / 2.0
                d.ellipse([cx0 - r, top - r, cx0 + r, top + r], fill=fill)

    def ink_box(text, bold, size):
        """文字从绘制原点 y=0 往下画时的真实墨迹上下界 (top, bottom)。

        为什么不用 `size * 1.02` 估：`x_0^2` 这种分子，下标是**往下挂**的，
        估出来的行框比墨迹窄，分数线就会压在下标上 —— 用户说的
        「分数线有一点点错位会和数字重叠」正是这个（2026-11-27 椭圆那道题）。
        这里逐字取字体自带的 bbox，再加上上下标的位移，算的才是真正画到哪。
        """
        top, bot = size * 0.92, -size * 0.06      # 空串时的兜底
        for at in iter_atoms(text):
            tag = at[0]
            if tag == "f":                        # 嵌套分式
                fs2 = max(9, int(round(size * FRAC_SCALE)))
                t2, b2 = ink_box(at[1], bold, fs2)
                t3, b3 = ink_box(at[2], bold, fs2)
                gap2 = max(2.4, size * 0.10)
                bar2 = max(2, int(round(size / 20.0)))
                hh = (b2 - t2) + (b3 - t3) + gap2 * 2 + bar2
                top = min(top, size * 0.62 - hh / 2.0)
                bot = max(bot, size * 0.62 + hh / 2.0)
                continue
            if tag == "s":                        # 根号
                top = min(top, _inner_top(at[1], bold, size, 0.0))
                bot = max(bot, _inner_bottom(at[1], bold, size, 0.0))
                continue
            if tag == "a":                        # 带条件的反应箭头
                top = min(top, -size * (0.52 if at[1] else 0.12))
                bot = max(bot, size * (1.16 if at[2] else 0.90))
                continue
            if tag == "p":                        # 整串上标 / 下标
                ss = max(8, int(round(size * SCRIPT_SCALE)))
                t2, b2 = ink_box(at[1], bold, ss)
                dy2 = script_dy(bold, size, at[2])
                top = min(top, dy2 + t2)
                bot = max(bot, dy2 + b2)
                continue
            s = at[1] or ""
            for ch in s:
                if ch in MARKS:
                    top = min(top, -size * 0.24)
                    continue
                f, draw_ch = glyph_font(ch, bold, size)
                if f is None:
                    continue
                dy = 0.0
                p = _SCRIPT_PLAIN.get(ch)
                if p:
                    dy = script_dy(bold, size, p[1])
                bb = [v / float(SS) for v in f.getbbox(draw_ch)]
                top = min(top, dy + bb[1])
                bot = max(bot, dy + bb[3])
        return top, bot

    def draw_frac(d, cx, y, bold, size, fill, num, den, L):
        """画一个竖排分式：分子 / 分数线 / 分母，整块在行内垂直居中。返回右边界。

        2026-11-27 重写纵向排布：分子分母各自按**真实墨迹**量高度，
        分数线放在两团墨迹正中间（上下各留 0.10 字号的空），不再用行框硬估。
        """
        fs = max(9, int(round(size * FRAC_SCALE)))
        w1 = measure(num, bold, fs)
        w2 = measure(den, bold, fs)
        w = max(w1, w2) + size * 0.18
        gap = max(2.4, size * 0.10)
        bar = max(2, int(round(size / 20.0)))
        n_top, n_bot = ink_box(num, bold, fs)
        d_top, d_bot = ink_box(den, bold, fs)
        block = (n_bot - n_top) + (d_bot - d_top) + gap * 2 + bar
        # 对齐基准是正文的「数学轴」（x-height 中线），不是行框中线：
        # 按行框算会让分式整体下沉半个字
        mid = y + size * 0.62
        top = mid - block / 2.0
        draw_mixed(d, cx + (w - w1) / 2.0, top - n_top, num, bold, fs, fill)
        ly = top + (n_bot - n_top) + gap
        d.line([(cx + size * 0.05, ly + bar / 2.0),
                (cx + w - size * 0.05, ly + bar / 2.0)],
               fill=fill, width=bar)
        draw_mixed(d, cx + (w - w2) / 2.0, ly + bar + gap - d_top,
                   den, bold, fs, fill)
        return cx + w

    def draw_arrow_sym(d, x, y, w, bold, size, fill, sym):
        """画一条「长箭头」。

        字体里的 `→` 只有 0.6 个字宽，条件（点燃、高温高压）压上去以后，
        箭头就成了一条挤在条件下面的小短杠，完全不像化学方程式。
        这里按块宽自己画：箭杆 + 箭头尖，长度跟着条件走。
        """
        nb = [v / float(SS) for v in font(bold, size).getbbox("0")]
        ay = y + nb[3] - size * 0.26          # 箭杆高度：基线往上一点（x-height 中部）
        lw = max(2, int(round(size / 19.0)))
        head = max(6.0, size * 0.30)
        hh = max(4.0, size * 0.15)
        gap = max(4.0, size * 0.34)
        x0, x1 = x + size * 0.04, x + w - size * 0.04

        def bar(a, b, yy):
            d.line([(a, yy), (b, yy)], fill=fill, width=lw)

        def tip(a, b, yy, right=True):
            if right:
                d.line([(b - head, yy - hh), (b, yy)], fill=fill, width=lw)
                d.line([(b - head, yy + hh), (b, yy)], fill=fill, width=lw)
            else:
                d.line([(a + head, yy - hh), (a, yy)], fill=fill, width=lw)
                d.line([(a + head, yy + hh), (a, yy)], fill=fill, width=lw)

        if sym in ("→", "⟶"):
            bar(x0, x1, ay)
            tip(x0, x1, ay, True)
        elif sym in ("←", "⟵"):
            bar(x0, x1, ay)
            tip(x0, x1, ay, False)
        elif sym == "↔":
            bar(x0, x1, ay)
            tip(x0, x1, ay, True)
            tip(x0, x1, ay, False)
        elif sym == "=":
            bar(x0, x1, ay - gap)
            bar(x0, x1, ay + gap)
        elif sym == "⇌":
            bar(x0, x1, ay - gap)
            tip(x0, x1, ay - gap, True)
            bar(x0, x1, ay + gap)
            tip(x0, x1, ay + gap, False)
        elif sym == "⇄":
            bar(x0, x1, ay - gap)
            tip(x0, x1, ay - gap, True)
            bar(x0, x1, ay + gap)
            tip(x0, x1, ay + gap, True)
        else:                                  # 不认识的符号退回字体绘制
            f, ch = glyph_font(sym[0], bold, size)
            if f is not None:
                d.text((x + (w - f.getlength(ch)) / 2.0, y), ch, font=f, fill=fill)

    def draw_arrow(d, cx, y, bold, size, fill, up, down, sym):
        """反应箭头：箭头留在正文基线上，条件用 0.6 倍小字压在它上方（/下方）。

        以前条件夹在箭头中间（`—点燃→`），读起来像正文里插了个词；
        现在两层排开，跟教材上的化学方程式一样。返回右边界。
        """
        cs = max(10, int(round(size * ARROW_SCALE)))
        w = arrow_w(up, down, sym, bold, size)
        nb = [v / float(SS) for v in font(bold, size).getbbox("0")]
        if up:
            # 条件底部贴在数字顶再往上一点：条件归条件、箭头归箭头，两层不打架
            wu = measure(up, bold, cs)
            cb = [v / float(SS) for v in font(bold, cs).getbbox("0")]
            uy = y + nb[1] - size * 0.22 - (cb[3] - cb[1])
            draw_mixed(d, cx + (w - wu) / 2.0, uy, up, bold, cs, fill)
        draw_arrow_sym(d, cx, y, w, bold, size, fill, sym)
        if down:
            wd = measure(down, bold, cs)
            draw_mixed(d, cx + (w - wd) / 2.0, y + nb[3] + size * 0.22,
                       down, bold, cs, fill)
        return cx + w

    def draw_sqrt(d, cx, y, bold, size, fill, inner):
        """画真根号：左钩子 + 一条横跨被开方数的横线。返回右边界。

        钩子是三段折线（起笔小勾 → 底部尖 → 上升斜线），最后从斜线顶端
        一直横到内容末尾。横线的**高度**取被开方数的视觉顶端、底部尖取
        视觉底端，所以里面套分式时钩子会自己长高、横线抬到分子上方，
        不会切到字（普通数字就贴着数字顶端）。
        """
        iw = measure(inner, bold, size)
        rw = _sqrt_radical_w(size)
        top = _inner_top(inner, bold, size, y)
        bottom = _inner_bottom(inner, bold, size, y)
        lw = max(2, int(round(size / 15.0)))
        p1 = (cx + size * 0.02, top + (bottom - top) * 0.62)   # 起笔小勾
        p2 = (cx + rw * 0.44, bottom)                          # 底部尖
        p3 = (cx + rw * 0.94, top)                             # 斜线顶
        p4 = (cx + rw + iw + size * 0.05, top)                 # 横线末端（跨过全部内容）
        d.line([p1, p2, p3, p4], fill=fill, width=lw, joint="curve")
        draw_mixed(d, cx + rw, y, inner, bold, size, fill)
        return cx + rw + iw + size * 0.06

    def _inner_top(text, bold, size, y):
        """被开方数的视觉顶端：直接取真实墨迹上界（分式/根号/上下标都算进去）。"""
        t, _b = ink_box(text, bold, size)
        # 横线要抬到墨迹上方一段距离：只抬 0.05 字高时线贴着字顶，看着像没有横线
        return y + t - size * 0.20

    def _inner_bottom(text, bold, size, y):
        """被开方数的视觉底端：真实墨迹下界，往下再让 0.05 字号，钩子不切字。"""
        _t, b = ink_box(text, bold, size)
        return y + b + size * 0.08

    def draw_mixed(d, x, y, text, bold, size, fill, L=None):
        """逐字画（同一个字可能要用不同字体），返回画完后的 x。

        重音标记（MARKS）不占宽度，直接画在**前一个字符**上方。
        含分式/根号占位串时先按原子切开，交各自专用函数排。
        """
        if (FRAC_O in text or SQRT_O in text or ARROW_O in text
                or SUP_O in text or SUB_O in text):
            cx = x
            for at in iter_atoms(text):
                if at[0] == "f":
                    cx = draw_frac(d, cx, y, bold, size, fill, at[1], at[2],
                                   L if L else size * LINE_RATIO)
                elif at[0] == "s":
                    cx = draw_sqrt(d, cx, y, bold, size, fill, at[1])
                elif at[0] == "a":
                    cx = draw_arrow(d, cx, y, bold, size, fill,
                                    at[1], at[2], at[3])
                elif at[0] == "p":
                    ss = max(8, int(round(size * SCRIPT_SCALE)))
                    cx = draw_mixed(d, cx, y + script_dy(bold, size, at[2]),
                                    at[1], bold, ss, fill, L)
                elif at[1]:
                    cx = draw_mixed(d, cx, y, at[1], bold, size, fill, L)
            return cx
        cx = x
        prev_x, prev_w = x, 0.0
        for ch in text:
            if ch in MARKS:
                draw_mark(d, ch, prev_x, prev_w, y, size, fill)
                continue
            f, draw_ch = glyph_font(ch, bold, size)
            if f is None:
                continue
            dy = 0.0
            p = _SCRIPT_PLAIN.get(ch)
            if p:
                dy = script_dy(bold, size, p[1])
            d.text((cx, y + dy), draw_ch, font=f, fill=fill)
            w = f.getlength(draw_ch)
            prev_x, prev_w = cx, w
            cx += w
        return cx

    def tracked(d, x, y, text, f, fill, extra=2.5):
        """逐字加字距地画（小号英文眉标用，普通 text() 太挤）。"""
        cx = x
        for ch in text:
            d.text((cx, y), ch, font=f, fill=fill)
            cx += f.getlength(ch) + extra
        return cx

    # max_w / avail_c 在文件开头就算好了（图形渲染要先知道版心宽度）

    # 中文避头尾：这些字符不能出现在行首（否则会像「。」单独成行那样难看）。
    # 处理方式是允许它略微悬挂出右边距一格，比强行换行好看。
    NO_START = "。，、；：？！）】》」』”’·…%,.;:?!)"

    def _is_cjk(ch):
        return ("\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf"
                or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef")

    def tokenize(text):
        """切成不可再拆的最小单元：中文/全角标点逐字，英文单词与公式整段。

        这样 `n₁sinθ₁` 不会被拆成 `n₁si` + `nθ₁` 这种断词。
        分式/根号占位串自己就是一个 token（不能被拆开，否则分数线、
        根号的横线会劈成两半）。
        """
        toks, buf = [], ""
        for at in iter_atoms(text):
            if at[0] == "f":
                if buf:
                    toks.append(buf)
                    buf = ""
                toks.append(FRAC_O + at[1] + FRAC_M + at[2] + FRAC_C)
                continue
            if at[0] == "s":
                if buf:
                    toks.append(buf)
                    buf = ""
                toks.append(SQRT_O + at[1] + SQRT_C)
                continue
            if at[0] == "a":
                if buf:
                    toks.append(buf)
                    buf = ""
                toks.append(ARROW_O + at[1] + ARROW_M + at[2]
                            + ARROW_M2 + at[3] + ARROW_C)
                continue
            if at[0] == "p":
                # 整串上下标是一个整体：拆开的话上抬偏移会各画各的，字就散了
                if buf:
                    toks.append(buf)
                    buf = ""
                toks.append((SUP_O + at[1] + SUP_C) if at[2]
                            else (SUB_O + at[1] + SUB_C))
                continue
            for ch in at[1]:
                if _is_cjk(ch) or ch.isspace():
                    if buf:
                        toks.append(buf)
                        buf = ""
                    toks.append(ch)
                else:
                    buf += ch
        if buf:
            toks.append(buf)
        return toks

    def wrap(runs, size, width):
        """按像素宽度折行，返回 [[(片段, 粗体, 颜色), ...], ...]。"""
        lines, cur, cur_w = [], [], 0.0
        for text, bold, color in runs:
            for tok in tokenize(text):
                if tok.isspace() and not cur:
                    continue
                tw = measure(tok, bold, size)
                if cur_w + tw > width and cur and tok[0] not in NO_START:
                    lines.append(cur)
                    cur, cur_w = [], 0.0
                if tw > width:                     # 单个超长串：按字硬断
                    if FRAC_O in tok or SQRT_O in tok or ARROW_O in tok:
                        cur.append((tok, bold, color))   # 分式/根号/箭头不能断，整块留在本行
                        cur_w += tw
                        continue
                    for ch in tok:
                        cw2 = measure(ch, bold, size)
                        if cur_w + cw2 > width and cur:
                            lines.append(cur)
                            cur, cur_w = [], 0.0
                        cur.append((ch, bold, color))
                        cur_w += cw2
                    continue
                cur.append((tok, bold, color))
                cur_w += tw
        if cur:
            lines.append(cur)
        return lines

    def line_h_of(line, lh):
        """这一行要占多高。含分式/带条件的箭头就放大 —— 上下两层字得塞得下。"""
        k = 1.0
        for txt, _b, _c in line:
            if FRAC_O in txt:
                k = max(k, FRAC_LINE)
            if ARROW_O in txt:
                for at in iter_atoms(txt):
                    if at[0] != "a":
                        continue
                    k = max(k, ARROW_TWO if (at[1] and at[2]) else ARROW_ONE)
        return int(round(lh * k)) if k > 1.0 else lh

    # --- 表格 ---------------------------------------------------------
    # 尺寸全在这里算，layout 与 draw_page 共用同一套数字，不会出现
    # 「排版按一种高度算、画的时候按另一种」的错位。
    def table_metrics(tbl, size, scale=1.0):
        header, rows, aligns = tbl
        ncol = max([len(header)] + [len(r) for r in rows] + [1])
        ts = max(15, int(round(size * 0.86 * scale)))
        padx, pady = ts * 0.66, ts * 0.42
        lh = ts * 1.52
        allrows = [list(header) + [""] * (ncol - len(header))]
        allrows += [list(r) + [""] * (ncol - len(r)) for r in rows]

        def cell(r, c):
            return r[c] if c < len(r) else ""

        nat = []
        for c in range(ncol):
            w = 0.0
            for r in allrows:
                w = max(w, measure(cell(r, c), False, ts))
            nat.append(w + padx * 2)
        total = sum(nat) + 2
        opt_c = list(nat)
        if total < max_w:
            # 表格也撑满版心，但差额不能**均分**：3 列表均分时「量」这种
            # 两个字的列会被拉成三分之一页宽（2026-11-27 实测很难看）。
            # 按 nat^0.65 加权：宽列多分、窄列少分，又不像纯比例那样把宽度差放大。
            room = max_w - total
            wts = [max(1.0, w) ** 0.65 for w in nat]
            s_wt = sum(wts) or 1.0
            opt_c = [w + room * k / s_wt for w, k in zip(nat, wts)]
        elif total > max_w:
            # 超宽时**长列先让位**：备注、现象这种整句内容折行没问题，
            # 「序号」「类型」这种两个字的列一旦被压就折成「序/号」，很难看。
            # 所以按"可压缩量"（超出 3.4 个字宽的部分）比例分配削减额。
            need = total - max_w
            room = [max(0.0, w - ts * 3.4) for w in nat]
            room_sum = sum(room)
            if room_sum > 0:
                cut = min(need, room_sum)
                opt_c = [w - r * cut / room_sum for w, r in zip(nat, room)]
            tot2 = sum(opt_c)
            if tot2 > max_w:                # 全压到下限还超宽：只能等比例硬压
                k2 = max_w / tot2
                opt_c = [c * k2 for c in opt_c]
        cells, heights = [], []
        for r in allrows:
            line_cells, hs = [], 0.0
            for c in range(ncol):
                ls = wrap([(cell(r, c), False, INK)], ts,
                          max(ts * 1.3, opt_c[c] - padx * 2))
                ls = ls or [[]]
                line_cells.append(ls)
                hs = max(hs, len(ls) * lh)
            cells.append(line_cells)
            heights.append(hs + pady * 2)
        return {"ts": ts, "cols": opt_c, "heights": heights, "cells": cells,
                "w": sum(opt_c), "h": sum(heights) + 2, "padx": padx,
                "pady": pady, "lh": lh, "aligns": aligns, "ncol": ncol}

    def table_fit(tbl, size, room):
        """一页放不下就一档档缩表格字号（不拆表格，拆开的表格没法看）。"""
        m = None
        for sc in (1.0, 0.94, 0.88, 0.82, 0.76, 0.70, 0.64):
            m = table_metrics(tbl, size, sc)
            if m["h"] <= room:
                break
        return m

    def draw_table(d, x, y, tbl, metrics):
        """画一张表格：表头浅底、行线 + 列线、单元格内可折行。返回总高。

        列线必须**一次画到底**：按行分段画的话，每段首尾要留 2px 免得压住横线，
        结果整条竖线在横线处一排小断口 —— 正是用户说的"一行行断开的竖线"。
        """
        ts, cols = metrics["ts"], metrics["cols"]
        heights, cells = metrics["heights"], metrics["cells"]
        padx, lh, aligns = metrics["padx"], metrics["lh"], metrics["aligns"]
        w, H = metrics["w"], metrics["h"]
        # 1) 表头底色（铺到行线位置，别留一条白缝）
        d.rounded_rectangle([x + 2, y + 1, x + w - 2, y + heights[0]],
                            radius=10, fill=ACCENT_SOFT)
        # 2) 列线：贯穿全表
        cx = x + 1
        for cw in cols[:-1]:
            cx += cw
            d.line([(cx, y + 2), (cx, y + H - 2)],
                   fill=(221, 228, 241), width=2)
        # 3) 行线
        cy = y + 1
        for ri, h in enumerate(heights):
            cy += h
            if ri < len(heights) - 1:
                d.line([(x + 2, cy), (x + w - 2, cy)], fill=RULE, width=2)
        # 4) 文字
        cy = y + 1
        for ri, h in enumerate(heights):
            cx = x + 1
            for ci, cw in enumerate(cols):
                ls = cells[ri][ci]
                al = aligns[ci] if ci < len(aligns) else "l"
                ty = cy + (h - len(ls) * lh) / 2.0 + (lh - ts) / 2.0
                for ln in ls:
                    lw = sum(measure(t, b, ts) for t, b, _c in ln)
                    if al == "c":
                        tx = cx + (cw - lw) / 2.0
                    elif al == "r":
                        tx = cx + cw - padx - lw
                    else:
                        tx = cx + padx
                    xx = tx
                    for t, b, col in ln:
                        xx = draw_mixed(d, xx, ty, t, b, ts, col)
                    ty += lh
                cx += cw
            cy += h
        # 5) 外框最后画，把线头压干净
        d.rounded_rectangle([x, y, x + w, y + H], radius=12,
                            outline=CARD_BORDER, width=2)
        return H

    # --- 代码块（含模型画的 ASCII 示意图） -----------------------------
    # 2026-11-27：以前 ```text 整段没人管，围栏原样画进正文，用户看到
    # 「```text F 盆外水面 ___…」。现在按等宽块排：底色浅、左边一道主色竖条，
    # 空格全部保留，`|___|` 这类框线才对得齐。
    def code_metrics(lines, size):
        pad = max(10, int(round(size * 0.36)))
        fs = max(11, int(round(size * 0.68)))
        # 等宽块里一个汉字占两格：按「格数」量宽，中文注释才不会把框线挤歪
        while fs > 10:
            adv = mono(fs).getlength("0")
            cells = max([sum(1 if ord(ch) < 128 else 2 for ch in x)
                         for x in lines] or [0])
            if cells * adv <= max_w - pad * 2 - 14:
                break
            fs -= 1
        lh = int(round(fs * 1.62))
        adv = mono(fs).getlength("0")
        cells = max([sum(1 if ord(ch) < 128 else 2 for ch in x)
                     for x in lines] or [0])
        w = min(max_w, max(360, int(cells * adv) + pad * 2 + 14))
        return {"fs": fs, "lh": lh, "pad": pad, "adv": adv,
                "h": len(lines) * lh + pad * 2, "w": w}

    def _draw_code(d, x, y, lines, m):
        """浅底 + 左侧主色竖条的等宽块。空格原样保留，框线才对得齐。

        Consolas 没有汉字字形，直接画中文会得到一串空心方块 —— 所以逐字处理：
        ASCII 用等宽字体，汉字用雅黑，但**占两格**，这样 `| 盆内空气 |` 这种
        混排的表格框线仍然是直的。
        """
        fs, lh, pad, adv = m["fs"], m["lh"], m["pad"], m["adv"]
        w, H = m["w"], m["h"]
        d.rounded_rectangle([x, y, x + w, y + H], radius=14,
                            fill=(247, 249, 253), outline=(227, 234, 245),
                            width=2)
        d.rounded_rectangle([x + 2, y + 10, x + 6, y + H - 10],
                            radius=2, fill=ACCENT)
        f_mono = mono(fs)
        f_cn = font(False, fs)
        ty = y + pad
        for ln in lines:
            if ln.strip():
                cx = x + pad + 8
                for ch in ln:
                    if ch == " ":
                        cx += adv
                    elif ord(ch) < 128:
                        d.text((cx, ty + fs), ch, font=f_mono, fill=INK,
                               anchor="ls")
                        cx += adv
                    else:
                        d.text((cx, ty + fs), ch, font=f_cn, fill=INK,
                               anchor="ls")
                        cx += adv * 2
            ty += lh

    def math_line_h(row, size):
        """公式块里一行的占高（逻辑像素）。

        按**行内容**分档，不能一刀切：模型解题爱一个 `\\[ … \\]` 只写一个短式子，
        全按深分式的行高排，一页只放得下五六行，10 页的解答能涨到 19 页
        （2026-11-27 实测）。含分式/根号/求和的行往上往下各探半个字，
        没这些的行按正文行距走就行。
        """
        body = (row[0] or "") + (row[1] or "") if row else ""
        deep = any(t in body for t in ("frac", "sqrt", "sum", "int", "lim",
                                       "prod", "overline"))
        return int(size * (2.02 if deep else 1.40))

    def math_block_h(rows, size):
        """公式块总高：逐行累加。

        有对齐点（`&`）的才是"教材式多行公式"，整块居中排；
        没有 `&` 的单行公式只是把式子单独拎出来，左对齐跟正文同节奏 ——
        否则一页全是居中的短公式，右边空一大片、行与行之间还松得离谱
        （2026-11-27 实测第 1 页就是这样）。
        """
        if any(r and r[0] is not None for r in rows):
            return len(rows) * int(size * 2.10) + int(size * 0.34)
        return sum(math_line_h(r, size) for r in rows)

    def layout(size):
        """按某个字号排一遍，返回 (每段的折行结果, 总高, 行高, 段间距)。

        每段记成 (折行, 是否标签段, 是否答案段)，标签/答案的判定在**折行前**
        按整段首片段判断，避免被分词拆开后认不出来。
        """
        lh = int(size * LINE_RATIO)
        gap = int(lh * PARA_GAP)
        blocks, h = [], 0
        for idx, runs in enumerate(paras):
            if runs is None:
                blocks.append(None)
                h += int(lh * BLANK_H)
                continue
            if isinstance(runs, tuple) and runs[0] == "table":
                # 表格整块走，不折行也不拆列；尺寸算好存进 block 供绘制复用
                m = table_fit(runs[1], size, avail_c)
                blocks.append(("table", runs[1], m))
                h += m["h"]
                if idx != len(paras) - 1:
                    h += gap
                continue
            if isinstance(runs, tuple) and runs[0] == "img":
                # 图片整块走：图形/结构式拆开就没意义了，放不下就整块挪页
                _im, iw, ih = runs[1], runs[2], runs[3]
                _kind = runs[4] if len(runs) > 4 else "fig"
                blocks.append(("img", _im, iw, ih, _kind))
                h += ih + 20
                if idx != len(paras) - 1:
                    h += gap
                continue
            if isinstance(runs, tuple) and runs[0] == "hr":
                blocks.append(("hr",))
                h += 26
                if idx != len(paras) - 1:
                    h += gap
                continue
            if isinstance(runs, tuple) and runs[0] == "math":
                # 公式块整块走：逐行居中，行距放宽（分子分母会往上往下各探半行）
                mh = math_block_h(runs[1], size)
                blocks.append(("math", runs[1], mh))
                h += mh
                if idx != len(paras) - 1:
                    h += gap
                continue
            if isinstance(runs, tuple) and runs[0] == "code":
                m = code_metrics(runs[1], size)
                blocks.append(("code", runs[1], m))
                h += m["h"]
                if idx != len(paras) - 1:
                    h += gap
                continue
            head = runs[0]
            is_label = bool(head[1] and head[2] == ACCENT
                            and (head[0].endswith("：") or head[0].endswith(":")))
            is_answer = bool(is_label and "答案" in head[0])
            lines = wrap(runs, size, max_w)
            blocks.append((lines, is_label, is_answer))
            h += sum(line_h_of(ln, lh) for ln in lines)
            if idx != len(paras) - 1:
                h += gap
        return blocks, h, lh, gap

    # --- 分页：先按最大字号排，塞不进一页就续页，不再把字缩到看不清
    DENSE_LAYOUT_PAGE_THRESHOLD = 12  # 超过此页数时优化字号，不限制最终页数

    def _blk_h(blk, lh):
        if blk is None:
            return int(lh * BLANK_H)
        if blk[0] == "table":
            return blk[2]["h"]
        if blk[0] == "img":
            return blk[3] + 20
        if blk[0] == "code":
            return blk[2]["h"]
        if blk[0] == "math":
            return blk[2]
        if blk[0] == "hr":
            return 26
        return sum(line_h_of(ln, lh) for ln in blk[0])

    def paginate(size):
        """按某个字号排一遍并切页，返回 (每页的段落块列表, 行高, 段间距)。"""
        blocks, _h, lh, gap = layout(size)
        # 表格不拆（拆开以后表头和内容分两页比溢出更难读），其余交给按行续排
        flat = list(blocks)
        pages, cur, h = [], [], 0

        def _is_heading(blk):
            """整行加粗主色的「一、主要反应」这类小标题（不是「题目：」那种标签）。"""
            if blk is None or blk[0] in ("table", "img", "code", "hr", "math"):
                return False
            if blk[1]:
                return False
            ln = blk[0][0] if blk[0] else None
            if not ln:
                return False
            t, b, c = ln[0]
            return bool(b and c == ACCENT)

        def _shrink_table(tb, room):
            """把表格缩一档塞进 room 高度里；缩不下来（字会小到看不清）返回 None。

            表格不拆页，但一页只剩半页空位时整块挪走会让页底空掉一大半
            （实测化学回执第 1 页刚到 37% 就断页）。宁可表格略有大小差异。
            """
            if room <= 0:
                return None
            nm = table_fit(tb[1], size, room)
            # 缩字号的下限卡紧一点：表格字本来就比正文小（0.86 倍），
            # 再缩到 0.56 倍又小又挤，用户会直接说"看不清"（比多一页更糟）
            if nm["h"] <= room and nm["ts"] >= size * 0.74:
                return ("table", tb[1], nm)
            return None

        # --- 逐块铺页。普通段落可以**按行**跨页续排（表格、答案块整块走）。
        #     以前整段是原子的：一段三行放不下就整段挪走，页底常常空掉三四成
        #     （裂项相消那份实测第 1 页只排到 70%）。现在按行续，页底尽量排满。
        pages, cur, h = [], [], 0

        def _push():
            nonlocal cur, h
            pages.append(cur)
            cur, h = [], 0

        for i, blk in enumerate(flat):
            if blk is None:
                bh = int(lh * BLANK_H)
                if cur and h + bh > avail_c:
                    _push()
                    continue          # 空行不挪到新页开头（页首空一行很难看）
                cur.append(None)
                h += bh
                continue

            gap_here = gap if (cur and cur[-1] is not None) else 0

            if blk[0] == "table":
                bh = blk[2]["h"]
                if cur and h + gap_here + bh > avail_c:
                    room = avail_c - h - gap_here
                    # 门槛从 0.35 放到 0.25：差一行放不下表就整块挪页，
                    # 上一页会空掉四分之一（2026-11-27 酚醛那份 5 页里空了三处）
                    if room > avail_c * 0.25:
                        nb = _shrink_table(blk, room)
                        if nb is not None:
                            blk = flat[i] = nb
                            bh = nb[2]["h"]
                if cur and h + gap_here + bh > avail_c:
                    _push()
                    gap_here = 0
                cur.append(blk)
                h += gap_here + bh
                continue

            if blk[0] == "hr":
                if cur and h + gap_here + 26 > avail_c:
                    _push()
                    gap_here = 0
                cur.append(blk)
                h += gap_here + 26
                continue

            if blk[0] in ("img", "code", "math"):
                # 图和代码块都不能拆：拆了等于把示意图劈成两半；公式块同理，
                # 一个 `\begin{aligned}` 被切成两页就读不懂了
                bh = _blk_h(blk, lh)
                if blk[0] == "img" and cur and h + gap_here + bh > avail_c:
                    # 差一点点就能放下时把图缩一档：整块挪走会在上一页留下
                    # 一大片空白（实测第一页只排了 25%），缩 10% 比空半页好得多
                    room = avail_c - h - gap_here
                    # 结构式可以缩得比示意图狠：它没有小号文字，
                    # 缩到 0.45 倍还认得出苯环；示意图缩太小标注就糊了。
                    kind = blk[4] if len(blk) > 4 else "fig"
                    floor = 0.45 if kind == "mol" else 0.55
                    if room > (210 if kind == "mol" else 330):
                        k = max(floor, (room - 20) / float(max(1, blk[3])))
                        if k < 1.0:
                            im, iw, ih = blk[1], blk[2], blk[3]
                            nw, nh = iw * k, ih * k
                            nim = im.resize((max(1, int(nw * SS)),
                                             max(1, int(nh * SS))),
                                            Image.LANCZOS)
                            blk = flat[i] = ("img", nim, nw, nh, kind)
                            bh = nh + 20
                if cur and h + gap_here + bh > avail_c:
                    _push()
                    gap_here = 0
                cur.append(blk)
                h += gap_here + bh
                continue

            lines, is_label, is_answer = blk
            if is_answer:
                # 答案高亮块整块走：切一半浅底框会断在页脚上
                bh = sum(line_h_of(ln, lh) for ln in lines)
                if cur and h + gap_here + bh > avail_c:
                    _push()
                    gap_here = 0
                cur.append(blk)
                h += gap_here + bh
                continue

            # 小标题不留在页底：连下面第一行都放不下，就带着标题一起挪页
            if cur and _is_heading(blk):
                nxt_lh = 0
                for b2 in flat[i + 1:]:
                    if b2 is None:
                        continue
                    # ⚠️ 图和表**按实际高度**算，别封顶到 2.2 行高：
                    #    封顶后「标题 + 图」看起来放得下，实际图整块挪走，
                    #    标题就孤零零吊在页底（2026-11-27 综合样张实测：
                    #    「二、彩色示意图」留在第 1 页底，图跑到第 2 页）
                    if b2[0] == "table":
                        nxt_lh = b2[2]["h"]
                    elif b2[0] == "img":
                        nxt_lh = b2[3] + 20
                    elif b2[0] == "code":
                        nxt_lh = b2[2]["h"]
                    elif b2[0] == "math":
                        nxt_lh = b2[2]
                    elif b2[0]:
                        nxt_lh = line_h_of(b2[0][0], lh)
                    break
                need = (gap_here + sum(line_h_of(ln, lh) for ln in lines)
                        + gap + nxt_lh)
                if h + need > avail_c:
                    _push()
                    gap_here = 0

            rest = list(lines)
            first = True
            while rest:
                room = avail_c - h - gap_here
                take, th = 0, 0
                for ln in rest:
                    ln_h = line_h_of(ln, lh)
                    if th + ln_h > room:
                        break
                    th += ln_h
                    take += 1
                if take == 0:
                    if cur:                        # 本页排不下：换页再试
                        _push()
                        gap_here = 0
                        continue
                    take, th = 1, line_h_of(rest[0], lh)   # 空页兜底，防死循环
                cur.append((rest[:take], is_label and first, False))
                h += gap_here + th
                gap_here = 0
                rest = rest[take:]
                first = False
                if rest:
                    _push()

        if cur:                       # ⚠️ 别漏：最后一页的余量得收进 pages
            pages.append(cur)
        return pages or [[]], lh, gap

    sizes = list(range(BODY_MAX, BODY_MIN - 1, -1))
    # 为塞进一页而缩字号，最多缩到 29 号（再小就伤可读性了，宁可分页）
    SHRINK_FLOOR = 25     # 自动缩字号下限（正文主字号 32，留足自适应空间）
    chosen = BODY_MAX
    pages, line_h, p_gap = paginate(BODY_MAX)
    if len(pages) > 1:
        # 第一优先：稍微缩一点就能一页放下（27 号以上还是正文大小）
        for s in [x for x in sizes if x >= SHRINK_FLOOR]:
            pg, lh2, gap2 = paginate(s)
            if len(pg) == 1:
                chosen, pages, line_h, p_gap = s, pg, lh2, gap2
                break
        else:
            # 确实是长文：保持正文大小分页；页数太夸张才降一档字号
            if len(pages) > DENSE_LAYOUT_PAGE_THRESHOLD:
                for s in sizes[1:]:
                    pg, lh2, gap2 = paginate(s)
                    if len(pg) <= DENSE_LAYOUT_PAGE_THRESHOLD:
                        chosen, pages, line_h, p_gap = s, pg, lh2, gap2
                        break

    page_count = len(pages)

    def last_fill(pg, lh, gap):
        """最后一页填了多少（0~1）。太空的话说明这一页白发了。"""
        h, prev = 0, None
        for b in pg[-1]:
            h += _blk_h(b, lh) + (gap if prev is not None else 0)
            prev = b
        return h / float(avail_c) if avail_c else 0.0

    # 末页只有几行的时候，宁可整篇降一档字号少发一页 —— 三页里最后一页两行很难看
    # （但同样不下探到 SHRINK_FLOOR 以下：为了少一页把正文缩成小字不值）
    if page_count > 1 and last_fill(pages, line_h, p_gap) < 0.40:
        for s in [x for x in sizes if chosen > x >= SHRINK_FLOOR]:
            pg, lh2, gap2 = paginate(s)
            if len(pg) < page_count and (len(pg) == 1
                                         or last_fill(pg, lh2, gap2) >= 0.35):
                chosen, pages, line_h, p_gap = s, pg, lh2, gap2
                page_count = len(pages)
                break

    def draw_page(blocks, idx, total):
        """画一页，返回 (图, 正文总高)。idx/total 从 1 开始。"""
        total_h = 0
        for i, blk in enumerate(blocks):
            total_h += _blk_h(blk, line_h)
            # ⚠️ 空行块绘制时是 continue，不会推段距；这里也不能加，
            #    否则每个空行都给卡片多留 34px，页底就是一大片白（2026-11-26 实测差 5~7 行）
            if (blk is not None and i != len(blocks) - 1
                    and blocks[i + 1] is not None):
                total_h += p_gap

        # 卡片**铺满版心**（左右贴边、上下固定）：每页都是同一张纸，
        # 翻页时版面不跳；内容一律从卡片顶部往下排，末页短就是短，
        # 像文档的最后一页 —— 而不是「半页白条 + 半页灰底」那种怪样子。
        card_top = BODY_TOP
        card_bot = BODY_BOTTOM
        card_h = card_bot - card_top
        inner_top = CARD_PAD_Y
        x0 = CARD_X0 + CARD_PAD_X
        last_i = len(blocks) - 1

        # --- 背景：竖向淡渐变 + 两团柔和光晕
        #     画布是 SS 倍大的，绘制坐标仍按 1920×1080 这套逻辑值写，
        #     由 _SD 统一放大；最后再 LANCZOS 降回标准尺寸（见 return）。
        CW, CH = PAGE_W * SS, PAGE_H * SS
        img = Image.new("RGB", (CW, CH), BG_TOP)
        d = _SD(ImageDraw.Draw(img), SS)
        for yy in range(PAGE_H):
            t = yy / float(PAGE_H - 1)
            d.line([(0, yy), (PAGE_W, yy)],
                   fill=tuple(int(BG_TOP[k] * (1 - t) + BG_BOT[k] * t)
                              for k in range(3)))

        # 只留一团极淡的暖光在右上角，白纸上不至于死板；
        # 透明度压到 8，缩到平板上就当是纸面的自然反光。
        glow = Image.new("RGBA", (CW, CH), (0, 0, 0, 0))
        gd = _SD(ImageDraw.Draw(glow), SS)
        gd.ellipse([1300, -520, 2700, 480], fill=ACCENT_2 + (8,))
        glow = glow.filter(ImageFilter.GaussianBlur(200 * SS))
        img = Image.alpha_composite(img.convert("RGBA"), glow).convert("RGB")
        # ⚠️ alpha_composite 返回的是**新图**，旧的 draw 对象绑在旧图上，
        #    不重新绑的话后面画的全落到一张已经丢掉的图里 → 输出一片空白（踩过）
        d = _SD(ImageDraw.Draw(img), SS)

        # --- 白色卡片（2026-11-27 恢复竖屏末期的版面风格）
        #     上下留出淡蓝灰渐变、左右只留 32px 细边，既有"一张纸"的层次，
        #     又不会像上次那样两侧露出 110px 色带被当成"没贴满"。
        d.rounded_rectangle(
            [CARD_INSET_X, card_top, PAGE_W - CARD_INSET_X, card_bot],
            radius=22, fill=CARD_BG, outline=CARD_BORDER, width=2)

        # 顶部出血渐变条：横跨整幅画面（0 → PAGE_W），上缘"顶到边"，
        # 也让页面看起来是一张被裁切的纸，而不是一张带白边的海报。
        bar = max(10, int(PAGE_H * 0.011))
        for i in range(PAGE_W):
            t = i / float(max(1, PAGE_W - 1))
            col = tuple(int(ACCENT[k] * (1 - t) + ACCENT_2[k] * t) for k in range(3))
            d.line([(i, 0), (i, bar)], fill=col)

        # --- 顶部信息：小圆点 + 字距眉标 + 标题 + 右侧日期
        hy = HEAD_Y
        f_eye = font(True, 24)
        d.ellipse([TEXT_X + 1, hy + 8, TEXT_X + 11, hy + 18], fill=ACCENT)
        eye = "AI ANSWER" if total == 1 else "AI ANSWER  ·  %d / %d" % (idx, total)
        tracked(d, TEXT_X + 26, hy, eye, f_eye, INK_SOFT, 2.6)
        draw_mixed(d, TEXT_X, hy + 34, title, True, TITLE_SIZE, INK)
        f_date = font(False, 26)
        stamp = datetime.datetime.now().strftime("%Y年%m月%d日  %H:%M")
        d.text((PAGE_W - TEXT_X - f_date.getlength(stamp), hy + 36),
               stamp, font=f_date, fill=INK_SOFT)

        # --- 标题区与正文之间：一条**全宽**细线（左端主色、向右淡出到无）
        #     全宽 = 视觉上贴住画布两边（用户要的"填满"），也不像卡片那样有四个硬边。
        rule_y = card_top - 22
        for i in range(PAGE_W):
            t = i / float(max(1, PAGE_W - 1))
            col = tuple(int(ACCENT[k] * (1 - t) + BG_BOT[k] * t) for k in range(3))
            d.line([(i, rule_y), (i, rule_y + 2)], fill=col)

        # --- 正文
        y = card_top + inner_top
        # 整页只有一张图时垂直居中：不然图贴在上边、下面空一大片，
        # 看着像"发漏了半页"（2026-11-27 圆的切线那道题实测）
        real = [b for b in blocks if b is not None]
        if len(real) == 1 and real[0][0] == "img":
            y += max(0, int((avail_c - _blk_h(real[0], line_h)) * 0.42))
        for i, blk in enumerate(blocks):
            if blk is None:
                y += int(line_h * BLANK_H)
                continue
            if blk[0] == "table":
                draw_table(d, x0, y, blk[1], blk[2])
                y += blk[2]["h"]
                if i != last_i and blocks[i + 1] is not None:
                    y += p_gap
                continue
            if blk[0] == "img":
                im, iw, ih = blk[1], blk[2], blk[3]
                # 给图形垫一层极淡的方框：不是装饰，是让"这张图到哪为止"有边界，
                # 否则透明底的线条浮在白卡片上，看着像排版漏了一角。
                bx = x0 + (max_w - iw) / 2.0
                d.rounded_rectangle([bx - 18, y, bx + iw + 18, y + ih + 20],
                                    radius=16, fill=(250, 251, 255),
                                    outline=(231, 237, 248), width=2)
                # 图片已经按 SS 倍画好，直接贴到放大的画布上；左右居中
                px = int(round(bx * SS))
                py = int(round((y + 10) * SS))
                if im.size != (int(round(iw * SS)), int(round(ih * SS))):
                    im = im.resize((int(round(iw * SS)), int(round(ih * SS))),
                                   Image.LANCZOS)
                img.paste(im, (px, py), im)
                y += ih + 20
                if i != last_i and blocks[i + 1] is not None:
                    y += p_gap
                continue
            if blk[0] == "hr":
                d.line([(x0, y + 13), (x0 + max_w, y + 13)], fill=RULE, width=2)
                y += 26
                if i != last_i and blocks[i + 1] is not None:
                    y += p_gap
                continue
            if blk[0] == "math":
                rows_m, bh = blk[1], blk[2]
                aligned = any(r and r[0] is not None for r in rows_m)
                texts = [((clean_line(l) if l is not None else None),
                          clean_line(r)) for l, r in rows_m]
                ly = y + (int(chosen * 0.20) if aligned else 0)
                if aligned:
                    # 块里有对齐点时，单独成行的（`M(0)` 在本行、`&=` 在下面两行）
                    # 也算「左部」：让等号正好接在 M(0) 右边，而不是各居各的
                    texts = [((r if l is None else l), ("" if l is None else r))
                             for l, r in texts]
                    # 对齐点：所有行的「左部」右对齐到同一条竖线，右部从那里往右排
                    lw_max = max([measure(l, False, chosen)
                                  for l, _r in texts if l] or [0])
                    rw_max = max([measure(r, False, chosen)
                                  for _l, r in texts] or [0])
                    # 左对齐跟正文同一起始线：整块居中会在大屏上左右各空一片，
                    # 翻页时视线还得重新找位置（2026-11-27 实测观感）
                    base_x = x0 + int(chosen * 0.6)
                for k, (l, r) in enumerate(texts):
                    if aligned:
                        rh = int(chosen * 2.10)
                    else:
                        rh = math_line_h(rows_m[k], chosen)
                    # 文字顶端落在这一行内的中间：分式行上下都探，不能贴顶画
                    yy = ly + int((rh - chosen) * 0.55)
                    if not aligned:
                        # 单行公式跟正文一样左对齐，别悬在页面中间
                        draw_mixed(d, x0, yy, r, False, chosen, INK, rh)
                    elif l is None:
                        xx = x0 + max(0.0, (max_w - measure(r, False, chosen)) / 2.0)
                        draw_mixed(d, xx, yy, r, False, chosen, INK, rh)
                    else:
                        xx = base_x + lw_max - measure(l, False, chosen)
                        xx = draw_mixed(d, xx, yy, l, False, chosen, INK, rh)
                        draw_mixed(d, xx, yy, r, False, chosen, INK, rh)
                    ly += rh
                y += bh
                if i != last_i and blocks[i + 1] is not None:
                    y += p_gap
                continue
            if blk[0] == "code":
                _draw_code(d, x0, y, blk[1], blk[2])
                y += blk[2]["h"]
                if i != last_i and blocks[i + 1] is not None:
                    y += p_gap
                continue
            blk_lines, is_label, is_answer = blk
            block_h = sum(line_h_of(ln, line_h) for ln in blk_lines)
            if is_answer:
                # 高亮块贴合文字实际宽度、左右内边距对称，短答案不会成一条空带
                bw = max(sum(measure(t, b, chosen) for t, b, c in ln)
                         for ln in blk_lines)
                bw = min(bw + 32, max_w + 64)
                d.rounded_rectangle([x0 - 32, y - 18, x0 + bw, y + block_h + 10],
                                    radius=22, fill=ANSWER_BG)
            for j, line in enumerate(blk_lines):
                L = line_h_of(line, line_h)
                dy = (L - line_h) // 2 if L > line_h else 0   # 含分式的行，正文往下挪到中线
                if is_label and j == 0 and not is_answer:
                    d.rounded_rectangle([x0 - 28, y + 8, x0 - 22, y + L - 12],
                                        radius=3, fill=ACCENT)
                xx = x0
                for txt, is_bold, color in line:
                    xx = draw_mixed(d, xx, y + dy, txt, is_bold, chosen, color, L)
                y += L
            # 段距只在「下一块也是正文」时留：紧跟一个空行时，空行自己就是间隔，
            # 再加一份 p_gap 就多算了 —— 分页只算了一份，绘制却算两份，
            # 累计下来每页会多出 6~7 个段距（≈180px），正文直接压到信息行上。
            if i != last_i and blocks[i + 1] is not None:
                y += p_gap

        # --- 卡片下方信息行
        mname = os.environ.get("REPLY_MODEL_LABEL") or "Codex"
        f_meta = font(False, 26)
        meta = "%s    ·    %s    ·    AI 生成，请核对" % (
            mname, datetime.datetime.now().strftime("%Y-%m-%d"))
        d.text((TEXT_X + 4, card_bot + META_GAP), meta, font=f_meta, fill=INK_SOFT)

        # --- 页脚
        d.line([TEXT_X, FOOT_LINE_Y, PAGE_W - TEXT_X, FOOT_LINE_Y],
               fill=RULE, width=2)
        f_foot = font(False, 26)
        d.text((TEXT_X + 4, FOOT_TEXT_Y), "Codex 学科问答 · 自动回传",
               font=f_foot, fill=INK_SOFT)
        if total > 1:
            # 多页时右下角换成页码，比 "CLOUD NOTE" 更有用
            f_pg = font(True, 26)
            lab = "%d / %d" % (idx, total)
            d.text((PAGE_W - TEXT_X - f_pg.getlength(lab), FOOT_TEXT_Y),
                   lab, font=f_pg, fill=(158, 168, 186))
        else:
            lab = "CLOUD NOTE"
            lw = sum(f_foot.getlength(ch) + 2.6 for ch in lab)
            tracked(d, PAGE_W - TEXT_X - lw, FOOT_TEXT_Y, lab, f_foot,
                    (170, 180, 196), 2.6)
        # 超采样降回标准尺寸：细笔画边缘比直接按 1920 画要实一档
        if SS != 1:
            img = img.resize((PAGE_W, PAGE_H), Image.LANCZOS)
        return img, total_h

    # --- 落盘：一页一张，第 2 页起文件名带 -2 / -3
    #     默认**不拼长图**：一个笔记只能挂一张页图，拼长了平板整页缩小，反而糊。
    #     REPLY_MERGE=1 / --merge 时才额外拼一张全文长图（排查、存档用）。
    base = os.path.splitext(png)[0]
    out_pages = []
    first_h = 0
    merge_ok = MERGE and 1 < page_count <= 6
    merged = (Image.new("RGB", (PAGE_W, PAGE_H * page_count), BG_TOP)
              if merge_ok else None)
    for idx, blks in enumerate(pages, 1):
        img, page_h = draw_page(blks, idx, page_count)
        if idx == 1:
            first_h = page_h
        if merged is not None:
            merged.paste(img, (0, (idx - 1) * PAGE_H))
        p_png = png if idx == 1 else "%s-%d.png" % (base, idx)
        p_jpg = jpg if idx == 1 else "%s-%d.jpg" % (base, idx)
        for path in (p_png, p_jpg):
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            if path.lower().endswith((".jpg", ".jpeg")):
                img.save(path, "JPEG", quality=95, optimize=True, subsampling=0)
            else:
                img.save(path, "PNG")
        out_pages.append({"index": idx, "png": p_png, "jpg": p_jpg})
        del img

    merged_info = None
    if merged is not None:
        # 页与页之间画一道极淡的分隔带，长图里能看出"翻页"的位置（像 PDF）
        md = ImageDraw.Draw(merged)
        for k in range(1, page_count):
            y = k * PAGE_H
            md.line([(TEXT_X, y), (PAGE_W - TEXT_X, y)],
                    fill=(214, 220, 232), width=3)
        mp, mj = base + "-全文.png", base + "-全文.jpg"
        merged.save(mp, "PNG")
        merged.save(mj, "JPEG", quality=95, optimize=True, subsampling=0)
        merged_info = {"png": mp, "jpg": mj, "pages": page_count,
                       "width": PAGE_W, "height": PAGE_H * page_count}
        merged.close()

    # ⚠️ 结果 JSON 里含中文路径（_out\发送-*.png）。
    #    ensure_ascii=True 把它变成纯 ASCII 的 \uXXXX，无论子进程 stdout 是 GBK
    #    还是 UTF-8 都不会毁掉路径；父进程 json.loads 后自动还原成正确 Unicode。
    #    2026-11-27 实测：原来 ensure_ascii=False + GBK 管道 → 路径全变 U+FFFD，
    #    upload_note_pages 打开乱码路径直接 FileNotFoundError，回执卡死。
    print(json.dumps({"size": chosen, "height": first_h, "room": avail_c,
                      "paragraphs": sum(1 for r in paras if r is not None),
                      "pageCount": page_count, "pages": out_pages,
                      "merged": merged_info,
                      "png": png, "jpg": jpg}, ensure_ascii=True))


# ------------------------------------------------------------------ 上传

def _decode_out(raw):
    """子进程输出解码：依次试 utf-8 / mbcs / gbk，取第一个没有替换符的。"""
    for enc in ("utf-8", "mbcs", "gbk"):
        try:
            cand = (raw or b"").decode(enc)
        except Exception:
            continue
        if "\ufffd" not in cand:
            return cand
    return (raw or b"").decode("utf-8", "replace")


def note_title(raw):
    match = re.match(r"\A\ufeff?\s*#\s+([^\r\n]+)", raw)
    if not match:
        return None
    return re.sub(r"\s+#+\s*$", "", match.group(1)).strip()


def do_render(title, content, png, jpg, *, image_dir=None, merge=False, model_label=None, answer_model=None):
    request = {"title": title, "png": png, "jpg": jpg, "merge": merge}
    if isinstance(content, str):
        request.update(raw=content, image_dir=image_dir, answer_model=answer_model)
    else:
        request["lines"] = content
    payload = json.dumps(request, ensure_ascii=True)
    if not os.path.exists(PY_WITH_PIL):
        raise RuntimeError("找不到带 Pillow 的解释器：" + PY_WITH_PIL)
    cmd = [PY_WITH_PIL, "-B", os.path.abspath(__file__), "--render-only"]
    # ⚠️ Windows 管道默认 cp936(GBK)；强制 UTF-8，避免中文目录/标题在回传时被毁掉。
    env = dict(os.environ)
    env["PYTHONPATH"] = ""
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if model_label:
        env["REPLY_MODEL_LABEL"] = model_label
    r = subprocess.run(cmd,
                       input=payload.encode("utf-8"),
                       capture_output=True, timeout=900, env=env,
                       # 不弹控制台：这个孙进程若开窗，会闪一下甚至被同轮截图拍进去
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        raise RuntimeError("渲染失败：\n" + _decode_out(r.stderr)[-800:])
    return json.loads(_decode_out(r.stdout))


def _recycle_pages(pages, keep):
    """上传成功后把分页留下的单页图也清掉（只动工作区 `_out/` 里的，别碰别处）。"""
    if keep or not pages:
        return
    try:
        import zy_upload
        paths = [p for pg in pages for p in (pg.get("png"), pg.get("jpg"))
                 if p and os.path.exists(p) and zy_upload._is_in_out_dir(p)]
        if paths:
            zy_upload.recycle_paths(paths)
    except Exception:
        pass


def send_block(text, title=None, name=None, parent=ROOT_FOLDER, keep=False,
               merge=False, split=False, *, client=None, delivery_id=None, model_label=None,
               appendix=None, subject_test=False, answer_model=None):
    """把一段文字渲染成图片笔记并上传。供监听器**直接调用**（不起命令行）。

    内容超过一页会自动续页，**默认一篇笔记里放多页**（每页 pageIndex 递增）：
    每页都是 1920×1080 横版标准页，既不会像长图那样被平板整页缩糊，也不用拆成好几本。
    split=True 才一页一条笔记；merge=True 才拼长图（两个都是回退选项）。
    返回上传结果 dict（含 pageCount / pages）。
    """
    t = (title or note_title(text) or "电脑发来的笔记").strip()
    if appendix and (merge or split):
        raise ValueError('截图附页须与正文一起分页上传')
    if subject_test and (not name or not name.startswith('【测试】') or parent == ROOT_FOLDER):
        raise ValueError('学科测试需要指定测试标题与学科目录')
    stamp = datetime.datetime.now().strftime("%m%d-%H%M%S")
    os.makedirs(OUT_DIR, exist_ok=True)
    base = os.path.join(OUT_DIR, "发送-" + stamp + "-" + uuid.uuid4().hex)
    png, jpg = base + ".png", base + ".jpg"
    from codex_common import timed_phase
    timed = bool(delivery_id)
    with timed_phase(delivery_id, '回执渲染') if timed else nullcontext():
        info = do_render(t, text, png, jpg, merge=merge, model_label=model_label, answer_model=answer_model)
    with timed_phase(delivery_id, '回执上传') if timed else nullcontext():
        return _upload_block(info, png, jpg, name or t, parent, client, keep, split, appendix,
                             subject_test, delivery_id)


def _upload_block(info, png, jpg, name, parent, client, keep, split, appendix, subject_test, delivery_id):

    import zy_client
    import zy_upload
    cli = client if client is not None else zy_client.build_client()
    nm = strip_marks(name)
    # ⚠️ 发到非根目录（通常是「控制」文件夹）的笔记，必须带【电脑】前缀，
    #    否则巡检会把我们自己发的说明书/测试页当成新题再回答一遍。
    #    分页时每页都带图，一次能被当成十几条识图请求（2026-11-26 踩到）。
    typed_reply = (delivery_id or '').startswith(('subject-', 'review-')) and re.match(
        r'^【(?:习题|试卷|作文|知识笔记|复习资料|错题·[^】]+|重做)】', nm)
    if parent and str(parent) != ROOT_FOLDER and not nm.startswith("【电脑】") and not subject_test and not typed_reply:
        nm = "【电脑】" + nm

    merged = info.get("merged")
    if merged:
        res = zy_upload.upload_note_page(
            cli, merged["png"], nm, parent_id=parent,
            progress=lambda *a: None, body_image_path=merged["jpg"],
            keep_source=keep, delivery_id=delivery_id)
        res["pageCount"] = merged["pages"]
        _recycle_pages(info.get("pages"), keep)
        return res

    pages = info.get("pages") or [{"index": 1, "png": png, "jpg": jpg}]
    if appendix:
        try:
            additions = appendix if isinstance(appendix, list) else [appendix]
            return zy_upload.upload_note_pages(
                cli, [(pg['png'], pg['jpg']) for pg in pages] + [(str(page), None) for page in additions], nm,
                parent_id=parent, progress=lambda *args: None, keep_source=True, delivery_id=delivery_id)
        finally:
            _recycle_pages(pages, keep)
    if len(pages) > 1 and not split:
        # 一篇多页：每页一个 pageIndex，App 里左右/上下翻页
        res = zy_upload.upload_note_pages(
            cli, [(pg["png"], pg["jpg"]) for pg in pages], nm,
            parent_id=parent, progress=lambda *a: None, keep_source=keep, delivery_id=delivery_id)
        _recycle_pages(info.get("pages"), keep)
        return res

    results = []
    for pg in pages:
        one = nm if len(pages) == 1 else "%s（%d/%d）" % (nm, pg["index"], len(pages))
        r = zy_upload.upload_note_page(
            cli, pg["png"], one, parent_id=parent,
            progress=lambda *a: None, body_image_path=pg["jpg"],
            keep_source=keep, delivery_id=(f'{delivery_id}:{pg["index"]}' if delivery_id and len(pages) > 1 else delivery_id))
        r["pageCount"] = 1
        results.append(r)
    _recycle_pages(info.get("pages"), keep)
    if len(results) == 1:
        return results[0]
    out = dict(results[0])
    out["pageCount"] = len(results)
    out["pages"] = results
    return out


def main():
    ap = argparse.ArgumentParser(description="把一段文字排版后发成云笔记（发到平板）")
    ap.add_argument("--render-only", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--delivery-id", help=argparse.SUPPRESS)
    ap.add_argument("--text-file", help="正文文件（UTF-8）；不传则读 stdin")
    ap.add_argument("--title", help="标题（也可在正文首行写 `# 标题`）")
    ap.add_argument("--parent", default=ROOT_FOLDER,
                    help="父文件夹 fileId，默认根目录 0")
    ap.add_argument("--name", help="笔记名（默认=标题）")
    ap.add_argument("--dry-run", action="store_true", help="只渲染，不上传（图留在 _out）")
    ap.add_argument("--out", help="配合 --dry-run：渲染到指定路径（不含扩展名）")
    ap.add_argument("--keep", action="store_true", help="上传后不回收本地渲染图")
    ap.add_argument("--image-dir", help="明确授权读取 Markdown 相对图片路径的目录；不读取远程图片")
    ap.add_argument("--body-image", metavar="PATH",
                    help="额外的页内图片；"
                         "不传就用文字页面缩略图")
    ap.add_argument("--split", action="store_true",
                    help="多页时一页一条笔记（默认：多页放进同一篇笔记）")
    ap.add_argument("--merge", action="store_true",
                    help="多页时拼成一条长图（旧行为，平板会整页缩放，不推荐）")
    args = ap.parse_args()

    if args.render_only:
        render_only()
        return

    if args.text_file:
        with open(args.text_file, "r", encoding="utf-8") as f:
            raw = f.read()
    else:
        raw = sys.stdin.buffer.read().decode("utf-8")

    if not raw.strip():
        print("[出错] 正文是空的")
        sys.exit(1)

    title = (args.title or note_title(raw) or "电脑发来的笔记").strip()

    stamp = datetime.datetime.now().strftime("%m%d-%H%M%S")
    if args.dry_run:
        os.makedirs(OUT_DIR, exist_ok=True)
        base = args.out or os.path.join(OUT_DIR, "预览-" + stamp)
    else:
        os.makedirs(OUT_DIR, exist_ok=True)
        base = os.path.join(OUT_DIR, "发送-" + stamp)
    png, jpg = base + ".png", base + ".jpg"

    image_dir = args.image_dir
    if not image_dir and args.dry_run and args.text_file:
        image_dir = os.path.dirname(os.path.abspath(args.text_file))
    info = do_render(title, raw, png, jpg, image_dir=image_dir, merge=args.merge)
    pages = info.get("pages") or [{"index": 1, "png": png, "jpg": jpg}]
    print("渲染完成：字号 %d，共 %d 页，首页正文高 %d / 可用 %d，共 %d 段"
          % (info["size"], len(pages), info["height"], info["room"],
             info["paragraphs"]))

    if args.dry_run:
        print("（dry-run，没有上传）")
        for pg in pages:
            print("  第 %d 页  %s" % (pg["index"], pg["png"]))
        mg = info.get("merged")
        if mg:
            print("  合成全文 %s（%d×%d，共 %d 页）"
                  % (mg["png"], mg["width"], mg["height"], mg["pages"]))
        return

    import zy_client
    import zy_upload

    name = strip_marks(args.name or title)
    # 往根目录发时补上回执前缀，避免被问答监听器再次当成新题。
    if args.parent == ROOT_FOLDER and not name.startswith("【电脑】"):
        name = "【电脑】Codex回复-%s-%s" % (name, datetime.datetime.now().strftime("%m%d-%H%M"))
    cli = zy_client.build_client()
    # 页内图：调用方提供时优先使用，没有就退回文字缩略图。
    # 有附图时只挂在最后一页。
    body_img = args.body_image
    if body_img and not os.path.exists(body_img):
        print("[警告] --body-image 指的文件不存在，改成文字缩略图：%s" % body_img)
        body_img = None
    merged = info.get("merged") if args.merge else None
    if merged:
        # --merge：多页合成一个笔记（正文图就是那张长图）
        if body_img:
            print("[提示] 本次分了 %d 页，合成一条笔记发送；"
                  "额外截图放不进长图，已忽略。" % merged["pages"])
        res = zy_upload.upload_note_page(
            cli, merged["png"], name, parent_id=args.parent,
            progress=lambda *a: None, body_image_path=merged["jpg"],
            keep_source=args.keep, delivery_id=args.delivery_id)
        print("已上传：%s（共 %d 页合成一条）\n%s"
              % (name, merged["pages"], json.dumps(res, ensure_ascii=False, indent=2)))
        if res.get("recycledLocal"):
            print("本地渲染图已移入回收站。")
        _recycle_pages(pages, args.keep)
        return

    if len(pages) > 1 and not args.split:
        # 默认：一篇笔记里放多页（pageIndex 0、1、2…），每页仍是标准 1920×1080 横版。
        # 附图挂最后一页。
        use = [(pg["png"], body_img if (body_img and pg["index"] == len(pages))
                else pg["jpg"]) for pg in pages]
        res = zy_upload.upload_note_pages(
            cli, use, name, parent_id=args.parent,
            progress=lambda *a: None, keep_source=args.keep, delivery_id=args.delivery_id)
        print("已上传：%s（%d 页合一）\n%s"
              % (name, len(pages), json.dumps(
                  {k: v for k, v in res.items() if k != "pages"},
                  ensure_ascii=False, indent=2)))
        _recycle_pages(pages, args.keep)
        return

    if len(pages) > 1:
        # --split：一页一条笔记（回退用），命名带（1/3）
        for pg in pages:
            one = "%s（%d/%d）" % (name, pg["index"], len(pages))
            use_body = (body_img if (body_img and pg["index"] == len(pages))
                        else pg["jpg"])
            res = zy_upload.upload_note_page(
                cli, pg["png"], one, parent_id=args.parent,
                progress=lambda *a: None, body_image_path=use_body,
                keep_source=args.keep, delivery_id=(f'{args.delivery_id}:{pg["index"]}' if args.delivery_id else None))
            print("已上传：%s\n%s"
                  % (one, json.dumps(res, ensure_ascii=False, indent=2)))
        return

    res = zy_upload.upload_note_page(
        cli, png, name, parent_id=args.parent,
        progress=lambda *a: None, body_image_path=body_img or jpg,
        keep_source=args.keep, delivery_id=args.delivery_id)
    print("已上传：%s\n%s" % (name, json.dumps(res, ensure_ascii=False, indent=2)))
    if res.get("recycledLocal"):
        print("本地渲染图已移入回收站。")
    _recycle_pages(pages, args.keep)


if __name__ == "__main__":
    main()
