"""Business logic: task generation, permissions, dashboard statistics."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import func

from models import (
    with_job_details,
    DONE_STATUSES,
    OPEN_STATUSES,
    STATUSES,
    Client,
    ClientService,
    Division,
    GenerationLog,
    Task,
    TaskTemplate,
    TaskUpdate,
    User,
    ReviewNote,
    add_months,
    db,
    status_for_stage,
    utcnow,
    period_label,
    parse_period,
    period_str,
    vat_due_date,
    vat_due_in,
    business_day_on_or_before,
    pay_runs,
)


# --------------------------------------------------------------------------- generation
def generate_tasks_for_period(period: str, run_by: User | None = None, service_ids=None) -> int:
    """Create tasks for every active client service that falls due in `period`.

    Idempotent: a (service, period) pair is only ever created once, so it is safe to
    re-run after adding clients or services.
    """
    year, month = parse_period(period)
    q = (
        ClientService.query.join(Client)
        .join(TaskTemplate)
        .filter(ClientService.active.is_(True), Client.active.is_(True), TaskTemplate.active.is_(True))
    )
    if service_ids is not None:
        q = q.filter(ClientService.id.in_(service_ids))
    existing = {
        (sid, rk)
        for (sid, rk) in db.session.query(Task.service_id, Task.run_key).filter(
            Task.period == period, Task.service_id.isnot(None))
    }
    created = 0
    for svc in q.all():
        tpl, client = svc.template, svc.client
        if not tpl.applies_to(year, month, client, svc.frequency):
            continue
        if tpl.frequency in ("salaries", "wages"):
            runs = pay_runs(client, tpl.frequency, year, month)  # one job per pay date
        else:
            runs = [("", None, None)]
        for run_key, pay_date, run_label in runs:
            if (svc.id, run_key) in existing:
                continue
            created += _create_task(svc, tpl, client, period, year, month, run_key, pay_date, run_label)
    if service_ids is None:
        db.session.add(GenerationLog(period=period, created_count=created, run_by_id=run_by.id if run_by else None))
    db.session.commit()
    return created


def _create_task(svc, tpl, client, period, year, month, run_key, pay_date, run_label) -> int:
    vat = (tpl.has_vat_stages or tpl.frequency == "vat") and vat_due_in(client, month)
    title = tpl.name if not pay_date else f"{run_label} – pay {pay_date:%d %b}"
    due = business_day_on_or_before(pay_date) if pay_date else tpl.due_date_for(year, month, client)
    task = Task(
        title=title,
        run_key=run_key,
        pay_date=pay_date,
        period=period,
        client_id=client.id,
        template_id=tpl.id,
        service_id=svc.id,
        division_id=tpl.division_id,
        assignee_id=svc.assignee_id,
        reviewer_id=svc.reviewer_id if tpl.requires_review else None,
        due_date=due,
        status="not_started",
        vat_due=vat,
        vat_due_date=vat_due_date(year, month) if vat else None,
        partner_id=client.partner_id if any(s["kind"] == "partner" for s in tpl.stage_defs) else None,
        budget_hours=svc.budget_hours,
    )
    task.checklist = build_checklist(tpl, vat)
    db.session.add(task)
    return 1


def build_checklist(tpl: TaskTemplate, vat_due: bool) -> list[dict]:
    """Plain checklist items plus each stage's items (VAT-only items only in VAT periods)."""
    items = [{"item": i, "done": False} for i in tpl.checklist_items]
    for st in tpl.stage_defs:
        if st["kind"] == "vat" and not vat_due:
            continue
        for it in st["items"]:
            if it["vat"] and not vat_due:
                continue
            entry = {"item": it["item"], "done": False, "stage": st["name"]}
            if it.get("optional"):
                entry["optional"] = True
            items.append(entry)
    return items


def refresh_client_vat(client: Client, from_period: str, user: User | None = None) -> dict:
    """After a client's VAT category changes, update their jobs from `from_period` onwards:
    the VAT part of open accounting jobs switches on/off, VAT-only jobs that haven't started
    are removed from months that are no longer VAT months, and new VAT months get their job."""
    stats = {"updated": 0, "removed": 0, "created": 0}
    tasks = (Task.query.join(TaskTemplate, Task.template_id == TaskTemplate.id)
             .filter(Task.client_id == client.id, Task.period >= from_period, Task.status.in_(OPEN_STATUSES)).all())
    for t in tasks:
        tpl = t.template
        y, m = parse_period(t.period)
        due = vat_due_in(client, m)
        if tpl.frequency == "vat":
            if not due and t.stage_index < 0 and not t.updates:
                db.session.delete(t)
                stats["removed"] += 1
            continue
        if not tpl.has_vat_stages or due == bool(t.vat_due):
            continue
        first_vat = next((i for i, s in enumerate(tpl.stage_defs) if s["kind"] == "vat"), len(tpl.stage_defs))
        if t.stage_index >= first_vat:
            continue  # already in the VAT stages - leave as is
        done = {(c.get("stage"), c["item"]) for c in t.checklist if c.get("done")}
        t.vat_due = due
        t.vat_due_date = vat_due_date(y, m) if due else None
        t.checklist = [{**c, "done": (c.get("stage"), c["item"]) in done} for c in build_checklist(tpl, due)]
        db.session.add(TaskUpdate(task_id=t.id, user_id=user.id if user else None, comment=(
            "VAT category changed – VAT201 is now due this period" if due else
            "VAT category changed – no VAT201 this period")))
        stats["updated"] += 1
    db.session.flush()
    svc_ids = [s.id for s in client.services if s.active]
    y, m = parse_period(from_period)
    for i in range(2):  # current and next month
        py, pm = add_months(y, m, i)
        p = f"{py:04d}-{pm:02d}"
        if i == 0 or Task.query.filter_by(period=p).first():
            stats["created"] += generate_tasks_for_period(p, service_ids=svc_ids)
    return stats


def refresh_client_due_dates(client: Client) -> int:
    """After a client's deadline day changes, move the due date of their open deadline-driven jobs."""
    n = 0
    tasks = (Task.query.join(TaskTemplate, Task.template_id == TaskTemplate.id)
             .filter(Task.client_id == client.id, Task.status.in_(OPEN_STATUSES),
                     TaskTemplate.use_client_deadline.is_(True)).all())
    for t in tasks:
        y, m = parse_period(t.period)
        new_due = t.template.due_date_for(y, m, client)
        if new_due != t.due_date:
            t.due_date = new_due
            n += 1
    return n


def ensure_period_generated(period: str):
    if not GenerationLog.query.filter_by(period=period).first():
        generate_tasks_for_period(period)


