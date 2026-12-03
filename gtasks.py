"""Google Tasks for partners: 'to invoice' reminders in the task list in Gmail.

Each partner connects once (OAuth, scope = Google Tasks only). AddFlo keeps their refresh token encrypted
and adds a task to a list called "AddFlo – to invoice" when one of their clients' annual jobs reaches the
stage with the 'Invoice client' tick-box. Ticking either side (AddFlo or Gmail) completes the other.
"""
from __future__ import annotations

import base64
import hashlib
import os
from datetime import date, datetime, timedelta

import requests
from cryptography.fernet import Fernet, InvalidToken

from models import InvoiceReminder, Task, TaskUpdate, User, db, utcnow

TASKS_SCOPE = "https://www.googleapis.com/auth/tasks"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://tasks.googleapis.com/tasks/v1"
LIST_TITLE = "AddFlo – to invoice"
INVOICE_WORDS = ("invoice client",)


class GoogleTasksError(Exception):
    pass


# --------------------------------------------------------------------------- encryption of refresh tokens
def _fernet() -> Fernet:
    secret = os.environ.get("SECRET_KEY") or "dev-only-secret"
    key = base64.urlsafe_b64encode(hashlib.sha256(("gtasks:" + secret).encode()).digest())
    return Fernet(key)


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str) -> str | None:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return None


# --------------------------------------------------------------------------- Google API (overridable in tests)
def _access_token(user: User) -> str:
    refresh = decrypt(user.gtasks_refresh_token or "")
    if not refresh:
        raise GoogleTasksError("not connected")
    r = requests.post(TOKEN_URL, data={
        "client_id": os.environ.get("GOOGLE_CLIENT_ID", ""), "client_secret": os.environ.get("GOOGLE_CLIENT_SECRET", ""),
        "refresh_token": refresh, "grant_type": "refresh_token"}, timeout=15)
    if r.status_code != 200:
        if r.status_code in (400, 401) and "invalid_grant" in r.text:
            user.gtasks_refresh_token = None  # access was revoked in the Google account
            user.gtasks_list_id = None
        raise GoogleTasksError(f"token refresh failed ({r.status_code})")
    return r.json()["access_token"]


def api(user: User, method: str, path: str, json=None, params=None) -> dict:
    token = _access_token(user)
    r = requests.request(method, API + path, headers={"Authorization": f"Bearer {token}"}, json=json, params=params,
                         timeout=15)
    if r.status_code >= 400:
        raise GoogleTasksError(f"Google Tasks {method} {path} failed ({r.status_code})")
    return r.json() if r.content else {}


def ensure_list(user: User) -> str:
    if user.gtasks_list_id:
        return user.gtasks_list_id
    lists = api(user, "GET", "/users/@me/lists", params={"maxResults": 100}).get("items", [])
    found = next((l for l in lists if l.get("title") == LIST_TITLE), None)
    if not found:
        found = api(user, "POST", "/users/@me/lists", json={"title": LIST_TITLE})
    user.gtasks_list_id = found["id"]
    return user.gtasks_list_id


# --------------------------------------------------------------------------- reminders
def invoice_stage(task: Task) -> str | None:
    """Name of the job's stage that holds the 'Invoice client' tick-box (annual work), if any."""
    for s in task.stage_defs:
        if any(any(w in it["item"].lower() for w in INVOICE_WORDS) for it in s["items"]):
            return s["name"]
    return None


def on_stage_entered(task: Task) -> InvoiceReminder | None:
    """Called after a job moves stage: create the partner's invoice reminder when it enters the invoice stage."""
    stage = invoice_stage(task)
    if not stage or task.stage != stage:
        return None
    partner = task.partner or (task.client.partner if task.client else None)
    if partner is None:
        return None
    rem = InvoiceReminder.query.filter_by(task_id=task.id).first()
    if rem is None:
        rem = InvoiceReminder(task_id=task.id, partner_id=partner.id, status="open")
        db.session.add(rem)
    return rem


def _title(task: Task) -> str:
    who = task.client.name if task.client else task.title
    return f"Invoice {who} – {task.title}"


