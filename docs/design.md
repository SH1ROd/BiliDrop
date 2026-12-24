# BiliDrop（哔哩投递箱）系统架构与详细设计

> 版本：v3.0（与当前 DS718+ 线上部署实现 100% 同步）  
> 关联文档：[需求规格与关键使用场景](requirements.md) · [部署与手机端分享配置指南](deployment-and-mobile.md)  
> 运行环境：Synology DS718+（Intel Celeron J3455 / 10GB RAM / DSM 7.1.1 / Docker Compose 1.28.5 + Caddy v2）

---

## 1. 第一性原理：从 4 个刚性约束推导系统架构

| 刚性约束 | 客观事实 | 推导出的核心架构决策 |
| --- | --- | --- |
| **约束 1：低功耗 NAS 硬件** | 群晖 DS718+（J3455 4 核无独显 / 10GB RAM）且同机运行大量其他服务 | **单容器单体架构**（FastAPI + SQLite WAL + 单并发 Worker），不引入 Redis/MQ/PostgreSQL；常驻内存 ~200MB；**重推理与 ASR 全走云端**（`deepseek-flash` + `deepseek/asr`），本地仅做轻量 IO、`ffmpeg` 切片与 Pillow 2x 绘图（零 Chromium）；配置 `mem_limit: 1g`。 |
| **约束 2：邮件客户端安全限制** | QQ 邮箱 / Gmail / Apple Mail 严格**禁 JS**、剥离外链 CSS、拦截内联 `<svg>`；Gmail 单封上限 25MB | 使用 **Table 布局 + 100% Inline CSS**；所有视觉图表（顶部「一图看懂」、文中 Mermaid 流程图、章节封面提纲卡、数据柱状图）均在**服务端离线渲染为 2x Retina PNG** 并通过 MIME **CID 内联**；全量原始数据单独打包为 `raw_archive.zip` 附件，既零污染正文又控制体积。 |
| **约束 3：家庭多用户低摩擦** | 5~6 名家人混用 iOS / Android，非技术成员零维护意愿，要求点击分享秒级确认 | 采用**系统原生分享菜单**（iOS 快捷指令 / Android PWA `share_target` / HTTP Shortcuts）→ **异步任务队列解耦**（提交口 `<500ms` 返回 `202`）→ 共享一份 B 站登录态并**每日自动续期** → 按 `platform:id:part` 做 **7 天跨成员缓存秒发**。 |
| **约束 4：公网隔离与防注入** | 公网暴露手机投递口但管理后台不可外泄；短链、视频简介、字幕、评论、弹幕均属不可信数据 | **网络层**：反向代理公网仅放行 `/share` 与 `/api/v1/*`，`/admin*` 建议限制为内网段（如 `192.168.0.0/16`）。<br>**采集层**：重定向与资源下载逐跳校验公网 IP（防 SSRF）；Cookie 严格仅发往 `*.bilibili.com`。<br>**AI 层**：`<untrusted_video_data>` 数据边界隔离 + `【内容不符】` 熔断校验。 |

---

## 2. 系统总体架构与网络拓扑

