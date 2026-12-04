"""Outgoing email over SMTP (Gmail app password). Settings come from the server's .env only."""

import asyncio
import smtplib
import ssl
from email.message import EmailMessage

from app.core.config import settings


def mail_enabled() -> bool:
    return bool(settings.smtp_user and settings.smtp_password)


def _send(to: str, subject: str, text: str, html: str | None) -> None:
    msg = EmailMessage()
    msg["From"] = f"{settings.smtp_from_name} <{settings.smtp_from or settings.smtp_user}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as s:
        s.starttls(context=ssl.create_default_context())
        s.login(settings.smtp_user, settings.smtp_password.replace(" ", ""))
        s.send_message(msg)


async def send_mail(to: str, subject: str, text: str, html: str | None = None) -> bool:
    """Send in a worker thread; returns False (and logs) instead of raising."""
    if not mail_enabled():
        print("Email not configured (SMTP_USER / SMTP_PASSWORD); not sending:", subject)
        return False
    try:
        await asyncio.to_thread(_send, to, subject, text, html)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Email to {to} failed: {exc}")
        return False