def push_pending(app_url: str = "") -> dict:
    """Send open reminders that aren't in Google Tasks yet (partners who connected). Safe to run any time."""
    stats = {"sent": 0, "skipped": 0, "failed": 0}
    for rem in InvoiceReminder.query.filter(InvoiceReminder.status == "open",
                                            InvoiceReminder.google_task_id.is_(None)).all():
        partner = rem.partner
        if not partner or not partner.gtasks_refresh_token:
            stats["skipped"] += 1
            continue
        t = rem.task
        link = f"{app_url.rstrip('/')}/tasks/{t.id}" if app_url else ""
        ye = ""
        if t.client and t.client.year_end_month:
            ye = f"Year-end month {t.client.year_end_month}. "
        try:
            list_id = ensure_list(partner)
            created = api(partner, "POST", f"/lists/{list_id}/tasks", json={
                "title": _title(t),
                "notes": f"{ye}The {t.title.lower()} is in finalisation – please invoice the client.\n{link}".strip(),
                "due": (datetime.combine(date.today() + timedelta(days=3), datetime.min.time())).isoformat() + "Z",
            })
            rem.google_task_id, rem.google_list_id, rem.sent_at, rem.error = created.get("id"), list_id, utcnow(), ""
            stats["sent"] += 1
        except Exception as exc:  # noqa: BLE001 - keep it open, retry on the next run
            rem.error = str(exc)[:300]
            stats["failed"] += 1
    db.session.commit()
    return stats


def mark_done(rem: InvoiceReminder, by: User | None, source: str) -> None:
    """Invoice done: close the reminder, tick 'Invoice client' on the job, complete the Google task."""
    if rem.status == "done":
        return
    rem.status, rem.done_at = "done", utcnow()
    t = rem.task
    stage = invoice_stage(t)
    items = t.checklist
    changed = False
    for it in items:
        if it.get("stage") == stage and any(w in it["item"].lower() for w in INVOICE_WORDS) and not it.get("done"):
            it["done"], changed = True, True
    if changed:
        t.checklist = items
        db.session.add(TaskUpdate(task_id=t.id, user_id=by.id if by else None, stage=stage,
                                  comment=f"☑ Invoice client ({source})"))
    if source != "Google Tasks" and rem.google_task_id and rem.partner and rem.partner.gtasks_refresh_token:
        try:
            api(rem.partner, "PATCH", f"/lists/{rem.google_list_id}/tasks/{rem.google_task_id}",
                json={"status": "completed"})
        except Exception as exc:  # noqa: BLE001
            rem.error = str(exc)[:300]


def on_checklist_saved(task: Task, by: User) -> None:
    """The trainee ticked 'Invoice client' in AddFlo -> close the partner's reminder."""
    stage = invoice_stage(task)
    if not stage:
        return
    ticked = any(it.get("stage") == stage and any(w in it["item"].lower() for w in INVOICE_WORDS) and it.get("done")
                 for it in task.checklist)
    rem = InvoiceReminder.query.filter_by(task_id=task.id, status="open").first()
    if ticked and rem:
        mark_done(rem, by, "ticked in AddFlo")


def sync_from_google(partner: User | None = None) -> int:
    """Partners who tick the task in Gmail: close the reminder and tick 'Invoice client' on the job."""
    n = 0
    q = InvoiceReminder.query.filter(InvoiceReminder.status == "open", InvoiceReminder.google_task_id.isnot(None))
    if partner is not None:
        q = q.filter(InvoiceReminder.partner_id == partner.id)
    for rem in q.all():
        if not rem.partner or not rem.partner.gtasks_refresh_token:
            continue
        try:
            gt = api(rem.partner, "GET", f"/lists/{rem.google_list_id}/tasks/{rem.google_task_id}")
        except Exception as exc:  # noqa: BLE001
            rem.error = str(exc)[:300]
            continue
        if gt.get("status") == "completed" or gt.get("deleted"):
            mark_done(rem, rem.partner, "Google Tasks")
            n += 1
    db.session.commit()
    return n