```mermaid
flowchart TD
    subgraph Clients["终端入口 (5~6 名家庭成员)"]
        IOS["iOS 快捷指令 (系统分享表单)"]
        AND["Android PWA share_target / HTTP Shortcuts"]
        PC["PC 浏览器 (/share 提交页)"]
        ADMIN["管理员浏览器 (家庭局域网 /admin)"]
    end

    subgraph Edge["NAS / 自托管网络边界 (192.168.x.x)"]
        DDNS["DDNS-Go (动态公网域名解析)"]
        CADDY["Caddy v2 (自动 TLS 反向代理)"]
    end

    subgraph App["bili-drop 单容器 (0.0.0.0:8780 -> 8000, mem_limit 1g)"]
        WEB["FastAPI HTTP 层 (api_public + api_admin + 免构建 UI)"]
        DB[("SQLite WAL (data/bili_drop.db)")]
        SECRETS[("私有凭据卷 (data/secrets/ 0600)")]
        WORKER["单并发后台 Worker + 定时管家"]

        subgraph Core["核心处理流水线"]
            REG["ReaderRegistry (readers/)"]
            BILI_R["BilibiliReader (五维提取 + 关键帧)"]
            XHS_R["XiaohongshuReader (V2 预留插槽)"]
            ASR_M["long_audio (yt-dlp + ffmpeg 静音切分)"]
            SUM["Two-Pass Summarizer (Pass 1 深度 -> Pass 2 速览)"]
            DIAG["Diagrams 2x PNG 引擎 (Overview / Mermaid / SectionMap / Chart)"]
            MAIL["HTML Renderer + Raw Archiver + SMTP"]
        end
    end

    subgraph Ext["外部云端服务"]
        BILI_API["B 站 Web API & 弹幕/字幕 CDN"]
        DS_API["DeepSeek API (deepseek-flash + /v1/tools/asr)"]
        QQ_SMTP["QQ 邮箱小号 SMTP (smtp.qq.com:465 SSL)"]
    end

    DDNS -. "维护 bilidrop.example.com A 记录" .-> CADDY
    IOS & AND & PC -->|"HTTPS POST /api/v1/submit (Bearer Token)"| CADDY
    ADMIN -->|"LAN 内网管理访问"| CADDY
    CADDY -->|"反代 127.0.0.1:8780"| WEB
    WEB <--> DB
    WEB <--> SECRETS
    WEB -. "wake()" .-> WORKER
    WORKER <--> DB
    WORKER --> REG
    REG --> BILI_R
    REG -. "V2 扩展" .-> XHS_R
    BILI_R <--> SECRETS
    BILI_R <--> BILI_API
    BILI_R -. "无字幕兜底" .-> ASR_M
    ASR_M <--> DS_API
    BILI_R --> SUM
    SUM <--> DS_API
    SUM --> DIAG
    DIAG --> MAIL
    MAIL --> QQ_SMTP
```

---

## 3. 代码目录与模块依赖关系

### 3.1 模块依赖图（严格单向分层，采集与下游解耦）

```mermaid
flowchart LR
    subgraph Entry["入口与调度层"]
        MAIN["main.py (App 工厂 & 生命周期)"]
        CLI["cli.py (serve / run-once)"]
        PUB["web/api_public.py"]
        ADM["web/api_admin.py"]
        WRK["pipeline/worker.py"]
    end

    subgraph Domain["业务流水线层"]
        REG["readers/__init__.py (ReaderRegistry)"]
        BASE["readers/base.py (BaseReader)"]
        BILI["readers/bilibili/*"]
        LA["media/long_audio.py"]
        SUM["pipeline/summarizer.py"]
        ARC["pipeline/archiver.py"]
        REN["mailer/renderer.py"]
        DIG["mailer/diagrams.py"]
        SMTP["mailer/smtp.py"]
    end

    subgraph Infra["基础与适配层"]
        AI_C["ai/client.py (Chat Completions)"]
        AI_A["ai/asr.py (DeepSeek/OpenAI ASR)"]
        AI_P["ai/prompts.py"]
        DB["db.py (SQLite WAL)"]
        SEC["security.py (SSRF / Fernet / HMAC)"]
        CFG["config.py & models.py"]
    end

    MAIN --> PUB & ADM & WRK & REG
    CLI --> REG & SUM & ARC & REN & SMTP
    PUB & ADM --> DB & SEC
    WRK --> REG & SUM & ARC & REN & SMTP & DB
    REG --> BASE
    BILI --> BASE & LA & SEC
    LA --> AI_A & SEC
    SUM --> AI_C & AI_P
    REN --> DIG & SUM
    DB & AI_C & AI_A & SMTP --> CFG
```

### 3.2 目录结构

