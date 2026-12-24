#!/usr/bin/env python3
"""Build an offline listening lesson from reviewed JSON (Python 3.9+, standard library)."""
import argparse
import json
import math
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import sys
import unicodedata

MARKER = "__LESSON_JSON__"
TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "player.html"
MEDIA_EXTENSIONS = set(".aac .aif .aiff .amr .avi .caf .flac .m4a .m4v .mka .mkv .mov .mp3 .mp4 .mpeg .mpg .oga .ogg .ogv .opus .ts .wav .weba .webm .wma .wmv .3gp .m2ts".split())
MAX_JSON_BYTES = 16 * 1024 * 1024


class LessonError(ValueError):
    pass


def unbroken_field(value):
    # splitlines includes CRLF, Unicode line/paragraph separators and NEL.
    return isinstance(value, str) and bool(value) and value.splitlines() == [value]


def words(obj, key, where, maximum=4096):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise LessonError(f"{where}.{key} 需要 1–{maximum} 个字符")
    if any(0xD800 <= ord(c) <= 0xDFFF or (ord(c) < 32 and c not in '\r\n\t') for c in value):
        raise LessonError(f"{where}.{key} 含无效文字字符")
    if key in ("kana", "surface") and not unbroken_field(value):
        raise LessonError(f"{where}.{key}: 假名和单词各自须为一行；请移除词内换行，不要删字或绕过校验。")
    return value.strip()


