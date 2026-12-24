"""RFC-compliant SMTP delivery (QQ Mail alt account default, portable to any SMTP provider)."""

from __future__ import annotations

import smtplib
import ssl
from email.header import Header
from email.mime.application import MIMEApplication
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Any, Optional

from ..config import Settings
from .renderer import RenderedEmail


class MailerError(RuntimeError):
    """Raised when SMTP configuration is missing or sending fails."""


def _attach_file_part(root: MIMEMultipart, ap: Path) -> None:
    suffix = ap.suffix.lower()
    raw = ap.read_bytes()
    if suffix == ".pdf":
        att = MIMEApplication(raw, _subtype="pdf")
    elif suffix == ".md":
        att = MIMEApplication(raw, _subtype="markdown")
    elif suffix == ".png":
        att = MIMEImage(raw, _subtype="png")
    elif suffix in (".jpg", ".jpeg"):
        att = MIMEImage(raw, _subtype="jpeg")
    elif suffix == ".zip":
        att = MIMEApplication(raw, _subtype="zip")
    else:
        att = MIMEApplication(raw, _subtype="octet-stream")
    att.add_header("Content-Disposition", "attachment", filename=("utf-8", "", ap.name))
    root.attach(att)


def build_mime_message(
    *,
    from_name: str,
    from_email: str,
    to_email: str,
    rendered: RenderedEmail,
    attachment_path: Optional[Path] = None,
    attachments: Optional[list[Path]] = None,
    max_bytes: int = 18_000_000,
) -> MIMEMultipart:
    """Build RFC multipart/mixed -> multipart/related -> multipart/alternative message with size guard."""
    inline_candidates = list(rendered.inline_images)
    att_list: list[Path] = []
    seen_att: set[str] = set()
    for p in list(attachments or []) + ([attachment_path] if attachment_path else []):
        if p is None:
            continue
        pp = Path(p)
        key = str(pp)
        if pp.is_file() and key not in seen_att:
            seen_att.add(key)
            att_list.append(pp)

    def _assemble(images: list[dict[str, Any]], files: list[Path]) -> MIMEMultipart:
        root = MIMEMultipart("mixed")
        root["From"] = formataddr((str(Header(from_name, "utf-8")), from_email))
        root["To"] = to_email
        root["Subject"] = str(Header(rendered.subject, "utf-8"))
        root["Date"] = formatdate(localtime=True)
        root["Message-ID"] = make_msgid(domain=from_email.split("@")[-1] if "@" in from_email else "bilidrop.local")

        related = MIMEMultipart("related")
        alt = MIMEMultipart("alternative")
        alt.attach(MIMEText(rendered.plain_text, "plain", "utf-8"))
        alt.attach(MIMEText(rendered.html_email, "html", "utf-8"))
        related.attach(alt)

        for img in images:
            p = Path(str(img.get("path") or ""))
            if not p.is_file():
                continue
            subtype = str(img.get("mime_subtype") or ("png" if p.suffix.lower() == ".png" else "jpeg"))
            part = MIMEImage(p.read_bytes(), _subtype=subtype)
            part.add_header("Content-ID", f"<{img['cid']}>")
            part.add_header("Content-Disposition", "inline", filename=str(img.get("filename") or f"{img['cid']}.{subtype}"))
            related.attach(part)

        root.attach(related)

        for ap in files:
            _attach_file_part(root, ap)
        return root

    msg = _assemble(inline_candidates, att_list)
    while len(msg.as_bytes()) > max_bytes and inline_candidates:
        inline_candidates.pop()
        msg = _assemble(inline_candidates, att_list)
    while len(msg.as_bytes()) > max_bytes and len(att_list) > 1:
        # Drop largest trailing attachment (typically raw_archive.zip) before ever dropping .md / share card
        att_list.pop()
        msg = _assemble(inline_candidates, att_list)
    return msg


def _send_raw_mime(settings: Settings, to_email: str, msg: MIMEMultipart) -> None:
    if not settings.smtp_host or not settings.smtp_user or not settings.smtp_password:
        raise MailerError("未完整配置 SMTP_HOST / SMTP_USER / SMTP_PASSWORD，无法发送邮件")
    from_email = settings.effective_smtp_from_email
    try:
        if settings.smtp_use_ssl:
            ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=30, context=ctx) as server:
                server.login(settings.smtp_user, settings.smtp_password)
                server.sendmail(from_email, [to_email], msg.as_bytes())
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as server:
                server.ehlo()
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
                server.login(settings.smtp_user, settings.smtp_password)
                server.sendmail(from_email, [to_email], msg.as_bytes())
    except smtplib.SMTPException as exc:
        raise MailerError(f"SMTP 发信失败：{type(exc).__name__}: {exc}") from exc
    except OSError as exc:
        raise MailerError(f"SMTP 网络连接失败：{exc}") from exc


def send_report_email(
    settings: Settings,
    *,
    to_email: str,
    rendered: RenderedEmail,
    attachment_path: Optional[Path] = None,
    attachments: Optional[list[Path]] = None,
) -> None:
    msg = build_mime_message(
        from_name=settings.smtp_from_name,
        from_email=settings.effective_smtp_from_email,
        to_email=to_email,
        rendered=rendered,
        attachment_path=attachment_path,
        attachments=attachments,
        max_bytes=settings.max_email_bytes,
    )
    _send_raw_mime(settings, to_email, msg)


def send_plain_notice(
    settings: Settings,
    *,
    to_email: str,
    subject: str,
    body_text: str,
) -> None:
    """Send a concise plain-text notification (task failure notice or Bilibili cookie alert)."""
    if not to_email or not settings.smtp_user or not settings.smtp_password:
        return
    msg = MIMEMultipart("alternative")
    from_email = settings.effective_smtp_from_email
    msg["From"] = formataddr((str(Header(settings.smtp_from_name, "utf-8")), from_email))
    msg["To"] = to_email
    msg["Subject"] = str(Header(subject, "utf-8"))
    msg["Date"] = formatdate(localtime=True)
    msg.attach(MIMEText(body_text, "plain", "utf-8"))
    _send_raw_mime(settings, to_email, msg)