```text
bili-drop/
├── docs/
│   ├── requirements.md          # 需求规格与关键场景
│   ├── design.md                # 本架构与详细设计文档
│   └── deployment-and-mobile.md # NAS 部署与手机端分享配置指南
├── src/bili_drop/
│   ├── main.py                  # FastAPI 工厂、Worker & 续期管家生命周期
│   ├── cli.py                   # CLI 入口（serve / run-once）
│   ├── config.py                # pydantic-settings 配置加载（含可选 VLM / 生图预留）
│   ├── models.py                # ContentBundle / BriefSummary / TaskRecord / CacheRecord
│   ├── security.py              # SSRF 公网 IP 校验、Token 哈希/Fernet、HMAC Cookie、日志脱敏
│   ├── db.py                    # SQLite WAL 初始化与 CRUD
│   ├── readers/
│   │   ├── __init__.py          # ReaderRegistry：按输入分发平台 Reader
│   │   ├── base.py              # BaseReader 抽象基类 & ResolvedTarget
│   │   ├── bilibili/            # [V1 实现] resolve / client / auth / extract / keyframes / reader
│   │   └── xiaohongshu/         # [V2 预留] 小红书图文/视频 Reader
│   ├── media/long_audio.py      # yt-dlp 下音轨 + ffmpeg silencedetect 切分 + 并发 ASR + 磁盘缓存
│   ├── ai/                      # client.py (Chat Completions) / asr.py / prompts.py
│   ├── pipeline/                # worker.py / summarizer.py (两段式) / archiver.py (raw_archive.zip)
│   ├── mailer/                  # diagrams.py (2x PNG 引擎) / renderer.py / smtp.py
│   └── web/                     # api_public.py / api_admin.py / static/{share.html,admin.html,sw.js,icon.svg}
├── tests/                       # 29 项全离线单元与 FastAPI 集成测试
├── Dockerfile                   # python:3.12-slim + ffmpeg + fonts-wqy-zenhei (DaoCloud/清华源)
├── docker-compose.yml           # Compose v2.4 (适配 DS718+ docker-compose 1.28.5, mem_limit 1g)
└── .env.example
```

---

## 4. 核心交互时序图

### 4.1 端到端主链路（提交 → 采集/ASR → 两段式研报 → 2x 图表与邮件送达）

```mermaid
sequenceDiagram
    autonumber
    actor User as 家庭成员手机 (iOS/Android)
    participant API as FastAPI (/api/v1/submit)
    participant DB as SQLite (WAL)
    participant Worker as TaskWorker (单并发)
    participant Bili as BilibiliReader + long_audio
    participant DS as DeepSeek API (Flash + ASR)
    participant Render as Diagrams + Renderer + Archiver
    participant Mail as QQ SMTP -> 成员邮箱

    User->>API: POST /api/v1/submit (Bearer Token + 分享文案)
    API->>DB: 校验 Token 哈希 -> 写入 tasks (status=queued)
    API-->>User: 202 Accepted (小于 500ms 即时确认)
    API-)Worker: wake() 唤醒后台线程

    Worker->>DB: claim_next_task() (queued -> extracting)
    Worker->>Bili: resolve() 展开 b23.tv 短链 (逐跳防 SSRF) -> BV+part
    Worker->>DB: 查询 content_cache (7 天内有效缓存?)

    Worker->>Bili: extract() 拉取元数据/外链/章节/字幕/分页评论+楼中楼/全量弹幕
    alt 无官方 CC 或 AI 字幕
        Bili->>Bili: yt-dlp 仅下音轨 + ffmpeg silencedetect 智能切分 (<=105s)
        Bili->>DS: 3 并发 POST /v1/tools/asr 转写 WAV 片段
        DS-->>Bili: 返回文字并拼装 [mm:ss] 逐字稿 (磁盘缓存 7 天)
    end
    Bili->>Bili: yt-dlp 低码率流 + ffmpeg 场景/章节/弹幕峰值抽帧 + dHash 去重压缩
    Bili-->>Worker: 返回统一 ContentBundle

    Worker->>DS: Pass 1: deepseek-flash (thinking=enabled + 关键帧看图 + 防注入)
    DS-->>Worker: 深度笔记 Markdown (含 [mm:ss]、Mermaid、SectionMap、FRAME 标记)

    Worker->>DS: Pass 2: deepseek-flash (thinking=disabled, JSON 模式)
    DS-->>Worker: 3 分钟速览 JSON (一句话结论 + 总览分支 + 3~4 要点 + 避坑提醒)

    Worker->>Render: build_raw_archive_zip() 打包 4 份全量原始文件
    Worker->>Render: 渲染 2x PNG 总览图 / Mermaid / SectionMap + 三层 HTML
    Render-->>Worker: RenderedEmail (CID 邮件 HTML + 离线预览 HTML + ZIP)

    Worker->>DB: 写入 content_cache 与 usage_logs
    Worker->>Mail: SMTP_SSL 发送 multipart/mixed 邮件 (含 CID 图与 ZIP 附件)
    Mail-->>User: 手机邮箱收到深度研报
    Worker->>DB: 更新任务 status=done
```

