"""The AddFlo mailbox: one Google Workspace mailbox (e.g. addflo@yourfirm.co.za) that AddFlo sends from and reads
replies with. An admin connects it once (Manage -> Email); AddFlo keeps its refresh token encrypted.

Sending:   notification emails go out from the mailbox, with a Reply-To address unique to the job:
           addflo+job123.k3j9d8f2@yourfirm.co.za  (Gmail delivers +anything to the same mailbox).
Receiving: every few minutes AddFlo reads new mail sent to those addresses. A reply from a staff member who may
           work on the job becomes a comment on it (quoted text stripped); @mentions in it notify people as usual.
           Anything else is left alone in the inbox.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

import requests

from models import Setting, Task, User, db

SCOPES = "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.modify"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
LABEL = "AddFlo – processed"


class MailboxError(Exception):
    pass


# --------------------------------------------------------------------------- settings
def _get(key: str) -> str:
    s = db.session.get(Setting, key)
    return s.value if s and s.value else ""


def _set(key: str, value: str | None):
    s = db.session.get(Setting, key)
    if s is None:
        s = Setting(key=key)
        db.session.add(s)
    s.value = value or ""


def address() -> str:
    return _get("mailbox_email")


def connected() -> bool:
    return bool(_get("mailbox_token") and address())


def save_connection(email: str, refresh_token: str):
    from gtasks import encrypt
    _set("mailbox_email", email.lower())
    _set("mailbox_token", encrypt(refresh_token))
    _set("mailbox_label", "")


def disconnect():
    for k in ("mailbox_email", "mailbox_token", "mailbox_label"):
        _set(k, "")


# --------------------------------------------------------------------------- reply addresses
def _sig(task_id: int) -> str:
    secret = (os.environ.get("SECRET_KEY") or "dev-only-secret").encode()
    return hmac.new(secret, f"job:{task_id}".encode(), hashlib.sha256).hexdigest()[:10]


def reply_address(task_id: int) -> str:
    """addflo+job123.<signature>@domain - the signature stops anyone guessing addresses for other jobs."""
    box = address()
    if not box or "@" not in box:
        return ""
    local, domain = box.split("@", 1)
    return f"{local}+job{task_id}.{_sig(task_id)}@{domain}"


def task_from_address(addr: str) -> int | None:
    m = re.search(r"\+job(\d+)\.([0-9a-f]{10})@", addr or "", re.IGNORECASE)
    if not m:
        return None
    tid = int(m.group(1))
    return tid if hmac.compare_digest(m.group(2).lower(), _sig(tid)) else None


# --------------------------------------------------------------------------- Gmail API
def _access_token() -> str:
    from gtasks import decrypt
    refresh = decrypt(_get("mailbox_token"))
    if not refresh:
        raise MailboxError("mailbox not connected")
    r = requests.post(TOKEN_URL, data={
        "client_id": os.environ.get("GOOGLE_CLIENT_ID", ""), "client_secret": os.environ.get("GOOGLE_CLIENT_SECRET", ""),
        "refresh_token": refresh, "grant_type": "refresh_token"}, timeout=15)
    if r.status_code != 200:
        if "invalid_grant" in r.text:
            _set("mailbox_token", "")  # access was removed in the Google account - an admin must reconnect
            db.session.commit()
        raise MailboxError(f"token refresh failed ({r.status_code})")
    return r.json()["access_token"]


def _api(method: str, path: str, token: str, **kw) -> dict:
    r = requests.request(method, API + path, headers={"Authorization": f"Bearer {token}"}, timeout=20, **kw)
    if r.status_code >= 400:
        raise MailboxError(f"Gmail {method} {path.split('?')[0]} failed ({r.status_code})")
    return r.json() if r.content else {}


def send_many(messages: list[dict], app_name: str = "AddFlo") -> list[tuple[bool, str]]:
    """messages: {to, subject, text, html, task_id}. Sent from the mailbox with a per-job Reply-To."""
    if not messages:
        return []
    try:
        token = _access_token()
    except Exception as exc:  # noqa: BLE001
        return [(False, str(exc))] * len(messages)
    out = []
    for m in messages:
        msg = EmailMessage()
        msg["From"] = formataddr((app_name, address()))
        msg["To"] = m["to"]
        msg["Subject"] = m["subject"]
        if m.get("task_id"):
            msg["Reply-To"] = formataddr((app_name, reply_address(m["task_id"])))
        msg.set_content(m["text"])
        if m.get("html"):
            msg.add_alternative(m["html"], subtype="html")
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        try:
            _api("POST", "/messages/send", token, json={"raw": raw})
            out.append((True, ""))
        except Exception as exc:  # noqa: BLE001
            out.append((False, str(exc)[:500]))
    return out


# --------------------------------------------------------------------------- reading replies
REPLY_CUT = [
    re.compile(r"^On .{3,200}wrote:\s*$", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^Op .{3,200}geskryf:\s*$", re.IGNORECASE | re.MULTILINE),      # Afrikaans Gmail
    re.compile(r"^-{2,}\s*Original Message\s*-{2,}", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^From:\s.*$", re.MULTILINE),
    re.compile(r"^_{5,}\s*$", re.MULTILINE),
    re.compile(r"^-- \s*$", re.MULTILINE),                                        # signature
    re.compile(r"^Sent from my ", re.IGNORECASE | re.MULTILINE),
]


def clean_reply(text: str) -> str:
    """Only the new part of an email reply: cut at the quoted message / signature, drop '>' lines."""
    text = (text or "").replace("\r\n", "\n")
    cut = len(text)
    for rx in REPLY_CUT:
        m = rx.search(text)
        if m:
            cut = min(cut, m.start())
    lines = [l for l in text[:cut].split("\n") if not l.lstrip().startswith(">")]
    return "\n".join(lines).strip()


def _plain_text(payload: dict) -> str:
    """The text/plain body of a Gmail message (falls back to stripped HTML)."""
    def walk(p):
        mt = p.get("mimeType", "")
        if mt == "text/plain" and p.get("body", {}).get("data"):
            return base64.urlsafe_b64decode(p["body"]["data"]).decode("utf-8", "replace")
        for part in p.get("parts", []) or []:
            t = walk(part)
            if t:
                return t
        return ""
    text = walk(payload)
    if text:
        return text
    def walk_html(p):
        if p.get("mimeType") == "text/html" and p.get("body", {}).get("data"):
            return base64.urlsafe_b64decode(p["body"]["data"]).decode("utf-8", "replace")
        for part in p.get("parts", []) or []:
            t = walk_html(part)
            if t:
                return t
        return ""
    h = walk_html(payload)
    h = re.sub(r"(?is)<(script|style).*?</\1>", "", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", h)
    h = re.sub(r"(?i)<blockquote.*", "", h, flags=re.S)
    return re.sub(r"<[^>]+>", "", h)


def _label_id(token: str) -> str:
    lid = _get("mailbox_label")
    if lid:
        return lid
    labels = _api("GET", "/labels", token).get("labels", [])
    found = next((l for l in labels if l.get("name") == LABEL), None)
    if not found:
        found = _api("POST", "/labels", token, json={"name": LABEL, "labelListVisibility": "labelShow",
                                                     "messageListVisibility": "show"})
    _set("mailbox_label", found["id"])
    return found["id"]


def apply_reply(sender_email: str, task_id: int, body: str, app_url: str = "", app_name: str = "AddFlo") -> str:
    """Turn one email reply into a comment on the job. Returns what happened (for the log)."""
    from services import StageError, can_edit_task, stage_action
    import notify
    user = User.query.filter_by(email=(sender_email or "").lower(), active=True).first()
    if user is None:
        return "ignored: sender is not an AddFlo user"
    t = db.session.get(Task, task_id)
    if t is None:
        return "ignored: job not found"
    if not (can_edit_task(user, t) or user.is_manager):
        return "ignored: sender may not comment on this job"
    text = clean_reply(body)
    if not text:
        return "ignored: empty reply"
    text = text[:5000] + "\n\n(by email)"
    before = t.next_person_id
    if t.stage_defs:
        # comment on the current stage, or the latest earlier stage this person may comment on
        idx = t.stage_index
        targets = [i for i in range(max(idx, 0), -1, -1) if t.can_work_on_stage(user, i)] or [max(idx, 0)]
        try:
            stage_action(user, t, "comment", comment=text, target=targets[0])
        except StageError as exc:
            return f"ignored: {exc}"
    else:
        from models import TaskUpdate
        db.session.add(TaskUpdate(task_id=t.id, user_id=user.id, comment=text))
    notify.queue_job_event(t, user, "comment", before, comment=text, app_url=app_url, app_name=app_name)
    db.session.commit()
    return f"comment added to job {t.id} by {user.email}"


def fetch_replies(app_url: str = "", app_name: str = "AddFlo", limit: int = 30) -> dict:
    """Read new replies in the mailbox and add them as comments. Safe to run often."""
    stats = {"checked": 0, "comments": 0, "ignored": 0}
    if not connected():
        return stats
    token = _access_token()
    label = _label_id(token)
    db.session.commit()
    q = f"in:inbox is:unread -label:\"{LABEL}\" newer_than:14d"
    msgs = _api("GET", "/messages", token, params={"q": q, "maxResults": limit}).get("messages", [])
    for ref in msgs:
        m = _api("GET", f"/messages/{ref['id']}", token, params={"format": "full"})
        headers = {h["name"].lower(): h["value"] for h in m.get("payload", {}).get("headers", [])}
        targets = " ".join(headers.get(k, "") for k in ("to", "cc", "delivered-to"))
        task_id = None
        for a in re.findall(r"[\w.+-]+@[\w.-]+", targets):
            task_id = task_from_address(a)
            if task_id:
                break
        if not task_id:
            continue  # not a reply to an AddFlo email - leave it for a person to read
        stats["checked"] += 1
        sender = parseaddr(headers.get("from", ""))[1]
        result = apply_reply(sender, task_id, _plain_text(m.get("payload", {})), app_url, app_name)
        stats["comments" if result.startswith("comment") else "ignored"] += 1
        _api("POST", f"/messages/{ref['id']}/modify", token,
             json={"addLabelIds": [label], "removeLabelIds": ["UNREAD"]})
    return stats
