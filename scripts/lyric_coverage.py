"""Independent, recording-bound lyric coverage check for final teaching videos."""
from bisect import bisect_left
import hashlib
import json
import math
from pathlib import Path
import re

from build_lesson import MAX_JSON_BYTES, _unique, number, surface_key, words

SOURCES = {"user_supplied", "authorized", "original", "audio_reviewed"}
CONFIRMED = {"", "verified", "confirmed", "reviewed", "high", "已核对", "已确认", "高"}
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
SHA256 = re.compile(r"[0-9a-fA-F]{64}")


class CoverageError(ValueError):
    """The lesson is not ready for final delivery."""


def _fail(message):
    raise CoverageError(f"歌词全量校验失败：{message}")


def _reference(path, review_pending=None):
    with Path(path).open("rb") as handle:
        data = handle.read(MAX_JSON_BYTES + 1)
    if len(data) > MAX_JSON_BYTES:
        _fail("独立核对清单不能超过 16 MiB。")
    return parse_reference(json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique),
                           review_pending=review_pending)


def parse_reference(ref, *, review_pending=None):
    """Validate an in-memory checklist before writing it, or after reading it."""
    if not isinstance(ref, dict) or type(ref.get("schemaVersion")) is not int or ref["schemaVersion"] != 1:
        _fail("独立核对清单的 schemaVersion 必须为 1。")
    # Older recording-bound manifests omit the review envelope. When one is
    # present, never ignore its explicit "draft/unresolved" in favor of numbers.
    pending = review_pending if review_pending is not None else []
    if (("reviewStatus" in ref and ref["reviewStatus"] != "complete") or
            ("unresolved" in ref and ref["unresolved"] != [])):
        pending.append("checklist")
    words(ref, "recording", "核对清单", 320)
    sig = ref.get("mediaSha256")
    if not isinstance(sig, str) or not SHA256.fullmatch(sig):
        _fail("核对清单需要原媒体的完整 SHA-256。")
    source = ref.get("source")
    if not isinstance(source, dict) or not isinstance(source.get("type"), str) or source["type"] not in SOURCES:
        _fail("请在核对清单写明已核实的歌词来源类型。")
    if not _evidence(words(source, "reference", "核对清单来源", 2048)):
        _fail("核对清单需要可追溯的来源说明，不能填写占位符。")
    items = ref.get("occurrences")
    if not isinstance(items, list) or not 1 <= len(items) <= 8000:
        _fail("核对清单需要按实唱顺序排列 1–8000 个出现条目。")
    out = []
    ids = set()
    last_verified_end = 0
    last_first_word = -1
    for i, item in enumerate(items, 1):
        key = item.get("id") if isinstance(item, dict) else None
        if not isinstance(key, str) or not ID.fullmatch(key):
            _fail(f"核对清单第 {i} 项的 id 需要合法且唯一。")
        if key in ids:
            _fail(f"核对清单 id 重复：{key}；副歌每次出现也必须有各自的 id。")
        ids.add(key)
        if (("status" in item and str(item["status"]).strip().lower() not in (CONFIRMED - {""}) | {"complete", "checked"}) or
                ("unresolved" in item and item["unresolved"] != [])):
            pending.append(key)
        body = surface_key(words(item, "text", f"核对清单 {key}"))
        if not _meaningful(body):
            _fail(f"核对清单 {key} 没有可核对的正文。")
        timing = None
        if "verifiedStart" in item or "verifiedEnd" in item:
            a, b = item.get("verifiedStart"), item.get("verifiedEnd")
            if not number(a) or not number(b) or a < last_verified_end or round(b * 1000) <= round(a * 1000):
                _fail(f"核对清单 {key} 的已核时间缺失、逆序、重叠或太短。")
            timing = (round(a * 1000), round(b * 1000))
            last_verified_end = b
        release = item.get("vocalEnd")
        if "vocalEnd" in item or "vocalEndEvidence" in item:
            if not number(release) or not _evidence(words(item, "vocalEndEvidence", key, 2048)):
                _fail(f"{key}: vocalEnd requires a measured recording-specific release and evidence.")
            if timing is not None and release <= item["verifiedStart"]:
                _fail(f"{key}: vocalEnd is not after the onset.")
        # A rounded display cue, or the timestamp of the final recognized
        # word, is not independent evidence about the sung first word or tail.
        first = item.get("firstWordStart")
        if "firstWordStart" in item or "firstWordEvidence" in item:
            if (not number(first) or first < 0 or first <= last_first_word or
                    not _evidence(words(item, "firstWordEvidence", key, 2048))):
                _fail(f"{key}: firstWordStart requires ordered recording-specific first-word evidence.")
            if timing is not None and not item["verifiedStart"] <= first < item["verifiedEnd"]:
                _fail(f"{key}: firstWordStart must fall inside the independently reviewed occurrence.")
            last_first_word = first
        kind = item.get("vocalEndKind")
        if "vocalEndKind" in item and (kind != "sustained-vocal-release" or release is None):
            _fail(f"{key}: vocalEndKind requires an evidenced sustained-vocal-release.")
        overlap = item.get("vocalOverlap")
        if "vocalOverlap" in item and (overlap != "unresolved" or kind is not None):
            _fail(f"{key}: vocalOverlap must be unresolved or replaced by verified tail evidence.")
        if first is not None and kind is not None and release <= first:
            _fail(f"{key}: vocalEnd must follow the sung first word.")
        # Optional recording-bound onsets for the actual split teaching cards.
        # Absence never turns a later fragment's arbitrary cue into sung evidence.
        fragment_words = item.get("fragmentFirstWords")
        if "fragmentFirstWords" in item:
            if not isinstance(fragment_words, list) or not 1 <= len(fragment_words) <= 8000:
                _fail(f"{key}: fragmentFirstWords must contain one entry for each rendered fragment.")
            marks = []
            for fragment in fragment_words:
                if (not isinstance(fragment, dict) or not number(fragment.get("start")) or fragment["start"] < 0
                        or not _evidence(words(fragment, "evidence", key, 2048))
                        or (marks and fragment["start"] <= marks[-1])):
                    _fail(f"{key}: fragmentFirstWords requires ordered, evidenced sung onsets.")
                marks.append(fragment["start"])
            if timing is not None and not (item["verifiedStart"] <= marks[0] <= marks[-1] < item["verifiedEnd"]):
                _fail(f"{key}: fragment onsets must lie inside the reviewed occurrence.")
            if first is not None and marks[0] != first:
                _fail(f"{key}: first fragment conflicts with firstWordStart.")
            fragment_words = marks
        out.append((key, body, timing, first, release, kind, overlap, fragment_words, item.get("verifiedStart")))
    return sig.lower(), out