### 4.2 跨成员缓存复用时序图

```mermaid
sequenceDiagram
    actor MemB as 成员 B
    participant API as FastAPI
    participant Worker as TaskWorker
    participant DB as SQLite content_cache
    participant Mail as QQ SMTP

    MemB->>API: 分享同一视频 (即使短链不同)
    API-->>MemB: 202 Accepted (立刻确认)
    Worker->>Worker: 展开短链归一为 bilibili:BV1xxxx:p1
    Worker->>DB: get_valid_cache("bilibili:BV1xxxx:p1")
    DB-->>Worker: 命中 7 天内有效缓存 (且附件存在)
    Worker->>Worker: 跳过采集/ASR/LLM，直接用缓存重渲染邮件
    Worker->>Mail: 秒发至成员 B 邮箱 (标注“命中家庭缓存秒发”)
    Worker->>DB: 标记 task status=done, cache_hit=1
```

### 4.3 B 站 Cookie 崩溃安全每日自动续期时序图

```mermaid
sequenceDiagram
    participant House as 定时管家 (24h 节流)
    participant Auth as BilibiliAuthManager
    participant Disk as data/secrets/bili_session.json (0600)
    participant Bili as passport.bilibili.com
    participant Admin as 管理员邮箱 (ADMIN_EMAIL)

    House->>Auth: maybe_refresh_cookie()
    Auth->>Bili: GET /x/passport-login/web/cookie/info?csrf=...
    alt refresh == false
        Bili-->>Auth: 无需刷新 -> 记录 checked_at
    else refresh == true
        Auth->>Auth: RSA-OAEP-SHA256 加密 refresh_<ts_ms> -> correspondPath
        Auth->>Bili: GET /correspond/1/<correspondPath> 提取 refresh_csrf
        Auth->>Bili: POST /x/passport-login/web/cookie/refresh
        Bili-->>Auth: 新 Set-Cookie + 新 refresh_token
        Auth->>Disk: 先原子落盘新凭据 (0600 tmp + os.replace)
        Auth->>Bili: POST /x/passport-login/web/confirm/refresh (注销旧会话)
    else 永久失效 (-101 / -111 / 86095)
        Auth->>Auth: 标记 needs_relogin=true
        opt alert_sent == false
            Auth->>Admin: 发送 1 封告警邮件 (防重复骚扰)
        end
    end
```

---

## 5. 数据流与三层邮件封装结构

```mermaid
flowchart LR
    RAW_IN["原始分享文案 / b23.tv / BV"] --> RES["ResolvedTarget (platform + id + part)"]
    RES --> BUNDLE["ContentBundle 五维数据结构"]

    BUNDLE -->|"全量无损通路"| ZIP["raw_archive.zip (独立附件)"]
    ZIP --> Z1["01_transcript.md"]
    ZIP --> Z2["02_comments.md"]
    ZIP --> Z3["03_danmaku.txt"]
    ZIP --> Z4["04_metadata.json"]

    BUNDLE -->|"高信噪比筛选通路"| P1_IN["头中尾文稿 + Top30评论 + Top8弹幕波峰 + 压缩关键帧"]
    P1_IN --> PASS1["Pass 1: deepseek-flash (thinking + vision)"]
    PASS1 --> MD["deep_markdown"]
    MD --> PASS2["Pass 2: deepseek-flash (JSON 速览)"]
    PASS2 --> BRIEF["BriefSummary"]

    MD & BRIEF --> VIZ["2x PNG 图表引擎 + 时间戳超链化 + 章节导图兜底"]
    VIZ --> MIME["RFC MIME 三层封装 (multipart/mixed)"]
    ZIP --> MIME
    MIME --> OUT["QQ 邮箱 / Gmail"]
```

---

## 6. 数据库 ER 图与任务状态机

