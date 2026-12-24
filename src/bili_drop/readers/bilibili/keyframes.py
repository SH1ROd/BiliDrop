"""Keyframe extraction: scene-change + chapter + danmaku-peak fusion, Pillow compression & dHash dedup."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from .extract import format_timestamp

_SHOWINFO_PTS_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")


def write_netscape_cookies(cookie_header: str, domain: str, path: Path) -> None:
    dom = "." + domain.lstrip(".")
    lines = ["# Netscape HTTP Cookie File"]
    for part in (cookie_header or "").split(";"):
        p = part.strip()
        if "=" not in p:
            continue
        name, val = p.split("=", 1)
        name, val = name.strip(), val.strip()
        if not name or "\n" in name or "\r" in name or "\n" in val or "\r" in val:
            continue
        lines.append(f"{dom}\tTRUE\t/\tTRUE\t0\t{name}\t{val}")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except Exception:
        path.unlink(missing_ok=True)
        raise


def compute_dhash(image_path: Path, hash_size: int = 8) -> int:
    """Compute a 64-bit difference hash (dHash) for near-duplicate frame filtering."""
    with Image.open(image_path) as img:
        gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
        pixels = list(gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata())
    bits = 0
    for row in range(hash_size):
        offset = row * (hash_size + 1)
        for col in range(hash_size):
            bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
    return bits


def hamming_distance(h1: int, h2: int) -> int:
    return (h1 ^ h2).bit_count()


def compress_frame(src: Path, dst: Path, *, max_width: int = 720, quality: int = 75) -> int:
    with Image.open(src) as img:
        rgb = img.convert("RGB")
        if rgb.width > max_width:
            ratio = max_width / float(rgb.width)
            rgb = rgb.resize((max_width, max(1, int(rgb.height * ratio))), Image.Resampling.LANCZOS)
        dst.parent.mkdir(parents=True, exist_ok=True)
        rgb.save(dst, format="JPEG", quality=quality, optimize=True)
    return dst.stat().st_size


def deduplicate_candidates(
    candidates: list[dict[str, Any]],
    *,
    max_frames: int = 8,
    min_hamming: int = 6,
    min_gap_seconds: int = 8,
) -> list[dict[str, Any]]:
    """Filter near-duplicate frames (dHash + temporal gap) and spread evenly if over budget."""
    kept: list[dict[str, Any]] = []
    seen_hashes: list[int] = []
    for cand in sorted(candidates, key=lambda c: int(c.get("seconds") or 0)):
        sec = int(cand.get("seconds") or 0)
        if kept and abs(sec - int(kept[-1]["seconds"])) < min_gap_seconds:
            continue
        p = Path(cand["tmp_path"])
        try:
            dh = compute_dhash(p)
        except Exception:
            continue
        if any(hamming_distance(dh, h) < min_hamming for h in seen_hashes):
            continue
        seen_hashes.append(dh)
        kept.append(cand)

    if len(kept) <= max_frames:
        return kept
    step = len(kept) / float(max_frames)
    return [kept[int(i * step)] for i in range(max_frames)]


def extract_keyframes(
    video_url: str,
    out_dir: Path,
    *,
    duration_sec: int = 0,
    chapters: Optional[list[dict[str, Any]]] = None,
    danmaku_peaks: Optional[list[dict[str, Any]]] = None,
    max_frames: int = 8,
    scene_threshold: float = 0.28,
    cookie_header: str = "",
) -> tuple[list[dict[str, Any]], str]:
    """Download low-res video via yt-dlp and extract deduplicated, compressed keyframes."""
    ytdlp = shutil.which("yt-dlp")
    ffmpeg = shutil.which("ffmpeg")
    if not ytdlp or not ffmpeg:
        return [], "skipped (yt-dlp or ffmpeg not found)"

    frames_dir = out_dir / "keyframes"
    frames_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="bilidrop_kf_") as tmp_str:
        tmp_dir = Path(tmp_str)
        vid_tpl = str(tmp_dir / "video.%(ext)s")
        cmd = [
            ytdlp,
            "--no-playlist",
            "--no-exec",
            "--no-warnings",
            "--no-progress",
            "--max-filesize",
            "350M",
            "-f",
            "worstvideo[height>=360][ext=mp4]/worstvideo[height>=360]/worst[ext=mp4]/worst",
            "--add-header",
            "Referer:https://www.bilibili.com/",
            "-o",
            vid_tpl,
        ]
        jar_path: Optional[Path] = None
        if cookie_header:
            jar_path = tmp_dir / "cookies.txt"
            write_netscape_cookies(cookie_header, "bilibili.com", jar_path)
            cmd.extend(["--cookies", str(jar_path)])
        cmd.append(video_url)

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240, check=False)
        except subprocess.TimeoutExpired:
            return [], "video_download_timeout"
        finally:
            if jar_path:
                with contextlib.suppress(OSError):
                    jar_path.unlink(missing_ok=True)

        vid_files = [
            p
            for p in tmp_dir.iterdir()
            if p.is_file() and p.name.startswith("video.") and not p.name.endswith((".part", ".ytdl"))
        ]
        if proc.returncode != 0 or not vid_files:
            return [], f"video_download_failed (code={proc.returncode})"
        vid_path = vid_files[0]

        raw_dir = tmp_dir / "raw"
        raw_dir.mkdir(exist_ok=True)
        candidates: list[dict[str, Any]] = []

        # 1. Scene-change detection
        scene_cmd = [
            ffmpeg,
            "-y",
            "-nostdin",
            "-i",
            str(vid_path),
            "-vf",
            f"select='gt(scene,{scene_threshold})',scale=720:-1,showinfo",
            "-vsync",
            "vfr",
            "-frames:v",
            "24",
            "-q:v",
            "5",
            str(raw_dir / "scene_%03d.jpg"),
        ]
        try:
            res = subprocess.run(scene_cmd, capture_output=True, text=True, timeout=180, check=False)
            pts_list = [float(m) for m in _SHOWINFO_PTS_RE.findall(res.stderr or "")]
            scene_files = sorted(raw_dir.glob("scene_*.jpg"))
            for idx, sf in enumerate(scene_files):
                ts = int(pts_list[idx]) if idx < len(pts_list) else 0
                candidates.append({"tmp_path": str(sf), "seconds": ts, "reason": "scene"})
        except subprocess.TimeoutExpired:
            pass

        # 2. Anchor frames from chapters & top danmaku peaks (seek fast with -ss before -i)
        anchor_points: list[tuple[int, str]] = []
        for ch in (chapters or [])[:6]:
            s = int(ch.get("start_sec") or 0)
            if s > 2:
                anchor_points.append((s + 2, f"chapter:{ch.get('title', '')[:20]}"))
        for pk in (danmaku_peaks or [])[:4]:
            s = int(pk.get("start_sec") or 0)
            if s > 2:
                anchor_points.append((s + 3, "danmaku_peak"))

        # 3. Fallback interval timestamps if still sparse
        if len(candidates) + len(anchor_points) < max_frames:
            dur = max(15, duration_sec or 60)
            step = dur / float(max_frames + 1)
            for i in range(1, max_frames + 1):
                anchor_points.append((int(step * i), "interval"))

        for idx, (sec, reason) in enumerate(anchor_points[:14], 1):
            out_img = raw_dir / f"anchor_{idx:02d}_{sec}s.jpg"
            ff_cmd = [
                ffmpeg,
                "-y",
                "-nostdin",
                "-ss",
                str(sec),
                "-i",
                str(vid_path),
                "-frames:v",
                "1",
                "-vf",
                "scale=720:-1",
                "-q:v",
                "5",
                str(out_img),
            ]
            try:
                subprocess.run(ff_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25, check=False)
            except subprocess.TimeoutExpired:
                continue
            if out_img.is_file() and out_img.stat().st_size > 0:
                candidates.append({"tmp_path": str(out_img), "seconds": sec, "reason": reason})

        selected = deduplicate_candidates(candidates, max_frames=max_frames)
        extracted: list[dict[str, Any]] = []
        for idx, item in enumerate(selected, 1):
            sec = int(item["seconds"])
            dst = frames_dir / f"frame_{idx:02d}_{sec}s.jpg"
            size_bytes = compress_frame(Path(item["tmp_path"]), dst)
            extracted.append(
                {
                    "index": idx,
                    "path": str(dst),
                    "filename": dst.name,
                    "seconds": sec,
                    "timestamp": format_timestamp(sec),
                    "reason": item["reason"],
                    "size_bytes": size_bytes,
                }
            )
        return extracted, f"ok ({len(extracted)}/{len(candidates)} candidates)"