# --------------------------------------------------------------------------- permissions
# --------------------------------------------------------------------------- visibility
def is_own_task(user: User, task: Task) -> bool:
    return user.id in (task.assignee_id, task.reviewer_id, task.partner_id)


VIEW_SCOPES = ("mine", "dept", "all")  # plus "dept:<division id>" for a specific department


def valid_scope(v: str | None) -> bool:
    if v in VIEW_SCOPES:
        return True
    return bool(v) and v.startswith("dept:") and v[5:].isdigit()


def scope_division_ids(user: User, scope: str) -> set[int]:
    if scope.startswith("dept:"):
        return {int(scope[5:])}
    return headed_division_ids(user)


def headed_division_ids(user: User) -> set[int]:
    """Departments a manager/partner runs: divisions they head, plus their own division (managers)."""
    ids = {d for (d,) in db.session.query(Division.id).filter(Division.head_id == user.id)}
    if user.division_id and user.role in ("manager", "partner"):
        ids.add(user.division_id)
    return ids


def default_scope(user: User) -> str:
    return "all" if user.is_admin else "mine"


def view_scope(user: User | None) -> str:
    """The 'Showing' choice for this request (set by the app per session). Trainees are always 'mine'."""
    if user is None:
        return "all"
    if user.is_trainee:
        return "mine"
    return getattr(user, "view_scope", None) or default_scope(user)


def involved_tasks(user: User):
    """Open jobs the user is involved in (as trainee, reviewer, partner or the client's partner) - ignores the
    'Showing' choice, because your own plate is always yours."""
    my_clients = db.session.query(Client.id).filter(Client.partner_id == user.id)
    return with_job_details(Task.query).filter(Task.status.in_(OPEN_STATUSES),
                             db.or_(Task.assignee_id == user.id, Task.reviewer_id == user.id,
                                    Task.partner_id == user.id, Task.client_id.in_(my_clients)))


def my_plate(user: User, tasks=None):
    """(on my plate now, waiting on the client for jobs I run). Only jobs where *this* person takes the next
    step: a manager sees a job once it reaches manager review, a partner once it reaches partner review."""
    if tasks is None:
        tasks = involved_tasks(user).all()
    now = [t for t in tasks if t.on_plate(user)]
    # jobs with the client stay visible to the person who runs them (the trainee, or the manager if unallocated)
    waiting = [t for t in tasks if t.next_actor == "Client" and (t.assignee_id or t.reviewer_id) == user.id]
    key = lambda t: (t.due_date is None, t.due_date or date.max, t.client.name if t.client else t.title)
    return sorted(now, key=key), sorted(waiting, key=key)


def scope_tasks(q, user: User | None):
    """Restrict a Task query to what `user` may see / chose to see.
    Trainees: only work allocated to them. Managers/partners: 'mine' = their clients and jobs,
    'dept' = the departments they run, 'all' = the whole firm."""
    if user is None:
        return q
    if user.is_trainee:
        return q.filter(db.or_(Task.assignee_id == user.id, Task.reviewer_id == user.id, Task.partner_id == user.id))
    scope = view_scope(user)
    if scope == "mine":
        my_clients = db.session.query(Client.id).filter(Client.partner_id == user.id)
        return q.filter(db.or_(Task.assignee_id == user.id, Task.reviewer_id == user.id,
                               Task.partner_id == user.id, Task.client_id.in_(my_clients)))
    if scope.startswith("dept"):
        return q.filter(Task.division_id.in_(scope_division_ids(user, scope) or {-1}))
    return q


def can_view_task(user: User, task: Task) -> bool:
    return not user.is_trainee or is_own_task(user, task)


def visible_client_ids(user: User) -> set[int] | None:
    """Clients in the user's current view; None = all clients."""
    scope = view_scope(user)
    if scope == "all":
        return None
    if scope.startswith("dept"):
        divs = scope_division_ids(user, scope) or {-1}
        ids = {cid for (cid,) in db.session.query(ClientService.client_id).join(
            TaskTemplate, ClientService.template_id == TaskTemplate.id).filter(
            ClientService.active.is_(True), TaskTemplate.division_id.in_(divs))}
    else:
        ids = {cid for (cid,) in db.session.query(ClientService.client_id).filter(
            ClientService.active.is_(True),
            db.or_(ClientService.assignee_id == user.id, ClientService.reviewer_id == user.id))}
        if not user.is_trainee:
            ids |= {cid for (cid,) in db.session.query(Client.id).filter(Client.partner_id == user.id)}
    ids |= {cid for (cid,) in scope_tasks(db.session.query(Task.client_id), user).filter(Task.client_id.isnot(None))}
    return ids


def permitted_client_ids(user: User) -> set[int] | None:
    """Clients the user may open at all. Only trainees are restricted; the 'Showing' switch is just a filter."""
    if not user.is_trainee:
        return None
    return visible_client_ids(user)


def visible_division_ids(user: User) -> set[int] | None:
    """Workflows that show up in a trainee's menu: the ones they have allocations or jobs in."""
    if not user.is_trainee:
        return None
    ids = {d for (d,) in db.session.query(TaskTemplate.division_id).join(
        ClientService, ClientService.template_id == TaskTemplate.id).filter(
        ClientService.active.is_(True), ClientService.assignee_id == user.id)}
    ids |= {d for (d,) in scope_tasks(db.session.query(Task.division_id), user).filter(
        Task.status.in_(OPEN_STATUSES))}
    return ids


def can_edit_task(user: User, task: Task) -> bool:
    if user.is_admin:
        return True
    if is_own_task(user, task):
        return True
    if user.is_trainee:
        return False  # trainees only work on what is allocated to them
    if user.division_id is None:
        return user.is_manager
    return user.division_id == task.division_id


def can_manage_task(user: User, task: Task) -> bool:
    """Reassign, change due dates, delete."""
    if user.is_admin:
        return True
    return user.is_manager and (user.division_id in (None, task.division_id))


def status_change_error(user: User, task: Task, new_status: str) -> str | None:
    """Segregation of duties: preparers send work to review; a reviewer/manager signs it off."""
    if new_status != "completed":
        return None
    needs_review = task.template.requires_review if task.template else bool(task.reviewer_id)
    if not needs_review:
        return None
    if user.id == task.assignee_id and user.id != task.reviewer_id and not user.is_manager:
        return "This task requires review. Move it to “In review” so the reviewer can sign it off."
    return None


# --------------------------------------------------------------------------- dashboard
def status_counts(tasks):
    c = {k: 0 for k, _ in STATUSES}
    for t in tasks:
        c[t.status] = c.get(t.status, 0) + 1
    return c


