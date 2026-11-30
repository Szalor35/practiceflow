"""Business logic: task generation, permissions, dashboard statistics."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import func

from models import (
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
    add_months,
    db,
    parse_period,
    period_str,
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
        sid
        for (sid,) in db.session.query(Task.service_id).filter(Task.period == period, Task.service_id.isnot(None))
    }
    created = 0
    for svc in q.all():
        if svc.id in existing:
            continue
        tpl, client = svc.template, svc.client
        if not tpl.applies_to(year, month, client):
            continue
        task = Task(
            title=tpl.name,
            period=period,
            client_id=client.id,
            template_id=tpl.id,
            service_id=svc.id,
            division_id=tpl.division_id,
            assignee_id=svc.assignee_id,
            reviewer_id=svc.reviewer_id if tpl.requires_review else None,
            due_date=tpl.due_date_for(year, month),
            status="not_started",
        )
        task.checklist = [{"item": i, "done": False} for i in tpl.checklist_items]
        db.session.add(task)
        created += 1
    if service_ids is None:
        db.session.add(GenerationLog(period=period, created_count=created, run_by_id=run_by.id if run_by else None))
    db.session.commit()
    return created


def ensure_period_generated(period: str):
    if not GenerationLog.query.filter_by(period=period).first():
        generate_tasks_for_period(period)


# --------------------------------------------------------------------------- permissions
def can_edit_task(user: User, task: Task) -> bool:
    if user.is_admin:
        return True
    if user.id in (task.assignee_id, task.reviewer_id):
        return True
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


def dashboard_data(period: str, today: date, division_id: int | None = None):
    base = Task.query.filter(Task.period == period)
    if division_id:
        base = base.filter(Task.division_id == division_id)
    tasks = base.all()

    counts = status_counts(tasks)

    overdue_q = Task.query.filter(Task.status.in_(OPEN_STATUSES), Task.due_date < today)
    if division_id:
        overdue_q = overdue_q.filter(Task.division_id == division_id)
    overdue = overdue_q.order_by(Task.due_date).all()

    soon_q = Task.query.filter(
        Task.status.in_(OPEN_STATUSES), Task.due_date >= today, Task.due_date <= today + timedelta(days=7)
    )
    if division_id:
        soon_q = soon_q.filter(Task.division_id == division_id)
    due_soon = soon_q.order_by(Task.due_date).all()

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
    open_q = Task.query.filter(Task.status.in_(OPEN_STATUSES))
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
        q = Task.query.filter(Task.period == p)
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

    recent_q = TaskUpdate.query.join(Task)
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
def pipeline_columns(template: TaskTemplate, tasks):
    """Group tasks into kanban columns: 'Not started' + one per stage."""
    defs = template.stage_defs
    cols = [{"index": -1, "name": "Not started", "kind": "", "tasks": []}]
    cols += [{"index": i, "name": s["name"], "kind": s["kind"], "tasks": []} for i, s in enumerate(defs)]
    for t in tasks:
        cols[t.stage_index + 1]["tasks"].append(t)
    return cols


def pipeline_summary(today: date):
    """Open annual jobs per pipeline division and template, counted by stage (for the dashboard)."""
    out = []
    for d in Division.query.filter_by(active=True, board_type="pipeline").order_by(Division.sort_order, Division.name):
        rows = []
        for tpl in TaskTemplate.query.filter_by(division_id=d.id, active=True).order_by(TaskTemplate.name):
            defs = tpl.stage_defs
            if not defs:
                continue
            open_tasks = Task.query.filter(Task.template_id == tpl.id, Task.status.in_(OPEN_STATUSES)).all()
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
