#!/usr/bin/env python3
"""Encode one continuous lesson video offline, with verified original sound."""
from bisect import bisect_left
from fractions import Fraction
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from release_delivery import RegistrationPending
from build_lesson import MEDIA_EXTENSIONS, check_path, load_lesson
from lyric_coverage import CoverageError, check_lyric_coverage, check_timeline, require_delivery_timing


class RenderError(ValueError):
    pass


SEC = 1e-6
MP4_COPY = {"aac", "alac", "mp3", "mp2", "ac3", "eac3", "opus", "flac"}


def _n(value, default=None):
    try:
        f = float(value)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _local(tool, name):
    binary = shutil.which(tool or name)
    if binary is None:
        raise RenderError(f"找不到 {name}。安装 FFmpeg（须含 ffprobe）或指定本机程序路径。")
    return str(Path(binary).resolve())


def _run(cmd, cwd=None):
    result = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False)
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RenderError("\n".join(detail[-5:]).strip() or "工具未能完成操作。")
    return result.stdout


def _safe_overlay_box(media, width, height, duration, *, lesson=None, arrangement="auto", still=False):
    """Keep one comfortable reading rail unless persistent source evidence warrants moving it."""
    from visual_anchor import select_overlay_box
    return select_overlay_box(media,width,height,duration,lesson=lesson,arrangement=arrangement,
                              still=still,fit_poster=_fit_poster)


def _jsonprobe(probe, file, *args):
    cmd = [probe, "-v", "error", "-protocol_whitelist", "file", *args, "-of", "json", str(file)]
    return json.loads(_run(cmd))


def _duration(meta, vid, aud):
    fmt = meta["format"]
    dt = _n(fmt.get("duration"), 0)
    start = _n(fmt.get("start_time"), 0)
    # Main video/audio metadata estimates media length for the generated canvas.
    # This does not trim, stop, pad, or modify any input audio track.
    ends = [(_n(s.get("start_time"), start) - start + _n(s.get("duration"), 0)) for s in aud + ([vid] if vid else [])]
    return max([dt, *ends])


def _tracks(meta):
    aud = [s for s in meta["streams"] if s["codec_type"] == "audio"]
    vid = next((s for s in meta["streams"] if s["codec_type"] == "video"
                and not s.get("disposition", {}).get("attached_pic", 0)), None)
    return vid, aud


def _frame_lists(probe, file):
    result = _jsonprobe(probe, file, "-show_frames", "-show_entries",
                        "frame=stream_index,media_type,best_effort_timestamp_time,pts_time,nb_samples,duration_time,pkt_duration_time")
    groups = {}
    for f in result.get("frames", []):
        # ffprobe can place decoded subtitle events here without stream_index.
        if f.get("media_type") in {"audio", "video"} and "stream_index" in f:
            groups.setdefault(f["stream_index"], []).append(f)
    return groups


def _frame_ts(frame):
    return _n(frame.get("best_effort_timestamp_time"), _n(frame.get("pts_time")))


def _asamples(frames, stream, origin, tol):
    """Return decoded sample count, offset and discontinuity checkpoints.

    Encoding losslessly can change audio frame sizes. Compare presentation
    against cumulative decoded sample counts rather than packet boundaries.
    """
    rate = int(stream["sample_rate"])
    last_gap = None
    gaps = []
    samples = 0
    for f in frames:
        stamp = _frame_ts(f)
        if stamp is None:
            raise RenderError("有音轨没有可核对的解码时间戳。")
        gap = stamp - origin - (samples / rate)
        if last_gap is None or abs(gap - last_gap) > tol:
            gaps.append((samples, gap))
            last_gap = gap
        samples += int(f.get("nb_samples", 0))
    if not samples:
        raise RenderError("有音轨没有能解码的音频样本。")
    return samples, gaps


def _canonical(stream):
    return "pcm_f64le" if stream.get("sample_fmt") in {"flt", "fltp", "dbl", "dblp"} else "pcm_s64le"


def _audio_hash(ffmpeg, file, idx, canonical):
    # Canonical Float64 for IEEE source or signed Int64 for integer source;
    # no resampling, downmixing or normalization. Keep original integer LSBs.
    output = _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                   "-protocol_whitelist", "file", "-i", str(file), "-map", f"0:{idx}",
                   "-c:a", canonical, "-f", "hash", "-hash", "sha256", "-"])
    value = output.decode("ascii", "strict").strip()
    if not value.startswith("SHA256="):
        raise RenderError("无法验证音频样本。")
    return value[7:]


def _packet_digest(probe, file, au_ordinal):
    # Packet digests are an additional stream-copy check and can differ for
    # mathematically identical sound when the container changes packet framing.
    data = _jsonprobe(probe, file, "-select_streams", f"a:{au_ordinal}", "-show_packets",
                      "-show_data_hash", "sha256", "-show_entries", "packet=data_hash")
    sha = hashlib.sha256()
    for packet in data.get("packets", []):
        sha.update(packet.get("data_hash", "").encode("ascii") + b"\n")
    return sha.hexdigest()


