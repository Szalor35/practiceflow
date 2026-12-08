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
    for k in ("mailbox_email", "mailbox_token", "mailbox_label", "mailbox_rechecked"):
        _set(k, "")


# --------------------------------------------------------------------------- reply addresses
def _sig(task_id: int, stage_idx: int | None = None) -> str:
    secret = (os.environ.get("SECRET_KEY") or "dev-only-secret").encode()
    key = f"job:{task_id}" if stage_idx is None else f"job:{task_id}:s{stage_idx}"
    return hmac.new(secret, key.encode(), hashlib.sha256).hexdigest()[:10]


def reply_address(task_id: int, stage_idx: int | None = None) -> str:
    """addflo+job123s4.<signature>@domain - job 123, stage 4. The signature stops anyone guessing addresses."""
    box = address()
    if not box or "@" not in box:
        return ""
    local, domain = box.split("@", 1)
    s = f"s{stage_idx}" if stage_idx is not None and stage_idx >= 0 else ""
    return f"{local}+job{task_id}{s}.{_sig(task_id, stage_idx if s else None)}@{domain}"


def parse_reply_address(addr: str) -> tuple[int, int | None] | None:
    """(job id, stage index or None) from a reply address, or None if it isn't one / the signature is wrong."""
    m = re.search(r"\+job(\d+)(?:s(\d+))?\.([0-9a-f]{10})@", addr or "", re.IGNORECASE)
    if not m:
        return None
    tid, sidx = int(m.group(1)), (int(m.group(2)) if m.group(2) is not None else None)
    return (tid, sidx) if hmac.compare_digest(m.group(3).lower(), _sig(tid, sidx)) else None


def task_from_address(addr: str) -> int | None:
    p = parse_reply_address(addr)
    return p[0] if p else None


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
            msg["Reply-To"] = formataddr((app_name, reply_address(m["task_id"], m.get("stage_idx"))))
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
    re.compile(r"^-- ?\s*$", re.MULTILINE),                                       # signature delimiter
    re.compile(r"^Sent from my ", re.IGNORECASE | re.MULTILINE),
    # sign-offs and the usual signature blocks: everything from here on is signature, not the reply
    re.compile(r"^[*_\s]*(kind(est)?\s+regards|best\s+regards|warm\s+regards|regards|groete|vriendelike\s+groete|"
               r"thank\s*s?\s*(you)?|thanks|cheers|sincerely)[\s,.!*_]*$", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^[*_\s]*(email\s+)?disclaimer\b", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^[*_\s]*please\s+note\s+that\s+our\s+offices?\b", re.IGNORECASE | re.MULTILINE),
]


def clean_reply(text: str) -> str:
    """Only the new part of an email reply: cut at the quoted message, sign-off or signature; drop '>' lines."""
    text = (text or "").replace("\r\n", "\n")
    cut = len(text)
    for rx in REPLY_CUT:
        for m in rx.finditer(text):
            if m.start() > 0 and text[:m.start()].strip():   # never cut away the whole reply
                cut = min(cut, m.start())
                break
    lines = [l for l in text[:cut].split("\n") if not l.lstrip().startswith(">")]
    out = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", out)


class _ReplyHTML:
    """Text of an HTML email without the signature and quoted message (Gmail and Outlook markers)."""
    SKIP_CLASSES = ("gmail_signature", "gmail_quote", "gmail_attr", "moz-signature", "moz-cite-prefix")
    SKIP_IDS = ("signature", "x_signature", "divrplyfwdmsg", "x_divrplyfwdmsg", "appendonsend", "mail-editor-reference-message-container")

    def __init__(self, html_text: str):
        from html.parser import HTMLParser
        outer = self
        self.parts, self.skip_depth, self.stopped = [], 0, False

        class P(HTMLParser):
            VOID = {"br", "img", "hr", "meta", "link", "input", "wbr"}

            def handle_starttag(self, tag, attrs):
                if outer.stopped:
                    return
                a = dict(attrs)
                cls = (a.get("class") or "").lower()
                ident = (a.get("id") or "").lower()
                if tag == "hr" and not outer.skip_depth:   # Outlook puts the quoted message after a line
                    outer.stopped = True
                    return
                if outer.skip_depth:
                    if tag not in self.VOID:
                        outer.skip_depth += 1
                    return
                if (tag == "blockquote" or any(c in cls for c in outer.SKIP_CLASSES) or ident in outer.SKIP_IDS
                        or a.get("data-smartmail") == "gmail_signature"):
                    outer.skip_depth = 1
                    return
                if tag in ("br", "p", "div", "li", "tr"):
                    outer.parts.append("\n")

            def handle_endtag(self, tag):
                if outer.stopped:
                    return
                if outer.skip_depth:
                    outer.skip_depth -= 1
                    return
                if tag in ("p", "div", "li", "tr"):
                    outer.parts.append("\n")

            def handle_data(self, data):
                if not outer.stopped and not outer.skip_depth:
                    outer.parts.append(data)

        p = P(convert_charrefs=True)
        p.feed(re.sub(r"(?is)<(script|style|head).*?</\1>", "", html_text or ""))

    def text(self) -> str:
        t = "".join(self.parts).replace("\xa0", " ")
        t = "\n".join(l.rstrip() for l in t.split("\n"))
        return re.sub(r"\n{3,}", "\n\n", t).strip()


