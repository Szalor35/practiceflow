"""Database models for PracticeFlow."""
from __future__ import annotations

import calendar
import json
from datetime import date, datetime

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

ROLES = ["staff", "manager", "admin"]

# Ordered workflow. `key` is stored in the DB; `label` is shown to people.
STATUSES = [
    ("not_started", "Not started"),
    ("in_progress", "In progress"),
    ("awaiting_client", "Awaiting client"),
    ("review", "In review"),
    ("completed", "Completed"),
    ("not_applicable", "Not applicable"),
]
STATUS_LABELS = dict(STATUSES)
OPEN_STATUSES = {"not_started", "in_progress", "awaiting_client", "review"}
DONE_STATUSES = {"completed", "not_applicable"}

FREQUENCIES = [
    ("monthly", "Monthly"),
    ("months", "Specific calendar months"),
    ("ye_offset", "Months after client's year-end"),
    ("anniversary", "Months after company registration anniversary"),
]

BOARD_TYPES = [
    ("monthly", "Monthly tasks (month-end board)"),
    ("pipeline", "Stage pipeline per client (annual work)"),
]

# A stage line may end in "| client" (waiting on the client) or "| review" (with the reviewer).
STAGE_KINDS = {"client": "awaiting_client", "review": "review"}


def parse_stages(text: str | None) -> list[dict]:
    out = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        name, _, kind = line.partition("|")
        kind = kind.strip().lower()
        out.append({"name": name.strip(), "kind": kind if kind in STAGE_KINDS else ""})
    return out


def status_for_stage(stages: list[dict], idx: int) -> str:
    """Overall task status implied by being at stage `idx` (-1 = not started)."""
    if idx < 0 or not stages:
        return "not_started"
    if idx >= len(stages) - 1:
        return "completed"
    return STAGE_KINDS.get(stages[idx]["kind"], "in_progress")

PRIORITIES = [("normal", "Normal"), ("high", "High"), ("low", "Low")]


def utcnow():
    return datetime.utcnow()


