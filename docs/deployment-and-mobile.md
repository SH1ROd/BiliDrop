# BiliDrop 部署与手机端分享配置指南

本指南涵盖：
1. 本地 PC / 群晖 DS718+ Docker 部署步骤
2. Caddy v2 公网 HTTPS 接入与 `/admin` 内网隔离
3. QQ 邮箱小号 SMTP 授权码获取
4. iOS 快捷指令 & Android PWA / HTTP Shortcuts 配置

---

## 1. 准备工作：配置 `.env`

在项目根目录复制模板：

```bash
cp .env.example .env
```

按以下说明填写关键配置（**严禁将 `.env` 提交至 Git**）：

1. **`PUBLIC_BASE_URL`**：对外公网 HTTPS 地址（如 `https://bilidrop.example.com`）；仅本地测试可保持 `http://localhost:8000`。
2. **`ADMIN_PASSWORD` & `ADMIN_EMAIL`**：管理后台密码与 B 站 Cookie 永久失效告警收件邮箱。
3. **`DEEPSEEK_API_KEY`**：在 DeepSeek 开放平台获取；同一把 Key 自动同时用于 `deepseek-flash` 研报看图与 `deepseek/asr` 无字幕语音转写。
4. **QQ 邮箱小号 SMTP**：
   - 登录你的 QQ 邮箱小号网页版 → **设置 → 账号 → POP3/IMAP/SMTP/Exchange/CardDAV/CalDAV 服务** → 开启 **POP3/SMTP 服务** → 按提示发送短信获取 **16 位授权码**。
   - 填入 `.env`：
     - `SMTP_HOST=smtp.qq.com`
     - `SMTP_PORT=465`
     - `SMTP_USE_SSL=true`
     - `SMTP_USER=你的小号@qq.com`
     - `SMTP_PASSWORD=刚刚获取的16位授权码`
   - 若家人中有 **Gmail** 收件人，首次收到邮件若落在垃圾箱，点击一次「报告非垃圾邮件」并将发件小号加入通讯录即可。

---

## 2. 本地验证（Windows / Linux）

### 方式 A：单条视频 CLI 快速验收（不启服务，直接生成本地预览 HTML + ZIP）
```powershell
uv sync --extra dev
uv run bili-drop run-once "https://www.bilibili.com/video/BV1xxxxxxxxxx" --out ./output/test1
# 如需同时测试真实 SMTP 发信：
uv run bili-drop run-once "https://www.bilibili.com/video/BV1xxxxxxxxxx" --out ./output/test1 --send-to your@qq.com
```
运行完成后，直接用浏览器打开 `./output/test1/report_preview.html` 验收三层排版效果，并解压查看 `*_raw_archive.zip` 附件。

### 方式 B：启动完整 Web 服务
```powershell
uv run bili-drop serve
```
访问 `http://127.0.0.1:8000/admin` 登录后台：
1. 点击「扫码登录」用 B 站 App 扫码建立共享登录态（之后每日自动续期）。
2. 添加家庭成员与收件邮箱，点击「配置指引」获取对应成员的手机端配置。

---

## 3. 群晖 DS718+ Docker Compose 部署

> **运维原则（PC 优先构建，不折腾 NAS）**：群晖 DS718+（赛扬 J3455 + 机械硬盘）仅负责运行容器。涉及 Docker 镜像构建（尤其是系统包、字体、依赖变更）时，**一律优先在本地 Windows PC（同为 `linux/amd64` 架构）通过 Docker Desktop 构建，再经千兆内网导入 NAS 零构建启动**，比直接在 NAS 构建快 5~10 倍。

1. **推荐发布方式（本地 PC 构建 → 内网灌入 DS718+）**：
   ```powershell
   # 先启动本地 Docker Desktop，然后一条命令完成构建 + 传输 + 加载 + 零构建重启 + 健康检查：
   .\scripts\deploy-nas.ps1 -LocalBuild
   ```
2. 首次在 NAS 上初始化目录与 `.env`：
   ```bash
   git clone <你的 Gitea 仓库地址> bili-drop
   cd bili-drop
   cp .env.example .env
   nano .env
   ```
   （仅在 PC 无法使用 Docker 时，才在 NAS 本地运行 `docker-compose up -d --build` 作为兜底。）
3. 在现有 Caddy v2 的 `sites.caddy` 中添加一条反代（确保 `/admin` 仅允许家庭局域网访问）：
   ```caddyfile
   bilidrop.example.com {
       @admin path /admin* /api/admin*
       handle @admin {
           @lan remote_ip 192.168.0.0/16 10.0.0.0/8 127.0.0.1
           handle @lan {
               reverse_proxy 127.0.0.1:8780
           }
           respond "Forbidden" 403
       }
       reverse_proxy 127.0.0.1:8780
   }
   ```
   重载 Caddy 并在 DNS 添加 `drop` 的 A 记录（或 CNAME）即可。

---

## 4. 手机端系统分享菜单配置

先在管理后台 `/admin` 为每位家人创建成员，点击「**配置指引**」即可直接复制该成员专属参数。

### iOS：系统「快捷指令」（推荐）
1. 打开 iPhone 自带 **快捷指令（Shortcuts）** App，新建快捷指令并命名为 **BiliDrop 投递**。
2. 点击顶部快捷指令详情（`i` 图标），开启 **「在共享表单中显示」**；将接收类型设为「文本、URL、Safari 网页」。
3. 添加以下 3 个动作：
   - **动作 1 — 获取 URL 内容**：
     - URL：`https://bilidrop.example.com/api/v1/submit`
     - 方法：`POST`
     - 标头：`Authorization` = `Bearer <该成员专属Token>`
     - 请求体：`JSON`，添加字段 `text` = `快捷指令输入`
   - **动作 2 — 获取词典值**：从「URL 内容」获取键 `message`。
   - **动作 3 — 显示通知**：正文填入上一步的「词典值」，标题填 `BiliDrop 哔哩投递箱`。
4. **使用**：在 B 站 App 点「分享 → 更多 → BiliDrop 投递」，0.5 秒内弹出确认通知。

### Android 方式 1：PWA 添加到主屏幕（零安装 App）
1. 将后台「配置指引」中的 **一键绑定链接**（`https://.../share#token=...`）发给家人。
2. 用 **Chrome / Edge** 打开链接，页面会自动完成绑定并显示“已绑定：姓名”。
3. 点浏览器右上角菜单 → **「添加到主屏幕 / 安装应用」**。
4. 之后在 B 站 Android App 点「分享 → BiliDrop」即可自动提交。

### Android 方式 2：HTTP Shortcuts 兜底（兼容所有国产 ROM）
若部分国产安卓手机浏览器不支持 PWA `share_target`：
1. 安装开源免费 App **HTTP Shortcuts**（Google Play / F-Droid / GitHub Release）。
2. 在后台点击「下载 HTTP Shortcuts 导入配置 (.json)」发给家人并导入，即可直接出现在系统分享菜单中。
