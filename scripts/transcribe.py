#!/usr/bin/env python3
"""Make a Japanese lyric *draft*, using a supplied transcript or local audio.
No web lyric lookup; no package install. See --help. Python 3.9+.
"""
import argparse
import html
import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path

MAX_CHARS = 8_000_000
MAX_CUES = 20000
MAX_SECONDS = 45 * 60
SIDE = (".lrc", ".srt", ".vtt", ".txt")
MEDIA = set(".mp3 .wav .flac .m4a .aac .ogg .oga .opus .aif .aiff .wma .mp4 .m4v .mov .mkv .webm .avi .wmv .3gp .mpg .mpeg .ts .m2ts".split())
DEMUXERS = "mp3,wav,flac,mov,mp4,m4a,3gp,3g2,mj2,aac,ogg,aiff,asf,matroska,webm,avi,mpeg,mpegts"
HMS = r"(?:(\d+):)?(\d{1,3}):(\d{2})(?:[.,](\d{1,3}))?"
LRC = re.compile(r"\[(\d{1,4}):(\d{2})(?:[.:](\d{1,3}))?\]")
RATE = 16000


class Problem(ValueError):
    pass


def read_text(path):
    if path.stat().st_size > MAX_CHARS * 2:
        raise Problem("字幕太大；请分段处理。")
    raw = path.read_bytes()
    # Avoid silently mis-decoding a Japanese legacy file. Convert explicitly to UTF-8.
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise Problem("字幕不是 UTF-8/带 BOM 的 UTF-16；请另存为 UTF-8 再试。") from e


def clock(value):
    m = re.fullmatch(HMS, value.strip())
    if not m:
        raise Problem("无法解析字幕时间：" + value[:40])
    hr, minute, sec, frac = m.groups()
    if int(sec) >= 60 or (hr is not None and int(minute) >= 60):
        raise Problem("字幕时间超出范围：" + value[:40])
    return int(hr or 0)*3600 + int(minute)*60 + int(sec) + int((frac or "").ljust(3, "0"))/1000


def bare(value):
    # Strip common *presentation* tags only; never parse documents as HTML or execute anything.
    value = re.sub(r"</?(?:b|i|u|c|v|lang|ruby|rt)(?:[. ][^>\n]*)?>", "", value, flags=re.I)
    value = re.sub(r"</?font\b[^>\n]*>", "", value, flags=re.I)
    value = re.sub(r"<(?:\d+:)?\d{1,3}:\d{2}(?:[.,]\d{1,3})?>", "", value)
    return html.unescape(value).strip()


def supplied(text, start=None, end=None):
    return dict(text=text, start=start, end=end, confidence="supplied")


def clean_cues(rows, warnings):
    if not rows:
        raise Problem("没有可用的歌词句子。请检查字幕/听写结果，不要虚构歌词。")
    if len(rows) > MAX_CUES:
        raise Problem("字幕条目过多；请分段处理。")
    if all(x["start"] is None for x in rows):
        return rows
    if any(x["start"] is None for x in rows):
        raise Problem("混有定时和无时间句子，请拆分或手动核对。")
    if any(row["end"] is not None and row["end"] <= row["start"] for row in rows):
        raise Problem("字幕结束时间不晚于开始时间，请修正后重试。")
    if any(b["start"] < a["start"] for a,b in zip(rows, rows[1:])):
        warnings.append("原字幕时间不递增，现按实际时间排序；请核对顺序。")
        rows.sort(key=lambda r:r["start"])
    if any(a["end"] is not None and a["end"] > b["start"] + 0.001 for a,b in zip(rows, rows[1:])):
        warnings.append("原字幕有重叠（可能是合唱、翻译或重复字幕）；已保留原始区间。制作同步课前人工确定主唱、拆合窗口，不可擅改歌词。")
    return rows


