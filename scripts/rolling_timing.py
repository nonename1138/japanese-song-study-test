"""Atomic two-card teaching rail. Indexes identify rendered lyric *segments*, not parity."""
from fractions import Fraction
import math


def rolling_events(lines, timed, clock=None, *, stats=None, error=ValueError):
    """Return atomic (presentation tick, (current, upcoming)) states.

    Original-media evidence is attached by check_lyric_coverage. A generic cue
    can stage a draft layout; it does not count as independently timed audio.
    Report any such transition so the final renderer can refuse unverified export.
    """
    if len(lines) != len(timed):
        raise error("Card timing mask must match the lesson.")
    active = [i for i, ok in enumerate(timed) if ok]
    events = []
    counts = dict(nextFirstWordSwitches=0, reviewedCueFallbacks=0,
                  previewCueFallbacks=0, verifiedOverlapHolds=0, previewOnlyCards=[])
    tick_of = clock or (lambda seconds: math.ceil(Fraction(str(seconds)) * 1000))
    def onset(row):
        for key in ("firstWordStart", "reviewedCueStart", "start"):
            value = row.get(key)
            if value is not None:
                return key, value
        raise error("No usable onset for this card.")
    for n, i in enumerate(active):
        following = active[n + 1] if n + 1 < len(active) else None
        if n == 0:
            # Prime the reading rail through the intro; keep last real card to EOF.
            tick = 0
        else:
            old = lines[active[n-1]]
            row = lines[i]
            if old.get("vocalOverlap") == "unresolved":
                raise error(f"Card {active[n-1]+1}: unresolved vocal overlap; review its release.")
            source, when = onset(row)
            if not onset(old)[1] < when:
                raise error(f"Card {i+1}: sung onsets are out of order; review the cues.")
            if source == "firstWordStart":
                counts["nextFirstWordSwitches"] += 1
            elif source == "reviewedCueStart":
                counts["reviewedCueFallbacks"] += 1
            else:
                counts["previewCueFallbacks"] += 1
                counts["previewOnlyCards"].append(i+1)
            if old.get("vocalEndKind") == "sustained-vocal-release":
                release = old["vocalEnd"]
                if release > when:
                    when = release
                    counts["verifiedOverlapHolds"] += 1
            # Two simultaneous voices fit (both already visible); three concurrent
            # rows or an incoming card that can no longer be current do not.
            end = row.get("end")
            if row.get("vocalEndKind") == "sustained-vocal-release":
                end = max(end, row["vocalEnd"]) if end is not None else row["vocalEnd"]
            if ((following is not None and when >= onset(lines[following])[1])
                    or (end is not None and when >= end)):
                raise error(f"Card {i+1}: onset/overlap leaves no current singing interval; review split or cues.")
            tick = tick_of(when)
            # The real master callback returns microsecond PTS; a VFR gap
            # must not first promote a row on a frame after its singing ends.
            if clock is not None and end is not None and tick >= math.ceil(Fraction(str(end))*1_000_000):
                raise error(f"Card {i+1}: no presentation frame remains in its singing interval.")
            if tick <= events[-1][0]:
                raise error(f"Card {i+1}: successive rolls share or reverse a presentation frame; review timing.")
        events.append((tick, (i, following)))
    if stats is not None:
        counts["timingAssurance"] = ("layout-preview-only" if counts["previewCueFallbacks"]
                                      else "reviewed-cue-fallback" if counts["reviewedCueFallbacks"]
                                      else "first-word-verified" if len(active)>1 else "no-switch")
        stats.update(counts)
    return events
