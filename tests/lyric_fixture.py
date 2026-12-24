"""Independent synthetic evidence used only by the regression tests."""
import hashlib
import json


ORIGINAL_FIXTURE_TEXTS = (
    "地図をたたんで、窓を開ける。",
    "雨がやんだら、角を曲がろう。",
)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")
    return path


def write_checklist(path, media, expected, reviewed_cues=None):
    """Expected text comes from the original fixture, not the cards under test."""
    return write_json(path, {
        "schemaVersion": 1,
        "recording": "Independent original local regression recording (edition 1)",
        "mediaSha256": hashlib.sha256(media.read_bytes()).hexdigest(),
        "source": {"type": "original", "reference": "Original fixed unit-test evidence"},
        "occurrences": [
            {"id": f"L{i:03d}", "text": text, **({"verifiedStart": reviewed_cues[i-1][0],
                "verifiedEnd": reviewed_cues[i-1][1]} if reviewed_cues is not None else {})}
            for i, text in enumerate(expected, 1)
        ],
    })