def _audio_presentation_end(frames, stream, origin):
    # A decoder can emit a full final AAC frame even when only part is presented
    # by the container edit. Keep *all* decoded samples in hashes. Only the
    # required picture coverage and track-end comparison use the presented end.
    f = frames[-1]
    decoded = int(f["nb_samples"]) / int(stream["sample_rate"])
    visible = _n(f.get("duration_time"), _n(f.get("pkt_duration_time")))
    return _frame_ts(f) - origin + (min(decoded, visible) if visible and visible > 0 else decoded)


def _fingerprint(ffmpeg, probe, original, meta, vid, aud, tol, canonical=None):
    allframes = _frame_lists(probe, original)
    origin = _n(meta["format"].get("start_time"), 0)
    if canonical is None:
        canonical = [_canonical(s) for s in aud]
    audio = [(_asamples(allframes.get(s["index"], []), s, origin, tol),
              _audio_hash(ffmpeg, original, s["index"], canonical[i]), _packet_digest(probe, original, i),
              _audio_presentation_end(allframes[s["index"]], s, origin))
             for i, s in enumerate(aud)]
    frame_times = None
    if vid:
        frame_times = [_frame_ts(f) for f in allframes.get(vid["index"], [])]
        if not frame_times or any(t is None for t in frame_times):
            raise RenderError("源视频没有完整可核对的画面时间戳。")
        frame_times = [t - origin for t in frame_times]
    return audio, frame_times


def _verify(ffmpeg, probe, output, imeta, input_vid, input_aud, expected, tol):
    meta = _jsonprobe(probe, output, "-show_streams", "-show_format")
    vid, aud = _tracks(meta)
    if any(s["codec_type"] == "subtitle" for s in meta["streams"]):
        raise RenderError("输出仍带有旧字幕轨；未交付。")
    if vid is None or len(aud) != len(input_aud):
        raise RenderError("成片没有正确保留画面和全部原音轨。")
    actual, times = _fingerprint(ffmpeg, probe, output, meta, vid, aud, tol, [_canonical(s) for s in input_aud])
    expected_audio, expected_times = expected
    packet_match = True
    audio_lengths = []
    for num, (old, new, old_stream, new_stream) in enumerate(zip(expected_audio, actual, input_aud, aud), 1):
        if (old_stream.get("sample_rate"), old_stream.get("channels")) != (new_stream.get("sample_rate"), new_stream.get("channels")):
            raise RenderError(f"第 {num} 条音轨采样率或声道数改变，未交付。")
        left_layout, right_layout = old_stream.get("channel_layout"), new_stream.get("channel_layout")
        if left_layout and right_layout and left_layout != right_layout:
            raise RenderError(f"第 {num} 条音轨声道映射改变，未交付。")
        (left_count, left_gaps), left_sha, left_packets, source_end = old
        (right_count, right_gaps), right_sha, right_packets, output_end = new
        if left_count != right_count or left_sha != right_sha:
            raise RenderError(f"第 {num} 条音轨解码样本与原版不一致，未交付。")
        if len(left_gaps) != len(right_gaps):
            raise RenderError(f"第 {num} 条音轨的播放时间或间断发生变化，未交付。")
        rate = int(old_stream["sample_rate"])
        for (left_sample, left_gap), (right_sample, right_gap) in zip(left_gaps, right_gaps):
            if abs(left_gap - right_gap) > tol or abs(left_sample - right_sample) / rate > tol:
                raise RenderError(f"第 {num} 条音轨的播放时间偏移，未交付。")
        if abs(source_end - output_end) > tol:
            raise RenderError(f"第 {num} 条音轨的实际播放终点改变，未交付。")
        if expected_times is None:
            if times[-1] + 1 / 30 + tol < output_end:
                raise RenderError("教学画面时长未覆盖完整原音。")
        packet_match = packet_match and left_packets == right_packets
        audio_lengths.append(left_count)
    before_duration = _n(imeta["format"].get("duration"))
    after_duration = _n(meta["format"].get("duration"))
    duration_delta = None
    if before_duration is not None and after_duration is not None:
        duration_delta = abs(before_duration - after_duration)
        allowed_delta = tol if input_vid else (1 / 30 + tol)
        if duration_delta > allowed_delta:
            raise RenderError(f"成片总时长变化 {duration_delta:.6f}s，未交付。")
    max_delta = 0
    if expected_times is not None:
        if len(expected_times) != len(times):
            raise RenderError("生成结果改变了源视频的画面帧数，未交付。")
        max_delta = max(abs(a - b) for a, b in zip(expected_times, times))
        if max_delta > tol:
            raise RenderError(f"生成结果改变了源视频的画面节奏（偏差 {max_delta:.6f}s），未交付。")
    return dict(audioTracks=len(aud), samples=audio_lengths, decodedAudio="identical",
                outputFrameCount=len(times), outputCanvas=[vid["width"], vid["height"]],
                audioSampleRates=[int(s["sample_rate"]) for s in aud],
                outputVideoCodec=vid.get("codec_name"), outputAudioCodecs=[s.get("codec_name") for s in aud],
                decodedAudioSha256=[a[1] for a in actual],
                audioPresentationEndSeconds=[round(a[3], 6) for a in actual],
                audioPacketPayloadsIdentical=packet_match, originalVideoFrames=None if expected_times is None else len(times),
                maxOriginalVideoFrameTimeDeltaSeconds=round(max_delta, 6), verificationToleranceSeconds=tol,
                outputDurationDeltaSeconds=None if duration_delta is None else round(duration_delta, 6))