def _part(payload: dict, mime: str) -> str:
    if payload.get("mimeType") == mime and payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", "replace")
    for part in payload.get("parts", []) or []:
        t = _part(part, mime)
        if t:
            return t
    return ""


def _plain_text(payload: dict) -> str:
    """The reply text of a Gmail message. The HTML part is preferred because it marks the signature and the
    quoted message exactly; the plain-text part is the fallback."""
    h = _part(payload, "text/html")
    if h:
        t = _ReplyHTML(h).text()
        if t:
            return t
    return _part(payload, "text/plain")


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


def guess_stage(task_id: int, sender_email: str) -> int | None:
    """Which stage an emailed reply answers when the address doesn't say: the stage of the latest comment that
    tagged the sender, else of the email the sender last got about the job, else the latest comment by someone else."""
    import notify
    from models import EmailOutbox, TaskUpdate
    t = db.session.get(Task, task_id)
    u = User.query.filter_by(email=(sender_email or "").lower()).first()
    if not t or not u or not t.stage_defs:
        return None
    idx = {st["name"]: i for i, st in enumerate(t.stage_defs)}
    ups = (TaskUpdate.query.filter(TaskUpdate.task_id == t.id, TaskUpdate.user_id != u.id, TaskUpdate.stage.isnot(None),
                                   TaskUpdate.comment != "").order_by(TaskUpdate.id.desc()).limit(50).all())
    for up in ups:
        if up.stage in idx and "@" in (up.comment or "") and any(m.id == u.id for m in notify.find_mentions(up.comment)):
            return idx[up.stage]
    last = EmailOutbox.query.filter_by(task_id=t.id, user_id=u.id).order_by(EmailOutbox.id.desc()).first()
    if last and last.stage in idx:
        return idx[last.stage]
    for up in ups:
        if up.stage in idx and not (up.comment or "").endswith("(by email)"):
            return idx[up.stage]
    return None


def tidy_email_comments() -> int:
    """One-off: comments that came in by email before signatures were stripped and stages known - clean the
    text and move each under the comment it answers. Runs once (remembered in settings)."""
    from models import TaskUpdate
    if _get("email_comments_tidied"):
        return 0
    n = 0
    for up in TaskUpdate.query.filter(TaskUpdate.comment.like("%(by email)")).all():
        body = up.comment[: -len("(by email)")].rstrip()
        cleaned = clean_reply(body) or body
        changed = cleaned != body
        if up.user and up.task and up.task.stage_defs:
            sidx = None
            # the latest comment before this one that tagged the author
            import notify
            names = {st["name"]: i for i, st in enumerate(up.task.stage_defs)}
            for prev in (TaskUpdate.query.filter(TaskUpdate.task_id == up.task_id, TaskUpdate.id < up.id,
                                                 TaskUpdate.user_id != up.user_id, TaskUpdate.comment.contains("@"))
                         .order_by(TaskUpdate.id.desc()).limit(30).all()):
                if prev.stage in names and any(m.id == up.user_id for m in notify.find_mentions(prev.comment)):
                    sidx = names[prev.stage]
                    break
            if sidx is not None and up.stage != prev.stage:
                up.stage = prev.stage
                changed = True
        if changed:
            up.comment = cleaned + "\n\n(by email)"
            n += 1
    _set("email_comments_tidied", "1")
    db.session.commit()
    return n


