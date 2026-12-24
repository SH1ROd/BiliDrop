"""BilibiliReader: orchestrates full 5-dimension Bilibili video extraction + ASR fallback."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from ...config import Settings
from ...media.long_audio import LongAudioError, transcribe_video_url
from ...models import ContentBundle
from ..base import BaseReader, ProgressCallback, ReaderError, ResolvedTarget
from .auth import BilibiliAuthManager
from .client import BilibiliClient
from .extract import (
    extract_chapters,
    extract_links_from_text,
    fetch_comments,
    fetch_danmaku,
    fetch_player_info,
    fetch_subtitles,
    fetch_video_tags,
    fetch_video_view,
    format_pubdate,
    resolve_part_info,
)
from .keyframes import extract_keyframes
from .resolve import is_bilibili_input, resolve_bilibili_input


class BilibiliReader(BaseReader):
    platform = "bilibili"

    def __init__(self, settings: Settings, auth: BilibiliAuthManager) -> None:
        self.settings = settings
        self.auth = auth
        self.client = BilibiliClient(cookie_provider=auth.get_cookie)

    def can_handle(self, raw_input: str) -> bool:
        return is_bilibili_input(raw_input)

    def _aid_to_bvid(self, aid: str) -> str:
        vd = fetch_video_view(self.client, aid=aid)
        bvid = str(vd.get("bvid") or "").strip()
        if not bvid:
            raise ReaderError(f"无法将 av{aid} 转换为 BV 号")
        return bvid

    def resolve(self, raw_input: str) -> ResolvedTarget:
        return resolve_bilibili_input(raw_input, aid_to_bvid=self._aid_to_bvid)

    def extract(
        self,
        target: ResolvedTarget,
        work_dir: Path,
        *,
        on_progress: Optional[ProgressCallback] = None,
    ) -> ContentBundle:
        def _progress(stage: str, detail: str) -> None:
            if on_progress is not None:
                on_progress(stage, detail)

        work_dir.mkdir(parents=True, exist_ok=True)
        warnings: list[str] = []

        _progress("extracting", f"获取 B 站视频元信息 ({target.canonical_id})")
        bvid = target.canonical_id
        if bvid.lower().startswith("av"):
            vd = fetch_video_view(self.client, aid=bvid[2:])
            bvid = str(vd.get("bvid") or bvid)
        else:
            vd = fetch_video_view(self.client, bvid=bvid)

        aid = int(vd.get("aid") or 0)
        cid, duration_sec, part_title, actual_part = resolve_part_info(vd, target.part)
        max_dur_min = int(self.settings.max_video_duration_minutes or 0)
        if max_dur_min > 0 and duration_sec > max_dur_min * 60:
            actual_min = max(1, int(round(duration_sec / 60.0)))
            raise ReaderError(
                f"该视频单集时长约 {actual_min} 分钟，超过当前系统上限（{max_dur_min} 分钟），已自动取消处理且不扣次数"
            )
        canonical_url = (
            f"https://www.bilibili.com/video/{bvid}?p={actual_part}"
            if actual_part > 1
            else f"https://www.bilibili.com/video/{bvid}"
        )

        tags = fetch_video_tags(self.client, aid) if aid else []
        player_data = fetch_player_info(self.client, bvid=bvid, cid=cid) if cid else {}
        chapters = extract_chapters(player_data)

        # Subtitles first
        _progress("extracting", "检查官方 CC / AI 字幕")
        segments, transcript_source, need_login_sub = fetch_subtitles(self.client, vd, player_data)
        if need_login_sub and not segments:
            if self.auth.has_session():
                warnings.append("检测到已保存 B 站 Cookie 但 AI 字幕仍提示需登录，将触发后台 Cookie 续期检查")
                self.auth.maybe_refresh_cookie(force=False)
            else:
                warnings.append("当前未扫码登录 B 站，无法直接拉取 AI 字幕，将尝试语音转写兜底")

        # Comments + subreplies
        _progress("extracting", "抓取置顶与热门评论及楼中楼")
        comments = (
            fetch_comments(
                self.client,
                aid,
                max_pages=self.settings.max_comment_pages,
                max_comments=self.settings.max_comments,
                max_subreply_roots=self.settings.max_subreply_roots,
                max_subreplies_per_root=self.settings.max_subreplies_per_root,
            )
            if aid
            else []
        )

        # Danmaku + density peaks
        _progress("extracting", "抓取弹幕与计算高能密度波峰")
        danmaku, danmaku_peaks = fetch_danmaku(self.client, cid)

        # External links from description + pinned comments
        desc = str(vd.get("desc") or "").strip()
        links = extract_links_from_text(desc, source="description")
        seen_urls = {lk["url"].lower() for lk in links}
        for c in comments:
            if c.get("pinned") or int(c.get("like") or 0) >= 20:
                src_label = "pinned_comment" if c.get("pinned") else "top_comment"
                for lk in extract_links_from_text(str(c.get("content") or ""), source=src_label):
                    if lk["url"].lower() not in seen_urls:
                        seen_urls.add(lk["url"].lower())
                        links.append(lk)

        # ASR fallback if no subtitles found
        extra_usage: dict[str, float] = {}
        if not segments:
            _progress("transcribing", "无官方字幕，正在下载音轨并分段调用云端 ASR 转写")
            try:
                asr_out = transcribe_video_url(
                    canonical_url,
                    self.settings,
                    cache_key=f"bilibili:{bvid}:p{actual_part}",
                    duration_hint=duration_sec,
                    cookie_header=self.auth.get_cookie(),
                )
                segments = asr_out.get("segments") or []
                if segments:
                    transcript_source = f"asr:{self.settings.asr_dialect}"
                    if not asr_out.get("cached"):
                        extra_usage["asr_audio_seconds"] = float(asr_out.get("duration_sec") or duration_sec)
                else:
                    warnings.append("音轨语音转写结果为空（可能为纯音乐或无口播视频）")
            except LongAudioError as exc:
                warnings.append(f"无官方字幕且语音转写降级失败：{exc}")

        # Keyframes
        _progress("extracting", "抽取并压缩关键帧画面")
        keyframes, kf_status = extract_keyframes(
            canonical_url,
            work_dir,
            duration_sec=duration_sec,
            chapters=chapters,
            danmaku_peaks=danmaku_peaks,
            max_frames=self.settings.max_keyframes,
            cookie_header=self.auth.get_cookie(),
        )
        if not keyframes:
            warnings.append(f"未能抽取关键帧（{kf_status}），将基于纯文本与评论/弹幕生成研报")

        owner = vd.get("owner") or {}
        stat = vd.get("stat") or {}
        cover_url = str(vd.get("pic") or "").strip()
        if cover_url.startswith("http://"):
            cover_url = "https://" + cover_url[7:]

        return ContentBundle(
            platform="bilibili",
            canonical_id=bvid,
            part=actual_part,
            part_title=part_title,
            canonical_url=canonical_url,
            title=str(vd.get("title") or bvid).strip(),
            author=str(owner.get("name") or "").strip(),
            published_at=format_pubdate(vd.get("pubdate")),
            duration_sec=duration_sec,
            cover_url=cover_url,
            category=str(vd.get("tname") or "").strip(),
            tags=tags,
            stats={
                "view": int(stat.get("view") or 0),
                "like": int(stat.get("like") or 0),
                "coin": int(stat.get("coin") or 0),
                "favorite": int(stat.get("favorite") or 0),
                "share": int(stat.get("share") or 0),
                "reply": int(stat.get("reply") or 0),
                "danmaku": int(stat.get("danmaku") or len(danmaku)),
            },
            description=desc,
            external_links=links,
            chapters=chapters,
            transcript_source=transcript_source,
            transcript_segments=segments,
            comments=comments,
            danmaku=danmaku,
            danmaku_peaks=danmaku_peaks,
            keyframes=keyframes,
            warnings=warnings,
            extra={
                "aid": aid,
                "cid": cid,
                "keyframe_status": kf_status,
                **extra_usage,
            },
        )