def _presentation_clock(frame_times, duration):
    """Snap each *overlay only* change forward to a real master picture PTS.
    FFmpeg can otherwise round a fractional original cue onto an earlier frame.
    Poster uses 30 fps; an MV keeps its complete original (possibly VFR) PTS.
    """
    def frame_tick(seconds):
        if seconds == 0:
            return 0
        if frame_times is None:
            index = math.ceil(Fraction(str(seconds))*30)
            if index >= math.ceil(duration*30-1e-6):
                raise RenderError("No picture after this verified cue.")
            pts = index/30
        else:
            index = bisect_left(frame_times, seconds)
            if index == len(frame_times):
                raise RenderError("No source picture after this verified cue.")
            pts = frame_times[index]
        # Six decimals match ffconcat and the probed master timestamps. Round
        # downward so framesync can see the overlay at the intended master PTS.
        return math.floor(pts*1_000_000+1e-6)
    return frame_tick


def apply_verified_ticks(lesson, plan, cards, clock):
    """Use one recording/frame clock for single, stacked, pane and lateral output."""
    if hasattr(cards, "ticks"):
        return cards
    from video_cards import _TimedCardImages, stacked_events
    if len(cards) != len(lesson["lines"]):
        raise RenderError("图卡与课程卡号不对应，无法套用已核对的时间轴。")
    events = stacked_events(lesson["lines"], plan.timed, clock)
    result = _TimedCardImages(cards[current] for _, (current, _) in events)
    result.ticks = [tick for tick, _ in events]
    result.rate = 1_000_000 if clock is not None else 1000
    return result


def _cue_images(lesson, images, blank, folder, duration):
    # The measured vocal END validates the input, never turns off a study card.
    # Preview the first reviewed pair during the intro and hold the final current card
    # to EOF. There are no visibility transitions on silence or ASR boundaries.
    from video_cards import teachable
    changes = []
    for line, img in zip(lesson["lines"], images):
        if line["start"] is None:
            continue
        start, end = line["start"], line["end"]
        # Overlay only. Quantizing the *transition* to ms does not quantize audio or video.
        a, b = round(start * 1000), round(end * 1000)
        if b <= a:
            raise RenderError("有歌词时间短于图片显示精度（毫秒）。请先核对时间。")
        if a > duration * 1000 + 100 or b > duration * 1000 + 100:
            raise RenderError("歌词时间超过原始媒体时长；请核对是不是同一版录音。")
        if teachable(line):
            changes.append((a if changes else 0, img))
    rate = 1000
    if hasattr(images,"ticks"):
        rate = images.rate
        if len(images) != len(images.ticks):
            raise RenderError("Invalid content-change card schedule.")
        changes = list(zip(images.ticks,images))
    if not changes:
        raise RenderError("没有可展示的已核对教学句；请先补齐同版歌词与进唱时点。")
    exact = {}
    for ms, image in changes:
        if image.parent.resolve() != folder.resolve():
            raise RenderError("歌词图卡路径不在本次临时目录。")
        if any(not (c.isascii() and (c.isalnum() or c in "._-")) for c in image.name):
            raise RenderError("歌词图卡必须使用安全 ASCII 文件名。")
        exact[ms] = image
    seq = sorted(exact.items())
    concat = ["ffconcat version 1.0"]
    last_frame = math.ceil(duration * rate) + rate
    for i, (t, p) in enumerate(seq):
        finish = seq[i + 1][0] if i + 1 < len(seq) else max(last_frame, t + rate)
        concat.extend((f"file '{p.name}'", f"option framerate {rate}", f"duration {(finish-t)/rate:.{6 if rate>1000 else 3}f}"))
    concat.extend((f"file '{seq[-1][1].name}'", f"option framerate {rate}"))
    path = folder / "cards.ffconcat"
    path.write_text("\n".join(concat) + "\n", encoding="ascii")
    return path


def _fragmented_input(path):
    """Identify ISO BMFF fragments without loading media payloads or trusting tags."""
    if path.suffix.lower() not in {".mp4", ".m4a", ".m4v", ".mov", ".3gp", ".3g2"}:
        return False
    size = path.stat().st_size
    with path.open("rb") as src:
        for _ in range(512):
            pos = src.tell()
            raw = src.read(8)
            if len(raw) != 8:
                return False
            count = int.from_bytes(raw[:4], "big")
            head = 8
            if count == 1:
                ext = src.read(8)
                if len(ext) != 8:
                    return False
                count = int.from_bytes(ext, "big")
                head = 16
            if count < head or pos + count > size:
                return False
            if raw[4:] == b"moof":
                return True
            src.seek(pos + count)
    return False