def _digest(path):
    sha = hashlib.sha256()
    with Path(path).open("rb") as media:
        for chunk in iter(lambda: media.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def _meaningful(value):
    return any(ch.isalnum() for ch in value)


def _evidence(value):
    # Reject explicit placeholders, not a heuristic "truth score" for free text.
    # A tool cannot establish by itself that a person really reviewed this audio.
    return _meaningful(value) and value.strip(" .…?？。").casefold() not in {
        "tbd", "todo", "n/a", "none", "unknown", "unverified", "待核", "待核对", "未知",
        "未核实", "未核对", "无法确定", "不确定", "占位",
    }


def require_delivery_timing(audit):
    """Run for every formal export, before the renderer can branch by visual mode."""
    if not audit.get("deliveryReady"):
        def brief(name):
            entries = audit.get(name, [])
            return ", ".join(map(str, entries[:8])) + (" …" if len(entries) > 8 else "")
        _fail("Missing recording-bound timing evidence. "
              f"缺独立 verifiedStart/verifiedEnd: {brief('missingRangeOccurrences') or '无'}；"
              f"缺查证的起唱时点（卡号）: {brief('missingOnsetCards') or '无'}；"
              f"尾音交叠未解决: {brief('unresolvedOverlaps') or '无'}；"
              f"审查标记仍未完成: {brief('pendingReviews') or '无'}。"
              "请在原录音上独立核对、补回清单，再预排；不要复制课程时码或改版式绕过。")


def check_lyric_coverage(lesson, checklist, media, teachable, *, audit=None):
    """Verify one ordered, complete partition of the independent reference."""
    pending = []
    sig, expected = _reference(checklist, pending)
    groups = []
    for i, line in enumerate(lesson["lines"], 1):
        key = line.get("occurrenceId")
        if not isinstance(key, str) or not ID.fullmatch(key):
            _fail(f"第 {i} 张教学卡缺有效的 occurrenceId。")
        if line["start"] is None or line["end"] is None:
            _fail(f"第 {i} 张教学卡（{key}）缺少已核对的时码。")
        if str(line.get("confidence", "")).strip().lower() not in CONFIRMED or not teachable(line):
            _fail(f"第 {i} 张教学卡（{key}）含未核内容或识别占位。")
        values = [line["translation"], *(t[k] for t in line["tokens"] for k in
                  ("kana", "surface", "grammar", "meaning"))]
        body = surface_key(line["text"])
        if not _meaningful(body) or not all(_meaningful(v) for v in values):
            _fail(f"第 {i} 张教学卡（{key}）的歌词、译文或语块含空占位。")
        if not groups or groups[-1][0] != key:
            groups.append((key, []))
        groups[-1][1].append((body, line["start"], line["end"]))
    timing_marks = {}
    end_indices = {row["occurrenceId"]:i for i,row in enumerate(lesson["lines"])}
    for i, (key, expected_body, timing, first, release, kind, overlap, fragment_words, checked_onset) in enumerate(expected):
        if i >= len(groups):
            _fail(f"缺少核对清单里的 {key}。同词的每次出现也必须覆盖。")
        actual_key, fragments = groups[i]
        if actual_key != key:
            _fail(f"应为 {key}，却遇到 {actual_key}；歌词缺失、重复或顺序有误。")
        if surface_key("".join(part[0] for part in fragments)) != expected_body:
            _fail(f"{key} 的字词不全或与核对清单不符；不能只用片段替代整句。")
        boundaries = (round(fragments[0][1] * 1000), round(fragments[-1][2] * 1000))
        index = end_indices[key]
        beginning = index + 1 - len(fragments)
        if checked_onset is not None:
            timing_marks.setdefault(beginning, {})["reviewedCueStart"] = checked_onset
        if fragment_words is not None:
            if len(fragment_words) != len(fragments):
                _fail(f"{key}: fragmentFirstWords count does not match the final split.")
            for j, mark in enumerate(fragment_words):
                if not fragments[j][1] <= mark < fragments[j][2]:
                    _fail(f"{key}: fragment onset crosses a different teaching interval.")
                timing_marks.setdefault(beginning+j, {})["firstWordStart"] = mark
        if first is not None:
            if not fragments[0][1] <= first < fragments[0][2]:
                _fail(f"{key}: sung first word falls outside the first teaching fragment; review the split.")
            timing_marks.setdefault(beginning, {})["firstWordStart"] = first
        if overlap:
            timing_marks.setdefault(index, {})["vocalOverlap"] = overlap
        if release is not None:
            if release <= lesson["lines"][index]["start"]:
                _fail(f"{key}: vocalEnd must follow the final fragment onset.")
            if kind == "sustained-vocal-release":
                timing_marks.setdefault(index, {}).update(vocalEnd=release, vocalEndKind=kind)
        if timing is not None and boundaries != timing:
            _fail(f"{key} 的首末唱词时码与独立核对清单不符。")
    if len(groups) > len(expected):
        _fail(f"出现核对清单之外的条目 {groups[len(expected)][0]}。")
    if _digest(media) != sig:
        _fail("原始媒体的 SHA-256 和独立核对清单不一致；请使用同一份录音。")
    # Only the recording-bound checklist may supply release evidence. Earlier
    # fragments of one occurrence must not inherit the full occurrence end.
    for i, row in enumerate(lesson["lines"]):
        for field in ("vocalEnd", "vocalEndEvidence", "vocalEndKind", "vocalOverlap",
                      "firstWordStart", "firstWordEvidence", "reviewedCueStart"):
            row.pop(field, None)
        row.update(timing_marks.get(i, {}))
    if audit is not None:
        missing_ranges = [key for key, _, span, *_ in expected if span is None]
        missing_onsets = []
        unresolved = []
        first_count = reviewed_count = 0
        for i, row in enumerate(lesson["lines"], 1):
            if "firstWordStart" in row:
                first_count += 1
            elif "reviewedCueStart" in row:
                reviewed_count += 1
            else:
                missing_onsets.append(i)
            if row.get("vocalOverlap") == "unresolved":
                unresolved.append(row["occurrenceId"])
        ready = not (missing_ranges or missing_onsets or unresolved or pending)
        audit.clear()
        audit.update(mediaSha256=sig, occurrences=len(expected),
                     verifiedRangeOccurrences=len(expected) - len(missing_ranges),
                     firstWordCards=first_count, reviewedOnlyCards=reviewed_count,
                     missingRangeOccurrences=missing_ranges, missingOnsetCards=missing_onsets,
                     unresolvedOverlaps=unresolved, pendingReviews=pending, deliveryReady=ready,
                     timingAssurance=("layout-preview-only" if not ready else
                                      "reviewed-cue-fallback" if reviewed_count else "first-word-verified"))
    return len(expected)


def check_timeline(lines, duration, frame_times=None):
    """Fail before writing even temporary files if a card can't be shown."""
    starts = []
    for i, line in enumerate(lines):
        start, end = line["start"], line["end"]
        a, b = round(start * 1000), round(end * 1000)
        if line.get("firstWordStart", -1) >= duration:
            _fail(f"{line['occurrenceId']}: firstWordStart exceeds this recording.")
        if line.get("vocalEnd", 0) > duration:
            _fail(f"{line['occurrenceId']}: vocalEnd exceeds this recording.")
        if b <= a or end > duration + .002 or start >= duration:
            _fail(f"{line['occurrenceId']} 的时码超出成片或短于毫秒分辨率。")
        starts.append((a / 1000 if i else 0, line["occurrenceId"]))
    count = math.ceil(duration * 30 - 1e-6)
    for i, (start, key) in enumerate(starts):
        until = starts[i + 1][0] if i + 1 < len(starts) else math.inf
        if frame_times is None:
            frame = math.ceil(start * 30 - 1e-6)
            visible = frame < count and frame / 30 < until - 1e-6
        else:
            frame = bisect_left(frame_times, start - 1e-6)
            visible = frame < len(frame_times) and frame_times[frame] < until - 1e-6
        if not visible:
            _fail(f"{key} 有教学卡不会落在任何视频帧；请复核唱词分段和时码。")
