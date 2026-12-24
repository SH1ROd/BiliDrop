# Changelog

All notable changes to BiliDrop are documented in this file. Starting from `v1.0.3`, Python package, Docker image tags, GitHub Release, and Android companion app (`versionName`) share a unified release version.

## [v1.0.3] - 2026-12-25

### Security & Release Engineering
- **Android permanent Release signing**: Replaced temporary debug signing in release builds with a dedicated Release Keystore managed via protected GitHub Actions Secrets (`release-apk` job restricted to `v*` tag pushes), publishing both certificate SHA-256 fingerprint and APK SHA-256 checksum on Releases.
  - **One-time migration notice**: Users who previously installed the `v1.0.0` Debug-signed APK must keep their binding link, uninstall the old APK once, and install `v1.0.3`. All future upgrades (`v1.0.3` → `v1.0.4+`) will install smoothly in-place.
- **Android local credential & transport hardening**:
  - Encrypted stored member tokens locally using `AndroidKeyStore` (`AES/GCM/NoPadding`) with transparent migration from legacy plaintext preferences.
  - Disabled cloud backup (`android:allowBackup="false"`) and excluded preference files via Android 12+ `dataExtractionRules` and `fullBackupContent`.
  - Enforced transport policy: `https://` allowed normally; private LAN `http://` requires explicit user confirmation warning; public non-LAN `http://` rejected by default.
- **Deterministic builds & least-privilege CI**:
  - Updated `Dockerfile` to install locked dependencies from `uv.lock`.
  - Scoped GitHub Actions `permissions` per job (`test`: `contents: read`, `docker`: `packages: write`, `release-apk`: `contents: write`) and switched CI test sync to `uv sync --locked --extra dev`.
  - Tightened `.dockerignore` and `.gitignore` (excluding local keystores, private keys, SQLite WAL/SHM files, and non-runtime docs/examples from Docker build context).
  - Added `no-new-privileges:true` to `docker-compose.yml`, plus standalone `docker-compose.vps.yml` (loopback `127.0.0.1:8780` hardening for public VPS reverse proxy) and `docker-compose.build.yml` (local source build override).

### Documentation & Showcase
- Unified version to `1.0.3` (`pyproject.toml`, `bili_drop.__version__`, Android `versionName="1.0.3"` / `versionCode=4`).
- Added `license = "AGPL-3.0-only"` metadata in `pyproject.toml` and aligned all docs with open-source AGPL-3.0 positioning.
- Cleaned internal private-deployment script references from public docs and reorganized `.env.example` into required / recommended / advanced sections.
- Expanded `SECURITY.md` with accurate secret storage locations and third-party AI/ASR/SMTP data-flow transparency.
- Added 5 real end-to-end showcase reports (`examples/`), product UI previews (`docs/assets/`), and third-party content copyright disclaimers.

## [v1.0.0] - 2026-12-24

- Initial public open-source release of BiliDrop under GNU AGPL-3.0.
- Bilibili 5-dimension deep analysis pipeline (official/AI subtitles + ASR fallback, keyframes, comments & subreplies, danmaku peaks, web verification).
- 4-piece email delivery: continuous single-page PDF, vector mindmap share card, Obsidian-ready Markdown, and raw archive ZIP.
- 4-level mobile access ladder (L0 Web / L1 Home Screen / L2 iOS Shortcut / L3 Android Companion APK) and `/admin` operations console with credits, rate limits, and DeepSeek usage analytics.