def _rectangle(raw):
    """Read an X,Y,W,H rectangle in normalized displayed-frame coordinates."""
    parts = raw.split(",") if isinstance(raw, str) else raw
    try:
        if isinstance(parts, (str, bytes)) or len(parts) != 4:
            raise ValueError
        if any(isinstance(part, bool) for part in parts):
            raise ValueError
        x, y, w, h = (_n(part) for part in parts)
        if None in (x, y, w, h) or min(x, y) < 0 or min(w, h) <= 0 or x + w > 1 or y + h > 1:
            raise ValueError
    except (TypeError, ValueError):
        raise RenderError("矩形请用 x,y,宽,高，各项用 0–1 小数，且不能超出画面。") from None
    return x, y, w, h


def _cover_filter(masks, color):
    # Expand to chroma-aligned boundaries so edge pixels cannot peek through.
    result = []
    for x, y, w, h in masks:
        x0, y0 = f"floor(iw*{x:.12f}/2)*2", f"floor(ih*{y:.12f}/2)*2"
        w0 = f"ceil(iw*{x+w:.12f}/2)*2-{x0}"
        h0 = f"ceil(ih*{y+h:.12f}/2)*2-{y0}"
        result.append(f"drawbox=x={x0}:y={y0}:w={w0}:h={h0}:color={color}:t=fill")
    return ",".join(result) + ("," if result else "")


def _fit_poster(original, width, height):
    """Fit one local still to the canvas, preserving aspect and EXIF rotation."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        with Image.open(original) as raw:
            if getattr(raw, "n_frames", 1) != 1:
                raise RenderError("背景图请选择单张静态图片，不支持动图。")
            if raw.width * raw.height > 64_000_000:
                raise RenderError("背景图超过 6400 万像素，请先缩小图片。")
            oriented = ImageOps.exif_transpose(raw)
            tile = ImageOps.contain(oriented.convert("RGBA"), (width, height), Image.Resampling.LANCZOS)
    except (Image.DecompressionBombError, UnidentifiedImageError) as exc:
        raise RenderError("背景图打不开或尺寸太大，请换一张本地图片。") from exc
    bg = Image.new("RGBA", (width, height), "#131d31")
    bg.alpha_composite(tile, ((width-tile.width)//2, (height-tile.height)//2))
    return bg.convert("RGB")


def _poster_canvas(original, dest, width, height):
    with _fit_poster(original, width, height) as img:
        img.save(dest, "PNG", compress_level=2)
    return dest


def _last_picture_timing(meta, vid, frame_times):
    """Get the source final frame's duration without relying on packet DTS order."""
    if not vid or not frame_times:
        return None
    duration = _n(vid.get("duration"))
    origin = _n(meta["format"].get("start_time"), 0)
    start = _n(vid.get("start_time"), frame_times[0] + origin)
    if duration is None or duration <= 0:
        return None
    last = start + duration - origin - frame_times[-1]
    return (len(frame_times) - 1, last) if last >= 1 / 90000 else None


def _encode(ffmpeg, original, dest, concat, vid, aud, width, height, pane, duration, mode,
            *, poster=None, masks=(), mask_color="0x000000", last_picture=None, sample_rows=None):
    color = "0x131d31"
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-n", "-copyts", "-start_at_zero",
           "-protocol_whitelist", "file", "-i", str(original),
           "-protocol_whitelist", "file", "-f", "concat", "-safe", "0", "-i", str(concat)]
    if vid:
        # Mask rectangles reference the oriented source pixels before fit/pad.
        # Neither compositing nor resizing may add, crop, skip, or retime a frame.
        picture_h = pane or height
        top = (f"[0:{vid['index']}]" + _cover_filter(masks, mask_color) +
               f"scale=w='max(2,trunc(min({width},{picture_h}*dar)/2)*2)':"
               f"h='max(2,trunc(min({picture_h},{width}/dar)/2)*2)',setsar=1,"
               f"pad={width}:{picture_h}:(ow-iw)/2:(oh-ih)/2:{color}"
               + (f",pad={width}:{height}:0:0:{color}" if pane else "") + "[base];")
    else:
        # Only synthetic picture stream gets 30 fps; neither audio nor MV does.
        frames = math.ceil(duration * 30 - SEC)
        # A generated CFR canvas also needs an explicit last packet duration.
        # FFmpeg 7 MP4 otherwise writes its final picture as a zero-time discard
        # (e.g. 94 encoded pictures but 93 displayed for a 3.12 s poster).
        # End precisely at the source presentation length, not at the next full tick.
        last_picture = (frames-1, max(1/90000, min(1/30, duration-(frames-1)/30)))
        if poster:
            cmd.extend(["-protocol_whitelist", "file", "-loop", "1", "-framerate", "30", "-i", str(poster)])
            top = f"[2:v:0]trim=end_frame={frames},setpts=PTS-STARTPTS[base];"
        else:
            top = f"color=c={color}:size={width}x{height}:rate=30:duration={frames / 30:.9f}[base];"
    filt = top + (f"[base][1:v:0]overlay=x=0:y={pane}:shortest=1:"
                  "eof_action=pass:repeatlast=0:alpha=straight,format=yuv420p[out]")
    if sample_rows is not None:
        from review_render import frame_filter
        # Same visual graph, master PTS, cards, masks and geometry as the actual export.
        filt += ";[out]" + frame_filter(sample_rows) + "[sample]"
        _run(cmd + ["-filter_complex",filt,"-map","[sample]","-an","-fps_mode:v","passthrough",
                    "-frames:v",str(len(sample_rows)),"-threads:v","1",str(dest)])
        return
    cmd.extend(["-filter_complex", filt, "-map", "[out]"])
    for s in aud:
        cmd += ["-map", f"0:{s['index']}"]
    cmd += ["-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-bf", "0", "-pix_fmt", "yuv420p",
            "-fps_mode:v", "passthrough", "-enc_time_base:v", "1:90000", "-avoid_negative_ts", "disabled",
            "-c:a", mode]
    if last_picture is not None:
        # No B-frames in the output, so an encoded packet's index is the
        # presentation index. MP4 otherwise guesses the duration of the last
        # frame from a recent frame, which can lengthen a sparse VFR clip.
        index, seconds = last_picture
        cmd += ["-bsf:v", rf"setts=duration=if(eq(N\,{index})\,round({seconds:.9f}/TB)\,DURATION)"]
    if dest.suffix == ".mp4":
        # Keep fragmented originals fragmented when copying the audio: some
        # AAC files otherwise acquire a false end-trim during regular MP4 mux.
        flags = ("+frag_keyframe+empty_moov+default_base_moof"
                 if mode == "copy" and _fragmented_input(original) else "+faststart")
        cmd += ["-movflags", flags, "-video_track_timescale", "90000", "-strict", "experimental"]
    cmd += [str(dest)]
    _run(cmd)


