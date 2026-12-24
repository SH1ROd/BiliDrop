"""Adaptive long-audio extraction, ffmpeg silencedetect splitting & bounded concurrent ASR."""

from __future__ import annotations

import concurrent.futures
import contextlib
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Optional

from ..ai.asr import ASRError, transcribe_wav_bytes
from ..config import Settings
from ..readers.bilibili.extract import format_timestamp
from ..readers.bilibili.keyframes import write_netscape_cookies
from ..security import validate_public_url

# Per-chunk duration ceilings (seconds) for 16 kHz mono 16-bit PCM WAV (~1.92 MB/min):
# DeepSeek ASR hard cap is 120s / 8 MiB -> 105s (~3.36 MB) is safe and fast.
DIALECT_CHUNK_SECONDS = {
    "deepseek": 105.0,
    "openai": 480.0,
}
MIN_CHUNK_SECONDS = 30.0
MAX_AUDIO_BYTES = 250_000_000
MAX_WORKERS = 3
DISK_CACHE_TTL_SECONDS = 7 * 86400

_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9]+(?:\.[0-9]+)?)")
_SILENCE_END_RE = re.compile(
    r"silence_end:\s*([0-9]+(?:\.[0-9]+)?)(?:\s*\|\s*silence_duration:\s*([0-9]+(?:\.[0-9]+)?))?"
)


class LongAudioError(RuntimeError):
    """Raised when audio download, splitting or chunked ASR fails."""


def chunk_seconds_for(dialect: str) -> float:
    return DIALECT_CHUNK_SECONDS.get((dialect or "").strip().lower(), 105.0)


def probe_duration(path: Path) -> float:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    try:
        r = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if r.returncode == 0:
            val = float((r.stdout or "").strip().splitlines()[0])
            return val if val > 0 else 0.0
    except Exception:
        pass
    return 0.0


