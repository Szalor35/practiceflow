"""Email notifications for workflow activity.

Who gets an email when something happens on a job:
  * the person whose turn it now is (the job just landed on their plate): ready for review, sent back with review
    notes, client responded, resubmitted after review notes, ...
  * anyone @mentioned in a comment (even if they're not on the job)
  * the people on the job (trainee, manager, partner) when someone comments on it
The person who did it never gets an email about their own action, and nobody gets two emails for one action.
Emails go through the outbox (models.EmailOutbox): sent straight away, kept for the record, retried if they failed.
"""
from __future__ import annotations

import html as _html
import re

from models import EmailOutbox, Task, User, db, utcnow

MENTION_RE = re.compile(r"@([A-Za-z][\w.'-]*(?:\s+[A-Z][\w.'-]*)?)")


# --------------------------------------------------------------------------- @mentions
def _mention_keys(u: User) -> list[str]:
    keys = []
    if u.name:
        keys.append(u.name.strip().lower())
    keys.append(u.email.split("@", 1)[0].lower())
    return keys


def find_mentions(text: str) -> list[User]:
    """People @mentioned in a comment: '@Aisha Patel', '@aisha.patel' or '@Aisha' (when only one active Aisha)."""
    if not text or "@" not in text:
        return []
    users = User.query.filter_by(active=True).all()
    lowered = text.lower()
    found: dict[int, User] = {}
    # full names and email names, longest first so '@Neo Motau' beats '@Neo'
    pairs = sorted(((k, u) for u in users for k in _mention_keys(u)), key=lambda kv: -len(kv[0]))
    taken = []
    for key, u in pairs:
        for m in re.finditer(r"@" + re.escape(key) + r"(?![\w])", lowered):
            if any(a <= m.start() < b for a, b in taken):
                continue
            taken.append((m.start(), m.end()))
            found[u.id] = u
    # first names that belong to exactly one person
    firsts: dict[str, list[User]] = {}
    for u in users:
        if u.name:
            firsts.setdefault(u.name.split()[0].lower(), []).append(u)
    for m in re.finditer(r"@([a-z][\w'-]*)", lowered):
        if any(a <= m.start() < b for a, b in taken):
            continue
        people = firsts.get(m.group(1), [])
        if len(people) == 1:
            found[people[0].id] = people[0]
    return list(found.values())


def render_mentions(text: str) -> str:
    """Comment text as safe HTML, with @mentions of real people highlighted."""
    safe = _html.escape(text or "")
    if "@" not in safe:
        return safe
    names = sorted({k for u in User.query.filter_by(active=True).all() for k in _mention_keys(u)}, key=len, reverse=True)
    if not names:
        return safe
    pattern = re.compile(r"@(" + "|".join(re.escape(_html.escape(n)) for n in names) + r")(?![\w])", re.IGNORECASE)
    return pattern.sub(lambda m: f'<span class="mention">@{m.group(1)}</span>', safe)


# --------------------------------------------------------------------------- composing
def _involved(task: Task) -> list[User]:
    people = [task.assignee, task.reviewer, task.partner or (task.client.partner if task.client else None)]
    seen, out = set(), []
    for p in people:
        if p is not None and p.active and p.id not in seen:
            seen.add(p.id)
            out.append(p)
    return out


def _job_name(task: Task) -> str:
    return f"{task.client.name} – {task.title}" if task.client else task.title


def _turn_line(task: Task, action: str, actor: User, notes: list[str]) -> tuple[str, str]:
    """(subject part, first line) for the person whose turn it now is."""
    step = task.stage or "the first stage"
    who = actor.display_name
    if action == "send_back":
        return (f"sent back with {len(notes)} review note(s)",
                f"{who} sent this job back to you with {len(notes)} review note(s) to clear.")
    if action == "resubmit":
        return "review notes cleared – ready for your review", f"{who} cleared the review notes. It's ready for your review again."
    actor_kind = task.next_actor
    if actor_kind in ("Manager", "Partner"):
        return "ready for your review", f"{who} moved this job to “{step}”. It's ready for your review."
    return f"your step: {step}", f"{who} moved this job to “{step}”. It's your step now."


def _email(task: Task, app_url: str, lines: list[str], comment: str, notes: list[str], app_name: str,
           reply_hint: bool = False) -> tuple[str, str]:
    link = f"{app_url.rstrip('/')}/tasks/{task.id}" if app_url else ""
    text = "\n".join(lines)
    if notes:
        text += "\n\nReview notes:\n" + "\n".join(f"  • {n}" for n in notes)
    if comment:
        text += f"\n\nComment:\n{comment}"
    if reply_hint:
        text += "\n\nReply to this email to add a comment to the job."
    text += f"\n\nOpen the job: {link}\n\n— {app_name}" if link else f"\n\n— {app_name}"
    h = "".join(f"<p style='margin:0 0 10px'>{_html.escape(l)}</p>" for l in lines)
    if notes:
        h += "<p style='margin:14px 0 4px'><b>Review notes</b></p><ul>" + "".join(f"<li>{_html.escape(n)}</li>" for n in notes) + "</ul>"
    if comment:
        h += ("<p style='margin:14px 0 4px'><b>Comment</b></p><div style='background:#f1f3f6;border-radius:8px;"
              f"padding:10px 12px;white-space:pre-wrap'>{render_mentions(comment)}</div>")
    h += "<p style='color:#49505a;font-size:13px'>Reply to this email to add a comment to the job.</p>" if reply_hint else ""
    if link:
        h += (f"<p style='margin:18px 0'><a href='{_html.escape(link)}' style='background:#357a38;color:#fff;"
              "padding:10px 16px;border-radius:8px;text-decoration:none;font-weight:600'>Open the job</a></p>")
    h = (f"<div style='font-family:Arial,sans-serif;font-size:15px;color:#191919;max-width:560px'>"
         f"<p style='color:#49505a;margin:0 0 12px'>{_html.escape(_job_name(task))}</p>{h}"
         f"<p style='color:#49505a;font-size:13px;margin-top:20px'>{_html.escape(app_name)}</p></div>")
    return text, h


