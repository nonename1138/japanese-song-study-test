"""Create original offline RGBA lesson-panel frames (requires Pillow).

Use render_cards from render_video; no media I/O, decoder, font downloads,
external assets, or timing modifications belong here.
"""
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import unicodedata

from PIL import Image, ImageDraw, ImageFont
from build_lesson import unbroken_field


ROWS = (("假名", "kana", "ja"),
        ("单词", "surface", "ja"), ("语法", "grammar", "zh"),
        ("词义", "meaning", "zh"))
DARK = "#122c2a"
WHITE = "#fffcf4"
INK = "#142e2a"
MUTED = "#4e6055"
BORDER = "#d1d8cb"
ACTIVE = "#257650"
TINT = "#ebf2e3"
COLORS = {
    "noun": "#226237", "particle": "#9d2e22", "verb": "#005c71",
    "grammar": "#67428e", "adjective": "#784b0b", "adverb": "#913864",
}
ALIASES = {
    "名词":"noun", "名詞":"noun", "动词":"verb", "動詞":"verb",
    "助词":"particle", "助詞":"particle", "形容词":"adjective",
    "形容詞":"adjective", "副词":"adverb", "副詞":"adverb", "aux":"grammar",
    "auxiliary":"grammar", "construction":"grammar", "语法":"grammar",
    "助动词":"grammar", "助動詞":"grammar", "adj":"adjective", "adv":"adverb",
}


class CardError(ValueError):
    """Lesson contains material that cannot be rendered safely/readably."""


@lru_cache(maxsize=2)
def font_path(lang):
    env = "SONG_JAPANESE_" + lang.upper() + "_FONT"
    override = os.environ.get(env)
    panel_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if lang == "ja":
        candidates = [panel_fonts / n for n in (
            "YuGothM.ttc", "meiryo.ttc", "NotoSansJP-VF.ttf", "msgothic.ttc")]
        candidates += [
            "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
            "/System/Library/Fonts/ヒラギノ角ゴシック W4.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJKjp-Regular.otf",
        ]
    else:
        candidates = [panel_fonts / n for n in (
            "msyh.ttc", "NotoSansSC-VF.ttf", "Noto Sans SC (TrueType).otf", "simhei.ttf")]
        candidates += [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        ]
    if override:
        candidates = [override]
    for raw in candidates:
        p = Path(raw)
        if not p.is_file():
            continue
        # Noto CJK's official pan-CJK TTC order is JP, KR, SC, TC, HK.
        # Other TTCs use their provider's default face.
        index = 2 if lang == "zh" and p.name == "NotoSansCJK-Regular.ttc" else 0
        try:
            f = ImageFont.truetype(str(p), 26, index=index)
            required = "汉语语法单词义" if lang == "zh" else "が靴窓あカ"
            missing = _mask_key(f, "\U0010ffff")
            if all(_mask_key(f, ch) != missing for ch in required):
                return str(p), index
        except (OSError, ValueError):
            continue
    raise CardError(f"找不到可显示{'中文' if lang=='zh' else '日文'}的字体。请安装 Noto Sans CJK 或设置 {env} 为本地字体文件。")


def _mask_key(font, ch):
    m = font.getmask(ch, mode="L")
    return m.size, bytes(m)


@lru_cache(maxsize=96)
def font(lang, size):
    p, i = font_path(lang)
    return ImageFont.truetype(p, max(9, size), index=i)


@lru_cache(maxsize=8192)
def _width(s, lang, px):
    return font(lang, px).getlength(s)


def _chunks(word):
    last = ""
    for ch in word:
        n = ord(ch)
        if last and (unicodedata.combining(ch) or 0xFE00 <= n <= 0xFE0F
                     or 0xE0100 <= n <= 0xE01EF or ch == "\u200d" or last[-1] == "\u200d"):
            last += ch
        else:
            if last:
                yield last
            last = ch
    if last:
        yield last


def wrap(text, lang, px, avail):
    """Wrap using measured font advances; keep CJK/Latin text without ellipsis."""
    if avail < 1:
        raise CardError("表格可用宽度不足")
    res = []
    for paragraph in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = ""
        for w in re.findall(r"[A-Za-z0-9_+'’.-]+|[^\S\n]+|.", paragraph):
            if _width(w, lang, px) > avail and not w.isspace():
                words = _chunks(w)
            else:
                words = [w]
            for chunk in words:
                if _width(line + chunk, lang, px) > avail:
                    if line.strip():
                        res.append(line.rstrip())
                    if _width(chunk, lang, px) > avail and not chunk.isspace():
                        raise CardError("单字宽度超过列宽")
                    line = chunk.lstrip()
                else:
                    line += chunk if line else chunk.lstrip()
        res.append(line.rstrip())
    return res


def _pos(t):
    kind = str(t.get("kind", "")).lower()
    kind = ALIASES.get(kind, kind)
    if kind in COLORS:
        return kind
    g = str(t.get("grammar", ""))
    cues = {
        "noun": ("名词", "名詞"), "particle": ("助词", "助詞", "格助", "係助", "接续助"),
        "verb": ("动词", "動詞", "动1", "动2", "动3", "五段", "一段", "サ変", "カ変"),
        "adjective": ("形容词", "形容詞"), "adverb": ("副词", "副詞"),
        "grammar": ("语法", "助动", "助動", "句型", "表达", "惯用"),
    }
    return next((k for k, prefixes in cues.items() if g.startswith(prefixes)), "")


