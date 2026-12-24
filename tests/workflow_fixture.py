"""Regression-fixture adapter for the public prepare/review/export workflow.

Only used on known, synthetic, temporary test cases. Never accept an actual
lesson with this helper: visual judgment and independent timing are not
properties that a populated review.json can establish.
"""
import json
import os
import subprocess
import tempfile
from pathlib import Path


def accept_fixture_samples(sample_dir):
    from PIL import Image

    review = sample_dir / "review.json"
    data = json.loads(review.read_text(encoding="utf-8"))
    frames = sorted(sample_dir.rglob("*.png"))
    assert frames, "preflight didn't write any inspectable PNG"
    for frame in frames:
        with Image.open(frame) as image:
            image.load()
            assert image.width > 0 and image.height > 0, frame
    data["decision"] = "accept"
    for key in data["checks"]:
        data["checks"][key] = ("Synthetic fixture, not a visual-review oracle: "
                               f"{key} has dedicated assertions on the fixture/output in this suite.")
    review.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return review


def checked_cli(args, *, timeout=120, encoding=None):
    """Use actual subprocesses. Return the *first* failed stage for negative tests."""
    argv = [str(a) for a in args]
    i = argv.index("--output")
    base = argv[:i] + argv[i+2:]
    def run(cmd):
        return subprocess.run(cmd, capture_output=True, timeout=timeout, encoding=encoding,
                              env=dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1"))
    with tempfile.TemporaryDirectory(prefix="synthetic-jss-qc-") as wd:
        wd = Path(wd)
        lock, samples = wd / "layout.json", wd / "samples"
        pre = run([*base, "--preflight-only", "--save-layout-plan", str(lock),
                   "--sample-dir", str(samples)])
        if pre.returncode != 0:
            return pre
        review = accept_fixture_samples(samples)
        return run([*argv, "--use-layout-plan", str(lock), "--review-file", str(review)])


def checked_api(lesson, source, dest, **kwargs):
    from render_video import render
    with tempfile.TemporaryDirectory(prefix="synthetic-jss-api-") as wd:
        wd = Path(wd)
        lock, samples = wd / "layout.json", wd / "samples"
        render(lesson, source, None, **kwargs, preflight_only=True, save_layout_plan=lock,
               sample_dir=samples)
        return render(lesson, source, dest, **kwargs, use_layout_plan=lock,
                      review_file=accept_fixture_samples(samples))
