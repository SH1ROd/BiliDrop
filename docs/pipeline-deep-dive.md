# BiliDrop 微观流水线拆解：从原始抓取数据到一封成品邮件

> 本文档以真实视频 **`BV1xgmDzsEz6`（V3 邮件，18 分 47 秒）** 为活体标本，逐层拆解从上游 `ContentBundle`（五维原始数据）到最终 RFC MIME 邮件送达之间的所有加工细节、两次大模型交互的提示词与输出形态，以及确定性图表与 HTML 渲染管道。

---

## 0. 全程 7 步微观变换总览

```mermaid
flowchart TD
    S0["Stage 0: 原始 ContentBundle (五维全量内存对象)"]
    S1["Stage 1: 无损旁路打包 -> raw_archive.zip (15.0 KB)"]
    S2["Stage 2: 信噪比加工 -> Pass 1 多模态请求 JSON (文本 + 8张图)"]
    S3["Stage 3: Pass 1 模型输出 -> deep_markdown (纠错/分节/Mermaid/SectionMap/FRAME)"]
    S4["Stage 4: Pass 2 极速提炼 -> BriefSummary JSON (一句话/总览分支/4要点/避坑)"]
    S5["Stage 5: 确定性渲染管道 -> 5张 2x PNG 图表 + 4张关键帧 + 47个时间戳胶囊 + Inline HTML"]
    S6["Stage 6: RFC 三层 MIME 封装 (mixed/related/alternative + 18MB 体积保护) -> SMTP_SSL"]

    S0 --> S1
    S0 --> S2
    S2 -->|"POST /chat/completions (thinking=enabled)"| S3
    S3 -->|"仅传研报文本, 不传长转写与图"| S4
    S3 & S4 --> S5
    S1 & S5 --> S6
```

---

## Stage 0：起点 —— 刚扒下来的 `ContentBundle` 长什么样？

上游 `BilibiliReader.extract()` 执行完毕后，产出统一的平台无关数据结构 `ContentBundle`（`src/bili_drop/models.py`）。以 **`BV1xgmDzsEz6`** 真实采集数据为例：

| 维度 | `ContentBundle` 字段 | 本例真实体量 | 真实原始样本 |
| --- | --- | --- | --- |
| **1. 元数据与外链** | `title`, `author`, `stats`, `description`, `external_links`, `chapters` | 播放 `61,578` · 赞 `1,001` · 收藏 `1,839` · 外链 `1` 条 · 章节 `0` | 外链：`https://www.youtube.com/watch?v=HC0caa3IYZw` |
| **2. 口播文稿** | `transcript_source`, `transcript_segments[]` | `asr:deepseek` · **12 段** · **22,619 字节** | `[00:00] Hello, 大家好... 例如Cloud啊...` / `[01:34] Cloud Code的账号被封了...` / `[03:19] 443和二二端口都被封掉了`（含真实 ASR 同音错字） |
| **3. 评论区** | `comments[]`（含 `pinned`, `like`, `subreplies[]`） | **3 条**主评（匿名抓取）· **1,482 字节** | `perceivorin (赞 455): 审核是看不懂吗[笑哭]`、`沉默水银灯 (赞 68): 12:30《没错，B站的这个搬运号我点你们呢》` |
| **4. 弹幕与波峰** | `danmaku[]` + `danmaku_peaks[]` | **96 条**原始弹幕 · **8 个** 15 秒峰值桶 | `PEAK[0] @ 00:00 (21条): ['？', '给我干哪来了？？', '总结：审核瞎了', 'YouTube 。。。吗？']` |
| **5. 关键帧** | `keyframes[]`（本地 JPEG 路径 + 时间戳 + 原因） | **8 张** JPEG · 单张 `16–26 KB` · 合计 **162 KB** | `frame_01_18s.jpg` ~ `frame_08_876s.jpg`（经 dHash 去重 + `720px / q=75` 压缩） |

---

## Stage 1：无损旁路 —— 原始归档附件打包（`pipeline/archiver.py`）

全量原始数据无损写入独立附件 `BV1xgmDzsEz6_raw_archive.zip`（**15.0 KB**），彻底与正文隔离：

- `01_transcript.md`：原始 `22,619 B` → 压缩 `10,853 B`（100% 完整带 `[mm:ss]` 逐字稿）
- `02_comments.md`：原始 `1,482 B` → 压缩 `907 B`（全量主评论 + 楼中楼）
- `03_danmaku.txt`：原始 `3,009 B` → 压缩 `1,529 B`（全量按时间排序弹幕）
- `04_metadata.json`：原始 `3,907 B` → 压缩 `1,667 B`（完整结构化元数据与峰值统计）

---

## Stage 2：Pass 1 输入组装（`ai/prompts.py` + `ai/client.py`）