def _plan(output, audio, allow_fallback):
    ext = output.suffix.lower()
    if ext not in {".mp4", ".mkv"}:
        raise RenderError("输出文件名请用 .mp4 或 .mkv。")
    if ext == ".mp4":
        if all(a.get("codec_name") in MP4_COPY for a in audio):
            yield ".mp4", "copy"
    if ext == ".mkv" or allow_fallback:
        yield ".mkv", "copy"
    if ext == ".mp4":
        # ALAC keeps integer PCM exactly when its precision is supported.
        # Some codecs contain fractional samples; the output fingerprint is decisive.
        yield ".mp4", "alac"
    if ext == ".mkv" or allow_fallback:
        yield ".mkv", "pcm_f64le"


def render(lesson_path, media, output, *, ffmpeg=None, ffprobe=None,
           width=1920, height=1080, container_strict=False, lyric_checklist=None,
           background_image=None, mv_layout="overlay", cover_lyrics=(), cover_color="#000000", card_box=None,
           card_arrangement="auto", remove_burned_lyrics=False, preflight_only=False, use_layout_plan=None,
           save_layout_plan=None, sample_dir=None, review_file=None, produced_list=None, song_name=None,
           layout_exception=None):
    from review_render import (digest, read_record, save_new, sampled_frames, make_samples,
                               extract_from_file, load_review, check_encoded_frames)
    if bool(save_layout_plan) != bool(sample_dir) or (save_layout_plan is not None and not preflight_only):
        raise RenderError("--save-layout-plan and --sample-dir belong together with --preflight-only.")
    if bool(produced_list) != bool(song_name):
        raise RenderError("--produced-list and --song-name belong together.")
    if preflight_only and (use_layout_plan or review_file or output or produced_list):
        raise RenderError("Preflight and final delivery are separate; do not pass final-output options during preflight.")
    if lyric_checklist is None:
        raise RenderError("成片需要独立歌词核对清单（--lyric-checklist）。")
    lesson_file, checklist = check_path(lesson_path), check_path(lyric_checklist)
    if lesson_file.samefile(checklist):
        raise RenderError("独立歌词核对清单不能与课程 JSON 是同一份文件。")
    lesson, original = load_lesson(lesson_file), check_path(media)
    if output is not None:
        output = check_path(output)
    if not preflight_only and (output is None or output.exists() or not output.parent.is_dir()):
        raise RenderError("Choose a new output file in an existing directory.")
    if original.suffix.lower() not in MEDIA_EXTENSIONS or not original.is_file():
        raise RenderError("请提供一个支持的本地原版音频或视频文件。")
    if not (960 <= width <= 3840 and 720 <= height <= 2160 and width % 2 == 0 and height % 2 == 0):
        raise RenderError("成片宽高必须是偶数（宽 960–3840，高 720–2160）。")
    try:
        from video_cards import plan_cards, render_cards, teachable, stacked_events
    except ImportError as exc:
        raise RenderError("缺少图卡组件或 Pillow。请按使用指南准备视频导出依赖。") from exc
    st = original.stat()
    identity = (st.st_size, st.st_mtime_ns, st.st_ino)
    try:
        timing_audit = {}
        matched = check_lyric_coverage(lesson, checklist, original, teachable, audit=timing_audit)
        if not preflight_only:
            require_delivery_timing(timing_audit)
        elif timing_audit["unresolvedOverlaps"]:
            # A draft can still measure the layout; don't invent a release time.
            # The evidence report remains preview-only and a real export fails above.
            for row in lesson["lines"]:
                row.pop("vocalOverlap", None)
    except CoverageError as exc:
        raise RenderError(str(exc)) from exc
    ffmpeg, ffprobe = _local(ffmpeg, "ffmpeg"), _local(ffprobe, "ffprobe")
    meta = _jsonprobe(ffprobe, original, "-show_streams", "-show_format")
    vid, aud = _tracks(meta)
    if not aud:
        raise RenderError("输入未发现原始音轨；无法交付边听边学视频。")
    if mv_layout not in {"overlay", "pane"}:
        raise RenderError("MV 版式只能使用 overlay（叠加）或 pane（独立区）。")
    if mv_layout == "pane" and not (isinstance(layout_exception,str) and 8 <= len(layout_exception.strip()) <= 1000):
        raise RenderError("pane requires explicit user authorization: keep the full-source overlay unless the user "
                          "specifically requested a smaller picture. Only then record the actual request with "
                          "--layout-exception TEXT during both preflight and final; never invent approval.")
    if layout_exception is not None and mv_layout != "pane":
        raise RenderError("--layout-exception is only for an explicitly requested reduced-source pane.")
    if not isinstance(cover_color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", cover_color):
        raise RenderError("遮挡填色使用 #RRGGBB，且始终不透明。")
    cover_lyrics = cover_lyrics or ()
    if len(cover_lyrics) > 16:
        raise RenderError("最多可设置 16 处旧字幕遮挡。")
    masks = tuple(_rectangle(r) for r in cover_lyrics)
    if remove_burned_lyrics and vid:
        burned = (0.0, 0.86, 1.0, 0.14)
        if burned not in masks:
            masks = (*masks, burned)
    picture = check_path(background_image) if background_image is not None else None
    if picture is not None and (vid or not picture.is_file()):
        raise RenderError("背景图只用于音频，且应是存在的本地静态图片；MV 保留原画面。")
    if not vid and (masks or mv_layout == "pane"):
        raise RenderError("旧字幕遮挡和分区版式只能用于 MV。")
    video_mode = mv_layout if vid else ("poster" if picture else "plain")
    translucent = video_mode in {"overlay", "poster"}
    if card_arrangement not in {"stacked", "side-by-side", "auto", "single"}:
        raise RenderError("教学卡排布可用 auto、single、stacked 或 side-by-side。")
    lateral = card_arrangement == "side-by-side"
    if lateral and not translucent:
        raise RenderError("左右排布仅用于带背景图或 MV 叠加版式。")
    box = None
    if card_box is not None:
        if not translucent:
            raise RenderError("教学卡区域只适用于带背景图或 MV 叠加版式。")
        x, y, w, h = _rectangle(card_box)
        box = (x, y, w, h)
        min_h = 150 if lateral else 300
        if round((x+w)*width)-round(x*width) < 640 or round((y+h)*height)-round(y*height) < min_h:
            raise RenderError(f"教学卡区域至少需 640×{min_h} 像素。")
    duration = _duration(meta, vid, aud)
    if duration <= 0:
        raise RenderError("invalid media duration")
    auto_box = box is None and translucent
    if auto_box:
        # Pick from sampled visual safe zones only when the caller did not
        # provide an explicit box. The choice is global for this MV so cards
        # do not jump between unrelated rails while the song plays.
        box = _safe_overlay_box(picture or original, width, height, duration,
                                lesson=lesson, arrangement=card_arrangement, still=picture is not None)
        if box is None:
            raise RenderError(
                "visualSafetyUnverified: no verified face/subject-safe lane; "
                "inspect representative frames and pass --card-box X,Y,W,H."
            )
    pane = (round(height * 0.47) // 2) * 2 if video_mode == "pane" else 0
    style = {"transparent":translucent, "overlay_box":box, "arrangement":card_arrangement,
             "static_poster":video_mode == "poster"}
    plan = plan_cards(lesson, width=width, height=height-pane, **style)
    plan.report["timingEvidence"] = timing_audit
    if "cardTiming" not in plan.report:
        counts = {}
        changes = stacked_events(lesson["lines"], plan.timed, stats=counts)
        plan.report["cardTiming"] = dict(counts, policy="current-card-on-verified-cue",
                                         contentStates=len(changes), presentationFrame="first-at-or-after")
    if not timing_audit["deliveryReady"]:
        plan.report["cardTiming"]["timingAssurance"] = "layout-preview-only"
    # Bind the validated session inputs without recording filenames or content.
    binding = [plan.report["planId"],digest(lesson_file),digest(checklist),digest(picture) if picture else None,
               video_mode,width,height,masks,cover_color,layout_exception]
    plan.report["planId"] = hashlib.sha256(json.dumps(binding).encode()).hexdigest()
    locked, locked_sha = read_record(use_layout_plan) if use_layout_plan is not None else (None,None)
    if use_layout_plan is not None and (not isinstance(locked,dict) or locked.get("layoutPlan") != plan.report):
        raise RenderError("Layout preflight changed; review a fresh whole-song plan before rendering.")

    def make_concat(temp, frame_times):
        clock = _presentation_clock(frame_times,duration)
        cards = render_cards(lesson, temp, width=width, height=height-pane, prepared=plan,
                             frame_clock=clock, **style)
        cards = apply_verified_ticks(lesson,plan,cards,clock)
        return _cue_images(lesson,cards,None,temp,duration), cards

    def review_rows(frame_times):
        events=stacked_events(lesson["lines"],plan.timed,_presentation_clock(frame_times,duration))
        return sampled_frames(lesson,plan,events,frame_times,duration)
    if preflight_only:
        ft = None
        if vid:
            origin = _n(meta["format"].get("start_time"),0)
            ft = [_frame_ts(f)-origin for f in _frame_lists(ffprobe,original).get(vid["index"],[])]
        try:
            check_timeline(lesson["lines"], duration, ft)
            stacked_events(lesson["lines"], plan.timed, _presentation_clock(ft,duration))
        except CoverageError as exc:
            raise RenderError(str(exc)) from exc
        summary = {"preflightOnly":True,"layoutPlan":plan.report,"visualMode":video_mode,
                   "cardArrangement":plan.report["selectedMode"],"lyricChecklistOccurrences":matched,
                   "coverRects":[list(rect) for rect in masks], "coverColor":cover_color,
                   "cardBox":list(box) if box else None,"userRequestedPane":video_mode=="pane"}
        if save_layout_plan is not None:
            dest = check_path(save_layout_plan)
            if dest.exists() or not dest.parent.is_dir():
                raise RenderError("Use a new plan filename in an existing directory.")
            rows = review_rows(ft)
            def images(out, rows):
                with tempfile.TemporaryDirectory(dir=out) as tmp:
                    work = Path(tmp)
                    concat,_ = make_concat(work,ft)
                    poster = _poster_canvas(picture,work/"poster.png",width,height) if picture else None
                    _encode(ffmpeg,original,out/"preview-%03d.png",concat,vid,aud,width,height,pane,duration,"copy",
                            poster=poster,masks=masks,mask_color="0x"+cover_color[1:],sample_rows=rows)
                    if vid:
                        extract_from_file(ffmpeg,original,"0:"+str(vid["index"]),rows,out/"source")
                    else:
                        from PIL import Image
                        bg = Image.open(poster).convert("RGB") if poster else Image.new("RGB",(width,height),"#131d31")
                        with bg:
                            bg.thumbnail((960,height),Image.Resampling.LANCZOS)
                            bg.save(out/"source-001.png")
                        for n in range(2,len(rows)+1):
                            shutil.copyfile(out/"source-001.png",out/f"source-{n:03d}.png")
            make_samples(sample_dir,summary,rows,images)
            save_new(dest,summary)
        return summary
    # Decide and log before the expensive timeline fingerprint and MP4 production.
    print("Song layout locked: %s (%s)" % (plan.report["selectedMode"],plan.report["reason"]),
          file=sys.stderr,flush=True)
    if locked is None:
        raise RenderError("Final export requires a reviewed locked plan: --preflight-only --save-layout-plan PLAN --sample-dir NEW_DIR; then --use-layout-plan PLAN --review-file NEW_DIR/review.json.")
    time_tol = 0.002
    expected = _fingerprint(ffmpeg, ffprobe, original, meta, vid, aud, time_tol)
    try:
        check_timeline(lesson["lines"], duration, expected[1])
        stacked_events(lesson["lines"], plan.timed, _presentation_clock(expected[1], duration))
    except CoverageError as exc:
        raise RenderError(str(exc)) from exc
    rows, reviewed_images, review_sha = load_review(locked,review_file,review_rows(expected[1]))
    last_picture = _last_picture_timing(meta, vid, expected[1])
    reasons = []
    sequence = list(_plan(output, aud, not container_strict))
    with tempfile.TemporaryDirectory(prefix=".jp-lesson-", dir=output.parent) as scratch:
        temp = Path(scratch)
        selected_box = box
        poster = _poster_canvas(picture, temp / "poster.png", width, height) if picture else None
        concat, cards = make_concat(temp,expected[1])
        for ext, mode in sequence:
            final = output.with_suffix(ext)
            if final.exists():
                reasons.append(f"{ext}/{mode}：目标文件已存在，不覆盖。")
                continue
            candidate = temp / f"video-{mode}{ext}"
            try:
                _encode(ffmpeg, original, candidate, concat, vid, aud, width, height, pane, duration, mode,
                        poster=poster, masks=masks, mask_color="0x" + cover_color[1:], last_picture=last_picture)
                report = _verify(ffmpeg, ffprobe, candidate, meta, vid, aud, expected, time_tol)
                if report.get("outputCanvas")!=[width,height]:
                    raise RenderError("Encoded canvas differs from locked size; not delivered.")
                sample_audit=check_encoded_frames(ffmpeg,candidate,rows,reviewed_images,temp)
                now = original.stat()
                if identity != (now.st_size, now.st_mtime_ns, now.st_ino):
                    raise RenderError("处理期间原始媒体发生变化，未交付。")
            except (OSError, RenderError) as exc:
                reasons.append(f"{ext}/{mode}：{exc}")
                continue
            reportdict = {"output": str(final), "container": ext[1:], "audioMode": mode,
                    "untimedLinesNotDisplayed": 0, "unreviewedLinesNotDisplayed": 0,
                    "displayedTeachingLines": sum(plan.timed),
                    "cardDisplay": ("current-top-next-bottom-no-animation" if plan.report["selectedMode"] == "stacked"
                                    else "hold-until-next-onset"),
                    "lyricChecklistOccurrences": matched, "lyricCoverage": "complete-against-checklist",
                    "inputMainVideoPreserved": vid is not None, "visualMode": video_mode,
                    "cardArrangement": plan.report["selectedMode"], "layoutPlan": plan.report,
                    "layoutSelection": ("sampled-safe-zone" if auto_box and box is not None
                                         else ("explicit-box" if card_box is not None else "fallback")),
                    "cardBox": list(box) if box is not None else None,
                    "burnedLyricMasks": len(masks),
                    "subtitleTracksOmitted": sum(s["codec_type"] == "subtitle" for s in meta["streams"]),
                    "layoutSafety": ("explicit-card-box" if card_box is not None else
                                     ("auto-face-guard" if auto_box and selected_box is not None else
                                      "visualSafetyUnverified")),
                    "selectedCardBox": selected_box,
                    "sampleAudit":sample_audit, "reviewedPlanSha256":locked_sha,
                    "reviewFileSha256":review_sha, **report}
            from release_delivery import deliver
            return deliver(candidate,final,reportdict,produced_list=produced_list,song_name=song_name)
    raise RenderError("没有得到通过原音/时间核验的成片：\n" + "\n".join(reasons))


def main(argv=None):
    p = argparse.ArgumentParser(description="输出带内嵌学习图卡的连续视频；保留并校验原音，不变速、不剪歌。")
    p.add_argument("lesson", type=Path, help="已核对歌词及时间的课程 JSON")
    p.add_argument("media", type=Path, help="本地原版音频或视频文件")
    p.add_argument("--lyric-checklist", type=Path, help="成片必需：独立核对的同版全量歌词 JSON")
    p.add_argument("--preflight-only",action="store_true",help="Measure every teaching card and print the whole-song layout plan without encoding.")
    p.add_argument("--use-layout-plan",type=Path, help="Require the complete saved JSON preflight to match before encoding.")
    p.add_argument("--save-layout-plan",type=Path,help="Write new plan file atomically; use with --preflight-only --sample-dir.")
    p.add_argument("--sample-dir",type=Path,help="New directory for paired source and actual composited PNGs and review.json.")
    p.add_argument("--review-file",type=Path,help="Reviewed sample evidence for the exact locked plan.")
    p.add_argument("--produced-list",type=Path,help="Requested song ledger (append only after verified delivery).")
    p.add_argument("--song-name",help="Name to append to --produced-list after delivery.")
    p.add_argument("--output", type=Path, help="新输出名 .mp4（必要时自动改用 .mkv）或 .mkv")
    p.add_argument("--background-image", type=Path, help="纯音频可指定本地静态背景图")
    p.add_argument("--mv-layout", choices=("overlay", "pane"), default="overlay", help="默认 overlay 全幅叠加；pane 仅用于用户明确要求的例外。")
    p.add_argument("--layout-exception",help="仅 --mv-layout pane：记录用户本次明确接受原画缩小的原意；不可由代理代为授权。")
    p.add_argument("--cover-lyrics", action="append", default=[], metavar="X,Y,W,H", help="不透明遮住旧烧录字幕，可多次使用；坐标按原画面 0–1 归一")
    p.add_argument("--cover-color", default="#000000", metavar="#RRGGBB", help="旧字幕遮挡填色，默认黑色")
    p.add_argument("--card-box", metavar="X,Y,W,H", help="教学卡活动区域，坐标按输出画布 0–1 归一")
    p.add_argument("--remove-burned-lyrics", action="store_true")
    p.add_argument("--card-arrangement", choices=("auto", "single", "stacked", "side-by-side"), default="auto",
                   help="默认 auto 全曲选单/双表；若用户明确指定，可用 single、stacked 或 side-by-side。")
    p.add_argument("--strict-container", action="store_true", help="不允许自动从 MP4 改用 MKV")
    p.add_argument("--width", type=int, default=1920)
    p.add_argument("--height", type=int, default=1080)
    p.add_argument("--ffmpeg")
    p.add_argument("--ffprobe")
    args = p.parse_args(argv)
    try:
        report = render(args.lesson, args.media, args.output, ffmpeg=args.ffmpeg, ffprobe=args.ffprobe,
                        width=args.width, height=args.height, container_strict=args.strict_container,
                        lyric_checklist=args.lyric_checklist,
                        background_image=args.background_image, mv_layout=args.mv_layout,
                        cover_lyrics=args.cover_lyrics, cover_color=args.cover_color, card_box=args.card_box,
                        card_arrangement=args.card_arrangement, remove_burned_lyrics=args.remove_burned_lyrics,
                        preflight_only=args.preflight_only, use_layout_plan=args.use_layout_plan,
                        save_layout_plan=args.save_layout_plan,sample_dir=args.sample_dir,review_file=args.review_file,
                        produced_list=args.produced_list,song_name=args.song_name,layout_exception=args.layout_exception)
    except RegistrationPending as exc:
        print(json.dumps(exc.result, ensure_ascii=True))
        p.exit(3, str(exc) + "\n")
    except (OSError, ValueError, ImportError, subprocess.SubprocessError) as exc:
        p.exit(2, f"没有交付视频：{exc}\n")
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())