```mermaid
erDiagram
    MEMBERS ||--o{ TASKS : submits
    CONTENT_CACHE ||--o{ TASKS : serves_cache
    TASKS ||--o{ USAGE_LOGS : records

    MEMBERS {
        int id PK
        string name
        string email
        string token_hash UK
        string token_hint
        string token_encrypted
        int enabled
        float created_at
    }

    TASKS {
        string id PK
        int member_id FK
        int cache_id FK
        string raw_input
        string platform
        string canonical_id
        int part
        string status
        int force_refresh
        int cache_hit
        int retry_count
        string error_message
        string progress_json
    }

    CONTENT_CACHE {
        int id PK
        string cache_key UK
        string platform
        string canonical_id
        int part
        string title
        string brief_json
        string deep_markdown
        string html_path
        string archive_zip_path
        float expires_at
    }

    USAGE_LOGS {
        int id PK
        string task_id
        string stage
        string provider
        string model
        int prompt_tokens
        int completion_tokens
        float audio_seconds
        int duration_ms
    }

    KV_STATE {
        string key PK
        string value_json
        float updated_at
    }
```

```mermaid
stateDiagram-v2
    [*] --> queued : POST /api/v1/submit 入队
    queued --> extracting : Worker claim_next_task()
    extracting --> sending : 命中 7 天 content_cache
    extracting --> transcribing : 无官方字幕 (触发 ASR)
    extracting --> summarizing_deep : 获取到官方字幕
    transcribing --> summarizing_deep : 分段转写完成
    summarizing_deep --> summarizing_brief : Pass 1 完成且通过一致性核验
    summarizing_brief --> rendering : Pass 2 速览 JSON 完成
    rendering --> sending : PNG 图表 + HTML + ZIP 生成完毕
    sending --> done : SMTP 投递成功

    extracting --> queued : 瞬时异常且 retry < max_retries
    transcribing --> queued : 瞬时异常且 retry < max_retries
    summarizing_deep --> queued : 瞬时异常且 retry < max_retries
    sending --> queued : 瞬时异常且 retry < max_retries

    extracting --> failed : 不支持链接 / 重试耗尽
    summarizing_deep --> failed : 【内容不符】熔断 / 重试耗尽
    sending --> failed : SMTP 永久失败
    failed --> queued : 管理员后台一键重试 / 强制重跑
    done --> [*]
```

---

## 7. 关键技术细节与未来扩展

1. **自适应长音频静音切分**：`ffmpeg silencedetect` 在 `[0.65*cap, cap]` 区间选取最靠近 90% 且停顿最长的切点，适配 DeepSeek ASR `120s / 8MiB` 上限（单段 ≤105s ≈ 3.36MB），3 并发转写并写盘缓存 7 天。
2. **0 成本 2x Retina PNG 图表引擎**：`overview_map`（顶部总览）、`mermaid`（带 `%% title:` 标题与防标签重叠 DAG 分层）、`sectionmap`（每大节封面提纲卡，含 `ensure_section_visuals()` 确定性兜底）、`chart`（数据柱状图），Linux 容器内使用 `fonts-wqy-zenhei` 中文字体，零浏览器依赖。
3. **关键帧融合与去重**：场景突变 + 章节节点 + 弹幕高能峰值三路融合，64-bit dHash 去重，宽 `720px` / JPEG `q=75` 压缩，正文精选 ≤4 张。
4. **多平台扩展（V2 小红书）**：在 `src/bili_drop/readers/xiaohongshu/` 实现 `BaseReader` 并注册进 `ReaderRegistry`，下游两段式研报、2x 图表引擎、HTML 邮件、附件归档、任务队列和手机分享入口全部零改动复用。
5. **当前 DS718+ 线上部署配置**：
   - 容器目录：`/volume1/docker/bili-drop`（`bili-drop:latest`，端口 `8780 -> 8000`，`mem_limit: 1g`）
   - Caddy 反代：推荐为 `bilidrop.example.com` 配置自动 Let's Encrypt 证书，并将 `/admin*` 限制在内网段访问
   - DDNS 解析：家庭宽带可搭配 `ddns-go` 自动同步公网 IP 至自定义域名
