# Security & Privacy Policy

## 1. Local-First Credential Protection
- All runtime secrets (`.env`, Bilibili session cookies, encrypted member tokens) are stored exclusively in the user's self-hosted `DATA_DIR` and are never transmitted to any third-party telemetry server.
- Bilibili cookies are strictly sent only to `*.bilibili.com` domains; member tokens are hashed (SHA-256) for authentication and Fernet-encrypted at rest.
- All link resolution and media fetching enforce public-IP validation on every redirect hop to prevent SSRF attacks against LAN/metadata services.
- Logs and error notifications automatically redact configured API keys, SMTP passwords, and admin credentials.

## 2. Deployment Recommendations
- Always place `/admin` behind a LAN allowlist or VPN (e.g., Caddy `remote_ip private_ranges`) rather than exposing the admin console directly to the public internet.
- Use a strong `ADMIN_PASSWORD` and never commit `.env`, `data/`, or `cookies.txt` to any Git repository.

## 3. Reporting a Vulnerability
If you discover a security issue (such as SSRF bypass, token leakage, or HTML/XSS injection in rendered emails), please **do not** open a public issue with exploit details. Instead, report it privately via GitHub Security Advisories or contact the repository maintainer directly.
