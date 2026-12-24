"""Local, bounded evidence for the official renderer. No lyric text or media are uploaded."""
from bisect import bisect_right, bisect_left
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import shutil
import tempfile

from build_lesson import check_path
from PIL import Image, ImageChops, ImageStat


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read_record(path):
    with check_path(path).open("rb") as src:
        raw = src.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("Review/plan JSON exceeds 8 MiB.")
    return json.loads(raw.decode("utf-8-sig")), hashlib.sha256(raw).hexdigest()


def read_json(path):
    return read_record(path)[0]


def save_new(path, data):
    dest = check_path(path)
    # A same-volume fully-written file is linked into place; never replace.
    with tempfile.TemporaryDirectory(dir=dest.parent) as td:
        tmp = Path(td) / "new"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if os.name == "nt":
            os.rename(tmp, dest)  # Windows rename is atomic and refuses existing paths.
        else:
            os.link(tmp, dest)


def sampled_frames(lesson, plan, events, ft, duration):
    """Choose actual presentation-frame indices, incl. adjacent frames at high-risk changes."""
    times = ft if ft is not None else [i / 30 for i in range(math.ceil(duration * 30 - 1e-6))]
    ticks = [math.floor(t * 1e6 + 1e-6) for t in times]
    if not times or not events:
        raise ValueError("No representative pictures/teaching events available.")
    at = [bisect_left(ticks, t) for t, _ in events]
    if any(a >= len(times) for a in at):
        raise ValueError("A reviewed change has no source picture.")
    reasons = {}
    def add(i, label):
        if 0 <= i < len(times):
            reasons.setdefault(i, set()).add(label)
    def event(j, label):
        start = at[j]
        stop = at[j+1] if j+1 < len(at) else len(times)
        for i, suffix in ((start-1, "before"), (start, "at"), (min(stop-1,start+1), "after")):
            add(i, label + "-" + suffix)
    add(0, "intro"); add(len(times)-1, "tail")
    for q in (1, 2, 3):
        add(min(len(times)-1,bisect_left(times,times[0]+(times[-1]-times[0])*q/4)), "quarter-" + str(q))
    for j, label in [(0,"first"), (len(events)-1,"last")]:
        event(j, label)
    heights = [plan.layouts[slots[0]][1][-1] for _, slots in events]
    event(max(range(len(heights)), key=heights.__getitem__), "tallest-card")
    event(min(range(len(heights)), key=heights.__getitem__), "shortest-card")
    widths = [plan.report["selectedNaturalWidths"][slots[0]] for _, slots in events]
    event(max(range(len(widths)), key=widths.__getitem__), "widest-line")
    event(min(range(len(widths)), key=widths.__getitem__), "narrowest-line")
    if len(at) > 1:
        event(1, "first-change")
        event(1 + min(range(len(at)-1), key=lambda j: at[j+1]-at[j]), "fast-change")
    groups = {}
    for j, (_, slots) in enumerate(events):
        text = "".join(lesson["lines"][slots[0]]["text"].split())
        groups.setdefault(text, []).append(j)
    repeats = [group for group in groups.values() if len(group) > 1]
    if repeats:
        group = max(repeats, key=lambda ids: (len(ids), ids[-1]-ids[0]))
        for j in (group[0], group[-1]):
            event(j, "repeated-occurrence")
        event(max(group[-1] for group in repeats), "last-repeat")
    rows = []
    for i, why in sorted(reasons.items()):
        j = max(0, bisect_right(at, i)-1)
        current, next_ = events[j][1]
        rows.append(dict(frame=i, seconds=times[i], reasons=sorted(why), currentCard=current+1,
                         nextCard=(next_+1 if next_ is not None and plan.report["selectedMode"]=="stacked" else None)))
    return rows


def frame_filter(rows):
    # Trim after select, never change selection via seek/CFR or guess frame numbers.
    ids = [int(r["frame"]) for r in rows]
    return "select='" + "+".join("eq(n,%d)" % i for i in ids) + "',scale=w='min(960,iw)':h=-2:flags=area"


def extract_from_file(ffmpeg, source, source_map, rows, prefix):
    from render_video import _run
    _run([ffmpeg, "-v","error","-nostdin","-n","-protocol_whitelist","file","-i",str(source),
          "-map",source_map,"-an","-sn","-dn","-vf",frame_filter(rows),"-fps_mode","passthrough",
          "-frames:v",str(len(rows)),"-threads:v","1",str(prefix)+"-%03d.png"])


