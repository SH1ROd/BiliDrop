"""Offline tests for silence-aware audio splitting, danmaku peak detection, link extraction & dHash dedup."""

from __future__ import annotations

import zlib
from pathlib import Path

from PIL import Image, ImageDraw

from bili_drop.media.long_audio import plan_splits
from bili_drop.readers.bilibili.extract import (
    compute_danmaku_peaks,
    extract_links_from_text,
    parse_danmaku_xml,
)
from bili_drop.readers.bilibili.keyframes import compute_dhash, deduplicate_candidates, hamming_distance


def test_plan_splits_prefers_silences_and_respects_cap():
    silences = [(40.0, 0.5), (92.0, 1.4), (150.0, 0.6), (186.0, 1.8), (275.0, 1.1)]
    segs = plan_splits(300.0, 105.0, silences)
    assert segs[0][0] == 0.0
    assert segs[-1][1] == 300.0
    # Must cut on silence at 92.0s instead of hard 105.0s
    assert segs[0][1] == 92.0
    for start, end in segs:
        assert end - start <= 105.0 + 1e-6
    # Contiguous coverage
    for (s1, e1), (s2, e2) in zip(segs, segs[1:]):
        assert abs(e1 - s2) < 1e-6


def test_plan_splits_short_audio_single_chunk():
    assert plan_splits(80.0, 105.0, []) == [(0.0, 80.0)]


def test_danmaku_deflate_and_peaks():
    xml_text = """<?xml version="1.0" encoding="UTF-8"?><i>
      <d p="5.2,1,25,16777215,1700000000,0,a,1">前排</d>
      <d p="61.0,1,25,16777215,1700000001,0,b,2">高能预警</d>
      <d p="62.5,1,25,16777215,1700000002,0,c,3">高能预警</d>
      <d p="64.0,1,25,16777215,1700000003,0,d,4">卧槽牛逼</d>
      <d p="68.0,1,25,16777215,1700000004,0,e,5">太强了</d>
      <d p="125.0,1,25,16777215,1700000005,0,f,6">课代表在哪</d>
    </i>"""
    raw_deflate = zlib.compress(xml_text.encode("utf-8"))[2:-4]
    items = parse_danmaku_xml(raw_deflate)
    assert len(items) == 6
    assert items[0]["timestamp"] == "00:05"

    peaks = compute_danmaku_peaks(items, bucket_seconds=15, top_k=2)
    assert any(p["start_sec"] == 60 and p["count"] == 4 and "高能预警" in p["sample_texts"] for p in peaks)


def test_extract_links_classification():
    desc = (
        "开源地址：github.com/example/demo-app 文档看 https://docs.example.com/guide "
        "网盘 https://pan.baidu.com/s/12345 忽略封面 https://i0.hdslb.com/bfs/test.jpg"
    )
    links = extract_links_from_text(desc)
    kinds = {lk["kind"] for lk in links}
    assert "github" in kinds
    assert "docs" in kinds
    assert "cloud_drive" in kinds
    assert all("hdslb.com" not in lk["url"] for lk in links)


def test_keyframe_dhash_deduplication(tmp_path: Path):
    def make_img(name: str, pattern: str) -> Path:
        p = tmp_path / name
        img = Image.new("RGB", (200, 120), "white")
        draw = ImageDraw.Draw(img)
        if pattern == "a":
            draw.rectangle([10, 10, 100, 110], fill="black")
        elif pattern == "b":
            draw.ellipse([80, 10, 190, 110], fill="navy")
            draw.line([0, 0, 200, 120], fill="red", width=8)
        img.save(p, "JPEG")
        return p

    img_a1 = make_img("a1.jpg", "a")
    img_a2 = make_img("a2.jpg", "a")
    img_b1 = make_img("b1.jpg", "b")

    assert hamming_distance(compute_dhash(img_a1), compute_dhash(img_a2)) == 0
    assert hamming_distance(compute_dhash(img_a1), compute_dhash(img_b1)) >= 6

    cands = [
        {"tmp_path": str(img_a1), "seconds": 10, "reason": "scene"},
        {"tmp_path": str(img_a2), "seconds": 30, "reason": "scene"},  # duplicate of a1
        {"tmp_path": str(img_b1), "seconds": 50, "reason": "scene"},
    ]
    kept = deduplicate_candidates(cands, max_frames=8)
    assert len(kept) == 2
    assert [c["seconds"] for c in kept] == [10, 50]
