# BiliDrop（哔哩投递箱）

> **把刷手机时遇到的 B 站长视频，1 秒装进你的私人深度研报库。**
> 零打断随手投递 · 五维深度精读（字幕 / 画面 / 评论区反转 / 弹幕高能 / 联网核查）· 高清矢量导图 · 精装连续 PDF + 一图速览卡 + Markdown + 原始归档四件套直达邮箱。

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-c94a6a.svg)](LICENSE)
[![CI & Release](https://github.com/SH1ROd/BiliDrop/actions/workflows/ci-and-release.yml/badge.svg)](https://github.com/SH1ROd/BiliDrop/actions/workflows/ci-and-release.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-3b5570.svg)](pyproject.toml)
[![Docker GHCR](https://img.shields.io/badge/GHCR-ghcr.io%2Fsh1rod%2Fbilidrop-1b3b5a.svg)](https://github.com/SH1ROd/BiliDrop/pkgs/container/bilidrop)

---

## 成品一眼看懂（真实 B 站视频零手工直出）

### 一图速览精华卡（自带核心脉络分支图与评论区避坑提示）

![BiliDrop 一图速览精华卡真实成品](docs/assets/preview_share_cards.png)

> 上图依次来自真实 B 站视频一键直出：43 分钟《Git+GitHub 全攻略》、20 分钟无官方字幕硬核科普《芯片流片也能“拼车”》（自动云端 ASR 转写）、10 分钟《笔吧 2026 笔记本避坑评选》。

### 精装深度研报与连续无分页 PDF（矢量导图 + 关键帧看图 + 联网核查 + 可点击空降时间戳）

![BiliDrop 深度研报与连续 PDF 排版预览](docs/assets/preview_report_spread.png)

> 完整 **5 篇真实成品样片**（包含可直接打开的连续 PDF、速览图卡与 Obsidian Markdown 原稿）见 [**`examples/` 真实成品库**](examples/README.md)：
> - **数码避坑**：笔吧评测室《2026 年表现欠佳笔记本电脑评选》（`10:13` → `7,058` 字） — [速览卡](examples/01-laptop-review/BV126UDzZETX_share_card.png) · [连续 PDF](examples/01-laptop-review/BV126UDzZETX_report.pdf) · [Markdown](examples/01-laptop-review/BV126UDzZETX_report.md)
> - **商业框架**：柏拉图学徒《行业分析的底层逻辑》（`07:08` → `9,264` 字） — [速览卡](examples/02-industry-logic/BV1xeWW66Esc_share_card.png) · [连续 PDF](examples/02-industry-logic/BV1xeWW66Esc_report.pdf) · [Markdown](examples/02-industry-logic/BV1xeWW66Esc_report.md)
> - **AI 工作流**：code秘密花园《AI 做动画视频完全指南》（`15:42` → `9,619` 字） — [速览卡](examples/03-ai-animation/BV1f94c6uEr3_share_card.png) · [连续 PDF](examples/03-ai-animation/BV1f94c6uEr3_report.pdf) · [Markdown](examples/03-ai-animation/BV1f94c6uEr3_report.md)
> - **无字幕 ASR 兜底**：辞月赴尘《芯片流片也能“拼车”【多项目晶圆】》（`20:34` → `11,397` 字） — [速览卡](examples/04-chip-mpw-asr/BV148UczHESz_share_card.png) · [连续 PDF](examples/04-chip-mpw-asr/BV148UczHESz_report.pdf) · [Markdown](examples/04-chip-mpw-asr/BV148UczHESz_report.md)
> - **超长硬核教程**：技术爬爬虾《Git+GitHub 核心概念大串讲》（`42:50` → `13,750` 字） — [速览卡](examples/05-git-complete/BV1ySLc6QEcB_share_card.png) · [连续 PDF](examples/05-git-complete/BV1ySLc6QEcB_report.pdf) · [Markdown](examples/05-git-complete/BV1ySLc6QEcB_report.md)

---

## 为什么做 BiliDrop？

刷 B 站时最常见的痛点是：收藏夹里躺了几百个“下次一定”的 40 分钟硬核长视频；而现有的总结工具普遍有两个遗憾：
1. **大多绑死在电脑端**：需要坐在书桌前开 Chrome 插件或粘贴到重型桌面软件里，**躺床上或通勤刷手机时完全用不了**；
2. **只读字幕，错过了 B 站一半的灵魂**：看 B 站视频不看评论区往往会吃亏——辟谣、勘误、课代表省流和隐藏避坑全在评论区楼中楼与高能弹幕里。

**BiliDrop 的定位非常聚焦**：一台面向个人、家庭与小型可信团队的 **「异步私人研报投递箱」**（可部署于低功耗 NAS 或轻量云主机）——刷视频时不打断心流，把消化交给后台异步处理，完成后把一份排版清晰的精装研报送进你的邮箱（耗时取决于视频长度与模型响应，常见 10~20 分钟视频约 1.5~3 分钟）。

---

## 界面预览（移动端投递箱 & 运营级管理后台）

### 双主题移动投递页（`/share`：棉纸浅色 / 暖炭深色）

![BiliDrop 双主题移动投递页](docs/assets/preview_share_ui.png)

### 自托管运营控制台（`/admin`：Agent 执行轨迹 & DeepSeek 账单与用量分析）

![BiliDrop 管理后台任务与轨迹](docs/assets/preview_admin_tasks.png)

![BiliDrop 管理后台用量与账单分析](docs/assets/preview_admin_usage.png)

---

## 核心特性

### 1. 五维融合精读（不止读字幕）
- **多源口播文稿**：优先直取 B 站官方 CC / AI 字幕；无字幕视频自动通过静音分段 + 云端 ASR 语音转写兜底。
- **关键画面看图**：融合视频章节与弹幕密度波峰智能抽帧（感知哈希去重），把 PPT、跑分图表与代码板书交给多模态模型一起看。
- **评论区真相与弹幕高能**：在平台可访问范围及配置上限内抓取置顶、高赞评论、楼中楼勘误反转及弹幕密度波峰，避免只听 UP 主一面之词。
- **多步 AI 自主查证**：内置 6 轮自主思考与限次联网核查引擎（默认基于 DeepSeek 模型，10~30 分钟常见视频在开启上下文缓存下参考 API 成本约 ¥0.08~0.20，具体取决于视频长度与是否触发 ASR），告别一次性 Prompt 的流水账。

### 2. 四件套精装交付（读得爽、存得住、发得出）
- **先简后深的移动端 HTML 邮件**：开头是零阅读压力的「一图看懂 + 3 分钟速览」，正文是带可点击 B 站空降时间戳与服务端离线渲染的**高清矢量导图**深度笔记。
- **连续无分页精装 PDF（`{bvid}_report.pdf`）**：单页自适应长度排版，彻底告别 A4 跨页截断与微信压糊；保留矢量清晰度、可复制文字与可点击 B 站时间戳，微信 / iPad / 电脑原生直开。
- **一图速览精华卡（`{bvid}_share_card.png`）**：带核心脉络分支图的高清手机竖版长图，长按即可转发微信群、朋友圈或小红书。
- **独立纯净 Markdown 附件（`{bvid}_report.md`）**：自带标准 YAML Frontmatter，直接拖进 **Obsidian / Notion / NotebookLM / 飞书** 成为个人知识库。
- **原始资料归档（`{bvid}_raw_archive.zip`）**：采集到的逐字稿、评论与楼中楼、弹幕、原始元数据独立打包，绝不污染正文阅读体验。

### 3. 四级零门槛入口（按信任度自由选择）
- **L0 纯网页直用（0 安装）**：浏览器打开专属链接，粘贴 B 站视频链接点发送，手机 / 电脑 / iPad 通用。
- **L1 桌面书签（免装 App）**：网页「添加到主屏幕」，点桌面图标一键读取剪贴板直接投递。
- **L2 iPhone 快捷指令**：苹果官方自带快捷指令，B 站内点分享 1 秒无跳转直达。
- **L3 Android 开源轻应用（约 700 KB）**：位于 [`android/`](android/) 目录，原生 Kotlin 编写，可在 [GitHub Releases](https://github.com/SH1ROd/BiliDrop/releases) 直接下载官方固定证书签名的开源 APK（附证书 SHA-256 指纹与文件校验值）。B 站点分享底部滑出拍立得纸条回执、停留原视频不跳屏，支持可选通知栏进度条；本地 Token 采用 `AndroidKeyStore` 加密存储，默认要求 HTTPS（局域网私有 IP 的 HTTP 需确认风险后放行）。

### 4. 轻量自托管 & 运营级管理后台（`/admin`）
- **极低资源占用**：单容器 FastAPI + SQLite（WAL），常驻内存约 200~350 MB，在低功耗 x86 NAS（`mem_limit: 1g`）与入门云主机上均可稳定运行。
- **免构建管理控制台**：内置 B 站扫码登录与 Cookie 自动续期、多成员独立 Token 与计次/日上限/并发护栏、7 天跨成员共享缓存、DeepSeek 官方余额监控与消费趋势图表、AI 执行轨迹审计抽屉、磁盘缓存一键清理与全局维护模式开关。

---

## 快速开始（使用预构建 Docker 镜像快速部署）

### 方式一：直接拉取预构建镜像（推荐，免本地构建）

```bash
# 1. 克隆仓库并准备配置文件（严禁将 .env 提交至 Git）
git clone https://github.com/SH1ROd/BiliDrop.git
cd BiliDrop
cp .env.example .env
```

编辑 `.env`，首次部署至少填入以下核心配置（完整分组说明见 [`.env.example`](.env.example)）：
- `PUBLIC_BASE_URL`：你的公网 HTTPS 域名或局域网访问地址（如 `https://bilidrop.example.com` 或 `http://192.168.1.100:8780`）
- `ADMIN_PASSWORD` & `ADMIN_EMAIL`：管理后台 `/admin` 登录密码，以及 B 站 Cookie 失效 / 低余额告警收件邮箱
- `DEEPSEEK_API_KEY`（兼容别名 `LLM_API_KEY`）：DeepSeek API Key，同一把 Key 同时支持多模态研报与无字幕语音转写
- `SMTP_USER` / `SMTP_PASSWORD`：发件邮箱与 SMTP 授权码（个人自用推荐 QQ 邮箱小号）

```bash
# 2. 拉取 GHCR 预构建镜像并启动（NAS 局域网默认暴露 8780 端口）
docker compose up -d

# 如部署在公网 VPS 且同机有 Caddy/Nginx 反代，建议仅绑定 127.0.0.1：
# docker compose -f docker-compose.yml -f docker-compose.vps.yml up -d

# 如需自行修改源码并本地构建（使用独立构建配置覆盖）：
# docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build

# 3. 验证服务健康
curl http://127.0.0.1:8780/health
```

启动后打开 `http://<你的主机IP>:8780/admin`：
1. 在「通行证与系统维护」中扫码登录 B 站（解锁官方 AI 字幕与完整评论分页，后台每日自动续期）；
2. 在「成员与专属 Token」中添加你的收件邮箱，点击「配置指引」即可复制网页直链 / iOS / Android 配置开始使用。

### 方式二：本地 Python 开发与单视频 CLI 体验

```bash
# 安装锁定依赖（Python 3.11+ & uv）
uv sync --locked --extra dev

# 运行离线全量单元测试
uv run pytest -v

# 启动本地 Web 服务（/share 投递页，/admin 管理后台）
uv run bili-drop serve

# 或直接通过命令行对单个视频产出本地研报预览与归档
uv run bili-drop run-once "https://www.bilibili.com/video/BV1xxxxxxxxxx" --out ./output/demo
```

> 也提供给 AI 编码助手（Claude Code / Codex 等）直接调用的 Skill 说明，详见 [`SKILL.md`](SKILL.md)。

---

## 文档导航

- [真实成品样例库](examples/README.md)：5 篇完整 B 站视频一键直出的速览卡、连续 PDF 与 Obsidian Markdown 原稿。
- [系统架构与详细设计](docs/design.md)：单容器架构、多平台 `readers/` 扩展接口、SQLite 表结构、全套时序与状态图。
- [微观流水线拆解](docs/pipeline-deep-dive.md)：从原始视频数据到成品四件套邮件的完整加工链路。
- [部署与多端配置指南](docs/deployment-and-mobile.md)：环境变量、SMTP 发件、反向代理（Caddy）与移动端配置详解。
- [需求规格说明书](docs/requirements.md)：产品场景、邮件三层信息架构与验收标准。
- [变更日志与版本规范](CHANGELOG.md)：自 `v1.0.3` 起，服务端、Docker 标签与 Android 客户端统一发布版本号。
- [安全与隐私政策](SECURITY.md)：本地凭据保护、第三方 AI/ASR/SMTP 数据流说明与漏洞反馈通道。

---

## 路线图

- **Phase 1（当前）**：把 B 站单平台的深度研报质量、矢量排版审美、多端无感投递与轻量自托管体验打磨到极致。
- **Phase 2（规划中）**：基于已预留的 `readers/` 插件架构，逐步扩展至公开网页 / PDF、播客 RSS、手机长截图（图片直出研报）与 YouTube。

---

## 开源协议与免责声明

- **开源协议**：本项目采用 [**GNU AGPL-3.0**](LICENSE) 协议开源。个人学习、研究与私有 NAS / 服务器自托管完全免费；若需闭源商业集成或解除 AGPL-3.0 对应源码提供义务，请联系作者获取商业授权。
- **免责声明**：本项目仅作为个人学习、信息整理与开源技术研究工具提供，所有内容解析均在用户自托管环境中基于其自有权限运行。请严格遵守目标平台服务条款及相关法律法规，严禁将本项目用于大规模商业爬取、绕过付费墙或侵权内容公开分发。
