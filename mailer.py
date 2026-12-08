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


def send_many(messages: list[tuple[str, str, str, str | None]]) -> list[tuple[bool, str]]:
    """Send several (to, subject, text, html) emails over one SMTP connection. Returns one result per message."""
    if not messages:
        return []
    if not mail_configured():
        return [(False, "Email not configured (MAIL_SERVER not set) – logged only")] * len(messages)
    out = []
    try:
        port = int(os.environ.get("MAIL_PORT", "587"))
        with smtplib.SMTP(os.environ["MAIL_SERVER"], port, timeout=15) as s:
            s.starttls(context=ssl.create_default_context())
            if os.environ.get("MAIL_USERNAME"):
                s.login(os.environ["MAIL_USERNAME"], os.environ.get("MAIL_PASSWORD", ""))
            for to, subject, text, html in messages:
                msg = EmailMessage()
                msg["Subject"], msg["To"] = subject, to
                msg["From"] = os.environ.get("MAIL_FROM") or os.environ.get("MAIL_USERNAME", "")
                msg.set_content(text)
                if html:
                    msg.add_alternative(html, subtype="html")
                try:
                    s.send_message(msg)
                    out.append((True, ""))
                except Exception as exc:  # noqa: BLE001
                    out.append((False, str(exc)[:500]))
    except Exception as exc:  # noqa: BLE001 - connection / login failed: all of them failed
        out += [(False, str(exc)[:500])] * (len(messages) - len(out))
    return out