def completion_pct(counts) -> int:
    total = sum(counts.values())
    if not total:
        return 0
    return round(100 * sum(counts[s] for s in DONE_STATUSES) / total)


def dashboard_data(period: str, today: date, division_id: int | None = None, user: User | None = None):
    base = scope_tasks(Task.query.filter(Task.period == period), user)
    if division_id:
        base = base.filter(Task.division_id == division_id)
    tasks = base.all()

    counts = status_counts(tasks)

    overdue_q = scope_tasks(Task.query.filter(Task.status.in_(OPEN_STATUSES), Task.due_date < today), user)
    if division_id:
        overdue_q = overdue_q.filter(Task.division_id == division_id)
    overdue = with_job_details(overdue_q).order_by(Task.due_date).all()

    soon_q = scope_tasks(Task.query, user).filter(
        Task.status.in_(OPEN_STATUSES), Task.due_date >= today, Task.due_date <= today + timedelta(days=7)
    )
    if division_id:
        soon_q = soon_q.filter(Task.division_id == division_id)
    due_soon = with_job_details(soon_q).order_by(Task.due_date).all()

    # per division
    divisions = Division.query.filter_by(active=True).order_by(Division.sort_order, Division.name).all()
    by_div = defaultdict(list)
    for t in tasks:
        by_div[t.division_id].append(t)
    overdue_by_div = defaultdict(int)
    for t in overdue:
        overdue_by_div[t.division_id] += 1
    division_rows = []
    for d in divisions:
        if division_id and d.id != division_id:
            continue
        if d.is_pipeline:  # annual workflows are shown by stage instead (pipeline_summary)
            continue
        if user is not None and user.is_trainee and not by_div[d.id]:
            continue
        dc = status_counts(by_div[d.id])
        division_rows.append(
            {
                "division": d,
                "counts": dc,
                "total": sum(dc.values()),
                "pct": completion_pct(dc),
                "overdue": overdue_by_div[d.id],
            }
        )

    # per staff member (open work across all periods + this period's completions)
    staff = defaultdict(lambda: {"open": 0, "overdue": 0, "done": 0, "review": 0})
    open_q = scope_tasks(Task.query.filter(Task.status.in_(OPEN_STATUSES)), user)
    if division_id:
        open_q = open_q.filter(Task.division_id == division_id)
    for t in open_q.all():
        s = staff[t.assignee_id]
        s["open"] += 1
        if t.is_overdue(today):
            s["overdue"] += 1
        if t.status == "review":
            s["review"] += 1
    for t in tasks:
        if t.status in DONE_STATUSES:
            staff[t.assignee_id]["done"] += 1
    users = {u.id: u for u in User.query.all()}
    staff_rows = sorted(
        ({"user": users.get(uid), **v} for uid, v in staff.items()),
        key=lambda r: (-r["overdue"], -r["open"]),
    )

    # 6-period trend: % completed and % completed on time
    trend = []
    y, m = parse_period(period)
    for i in range(5, -1, -1):
        py, pm = add_months(y, m, -i)
        p = f"{py:04d}-{pm:02d}"
        q = scope_tasks(Task.query.filter(Task.period == p), user)
        if division_id:
            q = q.filter(Task.division_id == division_id)
        ts = q.all()
        total = len(ts)
        done = [t for t in ts if t.status in DONE_STATUSES]
        on_time = [
            t
            for t in done
            if t.status == "not_applicable" or not t.due_date or (t.completed_at and t.completed_at.date() <= t.due_date)
        ]
        trend.append(
            {
                "period": p,
                "total": total,
                "done": len(done),
                "on_time": len(on_time),
                "pct": round(100 * len(done) / total) if total else 0,
                "on_time_pct": round(100 * len(on_time) / total) if total else 0,
            }
        )

    recent_q = scope_tasks(TaskUpdate.query.join(Task), user)
    if division_id:
        recent_q = recent_q.filter(Task.division_id == division_id)
    recent = recent_q.order_by(TaskUpdate.created_at.desc()).limit(12).all()

    return {
        "tasks": tasks,
        "counts": counts,
        "total": len(tasks),
        "pct": completion_pct(counts),
        "overdue": overdue,
        "due_soon": due_soon,
        "division_rows": division_rows,
        "staff_rows": staff_rows,
        "trend": trend,
        "recent": recent,
    }


def available_periods(today: date):
    """Periods that have tasks, plus the next 2 months, newest first."""
    ps = {p for (p,) in db.session.query(Task.period).distinct()}
    for i in range(-1, 3):
        y, m = add_months(today.year, today.month, i)
        ps.add(f"{y:04d}-{m:02d}")
    return sorted(ps, reverse=True)


# --------------------------------------------------------------------------- pipelines (annual workflows)
SERVICE_REMOVED = "Service removed from the client – job closed"
SERVICE_RESTORED = "Service ticked again – job reopened"


def close_jobs_for_service(svc, user=None) -> int:
    """A service was unticked: its open jobs leave the workflows, boards, My work and the whiteboard.
    They are closed as 'Not applicable' (history kept) rather than deleted, so ticking it again reopens them."""
    n = 0
    for t in Task.query.filter(Task.service_id == svc.id, Task.status.in_(OPEN_STATUSES)).all():
        db.session.add(TaskUpdate(task_id=t.id, user_id=user.id if user else None, old_status=t.status,
                                  new_status="not_applicable", comment=SERVICE_REMOVED))
        t.status = "not_applicable"
        n += 1
    return n


def reopen_jobs_for_service(svc, user=None) -> int:
    """The service was ticked again: reopen the jobs that were closed when it was unticked."""
    n = 0
    closed = Task.query.filter(Task.service_id == svc.id, Task.status == "not_applicable").all()
    for t in closed:
        last = (TaskUpdate.query.filter(TaskUpdate.task_id == t.id,
                                        TaskUpdate.comment.in_([SERVICE_REMOVED, SERVICE_RESTORED]))
                .order_by(TaskUpdate.id.desc()).first())
        if not last or last.comment != SERVICE_REMOVED:
            continue  # closed for another reason - leave it
        new = (last.old_status if last.old_status in OPEN_STATUSES
               else status_for_stage(t.stage_defs, t.stage_index, bool(t.open_review_notes)))
        t.status = new if new in OPEN_STATUSES else "in_progress"
        db.session.add(TaskUpdate(task_id=t.id, user_id=user.id if user else None, old_status="not_applicable",
                                  new_status=t.status, comment=SERVICE_RESTORED))
        n += 1
    return n


def close_jobs_of_removed_services() -> int:
    """One-off tidy-up: open jobs of services that were unticked before this rule existed."""
    n = 0
    for svc in ClientService.query.filter(ClientService.active.is_(False)).all():
        n += close_jobs_for_service(svc)
    if n:
        db.session.commit()
    return n