def subtitles(path, duration=None):
    text = read_text(path).replace("\r\n", "\n").replace("\r", "\n")
    if "\x00" in text or len(text) > MAX_CHARS:
        raise Problem("字幕文本包含空字节或过长。")
    ext = path.suffix.lower()
    warnings, rows = [], []
    if ext == ".txt":
        rows = [supplied(s.strip()) for s in text.splitlines() if s.strip()]
        warnings.append("纯文本没有时间轴。请听原音对齐；未对齐时只做手动翻句，不可均分时长当时间戳。")
    elif ext == ".lrc":
        offsets = re.findall(r"(?im)^\s*\[offset:\s*([+-]?\d+)\s*\]", text)
        if len(set(offsets)) > 1:
            raise Problem("LRC 含冲突的 offset；请先核对。")
        offset = int(offsets[0])/1000 if offsets else 0
        if offset:
            warnings.append("已应用标准 LRC offset（正值提前显示）。请按实际音频试听确认。")
        events = []
        for n, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or re.match(r"^\[[a-z][a-z0-9_-]*:",line,re.I):
                continue
            times = list(re.finditer(LRC,line))
            if not times or times[0].start() != 0:
                if line: warnings.append(f"LRC 第 {n} 行没有行首时间标签，未作为同步歌词导入。")
                continue
            if any(l.end() != r.start() for l,r in zip(times,times[1:])):
                raise Problem(f"LRC 第 {n} 行时间戳不连续，请核对。")
            body = bare(line[times[-1].end():])
            for m in times:
                if int(m.group(2))>=60:
                    raise Problem(f"LRC 第 {n} 行秒数错误。")
                t=int(m.group(1))*60+int(m.group(2))+int((m.group(3) or "").ljust(3,"0"))/1000
                events.append((max(0,round(t-offset,3)),body))
                if len(events)>MAX_CUES: raise Problem("LRC 条目过多。")
        from bisect import bisect_right
        stamps = sorted(set(t for t,_ in events))
        for t, body in sorted(events,key=lambda x:x[0]):
            if not body: continue
            j=bisect_right(stamps,t)
            # A timestamp is a real attack, not an observed end-of-phonation.
            end = stamps[j] if j<len(stamps) else (duration if duration and duration>t else None)
            rows.append(supplied(body,t,end))
        warnings.append("LRC 句尾是下一标签（最后可用媒体结尾）定义的播放窗口，不是实测的收音时刻；尾句缺结束时间时保留 null。")
    elif ext in (".srt", ".vtt"):
        for block in re.split(r"\n[ \t]*\n", text.strip()):
            lines=block.splitlines()
            if not lines: continue
            head=lines[0].strip()
            if ext==".vtt" and (head.startswith(("WEBVTT","NOTE ","NOTE\t","STYLE","REGION")) or head=="NOTE"): continue
            k=next((i for i,s in enumerate(lines[:2]) if "-->" in s), None)
            if k is None:
                raise Problem("有不含时间行的字幕块，请检查格式。")
            left,right=lines[k].split("-->",1)
            if not right.strip(): raise Problem("缺少字幕结束时间。")
            start,end=clock(left),clock(right.split()[0])
            body=bare(" ".join(s.strip() for s in lines[k+1:] if s.strip()))
            if body: rows.append(supplied(body,start,end))
    else:
        raise Problem("不支持的歌词文件；请选择 .srt、.vtt、.lrc 或 .txt。")
    return clean_cues(rows,warnings), warnings


def choose_lyrics(media, explicit, no_sidecar):
    if explicit:
        source=Path(explicit)
        if not source.is_file(): raise Problem("指定的歌词文件不存在。")
        if source.suffix.lower() not in SIDE: raise Problem("歌词文件扩展名不支持。")
        return source
    if media.suffix.lower() in SIDE: return media
    if no_sidecar: return None
    # Avoid reading unrelated files: only exact same-stem siblings.
    hits=[media.with_suffix(ext) for ext in SIDE if media.with_suffix(ext).is_file()]
    if len(hits)>1: raise Problem("发现多个同名歌词文件，请用 --lyrics 明确选择。")
    return hits[0] if hits else None