def _split_width(weights, avail, floor):
    left = avail - floor * len(weights)
    if left < 0:
        raise CardError("分词过多，每个学习单元需要更宽的列")
    total = sum(weights)
    shares = [floor + int(left * v / total) for v in weights]
    for j in range(avail - sum(shares)):
        shares[j % len(shares)] += 1
    return shares


def _assign(tokens, groups):
    if groups < 2:
        return [tokens]
    # Prefer balanced counts for reading order, and don't cut a token in half.
    return [tokens[j * len(tokens)//groups:(j+1) * len(tokens)//groups] for j in range(groups)]


@lru_cache(maxsize=8192)
def _unbroken_span(s, lang, px):
    """Full run at the same center anchor used to draw, including glyph overhang."""
    if not unbroken_field(s):
        raise CardError("假名和单词各自须在同一行；请移除词内换行，保留完整词形。")
    f = font(lang, px)
    left, _, right, _ = f.getbbox(s, anchor="mm")
    return math.ceil(max(f.getlength(s), -2*left, 2*right))


def _word_floors(group, sizes, pad):
    # A wrapping annotation still needs room for its widest indivisible glyph cluster.
    return [2*pad + max(
        _unbroken_span(token["kana"], "ja", sizes[0]),
        _unbroken_span(token["surface"], "ja", sizes[1]),
        math.ceil(max((_width(ch, "zh", px) for key,px in zip(("grammar","meaning"), sizes[2:4])
                       for part in token[key].splitlines() for ch in _chunks(part)), default=0)))
        for token in group]


class _NoColumnBudget(CardError):
    pass


def _protect_words(preferred, hard, avail):
    # First reserve every atomic cell. Only the pixels above these physical
    # bounds may be borrowed; exact budgets forbid clipping into neighbours.
    if sum(hard) > avail:
        raise _NoColumnBudget("单词或假名单行宽度之和超过表格区域。")
    if all(w>=m for w,m in zip(preferred,hard)):
        return preferred
    weights = [max(0,w-m) for w,m in zip(preferred,hard)]
    remaining = avail - sum(hard)
    if not remaining:
        return list(hard)
    shares = _split_width(weights, remaining, 0)
    return [m+x for m,x in zip(hard,shares)]


def _fitted_column_widths(group, avail, sizes, em, pad):
    """Budget pixels for the actual per-word stack, not word count or an empty last cell."""
    # Each column must fit at least one Japanese glyph and its two gutters.
    # A very long grammar explanation can wrap; don't let it swallow the table.
    floor = em * 3 + 2 * pad
    needs = [max(floor, math.ceil(min(em * 13, max(
        _width(part, lang, size) for (_, key, lang), size in zip(ROWS, sizes)
        for part in token[key].split("\n")
    ))) + 2*pad) for token in group]
    hard = _word_floors(group, sizes, pad)
    if sum(hard) > avail:
        raise _NoColumnBudget("单词或假名单行宽度之和超过表格区域。")
    if sum(needs) > avail:
        preferred = _split_width([max(1, n-floor) for n in needs], avail,
                                 min(floor,avail//len(group)))
        return _protect_words(preferred, hard, avail)
    # Compact particles don't inherit the width of a lengthy note. Spread spare
    # room gently over all live columns; no blank columns or trailing filler.
    slack = avail - sum(needs)
    preferred = [n + extra for n, extra in zip(needs, _split_width(
            [math.sqrt(n) for n in needs], slack, 0))]
    return _protect_words(preferred, hard, avail)


def _layout(l, w, maxh, default_em, min_em, *, fixed=False):
    tokens = l["tokens"]
    # Dense card may reduce vertical gutters before requiring a larger pane.
    # The real text line height and minimum readable font stay unchanged.
    attempts = [(em, compact) for em in range(default_em, min_em - 1, -1)
                for compact in (False, True)]
    for em, compact in attempts:
        sizes = (em, em, round(em * 1.13), max(round(em * .92), 12), em)
        pad = max(round(em * .42), 6)
        ypad = 1 if compact else max(round(em * .10), 2)
        labelw = max(round(em * 3.55), 54)
        head_size = round(em * 1.06)
        text_head = wrap(l["text"], "ja", head_size, w - 2 * pad - round(em*4.6))
        trans = wrap(l["translation"], "zh", sizes[-1], w - labelw - 2 * pad)
        reason = str(l.get("note", "")).strip()
        note = wrap(reason, "zh", sizes[3], w - 2*pad) if reason else []
        lh = lambda p: math.ceil(p * 1.26)
        headh = lh(head_size) * len(text_head) + 2 * ypad + 3
        transh = lh(sizes[-1]) * len(trans) + 2 * ypad + 1
        noteh = lh(sizes[3]) * len(note) + 2 * ypad if note else 0
        for groups in range(1, min(max(1, len(tokens)), 4)+1):
            blocks = []
            height = headh + transh + noteh + 2
            for group in _assign(tokens, groups):
                mincol = em * 3 + 2*pad
                hard = _word_floors(group, sizes, pad)
                if sum(hard) > w-labelw:
                    height = maxh+1
                    break
                if fixed:
                    widths = _fitted_column_widths(group, w-labelw, sizes, em, pad)
                else:
                    # Preserve v1.6.6's natural-measurement signal for the
                    # whole-song single/dual decision, before locking widths.
                    natural = []
                    for t in group:
                        lens = [max(_width(part, lang, px) for part in t[key].split("\n"))
                                for (_lab, key, lang), px in zip(ROWS, sizes)]
                        natural.append(max(em, min(em * 13, max(lens)) - em*2))
                    preferred = _split_width(natural, w-labelw, min(mincol,(w-labelw)//len(group)))
                    widths = _protect_words(preferred, hard, w-labelw)
                contents, heights = [], []
                for (_lab, key, lang), px in zip(ROWS, sizes):
                    # Do not use a generic wrapper for a word, not even as a fallback.
                    cell = ([[t[key]] for t in group] if key in ("surface","kana") else
                            [wrap(t[key], lang, px, cw - 2*pad) for t, cw in zip(group, widths)])
                    rowh = max(len(s) for s in cell) * lh(px) + 2*ypad + 1
                    contents.append(cell)
                    heights.append(rowh)
                height += sum(heights)
                blocks.append((group, widths, contents, heights))
            if height <= maxh:
                return (em, sizes, pad, labelw, head_size, text_head, trans, note,
                        headh, transh, noteh, blocks, height)
    raise CardError("这句在当前视频尺寸中放不下，未省略任何文案。可按原音切成更短的句段、精简释义或增大字幕区。")


def _lock_layout(line, locked, geometry, natural_width, measured):
    """Prefer annotation-weighted cells, without losing a proven readable fit."""
    slot, base = geometry[3], geometry[5]
    # An equal or wider outer box must not make a previously readable card
    # smaller or impossible. Wrapping makes a new per-column split nonmonotone.
    for weighted in (True, False):
        try:
            return _layout(line, locked, slot, base, measured[0], fixed=weighted)
        except CardError:
            pass
    # Proof of fit: every old column grows by a nonnegative amount; preserve
    # its validated wraps and heights. Text still centers in the enlarged cells.
    slack = locked - natural_width
    assert slack >= 0
    blocks = []
    for group, widths, data, heights in measured[-2]:
        extra = _split_width([math.sqrt(w) for w in widths], slack, 0)
        blocks.append((group, [w+a for w,a in zip(widths,extra)], data, heights))
    return measured[:-2] + (blocks, measured[-1])


def _text(draw, bounds, text, lang, size, fill, *, center=True, pad=0):
    x, y, w, h = bounds
    if not text:
        return
    lh = math.ceil(size * 1.26)
    yy = y + (h - lh * len(text))/2
    f = font(lang, size)
    for line in text:
        draw.text((x + (w/2 if center else pad), yy + lh/2), line,
                  font=f, fill=fill, anchor="mm" if center else "lm")
        yy += lh


def _card_xy(width, geometry, slot_no, pane, used, arrangement, transparent=True):
    """Place the measured card, without centering short cards inside a side rail."""
    margin, panel_y, lane, slot, gap = geometry[:5]
    slack_x, slack_y = max(0, lane - pane), max(0, slot - used)
    if arrangement == "side-by-side":
        return margin + slot_no * (lane + gap) + slack_x // 2, panel_y + slack_y // 2
    base_y = panel_y + slot_no * (slot + gap)
    if not transparent:
        return margin + slack_x // 2, base_y + slack_y // 2
    # Compare outer clearances, not the card width; every card on this rail
    # shares its left edge (or its right edge on a right-anchored rail).
    clearance_delta = (width - margin - lane) - margin
    tol = max(2, round(width * .02))
    x = margin + (0 if clearance_delta > tol else slack_x if clearance_delta < -tol else slack_x // 2)
    # The two tables meet at a fixed gutter. A short upper table can contract
    # upward from the gutter; its lower companion never changes coordinates.
    y = base_y + (slack_y if arrangement == "single" or slot_no == 0 else 0)
    return x, y


def _panel(width, height, path, title, view, slots, layout, geometry, *, transparent=False, card_widths=None,
           arrangement="stacked"):
    bg = Image.new("RGBA", (width, height), (0, 0, 0, 0) if transparent else DARK)
    d = ImageDraw.Draw(bg)
    margin, panel_y, pane_width, slot, gap = geometry
    # Design original: no external images/logo. Tiny accents only; support stack.
    if not transparent and panel_y > 4:
        badge = "听歌学日语"
        sz = max(12, min(25, width//75))
        d.text((margin, panel_y*.48), badge, font=font("zh", sz), fill="#d3e9b8", anchor="lm")
        xx = margin+int(_width(badge,"zh",sz))+round(sz*.9)
        if title and (width-margin-xx)>round(sz*5):
            title_line=wrap(title, "zh", sz, width-margin-xx)
            # Long title is metadata already present outside video and is suppressed,
            # not clipped or substituted; all lyric/grammar data always rendered.
            if len(title_line)==1:
                d.text((xx,panel_y*.48),title_line[0],font=font("zh",sz),fill="#eeefdc",anchor="lm")
    for slot_no, j in enumerate(slots):
        if j is None:
            continue
        l, L = layout[j]
        em, sizes, pad, labelw, hs, head, trans, note, hh, th, nh, blocks, used = L
        pane = pane_width if not card_widths else min(
            pane_width, max(1, int(card_widths[j] or pane_width)))
        x, y = _card_xy(width, geometry, slot_no, pane, used, arrangement, transparent)
        # In the rolling layout only the upper/current table is active.
        is_current = view == j
        d.rounded_rectangle((x,y,x+pane-1,y+used-1), radius=max(5,pad*.75),
                            fill=WHITE, outline=ACTIVE if is_current else "#657971",
                            width=max(1, round(em*.10)))
        badge = f"{j+1:02d}"
        header = TINT if is_current else ("#d4d9d4" if arrangement == "stacked" else "#eeefe6")
        d.rectangle((x+2,y+2,x+pane-3,y+hh-1), fill=header)
        _text(d,(x,y,labelw,hh),[badge],"zh",hs,ACTIVE if is_current else MUTED)
        _text(d,(x+labelw,y,pane-labelw,hh),head,"ja",hs,INK,center=True)
        y += hh
        for cells, ws, data, heights in blocks:
            for r, (label,key,lang) in enumerate(ROWS):
                rh=heights[r]
                d.rectangle((x+2,y,x+labelw-1,y+rh-1),fill="#f1f1e6")
                d.line((x+2,y,x+pane-3,y), fill=BORDER)
                _text(d,(x,y,labelw,rh),[label],"zh",sizes[3],MUTED)
                pos=x+labelw
                for j2,(t,cw) in enumerate(zip(cells,ws)):
                    d.line((pos,y,pos,y+rh-1),fill=BORDER)
                    col=COLORS.get(_pos(t),INK) if key in {"surface","grammar"} else INK
                    _text(d,(pos,y,cw,rh),data[r][j2],lang,sizes[r],col)
                    pos+=cw
                y+=rh
        d.rectangle((x+2,y,x+labelw-1,y+th-1),fill="#eee5cf")
        d.rectangle((x+labelw,y,x+pane-3,y+th-1),fill="#faf2dc")
        d.line((x+2,y,x+pane-3,y),fill=BORDER)
        _text(d,(x,y,labelw,th),[badge],"zh",em,MUTED)
        _text(d,(x+labelw,y,pane-labelw,th),trans,"zh",em,INK,center=True)
        y+=th
        if note:
            _text(d,(x,y,pane,nh),note,"zh",sizes[3],MUTED,center=True)
    bg.save(path, format="PNG", compress_level=2)
    return path


def _geometry(width, height):
    if not isinstance(width,int) or not isinstance(height,int) or width < 640 or height < 300:
        raise CardError("视频词表区至少需 640×300 像素")
    margin = max(9, round(width*.017))
    pane = width - 2*margin
    panel_y = max(10, min(round(height*.077), round(width*.024)))
    gap = max(7, round(height*.03))
    h = (height-panel_y-gap-max(8,panel_y//3))//2
    base = min(round(width*.018), max(15, round(h/8.25)))
    floor = max(12, min(round(base*.64), 18))
    return margin, panel_y, pane, h, gap, base, floor


def _overlay_geometry(width, height, box, arrangement="stacked"):
    # An explicit box is a hard pixel boundary, not a positioning hint.
    if (not isinstance(box, (tuple, list)) or len(box) != 4
            or any(type(v) not in (int, float) or v < 0 or v > 1 or not math.isfinite(v) for v in box)):
        raise CardError("词表框需要 X,Y,宽,高 四个 0 到 1 的值（相对于输出画面）")
    x, y, w, h = box
    if w <= 0 or h <= 0 or x + w > 1 + 1e-9 or y + h > 1 + 1e-9:
        raise CardError("词表框超出输出画面")
    left, top = round(x * width), round(y * height)
    pane = round((x + w) * width) - left
    high = round((y + h) * height) - top
    horizontal = arrangement == "side-by-side"
    gap = max(6, round((width if horizontal else height) * .012))
    if horizontal:
        pane = (pane - gap)//2
    # A single table should use the whole safe area, not one half of a
    # two-table stack.  Otherwise a short lesson card is stranded in the
    # upper half and leaves an accidental dead band under it.
    if arrangement == "single":
        slot = high
    else:
        slot = high if horizontal else (high - gap)//2
    if pane < 160 or slot < (150 if horizontal else 90):
        raise CardError("词表框太小，无法在框内放置两张可读表格")
    base = min(max(12, round(width * .018)), max(12, round(slot / 8.25)), 32)
    floor = max(12, min(round(base * .64), 16 if horizontal else 18))
    return left, top, pane, slot, gap, base, floor


def _natural_panel_width(line, em):
    sizes = (em, em, round(em * 1.13), max(round(em * .92), 12), em)
    pad = max(round(em * .42), 6)
    label = max(round(em * 3.55), 54)

    def longest(value, lang, px):
        return max(_width(v, lang, px) for v in str(value).split("\n"))

    # Head, translation and each token column contribute separately: a
    # one-token card does not inherit the width of the neighboring table.
    cell_needs = (
        max(em * 3, _unbroken_span(t["kana"], "ja", sizes[0]),
            _unbroken_span(t["surface"], "ja", sizes[1]),
            min(em * 12, max(longest(t[key], lang, px)
            for (_, key, lang), px in zip(ROWS, sizes)))) + 2 * pad
        for t in line["tokens"]
    )
    return math.ceil(max(em * 9, label + sum(cell_needs),
                        longest(line["text"], "ja", round(em * 1.06)) + label + 2 * pad,
                        longest(line["translation"], "zh", em) + label + 2 * pad))


def _overlay_layout(line, geometry):
    _, _, pane, slot, _, base, floor = geometry
    initial = min(pane, _natural_panel_width(line, base))
    layout = None
    # Expand the table, not the frame footprint, if dense vocabulary needs
    # more width for legibility. Do not reflow it during the same line.
    for wanted in sorted({initial, (initial + pane)//2, pane}):
        try:
            layout = _layout(line, wanted, slot, base, floor)
            break
        except CardError:
            continue
    if layout is None:
        pad = max(round(floor * .42), 6)
        label = max(round(floor * 3.55), 54)
        need, idx, field = max((_unbroken_span(t[k], "ja", floor) + 2*pad, n, k)
                               for n,t in enumerate(line["tokens"],1) for k in ("kana","surface"))
        raise CardError(f"该句在当前安全区无法完整排下。第 {idx} 词的 {field} 在字号下限 "
                        f"{floor}px 需 {need}px（含边距），整行可分配 {pane-label}px；"
                        "请扩大教学安全区，或在词与词之间按语义拆卡；不要截字或在词内断行。")
    # If a shorter font was necessary for the measured height, re-measure
    # width at that exact size. Only accept if no further font reduction.
    actual_em = layout[0]
    compact = min(wanted, _natural_panel_width(line, actual_em))
    if wanted - compact >= actual_em:
        try:
            return compact, _layout(line, compact, slot, actual_em, actual_em)
        except CardError:
            pass
    return wanted, layout


_UNREVIEWED = {"low", "uncertain", "unverified", "pending", "低", "待核", "待核对", "低置信"}
_PLACEHOLDER = re.compile(
    r"(?:歌词无法识别|无法识别|无法辨认|辨识失败|识别不清|听辨待核|听写待核|待核对|待核|"
    r"未识别|听不清|unintelligible|inaudible|unrecognized)", re.I)
# These can be legitimate words inside a real description (e.g. 待补天);
# treat them as diagnostic placeholders only when they are the entire cell.
_EMPTY_LABEL = re.compile(r"(?:待补(?:充)?|待定|未填(?:写)?|暂无|TBD|TODO|TBC|N/A|UNKNOWN)", re.I)

_BRACKETED = re.compile("[" + re.escape("[【〔［(（") + "]([^" +
                        re.escape("]】〕］)）") + "]{1,64})[" + re.escape("]】〕］)）") + "]")


def teachable(line):
    """One eligibility rule for primary cards, companion cards and transitions."""
    if line.get("start") is None or line.get("end") is None:
        return False
    if str(line.get("confidence", "")).strip().lower() in _UNREVIEWED:
        return False
    # Omit legacy editorial placeholders; do not accidentally show them as
    # Japanese, even in a preview slot. Don't treat ordinary glosses such as
    # “听不清你的声音” as placeholders when surrounded by real words.
    for value in [line.get("text"), line.get("translation"),
                  *(tok.get(k) for tok in line.get("tokens", [])
                    for k in ("surface", "kana", "romaji", "grammar", "meaning"))]:
        value = str(value or "").strip()
        clean = value.strip(" []【】〈〉＜＞()（）…⋯。.!！?？")
        if _PLACEHOLDER.fullmatch(clean) or _EMPTY_LABEL.fullmatch(clean):
            return False
        if any(_PLACEHOLDER.search(part) or _EMPTY_LABEL.fullmatch(part.strip())
               for part in _BRACKETED.findall(value)):
            return False
    return not _PLACEHOLDER.search(str(line.get("note", "")))


@dataclass
class CardPlan:
    """Resolved and measured before any frame is drawn or encoded."""
    report: dict
    geometry: tuple
    layouts: list
    widths: list
    timed: list


def _song_pattern(measured, lines, geometry):
    """Use both strength AND spread of visible adjacent changes; no silent gaps."""
    edge_count = max(0, len(measured)-1)
    hits = [0, 0, 0, 0]
    counts = [0, 0, 0, 0]
    where, directions, sung_positions = [], [], []
    durations = [max(0, lines[m["line"]-1]["end"] - lines[m["line"]-1]["start"])
                 for m in measured]
    total = sum(durations) or 1
    sung = 0
    for i, (a, b) in enumerate(zip(measured, measured[1:])):
        sung += durations[i]
        q = min(3, int(4*(i+.5)/edge_count))
        counts[q] += 1
        aw, bw, ah, bh = a["width"], b["width"], a["height"], b["height"]
        em = max(a["em"], b["em"])
        dw, dh = abs(aw-bw), abs(ah-bh)
        wide = dw >= max(3*em, .12*geometry[2]) and max(aw,bw) >= 1.38*min(aw,bw)
        tall = dh >= max(1.25*em, .07*geometry[3]) and max(ah,bh) >= 1.35*min(ah,bh)
        if not (wide or tall):
            continue
        delta = bw-aw if wide and (not tall or dw/max(aw,bw) >= dh/max(ah,bh)) else bh-ah
        where.append(i)
        sung_positions.append(sung/total)
        hits[q] += 1
        directions.append(1 if delta > 0 else -1)
    def densest_window(span):
        left = peak = 0
        for right, index in enumerate(where):
            while index - where[left] >= span:
                left += 1
            peak = max(peak, right-left+1)
        return peak

    def middle_half_span(values):
        # Linear quartiles: isolated changes at either edge cannot create
        # apparent coverage of a song by themselves.
        if len(values) < 2:
            return 0.
        def at(q):
            loc = (len(values)-1)*q
            lo = int(loc)
            return values[lo]+(loc-lo)*(values[min(lo+1,len(values)-1)]-values[lo])
        return at(.75)-at(.25)

    marked = len(where)
    outside_quarter = marked-densest_window(max(1,math.ceil(edge_count/4)))
    outside_third = marked-densest_window(max(1,math.ceil(edge_count/3)))
    active = [h >= max(1, math.ceil(n*.25)) for h,n in zip(hits,counts)]
    reversals = sum(x!=y for x,y in zip(directions,directions[1:]))
    oscillating = (len(measured) >= 6 and marked >= 4 and directions.count(1) >= 2
                   and directions.count(-1) >= 2 and reversals >= 3)
    # Preserve the strong, end-to-end distributed pattern. It is sufficient
    # evidence, not a requirement that the intro and outro must alternate.
    full_span = bool(sung_positions and active[0] and active[-1] and sum(active) >= 3
                     and sung_positions[0] <= .30 and sung_positions[-1] >= .70
                     and outside_quarter >= max(2,math.ceil(marked*.45)))
    line_iqr = middle_half_span(where)/max(1,edge_count)
    sung_iqr = middle_half_span(sung_positions)
    # Each half of the marked sequence must itself include both expansion and
    # contraction. Split at the event median rather than at a fixed song time.
    # With an odd count, let the median event support either side equally.
    early = directions[:(marked+1)//2]
    late = directions[marked//2:]
    recurrent = (marked >= 6 and len(set(early)) == len(set(late)) == 2
                 and outside_third >= max(3,math.ceil(marked*.30))
                 and line_iqr >= .25 and sung_iqr >= .20)
    strong_global = oscillating and full_span and marked >= math.ceil(.35*edge_count)
    broad_recurrence = oscillating and recurrent and marked >= math.ceil(.25*edge_count)
    dual = strong_global or broad_recurrence
    evidence_type = ("end_to_end" if strong_global else
                     "broad_recurrence" if broad_recurrence else "none")
    metrics = {"eligibleCards":len(measured), "adjacentPairs":edge_count,
               "markedChanges":marked, "changeRate":round(marked/max(1,edge_count),3),
               "changesPerQuarter":hits, "pairsPerQuarter":counts,
               "sungSpanOfChanges":[round(sung_positions[0],3), round(sung_positions[-1],3)]
                                   if sung_positions else [],
               "outsideDensestQuarter":outside_quarter,"outsideDensestThird":outside_third,
               "middleHalfLineSpan":round(line_iqr,3),"middleHalfSungSpan":round(sung_iqr,3),
               "directionReversals":reversals,"distributionEvidence":evidence_type}
    reason = ("song_wide_alternation" if dual else
              "too_few_cards" if len(measured)<6 else
              "localized_changes" if where and not (full_span or recurrent) else "insufficient_alternation")
    return ("stacked" if dual else "single"), reason, metrics


def plan_cards(lesson, *, width, height, transparent=False, overlay_box=None, arrangement="auto",
               static_poster=False):
    """Measure the whole ordered performance at final dimensions, then freeze one mode."""
    plain = _geometry(width,height)
    if transparent and overlay_box is None:
        raise CardError("visualSafetyUnverified: transparent overlay requires an inspected overlay_box (X,Y,W,H)")
    if arrangement not in ("stacked","side-by-side","auto","single"):
        raise CardError("Unknown card arrangement")
    if not transparent and (overlay_box is not None or arrangement == "side-by-side"):
        raise CardError("An overlay box and side-by-side require a poster or an MV overlay")
    def geometry(mode):
        if transparent:
            return _overlay_geometry(width, height, overlay_box, mode)
        x,y,w,h,gap,base,floor = plain
        # A dedicated opaque lesson canvas has no face to protect. Keep its
        # typography large enough to read when short cards use natural widths.
        # Overlay and poster retain their separately measured baseline sizes.
        dedicated_em = min(46,max(base,round(width*.023)))
        return x,y,w,(2*h+gap if mode == "single" else h),gap,dedicated_em,floor

    lines = lesson["lines"]
    timed = [teachable(l) for l in lines]
    def measure(g):
        layouts, widths = [], []
        for i, (line, ok) in enumerate(zip(lines, timed)):
            if not ok:
                layouts.append(None)
                widths.append(None)
                continue
            try:
                w, item = _overlay_layout(line, g)
            except CardError as e:
                raise CardError(f"Card {i+1}: {e}") from e
            layouts.append((line,item))
            widths.append(w)
        return layouts, widths

    single = geometry("single")
    layouts, widths = measure(single)
    sizes = [{"line":i+1,"width":w,"height":layout[1][-1],"em":layout[1][0]}
             for i,(w,layout) in enumerate(zip(widths,layouts)) if layout]
    mode, reason, evidence = _song_pattern(sizes,lines,single)
    # When many cards saturate the same narrow rail, their equal display
    # widths no longer distinguish natural reading loads. Pre-layout the same
    # cells on the available canvas (same height/typography/line wrapping) as
    # an independent reference. A projected width never becomes a draw width.
    capped = sum(row["width"] >= single[2]-1 for row in sizes)
    need_reference = (mode == "single" and plain[2] > single[2] and
                      capped >= max(3, math.ceil(len(sizes)*.25)))
    measured_mode = "actual_rail"
    actual_marked = evidence["markedChanges"]
    ref_width = None
    reference_pattern = None
    if need_reference:
        ref_width = plain[2]
        ref = single[:2] + (ref_width,) + single[3:]
        ref_layouts, ref_widths = measure(ref)
        ref_sizes = [{"line":i+1,"width":w,"height":layout[1][-1],"em":layout[1][0]}
                     for i,(w,layout) in enumerate(zip(ref_widths,ref_layouts)) if layout]
        for physical, projected in zip(sizes, ref_sizes):
            physical["referenceWidth"] = projected["width"]
            physical["referenceHeight"] = projected["height"]
            physical["referenceEm"] = projected["em"]
        alt, why, alt_evidence = _song_pattern(ref_sizes,lines,ref)
        reference_pattern = alt_evidence
        if alt == "stacked":
            mode,reason,evidence = alt,why,alt_evidence
            measured_mode = "canvas_reference"
    evidence.update(measurementBasis=measured_mode, railCappedCards=capped,
                    referenceWidth=ref_width, actualRailMarkedChanges=actual_marked)
    # A static picture makes two stable reading slots useful even without
    # strong song-wide oscillation. It is a preference, not permission to
    # squeeze small text into two slots or mistake one chorus for the song.
    poster_decision = "not_applicable"
    pair_cache = None
    if static_poster and transparent and arrangement == "auto":
        poster_decision = "already_supported_by_song"
        if mode == "single":
            def concentrated(stats):
                n = stats["markedChanges"]
                return (n >= 4 and stats["directionReversals"] >= 2
                        and stats["outsideDensestThird"] <= int(.20*n)
                        and stats["middleHalfLineSpan"] < .25)
            if len(sizes) < 2:
                poster_decision = "no_companion"
            elif any(concentrated(st) for st in (evidence, reference_pattern) if st):
                poster_decision = "clearly_local_changes"
            else:
                try:
                    candidate = geometry("stacked")
                    pairs, pair_widths = measure(candidate)
                except CardError:
                    poster_decision = "pair_does_not_fit"
                else:
                    # Human-readable guard independent of the renderer's low
                    # emergency fitting minimum. It is scale-aware and does
                    # not penalize a single that was itself naturally compact.
                    comfortable = max(12,min(20,math.ceil(height*.018)))
                    paired_fonts = [pairs[r["line"]-1][1][0] for r in sizes]
                    evidence["posterPairMinEm"] = min(paired_fonts)
                    readable = all(em >= max(comfortable,math.ceil(.72*r["em"]))
                                   for em,r in zip(paired_fonts,sizes))
                    if readable:
                        mode, reason = "stacked", "poster_readable_pair"
                        poster_decision = "readable_pair"
                        pair_cache = (candidate,pairs,pair_widths)
                    else:
                        poster_decision = "keep_larger_single_text"
    evidence["posterPreference"] = poster_decision
    if arrangement != "auto":
        mode, reason = arrangement, "explicit_override"
    chosen = single
    if mode != "single":
        try:
            if pair_cache is None:
                chosen = geometry(mode)
                paired_layouts, paired_widths = measure(chosen)
            else:
                chosen,paired_layouts,paired_widths = pair_cache
        except CardError as exc:
            # Do not silently downgrade a truly alternating song to single,
            # or degrade the defining visual style during production.
            raise CardError(f"Whole-song {mode} preflight does not fit. Enlarge "
                            f"the readable overlay area, condense annotations, or split long cards and recheck the recording; do not switch modes merely to bypass a failed layout: {exc}") from exc
        layouts, widths = paired_layouts, paired_widths
    # Choose the mode using the unmodified, natural card measurements above.
    # Then lock the physical width to the largest split card in the FINAL rail.
    # Do not pass uniform widths to the long/short alternation detector.
    natural_widths = list(widths)
    locked = max((w for w in natural_widths if w is not None), default=0)
    widest_rows = [i+1 for i,w in enumerate(natural_widths) if w == locked]
    fixed_layouts = []
    for i, (line, ok) in enumerate(zip(lines, timed)):
        if not ok:
            fixed_layouts.append(None)
            continue
        geometry_layout = _lock_layout(line, locked, chosen, natural_widths[i], layouts[i][1])
        fixed_layouts.append((line,geometry_layout))
    layouts = fixed_layouts
    widths = [locked if ok else None for ok in timed]
    report = {"schemaVersion":1,"plannerVersion":"1.6.7-test.3","atomicTextRows":["kana","surface"],
              "widthPolicy":"widest-split-card-in-selected-mode","fixedTableWidth":locked,
              "selectedNaturalWidths":natural_widths,"widestCardNumbers":widest_rows,
              "finalCardFontPx":[layout[1][0] if layout else None for layout in layouts],"requestedMode":arrangement,
              "selectedMode":mode,"reason":reason,"metrics":evidence,"measurements":sizes,
              "canvas":[width,height],"cardBox":list(overlay_box) if overlay_box is not None else None,
              "fixedGeometry":list(chosen[:5]),"transparent":transparent}
    if mode == "stacked":
        timing_report = {}
        content_events = stacked_events(lines,timed,stats=timing_report)
        report["cardTiming"] = {"policy":"current-top-next-bottom-no-animation", **timing_report,
                                "contentStates":len(content_events), "presentationFrame":"first-at-or-after"}
    # Bind all measured & printed content, timings, geometry/options and actual
    # font identity; do not put lyrics or local paths in the shareable report.
    enc = lambda x: json.dumps(x,ensure_ascii=True,sort_keys=True,separators=(",",":")).encode()
    # Metric/name equality does not imply glyph equality (e.g. two modified TTCs).
    # Read each actual file once per plan, even when both locales share its collection.
    digests = {}
    fonts = []
    for lang in ("ja","zh"):
        path, index = font_path(lang)
        if path not in digests:
            hash_ = hashlib.sha256()
            with Path(path).open("rb") as src:
                for chunk in iter(lambda: src.read(1024*1024), b""):
                    hash_.update(chunk)
            digests[path] = hash_.hexdigest()
        fonts.append([lang, Path(path).name, index, font(lang,20).getname(), digests[path]])
    report["fontFiles"] = [{"language":lang, "collectionIndex":index, "sha256":digest}
                           for lang, _, index, _, digest in fonts]
    actual = [[w,layout[1]] for w,layout in zip(widths,layouts) if layout]
    report["planId"] = hashlib.sha256(enc([report,lesson,actual,fonts])).hexdigest()
    return CardPlan(report, chosen, layouts, widths, timed)


def stacked_events(lines, timed, clock=None, *, stats=None):
    """Plan instantaneous top-current / bottom-next changes at verified onsets."""
    from rolling_timing import rolling_events
    return rolling_events(lines, timed, clock, stats=stats, error=CardError)


class _TimedCardImages(list):
    """An explicitly timed image list; other modes retain their onset-indexed contract."""
    @property
    def times_ms(self):
        return [tick*1000/self.rate for tick in self.ticks]



def render_cards(lesson, folder, *, width, height, transparent=False, overlay_box=None,
                 arrangement="auto", prepared=None, static_poster=False, frame_clock=None):
    """Paint the exact preflight layout; never revisit the mode for a line or a shot."""
    plan = prepared if prepared is not None else plan_cards(
        lesson,width=width,height=height,transparent=transparent,overlay_box=overlay_box,
        arrangement=arrangement, static_poster=static_poster)
    frame_arr = plan.report["selectedMode"]
    timed = plan.timed
    folder = Path(folder)
    folder.mkdir(parents=True,exist_ok=True)
    if frame_arr == "stacked":
        events = stacked_events(lesson["lines"],timed,frame_clock)
        output = _TimedCardImages()
        output.ticks = [tick for tick,_ in events]
        output.rate = 1_000_000 if frame_clock is not None else 1000
        for n,(_,slots) in enumerate(events):
            output.append(_panel(width,height,folder/f"card-{n:05d}.png",lesson.get("title",""),
                                 slots[0],slots,plan.layouts,plan.geometry[:5],transparent=transparent,
                                 card_widths=plan.widths,arrangement=frame_arr))
        return output
    following = [None] * len(timed)
    nearest = [None,None]
    for i in reversed(range(len(timed))):
        following[i] = nearest[1 - i%2]
        if timed[i]:
            nearest[i%2] = i
    previous = [None,None]
    output = []
    for i,ok in enumerate(timed):
        slots=(None,None)
        if ok:
            side=i%2
            if frame_arr == "single":
                slots=(i,None)
            else:
                other=following[i] if following[i] == i+1 else previous[1-side]
                slots=(i,following[i] if other is None else other)
            previous[side]=i
        output.append(_panel(width,height,folder/f"card-{i:05d}.png",lesson.get("title",""),
                             i,slots,plan.layouts,plan.geometry[:5],transparent=transparent,
                             card_widths=plan.widths,arrangement=frame_arr))
    return output


def render_blank(folder, *, width, height):
    """Neutral frame for part of source where no material was confidently timed."""
    g=_geometry(width,height)
    folder=Path(folder)
    folder.mkdir(parents=True,exist_ok=True)
    return _panel(width,height,folder/"card-blank.png","",None,(None,None),[],g[:5])