def upcoming_jobs(client: Client, from_period: str, months: int = 24) -> list[dict]:
    """For each active service job of a client: the next month it opens (or why it never will)."""
    out = []
    y0, m0 = parse_period(from_period)
    for svc in ClientService.query.filter_by(client_id=client.id, active=True).all():
        tpl = svc.template
        if not tpl or not tpl.active:
            continue
        nxt = None
        for k in range(months):
            y, m = add_months(y0, m0, k)
            p = f"{y:04d}-{m:02d}"
            if tpl.applies_to(y, m, client, svc.frequency):
                exists = Task.query.filter_by(service_id=svc.id, period=p).first()
                if not exists or k > 0:
                    nxt = p
                    break
        out.append({"template": tpl, "service": svc, "next": nxt})
    return sorted(out, key=lambda r: (r["next"] or "9999-99", r["template"].name))


def pipeline_columns(template: TaskTemplate, tasks):
    """Group tasks into kanban columns: 'Not started' + one per stage."""
    defs = template.stage_defs
    cols = [{"index": -1, "name": "Not started", "kind": "", "tasks": []}]
    cols += [{"index": i, "name": s["name"], "kind": s["kind"], "tasks": []} for i, s in enumerate(defs)]
    for t in tasks:
        cols[t.stage_index + 1]["tasks"].append(t)
    return cols


def pipeline_summary(today: date, user: User | None = None):
    """Open annual jobs per pipeline division and template, counted by stage (for the dashboard)."""
    out = []
    for d in Division.query.filter_by(active=True).order_by(Division.sort_order, Division.name):
        rows = []
        for tpl in TaskTemplate.query.filter_by(division_id=d.id, active=True).order_by(TaskTemplate.name):
            defs = tpl.stage_defs
            if not defs:
                continue
            open_tasks = scope_tasks(Task.query.filter(Task.template_id == tpl.id,
                                                       Task.status.in_(OPEN_STATUSES)), user).all()
            if user is not None and user.is_trainee and not open_tasks:
                continue
            counts = [0] * (len(defs) + 1)
            for t in open_tasks:
                counts[t.stage_index + 1] += 1
            rows.append({
                "template": tpl,
                "open": len(open_tasks),
                "overdue": sum(1 for t in open_tasks if t.is_overdue(today)),
                "stages": [("Not started", counts[0])] + [(s["name"], counts[i + 1]) for i, s in enumerate(defs[:-1])],
            })
        out.append({"division": d, "rows": rows})
    return out


# --------------------------------------------------------------------------- stage engine (pipelines)
class StageError(Exception):
    """A workflow action that isn't allowed right now; the message is shown to the user."""


def is_trainee_for(user: User, task: Task) -> bool:
    return user.id == task.assignee_id or can_manage_task(user, task)


def can_review(user: User, task: Task, kind: str) -> bool:
    """Who may approve / send back at a review stage. The preparer never reviews their own work."""
    if user.is_admin:
        return True
    if user.id == task.assignee_id:
        return False
    if kind == "partner":
        return user.id == task.partner_id if task.partner_id else user.is_partner
    return user.id == task.reviewer_id or (user.is_manager and can_manage_task(user, task))


def available_actions(user: User, task: Task) -> set[str]:
    """Which buttons to show this user on a pipeline job."""
    acts = set()
    if task.is_done:
        if can_manage_task(user, task):
            acts.add("move_back")
        return acts
    st = task.current_stage
    if st is None:
        if is_trainee_for(user, task):
            acts.add("start")
    elif task.returned:
        if is_trainee_for(user, task):
            acts |= {"clear_note", "resubmit"}
    elif st["kind"] in ("review", "partner"):
        if can_review(user, task, st["kind"]):
            acts |= {"approve", "send_back"}
    elif is_trainee_for(user, task):
        acts.add("complete")
    if can_manage_task(user, task) and task.stage_index > 0:
        acts.add("move_back")
    return acts


def _set_stage(task: Task, idx: int, user: User):
    defs = task.stage_defs
    task.stage = defs[idx]["name"] if idx >= 0 else None
    task.status = status_for_stage(defs, idx, task.returned)
    if task.status == "completed":
        task.completed_at, task.completed_by_id = utcnow(), user.id
    else:
        task.completed_at, task.completed_by_id = None, None
    task.updated_at = utcnow()


def _log(task: Task, user: User, comment: str, stage: str | None, new_stage: str | None = None,
         old_status: str | None = None):
    db.session.add(TaskUpdate(task_id=task.id, user_id=user.id, comment=comment, stage=stage,
                              new_stage=new_stage,
                              old_status=old_status if old_status and old_status != task.status else None,
                              new_status=task.status if old_status and old_status != task.status else None))