1. **文稿采样（`sample_long_text`）**：≤40,000 字全量保留（本例 100% 完整送入）；超长视频按 **45% 头 + 25% 中 + 30% 尾** 截取。
2. **评论精选（`select_curated_comments`）**：按 `(置顶, 点赞, 回复数, 字数)` 排序取 **Top 30 主评** + 每条 **Top 5 楼中楼**。
3. **弹幕峰值压缩**：只送 **Top 8 密度峰值桶**及代表性弹幕。
4. **安全隔离 + 视觉帧对齐**：所有外部内容包裹在 `<untrusted_video_data>...</untrusted_video_data>` 中，并附带 `FRAME_1` ~ `FRAME_8` 清单与 8 张 Base64 `image_url` 图片块，调用 `POST https://api.deepseek.com/chat/completions`（`model: "deepseek-flash"`, `thinking: {"type": "enabled"}`）。

---

## Stage 3：Pass 1 模型交互与中间产出（`pipeline/summarizer.py`）

Pass 1 输出结构化 `deep_markdown`，同时完成：
- **ASR 同音纠错**：`Cloud` → `Claude`、`Cloud Code` → `Claude Code`、`强` → `墙/GFW`、`二二端口` → `22 端口`；
- **每大节头部视觉导图**：机制/流程类输出带 `%% title:` 的 `mermaid` 流程图，概念/红线类输出 `sectionmap` JSON；
- **精选关键帧占位**：从 8 张中精选 3~4 张高信息量画面，在对应段落插入 `{{FRAME:编号|说明}}`；
- **时间戳标记**：关键节点标注 `[mm:ss]`；
- **防翻车保护**：前 60 字含 `【内容不符】` 立即熔断；若模型拒绝多模态图片则自动降级纯文本重试。

---

## Stage 4：Pass 2 模型交互 —— 3 分钟速览 JSON 提炼（`pipeline/summarizer.py`）

Pass 2 **只输入视频元信息 + Pass 1 的 `deep_markdown`**（不重复传逐字稿和图片），调用 `deepseek-flash`（`thinking: {"type": "disabled"}`, `response_format: {"type": "json_object"}`），极速产出 `BriefSummary`：
- `one_liner`：一句话核心结论；
- `overview_branches`：3~4 个总览板块（喂给顶部「一图看懂」）；
- `verdict`：观影建议、适用人群、评论区避坑提醒；
- `quick_takeaways`：3~4 条带时间戳的精炼速览要点；
- `keywords`：3~4 个标签。

---

## Stage 5：确定性渲染管道（`mailer/renderer.py` + `mailer/diagrams.py`）

按严格顺序执行 8 步纯 Python 确定性转换：
1. `render_overview_map()` → 生成顶部 `overview_map.png`（`1160px` 2x Retina，本例 190 KB）。
2. `strip_duplicate_lead_header()` → 剥离 Pass 1 误写的一级 `# 标题` 和重复元信息引用块。
3. `ensure_section_visuals()` → 扫描所有 `## 一、...` 大节，漏图章节自动提取 `###` 合成 `sectionmap` 兜底。
4. `_MERMAID_FENCE_RE` → `render_mermaid_flowchart()` → 渲染 `mermaid_1.png` (49 KB)、`mermaid_2.png` (43 KB) 并用保护标记占位。
5. `_SECTIONMAP_FENCE_RE` → `render_section_cover()` → 渲染 `sectionmap_1.png` (57 KB)、`sectionmap_2.png` (57 KB) 并占位。
6. `_FRAME_PLACEHOLDER_RE` → 精选最多 4 张关键帧（`MAX_BODY_KEYFRAMES=4`），邮件版用 `cid:frame_k`，预览版用 Base64。
7. `linkify_timestamps()` → 将所有 `[mm:ss]`（含 `[00:00]` → `?t=0`）转为可点击 B 站跳转链接（本例 47 个）。
8. `markdown-it-py` → `_apply_inline_email_styles()`（注入 100% Inline CSS + `▶ mm:ss` 胶囊样式）→ 还原图表/帧卡片占位符 → 拼装三层 HTML。

---

## Stage 6：RFC 三层 MIME 封装与 SMTP 投递（`mailer/smtp.py`）

- 封装 `multipart/mixed` → `multipart/related` → `multipart/alternative`（`text/plain` + `text/html`）+ 5 张 `image/png` + 4 张 `image/jpeg` + 1 个 `application/zip`，本例整封约 **720 KB**。
- 内置 **18 MB 体积护栏**（超限时从末尾逐张丢弃次要内联图，确保低于 Gmail 25 MB 限制）。
- 通过 `SMTP_SSL(smtp.qq.com, 465)` 投递，并写入 7 天 `content_cache` 与 `usage_logs`。

---

## Stage 7：调优杠杆速查表

| 调整目标 | 修改位置 |
| --- | --- |
| 研报文风、详细度、分节结构、纠错规则 | `src/bili_drop/ai/prompts.py` (`DEEP_REPORT_SYSTEM_PROMPT`) |
| 顶部 3 分钟速览条数与总览图分支密度 | `src/bili_drop/ai/prompts.py` (`BRIEF_SUMMARY_SYSTEM_PROMPT`) |
| 图表配色、字号、画布宽度与防重叠间距 | `src/bili_drop/mailer/diagrams.py` |
| 关键帧数量上限、HTML Inline CSS 与深色模式样式 | `src/bili_drop/mailer/renderer.py` |
| 文稿字数上限、评论抓取页数、主力模型切换 | NAS `/volume1/docker/bili-drop/.env` |