def queue_job_event(task: Task, actor: User, action: str, before_person_id: int | None, comment: str = "",
                    notes: list[str] | None = None, app_url: str = "", app_name: str = "AddFlo",
                    before_stage: str | None = None, before_status: str | None = None,
                    stage: str | None = None) -> list[EmailOutbox]:
    """Work out who should hear about this action and add one email per person to the outbox."""
    notes = [n.strip() for n in (notes or []) if n and n.strip()]
    comment = (comment or "").strip()
    per_person: dict[int, dict] = {}

    def add(user: User | None, kind: str, subject_part: str, line: str):
        if user is None or not user.active or user.id == actor.id or not user.email:
            return
        p = per_person.setdefault(user.id, {"user": user, "kinds": [], "subject": subject_part, "lines": []})
        p["kinds"].append(kind)
        p["lines"].append(line)

    # 1. the job moved on (or landed on someone else's plate): the person next in line is told
    moved = (before_stage is not None or before_status is not None) and (
        (task.stage or "") != (before_stage or "") or (before_status is not None and task.status != before_status))
    now_id = task.next_person_id
    if now_id and (now_id != before_person_id or moved) and action not in ("comment", "clear_note"):
        subj, line = _turn_line(task, action, actor, notes)
        add(db.session.get(User, now_id), "review_notes" if action == "send_back" else "your_turn", subj, line)
    # 2. @mentions
    for u in find_mentions(comment):
        add(u, "mention", f"{actor.display_name} mentioned you", f"{actor.display_name} mentioned you in a comment.")
    # 3. a plain comment: everyone on the job
    if action in ("comment", "clear_note") and comment:
        what = "replied to a review note" if action == "clear_note" else "commented"
        for u in _involved(task):
            add(u, "comment", f"{actor.display_name} {what}", f"{actor.display_name} {what} on this job.")

    rows = []
    for p in per_person.values():
        u = p["user"]
        import addflo_mailbox
        text, html = _email(task, app_url, p["lines"], comment, notes if "review_notes" in p["kinds"] else [], app_name,
                            reply_hint=addflo_mailbox.connected())
        subject = f"[{app_name}] {_job_name(task)}: {p['subject']}"
        row = EmailOutbox(to_email=u.email, user_id=u.id, task_id=task.id, kind=",".join(p["kinds"]),
                          stage=(stage if stage is not None else (task.stage or ""))[:120],
                          subject=subject[:300], body_text=text, body_html=html, status="pending")
        db.session.add(row)
        rows.append(row)
    return rows


def send_pending(limit: int = 50, retry_failed: bool = False, app_name: str = "AddFlo") -> dict:
    """Send waiting emails (and, from the daily run, retry failed ones up to 5 times)."""
    from mailer import mail_configured, send_many
    q = EmailOutbox.query.filter(EmailOutbox.status == "pending")
    if retry_failed:
        q = EmailOutbox.query.filter(db.or_(EmailOutbox.status == "pending",
                                            db.and_(EmailOutbox.status == "failed", EmailOutbox.tries < 5)))
    rows = q.order_by(EmailOutbox.id).limit(limit).all()
    stats = {"sent": 0, "failed": 0, "logged": 0}
    if not rows:
        return stats
    import addflo_mailbox
    use_mailbox = addflo_mailbox.connected()
    if not use_mailbox and not mail_configured():
        for r in rows:
            r.status, r.error = "logged", "Email not set up (Manage → Email) – not sent"
            stats["logged"] += 1
        db.session.commit()
        return stats
    if use_mailbox:   # the connected AddFlo mailbox: replies come back as comments
        def stage_idx(r):
            t = r.task
            if not t or not r.stage:
                return None
            return next((i for i, st in enumerate(t.stage_defs) if st["name"] == r.stage), None)
        results = addflo_mailbox.send_many([{"to": r.to_email, "subject": r.subject, "text": r.body_text,
                                             "html": r.body_html, "task_id": r.task_id, "stage_idx": stage_idx(r)}
                                            for r in rows], app_name)
    else:             # plain SMTP (MAIL_SERVER settings)
        results = send_many([(r.to_email, r.subject, r.body_text, r.body_html) for r in rows])
    for r, (ok, err) in zip(rows, results):
        r.tries = (r.tries or 0) + 1
        if ok:
            r.status, r.sent_at, r.error = "sent", utcnow(), ""
            stats["sent"] += 1
        else:
            r.status, r.error = "failed", err
            stats["failed"] += 1
    db.session.commit()
    return stats