def stage_action(user: User, task: Task, action: str, comment: str = "", notes: list[str] | None = None,
                 note_id: int | None = None, target: int | None = None) -> str:
    """Perform a workflow action. Returns a success message or raises StageError."""
    defs = task.stage_defs
    if not defs:
        raise StageError("This task has no workflow stages.")
    if action not in available_actions(user, task) and action != "comment":
        raise StageError("You can't do that at this stage.")
    st = task.current_stage
    here = st["name"] if st else None
    old_status = task.status
    comment = (comment or "").strip()

    if action == "comment":
        if not comment:
            raise StageError("Write a comment first.")
        idx = target if target is not None and 0 <= target < len(defs) else task.stage_index
        if not task.can_comment_on_stage(user, idx):
            raise StageError("Only the manager or partner can comment on this stage.")
        _log(task, user, comment, defs[idx]["name"] if idx >= 0 else None)
        return "Comment added."

    if action == "start":
        first = task.next_stage_index(-1)
        _set_stage(task, first, user)
        _log(task, user, comment, task.stage, new_stage=task.stage, old_status=old_status)
        return f"Started – now at “{task.stage}”."

    if action in ("complete", "approve"):
        open_items = task.stage_checklist_open(here)
        if open_items:
            raise StageError(f"Tick off the {open_items} remaining checklist item(s) for “{here}” first.")
        nxt = task.next_stage_index()
        if nxt is None:
            raise StageError("This is already the last stage.")
        if action == "complete" and st["kind"] == "client" and not comment:
            comment = "Client responded"
        _set_stage(task, nxt, user)
        verb = {"review": "Manager approved", "partner": "Partner approved"}.get(st["kind"], "Completed")
        _log(task, user, comment or verb, here, new_stage=task.stage, old_status=old_status)
        return "Job completed. 🎉" if task.status == "completed" else f"{verb} “{here}” – now at “{task.stage}”."

    if action == "send_back":
        notes = [n.strip() for n in (notes or []) if n.strip()]
        if not notes:
            raise StageError("Add at least one review note (one per line) so the trainee knows what to fix.")
        rnd = 1 + max([n.round for n in task.review_notes if n.stage == here] or [0])
        for text in notes:
            db.session.add(ReviewNote(task_id=task.id, stage=here, round=rnd, text=text, raised_by_id=user.id))
        task.returned = True
        task.status = status_for_stage(defs, task.stage_index, True)
        task.updated_at = utcnow()
        _log(task, user, (comment + "\n" if comment else "") + f"Sent back to trainee with {len(notes)} review note(s)",
             here, old_status=old_status)
        return f"Sent back to {task.assignee.display_name if task.assignee else 'the trainee'} with {len(notes)} review note(s)."

    if action == "clear_note":
        note = db.session.get(ReviewNote, note_id or 0)
        if not note or note.task_id != task.id or note.cleared_at:
            raise StageError("Review note not found.")
        if not comment:
            raise StageError("Explain how the review note was cleared.")
        note.response, note.cleared_at, note.cleared_by_id = comment, utcnow(), user.id
        return "Review note cleared."

    if action == "resubmit":
        if task.open_review_notes:
            raise StageError(f"Clear all review notes first ({len(task.open_review_notes)} still open).")
        task.returned = False
        task.status = status_for_stage(defs, task.stage_index, False)
        task.updated_at = utcnow()
        who = "partner" if st and st["kind"] == "partner" else "manager"
        _log(task, user, comment or f"Review notes cleared – resubmitted to {who}", here, old_status=old_status)
        return f"Resubmitted to the {who}."

    if action == "move_back":
        if target is None or not (0 <= target < len(defs)) or (target >= task.stage_index and not task.is_done):
            raise StageError("Choose an earlier stage.")
        if not comment:
            raise StageError("Give a reason for moving the job back.")
        task.returned = False
        _set_stage(task, target, user)
        _log(task, user, comment, here, new_stage=task.stage, old_status=old_status)
        return f"Moved back to “{task.stage}”."

    raise StageError("Unknown action.")


# --------------------------------------------------------------------------- deadline reminders
REMINDER_DAYS_BEFORE = 2


def reminder_date(due: date, days_before: int = REMINDER_DAYS_BEFORE) -> date:
    """Two days before the deadline; if that is a weekend, the Friday before."""
    d = due - timedelta(days=days_before)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def pending_reminders(today: date) -> dict:
    """Open jobs whose reminder is due today (or was missed) and not yet sent, grouped by trainee."""
    from models import ReminderLog

    # a failed SMTP send is retried on the next run; "not configured" counts as handled (logged only)
    sent = {(r.task_id, r.due_date) for r in ReminderLog.query.filter(
        ReminderLog.due_date >= today,
        db.or_(ReminderLog.delivered.is_(True), ReminderLog.error.like("Email not configured%")))}
    tasks = (Task.query.filter(Task.status.in_(OPEN_STATUSES), Task.assignee_id.isnot(None),
                               Task.due_date >= today, Task.due_date <= today + timedelta(days=10))
             .order_by(Task.due_date).all())
    out = defaultdict(list)
    for t in tasks:
        if reminder_date(t.due_date) <= today and (t.id, t.due_date) not in sent:
            out[t.assignee].append(t)
    return out


def send_deadline_reminders(today: date, app_url: str = "", app_name: str = "") -> dict:
    """Email each trainee one summary of their jobs due soon. Safe to run more than once a day."""
    from mailer import send_email
    from models import ReminderLog, period_label

    stats = {"emails": 0, "tasks": 0, "delivered": 0, "failed": 0}
    for user, tasks in pending_reminders(today).items():
        if not user or not user.active:
            continue
        lines, rows = [], []
        for t in tasks:
            where = t.client.name if t.client else "Internal"
            stage = f" – stage: {t.stage}" if t.stage else ""
            notes = f" – {len(t.open_review_notes)} review note(s) open" if t.open_review_notes else ""
            link = f"{app_url.rstrip('/')}/tasks/{t.id}" if app_url else ""
            lines.append(f"• {t.due_date:%a %d %b}: {where} – {t.title} ({period_label(t.period)}){stage}{notes} {link}")
            rows.append(f"<tr><td style='padding:4px 10px 4px 0'><b>{t.due_date:%a %d %b}</b></td>"
                        f"<td style='padding:4px 10px 4px 0'>{where}</td>"
                        f"<td style='padding:4px 10px 4px 0'>{'<a href=\"' + link + '\">' if link else ''}{t.title}{'</a>' if link else ''}"
                        f" <span style='color:#666'>({period_label(t.period)})</span></td>"
                        f"<td style='padding:4px 0;color:#666'>{t.stage or t.status_label}{notes}</td></tr>")
        first = (user.name or user.email).split(" ")[0]
        due_days = sorted({t.due_date for t in tasks})
        subject = f"Reminder: {len(tasks)} job(s) due {due_days[0]:%d %b}" + (" and later" if len(due_days) > 1 else "")
        text = (f"Hi {first},\n\nThese jobs are due soon and are not finished yet:\n\n" + "\n".join(lines)
                + f"\n\nPlease update their status in {app_name or 'AddFlo'}.\n")
        html = (f"<p>Hi {first},</p><p>These jobs are due soon and are not finished yet:</p>"
                f"<table style='border-collapse:collapse;font-family:Arial,sans-serif;font-size:14px'>{''.join(rows)}</table>"
                f"<p>Please update their status in {app_name or 'AddFlo'}.</p>")
        delivered, err = send_email(user.email, subject, text, html)
        for t in tasks:
            db.session.add(ReminderLog(user_id=user.id, task_id=t.id, due_date=t.due_date,
                                       delivered=delivered, error=err))
        stats["emails"] += 1
        stats["tasks"] += len(tasks)
        stats["delivered" if delivered else "failed"] += 1
    db.session.commit()
    return stats


def workload_summary(template: TaskTemplate, today: date, user: User | None = None):
    """Managers' view: open jobs per trainee, split by who has to act (within the current view)."""
    rows = defaultdict(lambda: {"open": 0, "Trainee": 0, "Manager": 0, "Partner": 0, "Client": 0,
                                "returned": 0, "overdue": 0, "not_started": 0})
    for t in scope_tasks(Task.query.filter(Task.template_id == template.id, Task.status.in_(OPEN_STATUSES)), user).all():
        r = rows[t.assignee_id]
        r["open"] += 1
        r[t.action_by] += 1
        r["returned"] += 1 if t.returned else 0
        r["overdue"] += 1 if t.is_overdue(today) else 0
        r["not_started"] += 1 if t.stage_index < 0 else 0
    users = {u.id: u for u in User.query.all()}
    out = [{"user": users.get(uid), **v} for uid, v in rows.items()]
    return sorted(out, key=lambda r: (-r["overdue"], -r["open"]))