def detect_silences(path: Path, *, noise_db: int = -32, min_dur: float = 0.45, timeout: float = 90.0) -> list[tuple[float, float]]:
    """Return `[(midpoint_sec, silence_duration_sec), ...]` via `ffmpeg silencedetect`."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return []
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-i",
        str(path),
        "-vn",
        "-af",
        f"silencedetect=noise={noise_db}dB:d={min_dur}",
        "-f",
        "null",
        "-",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except Exception:
        return []

    silences: list[tuple[float, float]] = []
    cur_start: Optional[float] = None
    for line in (r.stderr or "").splitlines():
        if m := _SILENCE_START_RE.search(line):
            cur_start = float(m.group(1))
        elif m := _SILENCE_END_RE.search(line):
            end = float(m.group(1))
            dur = float(m.group(2)) if m.group(2) else (end - cur_start if cur_start is not None else min_dur)
            start = cur_start if cur_start is not None else max(0.0, end - dur)
            silences.append(((start + end) * 0.5, max(0.0, dur)))
            cur_start = None
    return silences


def plan_splits(
    duration: float,
    max_chunk_s: float,
    silences: Optional[list[tuple[float, float]]] = None,
) -> list[tuple[float, float]]:
    """Plan `[(start_s, end_s), ...]` covering `[0, duration]` with every chunk <= `max_chunk_s`.

    Prefers splitting on silence midpoints inside `[pos + 0.65 * cap, pos + cap]`, favoring longer pauses near
    ~90% of the cap so sentences are not cut mid-word.
    """
    dur = max(0.0, float(duration))
    cap = max(MIN_CHUNK_SECONDS, float(max_chunk_s))
    if dur <= 0:
        return []
    if dur <= cap + 1e-6:
        return [(0.0, dur)]

    pts = sorted((t, d) for t, d in (silences or ()) if 0.0 < t < dur)
    segments: list[tuple[float, float]] = []
    pos = 0.0
    while pos < dur - 0.5:
        rem = dur - pos
        if rem <= cap + 1e-6:
            segments.append((pos, dur))
            break
        lo = pos + cap * 0.65
        hi = pos + cap
        ideal = pos + cap * 0.90
        cands = [(t, d) for t, d in pts if lo <= t <= hi]
        if cands:
            cut = max(cands, key=lambda td: min(td[1], 2.0) * 6.0 - abs(td[0] - ideal))[0]
        else:
            cut = hi
        if cut <= pos + 1.0:
            cut = min(dur, pos + cap)
        segments.append((pos, cut))
        pos = cut
    return segments


def _extract_wav_segment(src: Path, dst: Path, start_s: float, end_s: float, *, timeout: float = 60.0) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise LongAudioError("本机未找到 ffmpeg，无法切分音频")
    dur = max(0.2, end_s - start_s)
    cmd = [
        ffmpeg,
        "-y",
        "-nostdin",
        "-loglevel",
        "error",
        "-ss",
        f"{start_s:.3f}",
        "-t",
        f"{dur:.3f}",
        "-i",
        str(src),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(dst),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if r.returncode != 0 or not dst.is_file() or dst.stat().st_size <= 44:
        err = " ".join((r.stderr or "").split())[:180]
        raise LongAudioError(f"ffmpeg 切分音频失败：{err or f'exit {r.returncode}'}")
    return dst.read_bytes()


def download_audio(
    url: str,
    out_dir: Path,
    *,
    max_minutes: float = 90.0,
    timeout: float = 180.0,
    cookie_header: str = "",
    cookie_domain: str = "bilibili.com",
    referer: str = "https://www.bilibili.com/",
) -> tuple[Path, float]:
    validate_public_url(url)
    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        raise LongAudioError("本机未找到 yt-dlp，无法下载无字幕视频的音轨")

    template = str(out_dir / "audio.%(ext)s")
    cmd = [
        ytdlp,
        "--no-playlist",
        "--no-exec",
        "--no-warnings",
        "--no-progress",
        "--max-filesize",
        str(MAX_AUDIO_BYTES),
        "-f",
        "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best",
        "-o",
        template,
    ]
    if max_minutes > 0:
        cmd.extend(["--match-filter", f"duration <= {int(max_minutes * 60)}"])
    if referer:
        cmd.extend(["--add-header", f"Referer:{referer}"])
    jar_path: Optional[Path] = None
    if cookie_header and cookie_domain:
        jar_path = out_dir / "cookies.txt"
        write_netscape_cookies(cookie_header, cookie_domain, jar_path)
        cmd.extend(["--cookies", str(jar_path)])
    cmd.append(url)

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise LongAudioError(f"下载音轨超时（超过 {int(timeout)} 秒）") from exc
    finally:
        if jar_path:
            with contextlib.suppress(OSError):
                jar_path.unlink(missing_ok=True)

    files = [
        p
        for p in out_dir.iterdir()
        if p.is_file() and p.name.startswith("audio.") and not p.name.endswith((".part", ".ytdl"))
    ]
    if not files:
        detail = " ".join((r.stderr or r.stdout or "").split())
        if "does not pass filter" in detail.lower() or "duration" in detail.lower():
            raise LongAudioError(f"视频时长超过语音转写上限（{int(max_minutes)} 分钟）")
        raise LongAudioError(f"下载音轨失败：{detail[:180] or f'exit {r.returncode}'}")

    audio_path = max(files, key=lambda p: p.stat().st_size)
    dur = probe_duration(audio_path)
    if max_minutes > 0 and dur > max_minutes * 60 + 5:
        raise LongAudioError(f"视频时长 {int(dur // 60)} 分钟，超过语音转写上限（{int(max_minutes)} 分钟）")
    return audio_path, dur


def _cache_file(cache_dir: Path, cache_key: str) -> Path:
    digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:24]
    return cache_dir / f"{digest}.json"


def _load_disk_cache(cache_dir: Path, cache_key: str) -> Optional[dict[str, Any]]:
    p = _cache_file(cache_dir, cache_key)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if time.time() - float(data.get("saved_at") or 0.0) <= DISK_CACHE_TTL_SECONDS:
            return data
    except Exception:
        pass
    return None


def _save_disk_cache(cache_dir: Path, cache_key: str, payload: dict[str, Any]) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    p = _cache_file(cache_dir, cache_key)
    p.write_text(json.dumps({**payload, "saved_at": time.time()}, ensure_ascii=False), encoding="utf-8")


def transcribe_video_url(
    url: str,
    settings: Settings,
    *,
    cache_key: str,
    duration_hint: float = 0.0,
    cookie_header: str = "",
    cookie_domain: str = "bilibili.com",
    referer: str = "https://www.bilibili.com/",
    transcribe_fn: Optional[Callable[[bytes], str]] = None,
) -> dict[str, Any]:
    """Download audio-only stream, split on silences, transcribe concurrently, and cache on disk."""
    cached = _load_disk_cache(settings.transcripts_dir, cache_key)
    if cached and cached.get("segments"):
        return {**cached, "cached": True}

    cap_s = chunk_seconds_for(settings.asr_dialect)
    with tempfile.TemporaryDirectory(prefix="bilidrop_asr_") as tmp_str:
        tmp_dir = Path(tmp_str)
        audio_path, probed_dur = download_audio(
            url,
            tmp_dir,
            max_minutes=settings.asr_max_audio_minutes,
            cookie_header=cookie_header,
            cookie_domain=cookie_domain,
            referer=referer,
        )
        dur = probed_dur or float(duration_hint or 0.0)
        if dur <= 0:
            raise LongAudioError("无法识别音轨时长")

        silences = detect_silences(audio_path) if dur > cap_s else []
        slices = plan_splits(dur, cap_s, silences)
        if not slices:
            raise LongAudioError("音轨切片规划为空")

        wav_chunks: list[tuple[int, float, float, bytes]] = []
        for idx, (start_s, end_s) in enumerate(slices):
            wav_path = tmp_dir / f"chunk_{idx:03d}.wav"
            wav_bytes = _extract_wav_segment(audio_path, wav_path, start_s, end_s)
            wav_chunks.append((idx, start_s, end_s, wav_bytes))

        def _do_chunk(item: tuple[int, float, float, bytes]) -> tuple[int, float, float, str]:
            idx, start_s, end_s, wav_bytes = item
            if transcribe_fn is not None:
                txt = transcribe_fn(wav_bytes)
            else:
                res = transcribe_wav_bytes(
                    wav_bytes,
                    settings,
                    prompt="视频口播或演讲音轨，请准确转写，保留专业术语并添加标点。",
                )
                txt = res.text
            return idx, start_s, end_s, txt.strip()

        results: list[tuple[int, float, float, str]] = []
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(wav_chunks))) as pool:
                futs = [pool.submit(_do_chunk, c) for c in wav_chunks]
                for fut in concurrent.futures.as_completed(futs):
                    results.append(fut.result())
        except ASRError as exc:
            raise LongAudioError(str(exc)) from exc
        except Exception as exc:
            raise LongAudioError(f"并发语音转写失败：{exc}") from exc

        results.sort(key=lambda x: x[0])
        segments = [
            {
                "start_sec": round(start_s, 2),
                "end_sec": round(end_s, 2),
                "timestamp": format_timestamp(start_s),
                "text": txt,
            }
            for _, start_s, end_s, txt in results
            if txt
        ]
        payload = {
            "segments": segments,
            "duration_sec": round(dur, 1),
            "chunks": len(slices),
            "dialect": settings.asr_dialect,
            "cached": False,
        }
        if segments:
            _save_disk_cache(settings.transcripts_dir, cache_key, payload)
        return payload
