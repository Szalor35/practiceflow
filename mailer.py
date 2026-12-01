"""Minimal email sending over SMTP (works with Google Workspace).

Configure with environment variables:
  MAIL_SERVER    e.g. smtp.gmail.com  (or smtp-relay.gmail.com for a Workspace SMTP relay)
  MAIL_PORT      587
  MAIL_USERNAME  the sending mailbox, e.g. practiceflow@yourfirm.co.za
  MAIL_PASSWORD  an app password for that mailbox (never your normal password)
  MAIL_FROM      "PracticeFlow <practiceflow@yourfirm.co.za>" (defaults to MAIL_USERNAME)

If MAIL_SERVER is not set, emails are not sent; they are only logged (handy for local testing).
"""
from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage


def mail_configured() -> bool:
    return bool(os.environ.get("MAIL_SERVER"))


def send_email(to: str, subject: str, text: str, html: str | None = None) -> tuple[bool, str]:
    """Returns (delivered, error_message)."""
    if not mail_configured():
        return False, "Email not configured (MAIL_SERVER not set) – logged only"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("MAIL_FROM") or os.environ.get("MAIL_USERNAME", "")
    msg["To"] = to
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    try:
        port = int(os.environ.get("MAIL_PORT", "587"))
        with smtplib.SMTP(os.environ["MAIL_SERVER"], port, timeout=20) as s:
            s.starttls(context=ssl.create_default_context())
            if os.environ.get("MAIL_USERNAME"):
                s.login(os.environ["MAIL_USERNAME"], os.environ.get("MAIL_PASSWORD", ""))
            s.send_message(msg)
        return True, ""
    except Exception as exc:  # noqa: BLE001 - report any SMTP failure in the log
        return False, str(exc)[:500]