# --------------------------------------------------------------------------- annual planning
ANNUAL_DIVISION = "Annual Financials"


def annual_templates():
    return (TaskTemplate.query.join(Division, TaskTemplate.division_id == Division.id)
            .filter(Division.name == ANNUAL_DIVISION, TaskTemplate.active.is_(True),
                    TaskTemplate.frequency == "ye_offset")
            .order_by(TaskTemplate.name).all())


class PlanItem:
    """One client engagement on the planning board: an existing open job, or one that hasn't opened yet."""

    def __init__(self, task=None, service=None, period=None):
        self.task, self.service = task, service
        self.client = task.client if task else service.client
        self.template = task.template if task else service.template
        self.period = task.period if task else period
        if task:
            self.due_date, self.assignee, self.reviewer = task.due_date, task.assignee, task.reviewer
            self.planned_month = task.planned_month
        else:
            y, m = parse_period(period)
            self.due_date = self.template.due_date_for(y, m, self.client)
            self.assignee, self.reviewer = service.assignee, service.reviewer
            self.planned_month = None

    @property
    def key(self):
        return f"t{self.task.id}" if self.task else f"s{self.service.id}-{self.period}"

    @property
    def opened(self):
        return self.task is not None

    def planned_after_due(self):
        return bool(self.planned_month and self.due_date and self.planned_month > period_str(self.due_date))


def planning_items(user, today: date, months: int = 6, template_id: int | None = None,
                   assignee_id: int | None = None) -> list[PlanItem]:
    tpls = [t for t in annual_templates() if not template_id or t.id == template_id]
    tpl_ids = [t.id for t in tpls]
    if not tpl_ids:
        return []
    items = []
    # open jobs (already opened after year-end)
    q = scope_tasks(Task.query.filter(Task.template_id.in_(tpl_ids), Task.status.in_(OPEN_STATUSES)), user)
    open_tasks = with_job_details(q).all()
    items += [PlanItem(task=t) for t in open_tasks]
    # engagements that open within the planning horizon but haven't been created yet
    allowed = visible_client_ids(user)
    existing = {(sid, p) for (sid, p) in db.session.query(Task.service_id, Task.period).filter(
        Task.template_id.in_(tpl_ids), Task.service_id.isnot(None))}
    services = (ClientService.query.join(Client).options(db.contains_eager(ClientService.client)).filter(
        ClientService.template_id.in_(tpl_ids), ClientService.active.is_(True), Client.active.is_(True)).all())
    for i in range(0, months + 1):
        y, m = add_months(today.year, today.month, i)
        p = f"{y:04d}-{m:02d}"
        for svc in services:
            if allowed is not None and svc.client_id not in allowed:
                continue
            if (svc.id, p) in existing or not svc.template.applies_to(y, m, svc.client):
                continue
            items.append(PlanItem(service=svc, period=p))
    if assignee_id:
        items = [it for it in items if it.assignee and it.assignee.id == assignee_id]
    items.sort(key=lambda it: (it.due_date or date.max, it.client.name))
    return items


def plan_engagement(user, *, task_id=None, service_id=None, period=None, planned_month=None,
                    assignee_id=None, reviewer_id=None) -> Task:
    """Plan an engagement into a month and allocate it. Creates the job first if it hasn't opened yet."""
    if task_id:
        t = db.session.get(Task, task_id)
        if not t:
            raise StageError("Job not found.")
    else:
        svc = db.session.get(ClientService, service_id or 0)
        if not svc or not period:
            raise StageError("Engagement not found.")
        t = Task.query.filter_by(service_id=svc.id, period=period, run_key="").first()
        if t is None:
            y, m = parse_period(period)
            _create_task(svc, svc.template, svc.client, period, y, m, "", None, None)
            db.session.flush()
            t = Task.query.filter_by(service_id=svc.id, period=period, run_key="").one()
    changes = []
    if planned_month != t.planned_month:
        t.planned_month = planned_month or None
        changes.append(f"Planned for {period_label(planned_month)}" if planned_month else "Removed from the plan")
    if assignee_id is not None and assignee_id != t.assignee_id:
        u = db.session.get(User, assignee_id) if assignee_id else None
        t.assignee_id = assignee_id or None
        changes.append(f"Allocated to {u.display_name if u else 'nobody'}")
    if reviewer_id is not None and reviewer_id != t.reviewer_id and t.template and t.template.requires_review:
        u = db.session.get(User, reviewer_id) if reviewer_id else None
        t.reviewer_id = reviewer_id or None
        changes.append(f"Manager set to {u.display_name if u else 'nobody'}")
    if changes:
        db.session.add(TaskUpdate(task_id=t.id, user_id=user.id, comment="Annual planning: " + "; ".join(changes)))
    return t


# --------------------------------------------------------------------------- whiteboard (weekly plan per trainee)
from datetime import timedelta as _td  # noqa: E402

WB_DIVISION_SECTIONS = {"Accounting": "accounting", "Payroll": "payroll", "Annual Financials": "annual",
                        "Taxation": "tax"}  # Secretarial is not planned on the whiteboard


def _section_of(task) -> str | None:
    return WB_DIVISION_SECTIONS.get(task.division.name) if task.division else None


def _lead_weeks(trainee, due: date) -> int:
    return (trainee.wb_lead_15 if trainee.wb_lead_15 is not None else 1) if due.day == 15 else (trainee.wb_lead_other or 0)


def wb_planned_before(task_ids, week_end: date) -> dict:
    """Hours planned on each job in earlier weeks (any trainee) - 'used so far' until Sage actuals come in."""
    from models import WhiteboardEntry
    if not task_ids:
        return {}
    rows = (db.session.query(WhiteboardEntry.task_id, db.func.sum(WhiteboardEntry.planned_hours))
            .filter(WhiteboardEntry.task_id.in_(task_ids), WhiteboardEntry.week_end < week_end)
            .group_by(WhiteboardEntry.task_id).all())
    return {tid: float(h or 0) for tid, h in rows}