def media_basename(value):
    if not isinstance(value, str) or not value or len(value) > 200 or value != value.strip():
        raise LessonError("mediaPath 必须是媒体文件名，不能是网址或路径")
    if value[0] == "." or value[-1] in ". " or any(c in '<>:"/\\|?*#%' or ord(c) < 32 for c in value):
        raise LessonError("mediaPath 不允许外链、目录、转义码或特殊路径符号")
    name = PureWindowsPath(value)
    if name.name != value or name.suffix.lower() not in MEDIA_EXTENSIONS:
        raise LessonError("mediaPath 必须是支持的音频或视频文件名")
    if value.split(".", 1)[0].upper().rstrip() in ({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {p + n for p in ("COM", "LPT") for n in "0123456789¹²³"}):
        raise LessonError("mediaPath 不能使用系统保留名称")
    return value


def surface_key(s):
    # The word row must contain the sung surface form in the heard order.
    # Commas/spaces used to make a sentence or chunk readable do not count.
    return "".join(c for c in unicodedata.normalize("NFC", s)
                   if not (c.isspace() or unicodedata.category(c).startswith("P")))


def number(t):
    return isinstance(t, (int, float)) and not isinstance(t, bool) and 0 <= t <= 1e8 and math.isfinite(t)


def validate(raw):
    if not isinstance(raw, dict):
        raise LessonError("课程必须是一个 JSON 对象")
    out = {"title": words(raw, "title", "课程", 320)}
    if "mediaPath" in raw and raw["mediaPath"] not in ("", None):
        out["mediaPath"] = media_basename(raw["mediaPath"])
    lines = raw.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 8000:
        raise LessonError("lines 需要 1–8000 个句子")
    out["lines"] = []
    last_end = 0
    for n, line in enumerate(lines, 1):
        where = f"第 {n} 句"
        if not isinstance(line, dict):
            raise LessonError(f"{where} 不是对象")
        a, b = line.get("start"), line.get("end")
        if a is None and b is None:
            pass
        elif not number(a) or not number(b) or b <= a or a < last_end:
            raise LessonError(f"{where} 时间不正确：用不重叠的起止秒数，时间未核实则两项均填 null")
        else:
            last_end = b
        row = {"start": a, "end": b, "text": words(line, "text", where),
               "translation": words(line, "translation", where)}
        for k, maximum in (("note", 2048), ("confidence", 80), ("occurrenceId", 64)):
            if k in line and line[k] not in ("", None):
                row[k] = words(line, k, where, maximum)
        tok = line.get("tokens")
        if not isinstance(tok, list) or not 1 <= len(tok) <= 200:
            raise LessonError(f"{where}.tokens 需要 1–200 个语块；听不清时使用明确的待核占位，不要编词")
        row["tokens"] = []
        for j, t in enumerate(tok, 1):
            loc = f"{where}·第 {j} 块"
            if not isinstance(t, dict):
                raise LessonError(f"{loc} 不是语块对象")
            # Keep accepting and validating legacy romaji input for compatibility,
            # but do not carry it into the lesson data model: the teaching table
            # intentionally no longer renders a pronunciation row.
            words(t, "romaji", loc, 2048)
            unit = {k: words(t, k, loc, 2048) for k in ("kana", "surface", "grammar", "meaning")}
            if "kind" in t and t["kind"] not in ("", None):
                unit["kind"] = words(t, "kind", loc, 64)
            row["tokens"].append(unit)
        if surface_key(row["text"]) != surface_key("".join(t["surface"] for t in row["tokens"])):
            raise LessonError(f"{where} 原句和语块词面不一致：请按原句顺序切分，不要漏字或用词典形替换")
        out["lines"].append(row)
    return out


def _unique(pairs):
    obj = {}
    for key, val in pairs:
        if key in obj:
            raise LessonError("课程 JSON 含重复键")
        obj[key] = val
    return obj


def load_lesson(path):
    with Path(path).open("rb") as data:
        buf = data.read(MAX_JSON_BYTES + 1)
    if len(buf) > MAX_JSON_BYTES:
        raise LessonError("课程 JSON 超过 16 MiB")
    return validate(json.loads(buf.decode("utf-8-sig"), object_pairs_hook=_unique,
                               parse_constant=lambda _: (_ for _ in ()).throw(LessonError("数值必须是有限数字"))))


def render(template, lesson):
    if template.count(MARKER) != 1:
        raise LessonError("课程模板缺少唯一数据占位符")
    payload = json.dumps(lesson, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    payload = (payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
               .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))
    return template.replace(MARKER, payload)


def check_path(path):
    # Do not publish through a junction/symlink a caller could mistake for a new local folder.
    here = Path(os.path.abspath(path))
    for node in (here, *here.parents):
        try:
            s = node.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(s.st_mode) or getattr(s, "st_file_attributes", 0) & 0x400:
            raise LessonError("不支持链接或重解析点，请使用普通本地文件和目录")
    return here


def build(lesson_path, directory, media=None):
    lesson = load_lesson(check_path(lesson_path))
    dest = check_path(directory)
    if not dest.name or dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise LessonError("输出目录必须是新目录或空目录，为避免覆盖不会写入已有成果")
    src = None
    if media is not None:
        src = check_path(media)
        if not src.is_file() or src.stat().st_size == 0:
            raise LessonError("--media 需要一个非空的本地媒体文件")
        lesson["mediaPath"] = media_basename("media" + src.suffix.lower())
    html = render(TEMPLATE.read_text(encoding="utf-8-sig"), lesson)
    readable = json.dumps(lesson, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    # Each file is exclusively created. Roll back only files this invocation created.
    created = []
    dest.mkdir(parents=True, exist_ok=True)
    try:
        if src:
            target = dest / lesson["mediaPath"]
            with src.open("rb") as inp, target.open("xb") as dst:
                created.append(target)
                shutil.copyfileobj(inp, dst, 1024 * 1024)
        for basename, content in (("lesson.json", readable), ("index.html", html)):
            target = dest / basename
            with target.open("x", encoding="utf-8", newline="\n") as dst:
                created.append(target)
                dst.write(content)
    except BaseException:
        for target in reversed(created):
            try:
                target.unlink()
            except OSError:
                pass
        raise
    return dest / "index.html"


def main(argv=None):
    p = argparse.ArgumentParser(description="把核对后的歌词和语法制成离线日语学习页；不会自动联网或覆盖已有文件。")
    p.add_argument("lesson", type=Path, help="已标注的 UTF-8 歌词课 JSON")
    p.add_argument("--output-dir", type=Path, required=True, help="新目录或空目录")
    p.add_argument("--media", type=Path, help="可选：把选定的原音/视频复制到离线课程；未指定则保留本地选择器")
    args = p.parse_args(argv)
    try:
        result = build(args.lesson, args.output_dir, args.media)
    except (OSError, ValueError, UnicodeError, RecursionError) as e:
        p.exit(2, f"没有生成学习页：{e}\n")
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())

