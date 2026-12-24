# Security & Privacy Policy

## 1. Where Secrets & Runtime Data Live
BiliDrop is a self-hosted application with no built-in telemetry or central server. Runtime data and credentials are stored strictly in the locations you control:

- **Server environment configuration (`.env`)**: Stored in your deployment directory (project root alongside `docker-compose.yml`) and injected into the container via `env_file`. Never commit `.env` to Git.
- **Persistent runtime data (`DATA_DIR`, `/app/data` in Docker)**:
  - `bili_drop.db`: SQLite database storing task metadata, usage logs, and member records (member tokens are SHA-256 hashed for lookup and Fernet-encrypted at rest).
  - `secrets/bili_session.json` & `.fernet.key`: Encrypted Bilibili session credentials used only for requests to `*.bilibili.com`.
  - `cache/` & `transcripts/`: Temporary extracted keyframes, transcripts, and rendered report caches (clearable from `/admin`).
- **Android companion app (local device)**:
  - The member Bearer token is encrypted locally with `AndroidKeyStore` (`AES/GCM/NoPadding`).
  - Cloud backup (`android:allowBackup="false"`) and device-to-device data extraction rules exclude local preference files.
  - Non-LAN `http://` server URLs are rejected by default; private LAN `http://` requires explicit user confirmation.

## 2. Third-Party Data Flow Transparency
When you submit a Bilibili video URL, your self-hosted BiliDrop instance sends extracted public content **only to the third-party services you explicitly configure in `.env`**:

- **Bilibili (`*.bilibili.com` / `b23.tv`)**: Resolves share links and fetches public video metadata, subtitles, comments, danmaku, and media streams (using your optional Bilibili session cookie if logged in via `/admin`).
- **Configured LLM Provider (default `api.deepseek.com`)**: Receives extracted video title/metadata, transcript/subtitle text, selected comments, danmaku highlights, and compressed keyframes to synthesize the report. If `AGENT_WEB_SEARCH_ENABLED=true`, search queries derived from the video topic are issued through the configured search tool.
- **Configured ASR Provider (default `api.deepseek.com`)**: Only invoked when a video has no official/AI subtitles; receives segmented audio chunks of the video for speech-to-text transcription.
- **Configured SMTP Server (e.g., `smtp.qq.com`)**: Delivers the rendered HTML report and attachments to the bound member's email address.

## 3. Built-In Defensive Boundaries
- All link resolution and remote media downloads validate public IPs on every redirect hop to guard against SSRF against LAN or cloud metadata endpoints.
- Logs and error notices automatically redact configured API keys, SMTP passwords, and admin credentials.
- Member quotas, daily limits, active queue caps, and maximum video duration guards are enforced atomically in SQLite.

## 4. Hardening Recommendations
- **Scope**: BiliDrop is designed for personal, family, and small trusted-team self-hosting.
- **Admin isolation**: Place `/admin*` and `/api/admin*` behind a LAN allowlist or VPN (e.g., Caddy `remote_ip private_ranges`) rather than exposing them to the public internet.
- **Public VPS port binding**: On a public cloud server with a local reverse proxy, use `docker-compose.vps.yml` (binds `127.0.0.1:8780:8000` instead of `0.0.0.0:8780`).
- **Credential hygiene**: Use a strong `ADMIN_PASSWORD`, dedicated SMTP app password, and never commit `.env`, `data/`, `secrets/`, or `.jks`/`.keystore` files.

## 5. Reporting a Vulnerability
If you discover a security issue (such as SSRF bypass, auth/isolation bypass, token leakage, or HTML/XSS injection), please **do not** open a public issue with exploit details. Report it privately via GitHub Security Advisories on the repository.
