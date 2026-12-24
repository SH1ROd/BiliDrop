"""CLI entrypoint: `bili-drop serve` or `bili-drop run-once <url> --out <dir>` for local smoke testing."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .config import get_settings
from .db import Database
from .mailer.renderer import render_report_email
from .mailer.smtp import send_report_email
from .pipeline.archiver import build_raw_archive_zip
from .pipeline.summarizer import summarize_bundle
from .readers import ReaderRegistry
from .readers.bilibili import BilibiliReader
from .readers.bilibili.auth import BilibiliAuthManager


def main() -> None:
    parser = argparse.ArgumentParser(prog="bili-drop", description="BiliDrop (哔哩投递箱) CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="启动 FastAPI 服务与后台 Worker")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)

    p_run = sub.add_parser("run-once", help="本地命令行单次运行：采集 -> 两段式研报 -> 生成本地预览 HTML + ZIP（可选发信）")
    p_run.add_argument("input", help="B 站视频链接、b23.tv 短链或分享文案")
    p_run.add_argument("--out", default="./output/smoke", help="输出目录")
    p_run.add_argument("--send-to", default="", help="可选：实际通过配置的 SMTP 发送到此邮箱")

    args = parser.parse_args()
    settings = get_settings()

    if args.cmd == "serve":
        uvicorn.run(
            "bili_drop.main:app",
            host=args.host or settings.host,
            port=args.port or settings.port,
            log_level="info",
        )
        return

    if args.cmd == "run-once":
        out_dir = Path(args.out).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        db = Database(settings.db_path, settings.secrets_dir)
        auth = BilibiliAuthManager(settings.bili_session_path, db)
        registry = ReaderRegistry()
        registry.register(BilibiliReader(settings, auth))

        reader, target = registry.resolve(args.input)
        print(f"[1/4] Resolved: {target.canonical_url} ({target.cache_key})")
        bundle = reader.extract(target, out_dir, on_progress=lambda st, m: print(f"  [{st}] {m}"))
        print(
            f"[2/4] Extracted: title={bundle.title!r}, transcript={bundle.transcript_source} "
            f"({len(bundle.transcript_segments)} segs), comments={len(bundle.comments)}, "
            f"danmaku={len(bundle.danmaku)}, keyframes={len(bundle.keyframes)}"
        )
        summary = summarize_bundle(
            bundle,
            settings,
            on_stage=lambda st, m: print(f"  [{st}] {m}"),
            work_dir=out_dir,
        )
        zip_path = build_raw_archive_zip(bundle, out_dir)
        rendered = render_report_email(
            bundle,
            summary.brief,
            summary.deep_markdown,
            archive_filename=zip_path.name,
            assets_dir=out_dir,
            model_info=summary.model_deep,
        )
        preview_path = out_dir / "report_preview.html"
        preview_path.write_text(rendered.html_preview, encoding="utf-8")
        print(f"[3/4] Saved preview: {preview_path}")
        print(f"      Saved raw archive: {zip_path}")
        if args.send_to:
            send_report_email(settings, to_email=args.send_to, rendered=rendered, attachment_path=zip_path)
            print(f"[4/4] Email sent to {args.send_to}")
        else:
            print("[4/4] Done (pass --send-to <email> to test SMTP delivery)")


if __name__ == "__main__":
    main()