def period_str(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def parse_period(p: str) -> tuple[int, int]:
    y, m = p.split("-")
    return int(y), int(m)


def add_months(year: int, month: int, n: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + n
    return idx // 12, idx % 12 + 1


def period_label(p: str) -> str:
    y, m = parse_period(p)
    return f"{calendar.month_name[m]} {y}"


def parse_int_list(s: str | None) -> list[int]:
    out = []
    for part in (s or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.append(int(part))
    return out


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    name = db.Column(db.String(255), nullable=False, default="")
    picture = db.Column(db.String(512))
    role = db.Column(db.String(20), nullable=False, default="staff")
    division_id = db.Column(db.Integer, db.ForeignKey("division.id"))
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    last_login = db.Column(db.DateTime)

    division = db.relationship("Division", foreign_keys=[division_id])

    @property
    def is_admin(self):
        return self.role == "admin"

    @property
    def is_manager(self):
        return self.role in ("manager", "admin")

    @property
    def initials(self):
        parts = [p for p in (self.name or self.email).replace(".", " ").split() if p]
        return "".join(p[0] for p in parts[:2]).upper() or "?"

    @property
    def display_name(self):
        return self.name or self.email.split("@")[0]


class Division(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    description = db.Column(db.String(500), default="")
    head_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    sort_order = db.Column(db.Integer, default=0)
    board_type = db.Column(db.String(20), default="monthly")  # 'monthly' or 'pipeline'
    active = db.Column(db.Boolean, default=True)

    head = db.relationship("User", foreign_keys=[head_id])

    @property
    def is_pipeline(self):
        return self.board_type == "pipeline"


class Client(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    code = db.Column(db.String(40), unique=True)
    entity_type = db.Column(db.String(60), default="Company")
    registration_number = db.Column(db.String(60), default="")
    tax_number = db.Column(db.String(60), default="")
    vat_number = db.Column(db.String(60), default="")
    paye_number = db.Column(db.String(60), default="")
    year_end_month = db.Column(db.Integer, default=2)  # 1-12
    anniversary_month = db.Column(db.Integer)  # CIPC registration anniversary month, 1-12
    contact_name = db.Column(db.String(255), default="")
    contact_email = db.Column(db.String(255), default="")
    partner_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    notes = db.Column(db.Text, default="")
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)

    partner = db.relationship("User", foreign_keys=[partner_id])
    services = db.relationship(
        "ClientService", back_populates="client", cascade="all, delete-orphan"
    )


class TaskTemplate(db.Model):
    """A recurring piece of work, e.g. 'VAT201 return' or 'Monthly bank reconciliation'."""

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    division_id = db.Column(db.Integer, db.ForeignKey("division.id"), nullable=False)
    description = db.Column(db.Text, default="")
    frequency = db.Column(db.String(20), nullable=False, default="monthly")
    months = db.Column(db.String(120), default="")  # "2,4,6" for 'months'; "6,12" for 'ye_offset'
    due_day = db.Column(db.Integer, default=25)
    due_month_offset = db.Column(db.Integer, default=0)  # 1 = due the month after the work period
    requires_review = db.Column(db.Boolean, default=True)
    checklist = db.Column(db.Text, default="")  # one item per line
    show_on_board = db.Column(db.Boolean, default=True)  # appears on the month-end board
    stages = db.Column(db.Text, default="")  # pipeline stages, one per line (see parse_stages)
    active = db.Column(db.Boolean, default=True)

    division = db.relationship("Division")

    @property
    def stage_defs(self):
        return parse_stages(self.stages)

    @staticmethod
    def default_show_on_board(frequency: str, months: str | None) -> bool:
        """Month-end work (monthly, or at least every second month like VAT) goes on the board;
        year-end and once/twice-a-year work (AFS, CIPC, ITR14, provisional tax, EMP501) does not."""
        if frequency == "monthly":
            return True
        if frequency == "months":
            return len(parse_int_list(months)) >= 6
        return False

    def applies_to(self, year: int, month: int, client: Client) -> bool:
        if self.frequency == "monthly":
            return True
        if self.frequency == "months":
            return month in parse_int_list(self.months)
        if self.frequency in ("ye_offset", "anniversary"):
            ye = client.year_end_month or 2 if self.frequency == "ye_offset" else client.anniversary_month
            if not ye:
                return False
            for off in parse_int_list(self.months):
                _, m = add_months(2000, ye, off)
                if m == month:
                    return True
        return False

    def due_date_for(self, year: int, month: int) -> date:
        y, m = add_months(year, month, self.due_month_offset or 0)
        day = min(max(self.due_day or 1, 1), calendar.monthrange(y, m)[1])
        return date(y, m, day)

    @property
    def checklist_items(self):
        return [l.strip() for l in (self.checklist or "").splitlines() if l.strip()]

    @property
    def schedule_text(self):
        when = {
            "monthly": "Every month",
            "months": "Months: "
            + ", ".join(calendar.month_abbr[m] for m in parse_int_list(self.months) if 1 <= m <= 12),
            "ye_offset": "Year-end + "
            + ", ".join(str(m) for m in parse_int_list(self.months))
            + " months",
            "anniversary": "Registration anniversary + "
            + ", ".join(str(m) for m in parse_int_list(self.months))
            + " months",
        }.get(self.frequency, self.frequency)
        due = f"due day {self.due_day}"
        if self.due_month_offset:
            due += f" of month +{self.due_month_offset}"
        return f"{when} · {due}"


class ClientService(db.Model):
    """Links a client to a recurring task template with a default assignee/reviewer."""

    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), nullable=False)
    template_id = db.Column(db.Integer, db.ForeignKey("task_template.id"), nullable=False)
    assignee_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    reviewer_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    active = db.Column(db.Boolean, default=True)

    client = db.relationship("Client", back_populates="services")
    template = db.relationship("TaskTemplate")
    assignee = db.relationship("User", foreign_keys=[assignee_id])
    reviewer = db.relationship("User", foreign_keys=[reviewer_id])

    __table_args__ = (db.UniqueConstraint("client_id", "template_id"),)


class Task(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    period = db.Column(db.String(7), nullable=False, index=True)  # YYYY-MM work period
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"))
    template_id = db.Column(db.Integer, db.ForeignKey("task_template.id"))
    service_id = db.Column(db.Integer, db.ForeignKey("client_service.id"))
    division_id = db.Column(db.Integer, db.ForeignKey("division.id"), nullable=False, index=True)
    assignee_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    reviewer_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    status = db.Column(db.String(30), nullable=False, default="not_started", index=True)
    stage = db.Column(db.String(120))  # current pipeline stage name (None = not started)
    priority = db.Column(db.String(10), default="normal")
    due_date = db.Column(db.Date, index=True)
    notes = db.Column(db.Text, default="")
    checklist_state = db.Column(db.Text, default="[]")  # JSON: [{"item": str, "done": bool}]
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)
    completed_at = db.Column(db.DateTime)
    completed_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))

    client = db.relationship("Client")
    template = db.relationship("TaskTemplate")
    division = db.relationship("Division")
    assignee = db.relationship("User", foreign_keys=[assignee_id])
    reviewer = db.relationship("User", foreign_keys=[reviewer_id])
    completed_by = db.relationship("User", foreign_keys=[completed_by_id])
    updates = db.relationship(
        "TaskUpdate",
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="desc(TaskUpdate.created_at)",
    )

    __table_args__ = (db.UniqueConstraint("service_id", "period", name="uq_service_period"),)

    @property
    def status_label(self):
        return STATUS_LABELS.get(self.status, self.status)

    def is_overdue(self, today: date) -> bool:
        return bool(self.due_date and self.due_date < today and self.status in OPEN_STATUSES)

    @property
    def stage_defs(self):
        return self.template.stage_defs if self.template else []

    @property
    def stage_index(self) -> int:
        for i, s in enumerate(self.stage_defs):
            if s["name"] == self.stage:
                return i
        return -1

    @property
    def checklist(self):
        try:
            return json.loads(self.checklist_state or "[]")
        except ValueError:
            return []

    @checklist.setter
    def checklist(self, items):
        self.checklist_state = json.dumps(items)

    @property
    def checklist_progress(self):
        items = self.checklist
        if not items:
            return None
        return sum(1 for i in items if i.get("done")), len(items)


class TaskUpdate(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    old_status = db.Column(db.String(30))
    new_status = db.Column(db.String(30))
    new_stage = db.Column(db.String(120))
    comment = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=utcnow, index=True)

    task = db.relationship("Task", back_populates="updates")
    user = db.relationship("User")


class GenerationLog(db.Model):
    """Records which periods have had their recurring tasks generated."""

    id = db.Column(db.Integer, primary_key=True)
    period = db.Column(db.String(7), nullable=False)
    created_count = db.Column(db.Integer, default=0)
    run_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=utcnow)

    run_by = db.relationship("User")
