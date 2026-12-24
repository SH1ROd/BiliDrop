"""Reserved V2 reader package for Xiaohongshu (小红书).

Future implementation plan:
- Match xiaohongshu.com / rednote.com / xhslink.com share links & copy-pasted text.
- Primary extraction via iOS Safari SSR HTML (`window.__INITIAL_STATE__`), combining
  experience from `archive/wechat-reply/wxbot/readers/xhs.py` and
  `agent-backpack/tools/xiaohongshu-research`.
- Map note caption/OCR -> `ContentBundle.transcript_segments`, note images ->
  `ContentBundle.keyframes`, comments -> `ContentBundle.comments`.
"""