def make_samples(output_dir, full_plan, rows, make_images):
    out = check_path(output_dir)
    out.mkdir(exist_ok=False)  # Never adopt or overwrite a partially populated directory.
    try:
        make_images(out, rows)
        for number, row in enumerate(rows,1):
            for key in ("source","preview"):
                name = f"{key}-{number:03d}.png"
                path = out/name
                if not path.is_file(): raise ValueError(f"Missing sampled frame: {name}")
                row[key+"File"] = name
                row[key+"Sha256"] = digest(path)
        full_plan["sampleEvidence"] = {"schema":1,"rows":rows}
        review = dict(planId=full_plan["layoutPlan"]["planId"], sampleSetId=sample_id(rows), decision="pending",
                      checks={key:"" for key in CHECKS})
        save_new(out/"review.json", review)
    except BaseException:
        shutil.rmtree(out)
        raise


def sample_id(rows):
    return hashlib.sha256(json.dumps(rows,sort_keys=True,separators=(",",":")).encode()).hexdigest()


CHECKS = ("songAndRepeatedSections","cardAndSourcePlacement","burnedSubtitles","cueTransitions")


def load_review(locked, review_file, expected_rows):
    if review_file is None: raise ValueError("Final export requires --review-file DIR/review.json; inspect paired source/preview frames first.")
    review_path=check_path(review_file)
    review, review_sha=read_record(review_path)
    ev = locked.get("sampleEvidence", {})
    rows=ev.get("rows") if isinstance(ev,dict) else None
    if not isinstance(rows,list) or len(rows)!=len(expected_rows):
        raise ValueError("Missing/stale sample evidence. Run --preflight-only --save-layout-plan PLAN --sample-dir NEW_DIR.")
    if not isinstance(review,dict) or review.get("planId") != locked["layoutPlan"]["planId"] or review.get("decision")!="accept" or review.get("sampleSetId")!=sample_id(rows):
        raise ValueError("Visual review is pending or belongs to another plan. Inspect the sampled pictures and their recording before accepting.")
    checks=review.get("checks")
    if not isinstance(checks,dict) or set(checks)!=set(CHECKS) or any(not isinstance(v,str) or not 4<=len(v.strip())<=2000 for v in checks.values()):
        raise ValueError("Record a concrete observation for each review item, including repeated lyrics, audible switches, faces and old subtitles.")
    observations = [" ".join(v.lower().split()).strip(" .!?。！") for v in checks.values()]
    boilerplate = {"looks good","passed","pass","done","approved","n/a","todo","pending","placeholder",
                   "全部通过","检查通过","全部正常","没有问题","没问题","已完成","待填写"}
    if len(set(observations))==1 or any(v in boilerplate for v in observations):
        raise ValueError("A generic approval is not a sample review. Give separate, concrete observations for each item.")
    for n,(row,expected) in enumerate(zip(rows,expected_rows),1):
        if not isinstance(row,dict) or any(row.get(k)!=v for k,v in expected.items()):
            raise ValueError("Sample indices/cues differ from the authoritative plan; redo preflight.")
        for kind in ("source","preview"):
            name=f"{kind}-{n:03d}.png"
            if row.get(kind+"File")!=name or digest(check_path(review_path.parent/name))!=row.get(kind+"Sha256"):
                raise ValueError("Review image missing/changed: "+name)
    return rows, review_path.parent, review_sha


def check_encoded_frames(ffmpeg, candidate, rows, sample_dir, tmpdir):
    """Compare reviewed composite with *decoded* output at exact master frame indices."""
    with tempfile.TemporaryDirectory(dir=tmpdir) as temp:
        extract_from_file(ffmpeg,candidate,"0:v:0",rows,Path(temp)/"actual")
        worst=0.0; worst_tile=0.0
        for i,row in enumerate(rows,1):
            raw=check_path(sample_dir/row["previewFile"]).read_bytes()
            if hashlib.sha256(raw).hexdigest()!=row["previewSha256"]:
                raise ValueError("Reviewed image changed during export; review again.")
            with Image.open(BytesIO(raw)) as prev, Image.open(Path(temp)/f"actual-{i:03d}.png") as got:
                if prev.size!=got.size: raise ValueError("Final sample dimensions differ from preview.")
                delta = ImageChops.difference(prev.convert("RGB"), got.convert("RGB"))
                w,h=delta.size
                mean=sum(ImageStat.Stat(delta).mean)/3
                tile=max(sum(ImageStat.Stat(delta.crop((x,y,min(w,x+64),min(h,y+64)))).mean)/3
                         for y in range(0,h,64) for x in range(0,w,64))
                worst=max(worst,mean); worst_tile=max(worst_tile,tile)
                # Compression and an RGB conversion roundtrip may introduce small differences.
                if mean>4 or tile>12:
                    raise ValueError(f"Encoded frame {row['frame']} differs from reviewed preview (mean {mean:.2f}, max tile {tile:.2f}); not delivered.")
        return dict(sampleSetId=sample_id(rows),decodedSampleFramesCompared=len(rows),maxMeanRgbError=round(worst,3),
                    maxTileMeanRgbError=round(worst_tile,3),visualReview="reviewer-attested-not-automatic-face-or-lyric-recognition")