def apply_reply(sender_email: str, task_id: int, body: str, app_url: str = "", app_name: str = "AddFlo",
                stage_idx: int | None = None) -> str:
    """Turn one email reply into a comment on the job - on the stage the email was about when possible.
    Returns what happened (shown in the replies log on Manage -> Email)."""
    from services import StageError, can_edit_task, stage_action
    import notify
    user = User.query.filter_by(email=(sender_email or "").lower(), active=True).first()
    if user is None:
        return f"not added: {sender_email or 'the sender'} is not an AddFlo user"
    t = db.session.get(Task, task_id)
    if t is None:
        return "not added: the job no longer exists"
    if not (can_edit_task(user, t) or user.is_manager):
        return f"not added: {user.display_name} is not on this job"
    text = clean_reply(body)
    if not text:
        return "not added: the reply was empty"
    text = text[:5000] + "\n\n(by email)"
    before = t.next_person_id
    stage_name = ""
    if t.stage_defs:
        defs = t.stage_defs
        wanted = stage_idx if stage_idx is not None and 0 <= stage_idx < len(defs) else max(t.stage_index, 0)
        # the stage the email was about, else the nearest earlier stage this person may comment on
        options = [wanted] + [i for i in range(wanted - 1, -1, -1)] + list(range(wanted + 1, len(defs)))
        target = next((i for i in options if t.can_comment_on_stage(user, i)), None)
        if target is None:
            return f"not added: {user.display_name} may not comment on this job's stages"
        if target != wanted and stage_idx is not None:   # couldn't go on the stage it answers: say where it belongs
            text = f"(reply to a comment on “{defs[wanted]['name']}”)\n" + text
        try:
            stage_action(user, t, "comment", comment=text, target=target)
        except StageError as exc:
            return f"not added: {exc}"
        stage_name = defs[target]["name"]
    else:
        from models import TaskUpdate
        db.session.add(TaskUpdate(task_id=t.id, user_id=user.id, comment=text))
    notify.queue_job_event(t, user, "comment", before, comment=text, app_url=app_url, app_name=app_name,
                           stage=stage_name)
    db.session.commit()
    return f"comment added{(' on “' + stage_name + '”') if stage_name else ''}"


def fetch_replies(app_url: str = "", app_name: str = "AddFlo", limit: int = 30, recheck: bool = False) -> dict:
    """Read new replies in the mailbox and add them as comments. Safe to run often."""
    stats = {"checked": 0, "comments": 0, "ignored": 0}
    if not connected():
        return stats
    token = _access_token()
    label = _label_id(token)
    db.session.commit()
    from models import InboundReply, utcnow
    from datetime import timedelta
    tidy_email_comments()
    # Once, after this version is deployed: look again at every reply of the last 14 days (some were turned away
    # under older rules and never logged). After that, each run reads new replies and retries the ones not added.
    if not _get("mailbox_rechecked"):
        recheck = True
        _set("mailbox_rechecked", "1")
        db.session.commit()
    q = f"in:inbox -label:\"{LABEL}\" newer_than:14d"   # read or unread: the label marks what's done
    if recheck:
        q, limit = "newer_than:14d", max(limit, 100)
    msgs = _api("GET", "/messages", token, params={"q": q, "maxResults": limit}).get("messages", [])
    # retry replies that weren't added yet (e.g. the person has since been tagged or put on the job)
    since = utcnow() - timedelta(days=14)
    seen = {m["id"] for m in msgs}
    for r in (InboundReply.query.filter(InboundReply.added.is_(False), InboundReply.received_at >= since)
              .order_by(InboundReply.id.desc()).limit(50).all()):
        if r.gmail_id and r.gmail_id not in seen:
            msgs.append({"id": r.gmail_id})
            seen.add(r.gmail_id)
    for ref in msgs:
        if InboundReply.query.filter_by(gmail_id=ref["id"], added=True).first():
            continue   # already a comment
        try:
            m = _api("GET", f"/messages/{ref['id']}", token, params={"format": "full"})
        except MailboxError:
            continue   # deleted from the mailbox
        headers = {h["name"].lower(): h["value"] for h in m.get("payload", {}).get("headers", [])}
        targets = " ".join(headers.get(k, "") for k in ("to", "cc", "delivered-to", "x-original-to"))
        parsed = None
        for a in re.findall(r"[\w.+-]+@[\w.-]+", targets):
            parsed = parse_reply_address(a)
            if parsed:
                break
        if not parsed:
            continue  # not a reply to an AddFlo email - leave it for a person to read
        stats["checked"] += 1
        task_id, stage_idx = parsed
        sender = parseaddr(headers.get("from", ""))[1]
        if stage_idx is None:   # older reply address without the stage
            stage_idx = guess_stage(task_id, sender)
        body = _plain_text(m.get("payload", {}))
        try:
            result = apply_reply(sender, task_id, body, app_url, app_name, stage_idx)
        except Exception as exc:  # noqa: BLE001 - log it and carry on with the next reply
            db.session.rollback()
            result = f"not added: error ({str(exc)[:150]})"
        added = result.startswith("comment added")
        stats["comments" if added else "ignored"] += 1
        prev = InboundReply.query.filter_by(gmail_id=ref["id"]).first()
        first_seen = prev.received_at if prev else None
        InboundReply.query.filter_by(gmail_id=ref["id"]).delete()   # keep only the latest outcome
        db.session.add(InboundReply(gmail_id=ref["id"], from_email=sender[:255], task_id=task_id, added=added,
                                    received_at=first_seen or utcnow(),
                                    stage="" if stage_idx is None else str(stage_idx), result=result[:300],
                                    snippet=clean_reply(body)[:300]))
        db.session.commit()
        _api("POST", f"/messages/{ref['id']}/modify", token,
             json={"addLabelIds": [label], "removeLabelIds": ["UNREAD"]})
    return stats