def wb_trainee_week(trainee, week_end: date) -> dict:
    """Everything on one trainee's block for one week: rows per section, capacity and totals."""
    from models import WhiteboardEntry, week_ending
    week_start = week_end - _td(days=4)
    month = period_str(week_end)
    entries = WhiteboardEntry.query.filter_by(user_id=trainee.id, week_end=week_end).all()
    by_task = {e.task_id: e for e in entries if e.task_id}
    tasks = with_job_details(Task.query).filter(Task.assignee_id == trainee.id).filter(
        db.or_(Task.status.in_(OPEN_STATUSES), Task.id.in_(list(by_task) or [-1]))).all()
    tasks += [e.task for e in entries if e.task_id and e.task and e.task.assignee_id != trainee.id]
    before = wb_planned_before([t.id for t in tasks], week_end)
    sections = {k: [] for k in ("accounting", "annual", "payroll", "tax", "other")}

    for t in tasks:
        sec = _section_of(t)
        if not sec:
            continue
        e = by_task.get(t.id)
        due = t.due_date
        due_week = week_ending(due) if due else None
        show, suggest, grey, next_due = False, False, False, (due.strftime("%d %b %Y") if due else "")
        if sec in ("accounting", "payroll", "tax"):
            if due_week:
                if sec == "accounting":
                    start = (due_week - _td(weeks=_lead_weeks(trainee, due)) if (trainee.wb_timing or "due") == "due"
                             else due_week - _td(weeks=4))
                else:
                    start = due_week - _td(weeks=1) if sec == "payroll" else due_week - _td(weeks=4)
                overdue = due_week < week_end and t.status in OPEN_STATUSES
                show = start <= week_end <= due_week or overdue
                if sec == "accounting" and (trainee.wb_timing or "due") == "spread":
                    suggest = show
                else:
                    suggest = week_end in (start, due_week) or overdue
        else:  # annual: on the plan when it's the trainee's turn and its planned month has come
            started = t.stage_index >= 0
            due_month_ok = (t.planned_month or "0000-00") <= month or started
            if t.action_by == "Trainee" and due_month_ok:
                show = True
            elif t.action_by == "Client" and due_month_ok:
                show, grey = True, True
                next_due = "Waiting on client"
            if t.stage:
                next_due = "Waiting on client" if grey else t.stage
            elif t.planned_month:
                next_due = f"Planned {period_label(t.planned_month)}"
        if e is not None:
            show = True
        if not show:
            continue
        budget = t.budget_hours
        used = before.get(t.id, 0.0)
        remaining_before = (budget - used) if budget is not None else None
        suggested = None
        if suggest and remaining_before and remaining_before > 0:
            if sec == "accounting" and (trainee.wb_timing or "due") == "spread" and due_week:
                weeks_left = max(1, (due_week - week_end).days // 7 + 1)
                suggested = round(remaining_before / weeks_left, 2)
            else:
                suggested = round(remaining_before, 2)
        planned = e.planned_hours if e else None
        sections[sec].append({
            "key": f"t{t.id}", "task": t, "client": t.client, "title": t.title, "next_due": next_due,
            "budget": budget, "used": used, "remaining_before": remaining_before, "suggested": suggested,
            "planned": planned, "remaining": (remaining_before - (planned or 0)) if remaining_before is not None else None,
            "status": e.status if e else "", "reason": e.reason if e else "", "note": e.note if e else "",
            "grey": grey, "kind": "job", "priority": t.priority,
        })
    order = lambda r: (r["grey"], r["task"].due_date or date.max, r["client"].name if r["client"] else "")
    for k in sections:
        sections[k].sort(key=order)

    # spare rows, review, unbillable and leave
    def entry_row(e, sec):
        return {"key": f"e{e.id}", "entry": e, "client": e.client, "title": e.label, "kind": e.kind,
                "planned": e.planned_hours, "status": e.status, "reason": e.reason, "note": e.note,
                "budget": None, "used": None, "remaining_before": None, "suggested": None, "remaining": None,
                "grey": False, "next_due": "", "task": None}
    for e in entries:
        if not e.task_id and e.kind == "spare":
            sections.get(e.section, sections["other"]).append(entry_row(e, e.section))
    review = next((e for e in entries if e.kind == "review"), None)
    unbill = next((e for e in entries if e.kind == "unbillable"), None)
    leave = [e for e in entries if e.kind == "leave"]
    review_hours = review.planned_hours if review and review.planned_hours is not None else (trainee.wb_review_hours or 0)
    unbill_hours = unbill.planned_hours if unbill and unbill.planned_hours is not None else (trainee.wb_unbillable_hours or 0)
    leave_hours = sum(e.planned_hours or 0 for e in leave)

    def total(sec):
        return sum(r["planned"] or 0 for r in sections[sec] if not r["grey"])
    acc, ann, pay, tax, oth = (total(s) for s in ("accounting", "annual", "payroll", "tax", "other"))
    capacity = (trainee.wb_hours_week if trainee.wb_hours_week is not None else 40.0) - leave_hours
    plan = acc + ann + pay + tax + oth + review_hours + unbill_hours
    # suggested hours of work rows that have no typed hours yet (typed hours replace the suggestion)
    suggested_open = sum(r["suggested"] or 0 for sec in sections.values() for r in sec
                         if r.get("planned") is None and not r.get("grey"))
    return {
        "trainee": trainee, "week_end": week_end, "week_start": week_start, "sections": sections,
        "review": review, "review_hours": review_hours, "unbillable": unbill, "unbillable_hours": unbill_hours,
        "leave": leave, "leave_hours": leave_hours,
        "totals": {"accounting": acc, "annual": ann, "payroll": pay, "tax": tax, "other": oth},
        "capacity": capacity, "plan": plan, "free": capacity - plan,
        "suggested": sum(r["suggested"] or 0 for s in sections.values() for r in s),
        # Month ahead: hours typed on work, suggestions still to plan, and free time counting both
        "work_planned": acc + ann + pay + tax + oth,
        "suggested_open": suggested_open,
        "free_outlook": capacity - plan - suggested_open,
    }


def wb_trainees():
    return [u for u in User.query.filter_by(active=True).order_by(User.name).all() if u.on_whiteboard]


def wb_reallocate(today: date):
    """Open work with no active owner, due in the next 8 weeks (or annual work already planned)."""
    soon = today + _td(weeks=8)
    out = []
    for t in Task.query.filter(Task.status.in_(OPEN_STATUSES)).all():
        sec = _section_of(t)
        if not sec:
            continue
        owner_ok = t.assignee is not None and t.assignee.active
        if owner_ok:
            continue
        if sec == "annual" or (t.due_date and t.due_date <= soon):
            out.append(t)
    out.sort(key=lambda t: (t.due_date or date.max))
    return out


def wb_save(manager, trainee, week_end: date, form, trainee_mode: bool = False) -> int:
    """Save one trainee's block from the whiteboard form. Returns the number of rows changed.
    trainee_mode: the trainee updates status, reason and note on their own rows only - planned hours,
    leave, review time and new rows stay with the managers."""
    from models import WB_LEAVE_TYPES, WB_REASONS, WB_STATUSES, WhiteboardEntry

    def num(v):
        try:
            return round(float(str(v).replace(",", ".")), 2) if str(v).strip() != "" else None
        except ValueError:
            return None
    changed = 0
    existing = {e.id: e for e in WhiteboardEntry.query.filter_by(user_id=trainee.id, week_end=week_end)}
    by_task = {e.task_id: e for e in existing.values() if e.task_id}
    keys = {k.split("__", 1)[1] for k in form.keys() if "__" in k}
    for key in keys:
        if trainee_mode and not ((key.startswith("t") or key.startswith("e")) and key[1:].isdigit()):
            continue  # trainees can't add rows, leave, review or unbillable time
        hours = num(form.get(f"hours__{key}"))
        status = form.get(f"status__{key}", "")
        status = status if status in WB_STATUSES else ""
        reason = form.get(f"reason__{key}", "")
        reason = reason if reason in WB_REASONS else ""
        note = (form.get(f"note__{key}") or "").strip()
        label = (form.get(f"label__{key}") or "").strip()[:255]
        empty = hours is None and not status and not reason and not note
        if label == "__other" and not (form.get(f"labeltext__{key}") or "").strip():
            label = ""
        e = None
        if trainee_mode:
            # keep what the manager planned; only status / reason / note come from the trainee
            prev = by_task.get(int(key[1:])) if key.startswith("t") else existing.get(int(key[1:]))
            if prev is not None and prev.kind not in ("job", "spare"):
                continue
            hours = prev.planned_hours if prev is not None else None
            label = ""
            empty = hours is None and not status and not reason and not note
        if key.startswith("t") and key[1:].isdigit():
            tid = int(key[1:])
            e = by_task.get(tid)
            if e is None and not empty:
                task = db.session.get(Task, tid)
                if not task:
                    continue
                if trainee_mode and task.assignee_id != trainee.id:
                    continue  # only rows on their own block
                e = WhiteboardEntry(user_id=trainee.id, week_end=week_end, task_id=tid, client_id=task.client_id,
                                    section=_section_of(task) or "other", kind="job")
                db.session.add(e)
        elif key.startswith("e") and key[1:].isdigit():
            e = existing.get(int(key[1:]))
            if e is None:
                continue
            if e.kind in ("spare", "leave") and empty and not label and not trainee_mode:
                db.session.delete(e)
                changed += 1
                continue
        elif key in ("review", "unbillable"):
            e = next((x for x in existing.values() if x.kind == key), None)
            if e is None and hours is not None:
                e = WhiteboardEntry(user_id=trainee.id, week_end=week_end, section="other", kind=key,
                                    label="Review" if key == "review" else "Unbillable time")
                db.session.add(e)
        elif key.startswith("new-"):
            _, kind, sec, _n = (key.split("-") + ["", "", ""])[:4]
            if label == "__other":
                label = (form.get(f"labeltext__{key}") or "").strip()[:255]
                empty = hours is None and not status and not reason and not note
            if kind not in ("spare", "leave") or (empty and not label):
                continue
            if kind == "leave" and label not in WB_LEAVE_TYPES:
                label = "Other leave"
            client_id = form.get(f"client__{key}")
            e = WhiteboardEntry(user_id=trainee.id, week_end=week_end, section=sec if sec else "other", kind=kind,
                                label=label, client_id=int(client_id) if client_id and client_id.isdigit() else None)
            db.session.add(e)
        if e is None:
            continue
        new_vals = (hours, status, reason, note)
        if (e.planned_hours, e.status or "", e.reason or "", e.note or "") != new_vals or (label and e.label != label):
            e.planned_hours, e.status, e.reason, e.note = new_vals
            if label and e.kind in ("spare", "leave"):
                e.label = label
            e.updated_by_id = manager.id
            changed += 1
    return changed


def move_to_stage(user, task, target: int, comment: str = "", notes: list[str] | None = None) -> str:
    """Drag-and-drop on a workflow board. Managers and partners may move a job to any stage (logged).
    Trainees follow the rules of the buttons (no skipping, checklists, reviewers approve)."""
    defs = task.stage_defs
    cur = task.stage_index
    if not defs or not -1 <= target < len(defs):
        raise StageError("Unknown stage.")
    if target == cur:
        return "No change."
    kind_here = defs[cur]["kind"] if cur >= 0 else ""
    # Managers and partners can put a job on any stage (e.g. work already done before AddFlo, or to correct a job).
    # Sending back from a review with review notes still runs the normal review loop.
    if user.is_manager and not (notes and target < cur and kind_here in ("review", "partner")):
        if target < cur and not comment:
            raise StageError("Give a reason for moving the job back.")
        here = defs[cur]["name"] if cur >= 0 else "Not started"
        old_status = task.status
        task.returned = False
        _set_stage(task, target, user)
        there = task.stage or "Not started"
        _log(task, user, (comment + "\n" if comment else "") + f"Moved from “{here}” to “{there}”",
             defs[cur]["name"] if cur >= 0 else None, new_stage=task.stage, old_status=old_status)
        return "Job completed. 🎉" if task.status == "completed" else f"Moved to “{there}”."
    # trainees: one step at a time, with the checks of the buttons
    if not is_trainee_for(user, task):
        raise StageError("Only the trainee on this job, or a manager or partner, can move it.")
    if target > cur and kind_here in ("review", "partner"):
        who = "partner" if kind_here == "partner" else "manager"
        raise StageError(f"“{defs[cur]['name']}” is the {who}'s review – only the {who} can approve it.")
    if target > cur:
        nxt = task.next_stage_index(-1) if cur < 0 else task.next_stage_index()
        if target != nxt:
            name = defs[nxt]["name"] if nxt is not None else "the next stage"
            raise StageError(f"Stages can't be skipped – move it to “{name}” first.")
        if cur < 0:
            return stage_action(user, task, "start", comment=comment)
        if task.returned:
            raise StageError("Clear the review notes and resubmit first.")
        kind = defs[cur]["kind"]
        return stage_action(user, task, "approve" if kind in ("review", "partner") else "complete", comment=comment)
    # moving back
    if target < 0:
        raise StageError("A started job can't go back to Not started – move it back to the first stage instead.")
    kind = defs[cur]["kind"] if cur >= 0 else ""
    if kind in ("review", "partner") and not task.returned and can_review(user, task, kind):
        if not notes:
            raise StageError("Add review notes to send it back to the trainee.")
        return stage_action(user, task, "send_back", comment=comment, notes=notes)
    if not comment:
        raise StageError("Give a reason for moving the job back.")
    return stage_action(user, task, "move_back", comment=comment, target=target)