def probe_duration(path):
    try:
        import av
        with path.open("rb") as f, av.open(f, options={"format_whitelist":DEMUXERS,"protocol_whitelist":"pipe"}) as c:
            if c.duration and c.duration>0: return c.duration/av.time_base  # keep presentation precision until display
    except (ImportError,OSError,ValueError):
        pass
    return None


def decode_audio(path):
    import av
    import numpy as np
    chunks=[]
    count=0
    with path.open("rb") as f, av.open(f, options={"format_whitelist":DEMUXERS,"protocol_whitelist":"pipe"}) as c:
        if not c.streams.audio: raise Problem("此文件没有可解码的音轨。")
        if c.duration and c.duration/av.time_base>MAX_SECONDS:
            raise Problem("单次最多 45 分钟，请拆成歌曲或段落。")
        audio=c.streams.audio[0]
        # MOV/MP4 edit lists can leave decoded codec padding past the displayed end.
        # Keep media-relative PTS (including real leading silence), but never present
        # padding past a known container presentation duration as a lyric interval.
        presentation_limit = (round(c.duration * RATE / av.time_base)
                              if c.duration and c.duration > 0
                              and "mov" in c.format.name.split(",") else None)
        if not c.start_time: origin=0
        else: origin=c.start_time/av.time_base
        resampler=av.AudioResampler(format="s16",layout="mono",rate=RATE)
        def add(frame):
            nonlocal count
            samples=frame.to_ndarray().reshape(-1)
            desired=round((frame.time-origin)*RATE) if frame.time is not None else count
            gap=desired-count
            if abs(gap)<RATE//200: gap=0
            if desired+len(samples)>RATE*MAX_SECONDS or count+max(gap,0)+len(samples)>RATE*MAX_SECONDS:
                raise Problem("音轨过长；请先裁出歌曲。")
            if gap>0:
                chunks.append(np.zeros(gap,dtype=np.int16)); count+=gap
            if gap<0: samples=samples[min(-gap,len(samples)):]
            if len(samples):
                chunks.append(samples);count+=len(samples)
        for frame in c.decode(audio):
            for out in resampler.resample(frame): add(out)
        for out in resampler.resample(None): add(out)
    if not count: raise Problem("音轨为空。")
    data=np.concatenate(chunks)
    del chunks
    if presentation_limit is not None:
        data=data[:presentation_limit]
    if not len(data): raise Problem("媒体的有效播放区间没有音轨。")
    if np.max(data)==0 and np.min(data)==0: raise Problem("整条音轨为数字静音；没有可听写的人声。")
    return data.astype(np.float32)/32768.0


def asr(path,args):
    if not args.allow_download:
        os.environ["HF_HUB_OFFLINE"]="1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"]="1"
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise Problem("当前 Python 未装 faster-whisper。可用宿主原生听音，或提供同名日语字幕。若要单独配置，请在独立环境中安装 requirements-asr.txt。") from e
    if args.model.endswith(".en"): raise Problem("不能用英语专用模型听写日语。")
    samples=decode_audio(path)
    try:
        model=WhisperModel(args.model,device=args.device,
            compute_type="int8" if args.device=="cpu" else "float16",
            cpu_threads=max(1,min(8,os.cpu_count() or 2)),local_files_only=not args.allow_download)
    except Exception as e:
        raise Problem(f"模型不可用（{type(e).__name__}）。可传现有 CTranslate2 模型目录，或经用户同意后使用 --allow-download。若 GPU 启动失败，改用默认 CPU。") from e
    seq,_info=model.transcribe(samples,language="ja",task="transcribe",beam_size=5,
                              condition_on_previous_text=False,vad_filter=False,without_timestamps=False)
    rows=[]
    for seg in seq:
        text=seg.text.strip()
        a=max(0.0,float(seg.start));b=min(len(samples)/RATE,float(seg.end))
        if not text or b<=a+0.001: continue
        if not math.isfinite(a) or not math.isfinite(b): continue
        low=seg.avg_logprob< -1 or seg.no_speech_prob>=0.5 or seg.compression_ratio>2.4
        rows.append(dict(text=text,start=round(a,3),end=round(b,3),confidence="low" if low else "unreviewed"))
    warnings=["本机日语 ASR 草稿，不是官方歌词；人声/伴奏、双人合唱、同音词、拉长音和外语段都可能听错。回听或对照用户提供的歌词后再做解析。",
              "ASR 只有句级估计范围，不提供逐字卡拉 OK 时码；low 是复核提示，unreviewed 不是已确认。"]
    return clean_cues(rows,warnings),warnings


