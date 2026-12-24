#!/usr/bin/env python3
"""Inspect local recording clues and prepare a checklist from a completed lyric review."""
import argparse
import json
from pathlib import Path
import sys
from unicodedata import category

from build_lesson import MEDIA_EXTENSIONS, MAX_JSON_BYTES, _unique, check_path, number, words
from lyric_coverage import parse_reference, _digest
from render_video import _duration, _jsonprobe, _local, _tracks

TAGS = {"title", "artist", "album", "album_artist", "composer", "performer",
        "track", "date", "year", "disc", "language", "version"}


def _clean(value):
    if not isinstance(value, str):
        return ""
    return "".join(" " if category(c).startswith("C") else c for c in value[:256]).strip()


def _tags(meta, keys=TAGS):
    return {k: s for key, value in meta.get("tags", {}).items()
            if (k := key.lower()) in keys and (s := _clean(value))}


def _identity(file):
    item = file.stat()
    return item.st_size, item.st_mtime_ns, item.st_ino


def inspect_media(media, ffprobe=None):
    """Read local metadata as clues only; user media is not uploaded or changed."""
    file = check_path(media)
    if file.suffix.lower() not in MEDIA_EXTENSIONS or not file.is_file():
        raise ValueError("请提供支持的本地歌曲音频或视频。")
    identity = _identity(file)
    meta = _jsonprobe(_local(ffprobe, "ffprobe"), file, "-show_streams", "-show_format")
    vid, aud = _tracks(meta)
    if not aud:
        raise ValueError("原媒体中没有音轨。")
    duration = _duration(meta, vid, aud)
    if not number(duration) or duration <= 0:
        raise ValueError("无法确认录音时长。")
    tracks = [{"index": t["index"], "codec": t.get("codec_name"),
               "sampleRate": t.get("sample_rate"), "channels": t.get("channels"),
               "tags": _tags(t, {"title", "language", "artist"})} for t in aud]
    sig = _digest(file)
    if _identity(file) != identity:
        raise ValueError("原媒体在检查期间改变，请重新检查。")
    return {"mediaSha256": sig, "durationSeconds": duration, "fileName": _clean(file.name),
            "tags": _tags(meta["format"]), "audioTracks": tracks}


def _read_review(path):
    with check_path(path).open("rb") as file:
        raw = file.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("独立审查 JSON 不能超过 16 MiB。")
    review = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(review, dict) or type(review.get("schemaVersion")) is not int or review["schemaVersion"] != 1:
        raise ValueError("独立审查使用 schemaVersion: 1。")
    if review.get("reviewStatus") != "complete" or review.get("unresolved") != []:
        raise ValueError("还有未确认的歌词、版本或对齐，不能生成成片核对清单。")
    return review


def build_checklist(media, review_path, output, ffprobe=None):
    """Bind agent-checked occurrences to this file; never infer completeness."""
    target = check_path(output)
    if target.suffix.lower() != ".json" or target.exists() or not target.parent.is_dir():
        raise ValueError("核对清单必须使用已有文件夹下的新 .json 文件名。")
    review = _read_review(review_path)
    items = review.get("occurrences")
    if not isinstance(items, list) or not 1 <= len(items) <= 8000:
        raise ValueError("独立审查需要 1–8000 个按实际演唱顺序的条目。")
    inspected = inspect_media(media, ffprobe)
    if not isinstance(review.get("mediaSha256"), str) or review["mediaSha256"].lower() != inspected["mediaSha256"]:
        raise ValueError("独立审查的媒体 SHA-256 不匹配：请重新核对这份录音。")
    checklist = {k: review.get(k) for k in ("schemaVersion", "recording", "source")}
    checklist["mediaSha256"] = inspected["mediaSha256"]
    checklist["occurrences"] = []
    # Use exactly the same placeholder check as the renderer; the private
    # listening/markup review does not create cards or teach from ASR output.
    from video_cards import teachable
    limit = inspected["durationSeconds"]
    prev = 0
    for i, item in enumerate(items, 1):
        key = f"L{i:03d}"
        if (not isinstance(item, dict) or item.get("status") != "verified" or
                ("unresolved" in item and item["unresolved"] != [])):
            raise ValueError(f"{key} 尚未核实或仍有待解决项目，不能生成成片核对清单。")
        a, b = item.get("start"), item.get("end")
        if not number(a) or not number(b) or not prev <= a < b <= limit + .002 or a >= limit \
                or round(b * 1000) <= round(a * 1000):
            raise ValueError(f"{key} 的时码无效：请核对实唱顺序与原媒体时间。")
        text = words(item, "text", key)
        if not teachable({"text": text, "start": a, "end": b}):
            raise ValueError(f"{key} 含识别占位，不能作为完整唱词。")
        occurrence = {"id":key, "text":text, "verifiedStart":a, "verifiedEnd":b}
        if "vocalEnd" in item or "vocalEndEvidence" in item:
            value = item.get("vocalEnd")
            if not number(value) or not a < value <= limit:
                raise ValueError(f"{key}: invalid recording-specific vocalEnd.")
            occurrence.update(vocalEnd=value, vocalEndEvidence=words(item, "vocalEndEvidence", key, 2048))
        for field in ("vocalEndKind", "vocalOverlap", "firstWordStart", "firstWordEvidence", "fragmentFirstWords"):
            if field in item:
                occurrence[field] = item[field]
        if "firstWordStart" in occurrence:
            first = occurrence["firstWordStart"]
            if not number(first) or not 0 <= first < limit:
                raise ValueError(f"{key}: firstWordStart must be inside the recording.")
        checklist["occurrences"].append(occurrence)
        prev = b
    parse_reference(checklist)
    # Write only after all validation; do not overwrite a lesson/review/media.
    payload = (json.dumps(checklist, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
    if len(payload) > MAX_JSON_BYTES:
        raise ValueError("独立核对清单不能超过 16 MiB。")
    made = False
    try:
        with target.open("xb") as handle:
            made = True
            handle.write(payload)
    except BaseException:
        if made:
            target.unlink(missing_ok=True)
        raise
    return {"checklist": str(target), "occurrences": len(items), "mediaSha256": inspected["mediaSha256"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cli = parser.add_subparsers(dest="command", required=True)
    inspect_cli = cli.add_parser("inspect", help="读取本地录音标记、时长、音轨与 SHA-256")
    checklist_cli = cli.add_parser("checklist", help="从独立人工/agent 审查记录生成渲染用核对清单")
    for cmd in (inspect_cli, checklist_cli):
        cmd.add_argument("media", type=Path)
        cmd.add_argument("--ffprobe")
    checklist_cli.add_argument("--review", required=True, type=Path)
    checklist_cli.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "inspect":
            result = inspect_media(args.media, args.ffprobe)
        else:
            result = build_checklist(args.media, args.review, args.out, args.ffprobe)
    except (OSError, ImportError, ValueError) as exc:
        parser.exit(2, f"没有完成歌词准备：{exc}\n")
    # Ensure Windows consoles can emit Japanese tags regardless of locale.
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
