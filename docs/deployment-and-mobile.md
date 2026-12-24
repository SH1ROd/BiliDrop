# BiliDrop 部署与多端配置指南

本指南涵盖：
1. 环境变量 `.env` 准备与 SMTP 发件配置
2. Docker Compose 标准部署（GHCR 预构建拉取 / 本地源码构建 / 公网 VPS 端口加固 / 低功耗 NAS 离线导入）
3. Caddy v2 公网 HTTPS 接入与 `/admin` 内网隔离
4. 四级入口配置（网页直用 / 桌面书签 / iOS 快捷指令 / Android 开源轻应用）

---

## 1. 准备工作：配置 `.env`

在项目根目录复制模板：

```bash
cp .env.example .env
```

首次部署至少填写以下核心配置（**严禁将 `.env` 提交至 Git**）：

1. **`PUBLIC_BASE_URL`**：对外公网 HTTPS 地址（如 `https://bilidrop.example.com`）；仅局域网直连可填 `http://192.168.1.100:8780`。
2. **`ADMIN_PASSWORD` & `ADMIN_EMAIL`**：管理后台 `/admin` 登录密码，以及用于接收 B 站 Cookie 失效 / 余额不足告警的管理员邮箱。
3. **`DEEPSEEK_API_KEY`**（也兼容 `LLM_API_KEY`）：在 DeepSeek 开放平台获取；同一把 Key 默认同时用于研报生成与无字幕视频语音转写。
4. **发件邮箱 SMTP**（个人自用推荐 QQ 邮箱小号 + SMTP 授权码）：
   - 登录 QQ 邮箱网页版 → **设置 → 账号 → POP3/IMAP/SMTP 服务** → 开启 **POP3/SMTP 服务** → 获取 **16 位授权码**。
   - 填入 `.env`：`SMTP_HOST=smtp.qq.com`、`SMTP_PORT=465`、`SMTP_USE_SSL=true`、`SMTP_USER=sender@example.com`、`SMTP_PASSWORD=<16位授权码>`。
   - 若使用 Gmail 等海外邮箱收件，首次邮件若落在垃圾箱，标记一次「非垃圾邮件」并将发件地址加入通讯录即可。

---

## 2. Docker Compose 部署

### 方式 A：直接拉取 GHCR 预构建镜像（推荐，适合 NAS 与轻量主机）

```bash
git clone https://github.com/SH1ROd/BiliDrop.git
cd BiliDrop
cp .env.example .env
# 编辑 .env 填入必填项后启动
docker compose up -d
curl http://127.0.0.1:8780/health
```

> 默认 `docker-compose.yml` 映射宿主机 `8780:8000`，方便 NAS 用户在局域网通过 `http://<NAS_IP>:8780/admin` 直接打开管理后台。

### 方式 B：公网 VPS 部署加固（仅绑定回环地址，配合同机反代）

如果你部署在公网云主机上，并且前面有同机 Caddy / Nginx 反向代理，建议叠加 `docker-compose.vps.yml`，避免将 `8780` 端口暴露在公网网卡：

```bash
docker compose -f docker-compose.yml -f docker-compose.vps.yml up -d
```

### 方式 C：自行修改源码并本地构建

使用独立的 `docker-compose.build.yml` 叠加文件即可直接从当前源码构建镜像：

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

### 方式 D：低功耗 NAS 离线构建导入（可选技巧）

若你修改了源码且目标机器是低功耗 NAS（不适合直接跑 Docker 构建），可在同架构（`linux/amd64`）的高性能电脑上构建并导出镜像，再导入 NAS 零构建启动：

```bash
# 1. 在开发机构建并打包镜像
docker build --platform linux/amd64 -t ghcr.io/sh1rod/bilidrop:local .
docker save ghcr.io/sh1rod/bilidrop:local | gzip > bilidrop-local.tar.gz

# 2. 传到 NAS 后导入并启动（将 compose 中 image 改为 ghcr.io/sh1rod/bilidrop:local）
gunzip -c bilidrop-local.tar.gz | docker load
docker compose up -d --no-build
```

---

## 3. 公网 HTTPS 反向代理与 `/admin` 隔离（Caddy v2 示例）

强烈建议**仅对公网暴露 `/share` 和 `/api/v1/*`**，将 `/admin*` 与 `/api/admin*` 限制在局域网或 VPN 网段：

```caddyfile
bilidrop.example.com {
    @admin path /admin* /api/admin*
    handle @admin {
        @lan remote_ip private_ranges
        handle @lan {
            reverse_proxy 127.0.0.1:8780
        }
        respond "Forbidden" 403
    }
    reverse_proxy 127.0.0.1:8780
}
```

---

## 4. 本地 Python 开发与单视频 CLI 体验

```bash
uv sync --locked --extra dev
uv run pytest -v

# 启动本地 Web 服务（/share 投递页，/admin 管理后台）
uv run bili-drop serve

# 单条视频命令行验收（生成本地预览 HTML 与原始归档 ZIP）
uv run bili-drop run-once "https://www.bilibili.com/video/BV1xxxxxxxxxx" --out ./output/test1
```

---

## 5. 多端入口配置（L0 ~ L3）

先在管理后台 `/admin` 创建成员并获取专属配置，点击「**配置指引**」即可一键复制：

- **L0 纯网页直用（零安装）**：直接打开专属链接 `https://<你的域名>/share#token=<专属Token>`，粘贴 B 站视频链接或分享文案即可投递。
- **L1 手机桌面书签**：用手机浏览器打开专属链接后选择「添加到主屏幕」，点图标即可自动读取剪贴板一键投递。
- **L2 iPhone 快捷指令**：在 iPhone 自带「快捷指令」App 中开启「在共享表单中显示」，添加「获取 URL 内容（POST `/api/v1/submit`，Header `Authorization: Bearer <Token>`，JSON Body `{"text": "<快捷指令输入>"}`）→ 获取词典值 `message` → 显示通知」，即可在 B 站分享菜单 1 秒投递。
- **L3 Android 开源轻应用**：在 [GitHub Releases](https://github.com/SH1ROd/BiliDrop/releases) 下载官方签名版 `BiliDrop-OpenSource-v*.apk`，首次打开粘贴你的 `/share#token=...` 绑定链接完成校验，即可在 B 站内分享直达且停留原视频不跳屏。
  - 安全说明：App 默认要求使用 `https://`；若为家庭局域网私有 IP（如 `http://192.168.x.x:8780`），首次绑定会弹出明确的风险确认后放行；公网明文 `http://` 默认拒绝。