def save_json(path,obj,replace=False):
    if not path.parent.is_dir(): raise Problem("输出目录不存在，请先创建。")
    encoded=(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)+"\n").encode("utf-8")
    if not replace:
        with path.open("xb") as out: out.write(encoded)
        return
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
            tmp=Path(out.name);out.write(encoded)
        os.replace(tmp,path)
    finally:
        if tmp and tmp.exists(): tmp.unlink()


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path,help="本地音频/视频或 SRT、VTT、LRC、TXT")
    p.add_argument("--out",type=Path,required=True,help="输出 UTF-8 JSON 草稿")
    p.add_argument("--lyrics",help="优先使用明确提供的日语歌词/字幕")
    p.add_argument("--no-sidecar",action="store_true",help="不查找同名字幕（单测 ASR 用）")
    p.add_argument("--model",default="small",help="现有 faster-whisper 模型名或本地 CTranslate2 目录（默认 small）")
    p.add_argument("--device",choices=("cpu","cuda"),default="cpu")
    p.add_argument("--allow-download",action="store_true",help="经用户许可，可下载本地缺少的模型；不会上传音频")
    p.add_argument("--force",action="store_true",help="允许替换既有 JSON 输出（不能改写输入）")
    args=p.parse_args(argv)
    try:
        inp=args.input
        if not inp.is_file(): raise Problem("输入文件不存在；只接受本地文件。")
        if inp.suffix.lower() not in SIDE and inp.suffix.lower() not in MEDIA: raise Problem("不支持此扩展名。可转为 WAV、MP3、M4A、MP4、WebM，或提供日语字幕。")
        source=choose_lyrics(inp,args.lyrics,args.no_sidecar)
        if args.out.suffix.lower()!=".json": raise Problem("输出必须是 .json，避免改写媒体/字幕。")
        if any(args.out.exists() and f.samefile(args.out) for f in (inp,source) if f): raise Problem("不可覆盖原始输入。")
        if args.out.exists() and not args.force: raise Problem("输出已存在；请换文件名或显式使用 --force。")
        is_media=inp.suffix.lower() in MEDIA
        if source:
            typ=source.suffix.lower()[1:]
            dur=probe_duration(inp) if is_media and typ=="lrc" else None
            rows,warnings=subtitles(source,dur)
        elif is_media:
            rows,warnings=asr(inp,args);typ="faster-whisper"
        else: raise Problem("缺少字幕或媒体。")
        save_json(args.out,dict(schemaVersion=1,title=inp.stem,mediaPath=inp.name if is_media else None,source=typ,
                                warnings=warnings,lines=rows),args.force)
        print(f"OK: {len(rows)} segments ({typ}).");return 0
    except KeyboardInterrupt:
        print("取消。",file=sys.stderr);return 130
    except (ValueError,OSError,RuntimeError,ImportError) as e:
        print("转录未完成："+str(e),file=sys.stderr);return 2


if __name__ == "__main__":
    sys.exit(main())

