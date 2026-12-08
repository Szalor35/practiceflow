"""Database models for PracticeFlow."""
from __future__ import annotations

import calendar
import functools
import json
from datetime import date, datetime

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

ROLES = ["staff", "manager", "partner", "admin"]
# "staff" is stored in the database; on screen it is called Trainee.
ROLE_LABELS = {"staff": "Trainee", "manager": "Manager", "partner": "Partner", "admin": "Admin"}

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
    ("vat", "In the client's VAT months (due on the SARS eFiling deadline)"),
    ("salaries", "Monthly salaries pay run (due on the client's salary pay day)"),
    ("wages", "Wages pay runs (each weekly / bi-weekly pay day of the client)"),
]

BOARD_TYPES = [
    ("monthly", "Monthly tasks (month-end board)"),
    ("pipeline", "Stage pipeline per client (annual work)"),
]

# Stage kinds (written after a "|" on the stage line):
#   client  - waiting on the client            -> status "Awaiting client"
#   review  - manager review (approve / send back with review notes)
#   partner - partner review (approve / send back with review notes)
#   vat     - only happens when VAT is due for the client in that period
# Indented lines starting with "-" under a stage are that stage's checklist; every item must be
# ticked before the stage can be completed. An item ending in "| vat" only applies in VAT periods.
# The last stage is the finish line: reaching it completes the job.
STAGE_KINDS = {"client": "awaiting_client", "review": "review", "partner": "review", "vat": "in_progress"}
STAGE_ACTOR = {"": "Trainee", "vat": "Trainee", "client": "Client", "review": "Manager", "partner": "Partner"}


@functools.lru_cache(maxsize=256)
def _parse_stages_cached(text: str) -> list[dict]:
    return parse_stages(text)


def parse_stages(text: str | None) -> list[dict]:
    out = []
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        stripped = raw.strip()
        if stripped.startswith("-") and out:
            item, _, flag = stripped.lstrip("-").partition("|")
            flags = {f.strip().lower() for f in flag.split(",")}
            text = item.strip()
            out[-1]["items"].append({"item": text, "vat": "vat" in flags,
                                     "optional": "optional" in flags or "(if applicable)" in text.lower()})
            continue
        name, _, kind = stripped.partition("|")
        kind = kind.strip().lower()
        out.append({"name": name.strip(), "kind": kind if kind in STAGE_KINDS else "", "items": []})
    return out


def status_for_stage(stages: list[dict], idx: int, returned: bool = False) -> str:
    """Overall task status implied by being at stage `idx` (-1 = not started)."""
    if idx < 0 or not stages:
        return "not_started"
    if idx >= len(stages) - 1:
        return "completed"
    if returned:
        return "in_progress"  # back with the trainee to clear review notes
    return STAGE_KINDS.get(stages[idx]["kind"], "in_progress")


# --------------------------------------------------------------------------- VAT (SARS categories)
# Client entity types (Clients filter, client form, import sheet). Short labels are used on the filter chips.
ENTITY_TYPES = ["Company", "Close Corporation", "Trust", "Individual", "Sole proprietor", "Partnership",
                "NPC / NPO", "Body corporate / HOA"]
ENTITY_SHORT = {"Close Corporation": "CC", "Sole proprietor": "Sole prop.", "Body corporate / HOA": "Body corporate"}
_ENTITY_ALIASES = {
    "company": "Company", "pty": "Company", "pty ltd": "Company", "(pty) ltd": "Company", "private company": "Company",
    "ltd": "Company", "limited": "Company", "public company": "Company", "inc": "Company",
    "cc": "Close Corporation", "close corporation": "Close Corporation", "close corp": "Close Corporation",
    "trust": "Trust", "family trust": "Trust", "business trust": "Trust", "inter vivos trust": "Trust",
    "individual": "Individual", "person": "Individual", "natural person": "Individual",
    "sole proprietor": "Sole proprietor", "sole prop": "Sole proprietor", "sole trader": "Sole proprietor",
    "partnership": "Partnership",
    "npc": "NPC / NPO", "npo": "NPC / NPO", "npc / npo": "NPC / NPO", "non-profit": "NPC / NPO",
    "non profit": "NPC / NPO", "pbo": "NPC / NPO",
    "body corporate": "Body corporate / HOA", "body corporate / hoa": "Body corporate / HOA", "hoa": "Body corporate / HOA",
    "home owners association": "Body corporate / HOA", "homeowners association": "Body corporate / HOA",
}


def normalize_entity_type(value) -> str:
    """'cc', 'Pty Ltd', 'NPO' ... -> the standard entity type; anything unknown is kept as typed."""
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    key = text.lower().rstrip(".")
    return _ENTITY_ALIASES.get(key) or next((e for e in ENTITY_TYPES if e.lower() == key), text)


VAT_CATEGORIES = [
    ("", "Not VAT registered"),
    ("A", "Two-monthly – periods ending Jan, Mar, May, Jul, Sep, Nov (Category A)"),
    ("B", "Two-monthly – periods ending Feb, Apr, Jun, Aug, Oct, Dec (Category B)"),
    ("C", "Monthly (Category C)"),
    ("D", "Six-monthly – periods ending Feb and Aug (Category D)"),
    ("E", "Annually – at financial year-end (Category E)"),
]
VAT_SHORT = {"": "Not registered", "A": "2-monthly · Jan/Mar/May…", "B": "2-monthly · Feb/Apr/Jun…",
             "C": "Monthly", "D": "6-monthly · Feb/Aug", "E": "Annually"}
# The client form asks "how often" first, then (for two-monthly) which cycle.
VAT_FREQUENCY = [("", "Not VAT registered"), ("bimonthly", "Every two months"), ("monthly", "Monthly"),
                 ("sixmonthly", "Every six months (Feb & Aug)"), ("annual", "Annually (at year-end)")]


def vat_category_from_form(frequency: str | None, cycle: str | None) -> str:
    if frequency == "bimonthly":
        return "A" if cycle == "odd" else "B"
    return {"monthly": "C", "sixmonthly": "D", "annual": "E"}.get(frequency or "", "")


def vat_due_in(client, month: int) -> bool:
    """Does a VAT period end in `month` for this client?"""
    cat = (client.vat_category or "").upper()
    if cat == "A":
        return month % 2 == 1
    if cat == "B":
        return month % 2 == 0
    if cat == "C":
        return True
    if cat == "D":
        return month in (2, 8)
    if cat == "E":
        return month == (client.year_end_month or 2)
    return False


def vat_due_date(year: int, month: int) -> date:
    """eFiling deadline: last business day of the month after the VAT period."""
    y, m = add_months(year, month, 1)
    d = date(y, m, calendar.monthrange(y, m)[1])
    while d.weekday() >= 5:
        d = d.replace(day=d.day - 1)
    return d


# --------------------------------------------------------------------------- payroll
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
WAGES_FREQUENCIES = [("", "No wages"), ("weekly", "Weekly wages"), ("biweekly", "Bi-weekly (fortnightly) wages")]


def business_day_on_or_before(d: date) -> date:
    while d.weekday() >= 5:
        d = d.fromordinal(d.toordinal() - 1)
    return d


def pay_runs(client, kind: str, year: int, month: int) -> list[tuple[str, date, str]]:
    """The client's pay runs of `kind` ("salaries" / "wages") paid in this month: (run_key, pay date, label)."""
    last = calendar.monthrange(year, month)[1]
    if kind == "salaries":
        if not client.pay_salaries:
            return []
        day = min(max(client.salary_pay_day or 25, 1), last)
        return [("salaries", date(year, month, day), "Monthly salaries")]
    if kind == "wages" and client.wages_frequency in ("weekly", "biweekly"):
        wd = 4 if client.wages_weekday is None else client.wages_weekday
        days = [date(year, month, d) for d in range(1, last + 1) if date(year, month, d).weekday() == wd]
        if client.wages_frequency == "biweekly":
            anchor = client.wages_anchor
            if anchor is None:
                return []
            days = [d for d in days if (d - anchor).days % 14 == 0]
        label = "Weekly wages" if client.wages_frequency == "weekly" else "Bi-weekly wages"
        return [(f"wages-{d.isoformat()}", d, label) for d in days]
    return []


def payroll_summary(client) -> str:
    parts = []
    if client.pay_salaries:
        parts.append(f"Monthly salaries (pay day {client.salary_pay_day or 25})")
    if client.wages_frequency:
        wd = WEEKDAYS[4 if client.wages_weekday is None else client.wages_weekday]
        parts.append(("Weekly" if client.wages_frequency == "weekly" else "Bi-weekly") + f" wages ({wd}s)")
    return " + ".join(parts) or "Not set up"


# Per-client override of how often a monthly service is done; anchored to the client's year-end.
SERVICE_FREQUENCIES = [
    ("monthly", "Monthly", 1),
    ("bimonthly", "Every 2 months", 2),
    ("quarterly", "Quarterly", 3),
    ("biannual", "Six-monthly", 6),
    ("annual", "Annually (year-end)", 12),
]
SERVICE_STEP = {k: step for k, _, step in SERVICE_FREQUENCIES}

# The firm's two monthly deadlines; each client is on one of them.
DEADLINE_DAYS = [15, 25]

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
    """Months are shown one way everywhere: 'Dec 2026'."""
    y, m = parse_period(p)
    return f"{calendar.month_abbr[m]} {y}"


def period_long(p: str) -> str:
    """Page headings: 'December 2026'."""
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
    # whiteboard planning (trainees)
    wb_planned = db.Column(db.Boolean)  # planned on the whiteboard; None = default (trainees yes, managers no)
    wb_hours_week = db.Column(db.Float, default=40.0)  # planning hours per week
    wb_timing = db.Column(db.String(10), default="due")  # accounting: "due" = in the due week, "spread" = to due date
    wb_lead_15 = db.Column(db.Integer, default=1)  # lead weeks before the due week, clients due on the 15th
    wb_lead_other = db.Column(db.Integer, default=0)  # lead weeks, clients due on other days
    wb_review_hours = db.Column(db.Float, default=0.0)  # standing review hours per week
    wb_unbillable_hours = db.Column(db.Float, default=1.0)  # allowed unbillable hours per week
    # Google Tasks (partners' 'to invoice' list in Gmail) - refresh token is stored encrypted
    gtasks_refresh_token = db.Column(db.Text)
    gtasks_list_id = db.Column(db.String(200))
    gtasks_connected_at = db.Column(db.DateTime)

    division = db.relationship("Division", foreign_keys=[division_id])

    @property
    def is_admin(self):
        return self.role == "admin"

    @property
    def is_manager(self):
        """Managers, partners and admins can sign off reviews and manage work."""
        return self.role in ("manager", "partner", "admin")

    @property
    def on_whiteboard(self):
        return self.active and (self.wb_planned if self.wb_planned is not None else self.role == "staff")

    @property
    def code(self):
        parts = [p for p in (self.name or self.email).replace(".", " ").split() if p]
        return "".join(p[0] for p in parts[:3]).upper() or "?"

    @property
    def is_trainee(self):
        """Trainees only ever see the work allocated to them."""
        return self.role == "staff"

    @property
    def role_label(self):
        return ROLE_LABELS.get(self.role, self.role.capitalize())

    @property
    def is_partner(self):
        return self.role in ("partner", "admin")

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
    vat_category = db.Column(db.String(1), default="")  # SARS VAT category A-E, "" = not registered
    # payroll set-up
    pay_salaries = db.Column(db.Boolean, default=False)  # monthly salaried staff
    salary_pay_day = db.Column(db.Integer)  # day of the month salaries are paid, e.g. 25
    wages_frequency = db.Column(db.String(10), default="")  # "", "weekly" or "biweekly"
    wages_weekday = db.Column(db.Integer)  # 0 = Monday ... 4 = Friday
    wages_anchor = db.Column(db.Date)  # a known bi-weekly pay date, to know which weeks are pay weeks
    deadline_day = db.Column(db.Integer)  # firm's monthly deadline for this client: 15 or 25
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

    @property
    def active_services(self):
        return sorted((s.service for s in getattr(self, "subscriptions", []) if s.active and s.service.active),
                      key=lambda sv: (sv.sort_order, sv.name))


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
    use_client_deadline = db.Column(db.Boolean, default=False)  # due day = client's 15th/25th deadline
    active = db.Column(db.Boolean, default=True)

    division = db.relationship("Division")

    @property
    def stage_defs(self):
        # Parsed once per distinct stage text and shared (read-only) - list pages ask for this thousands of times.
        return _parse_stages_cached(self.stages or "")

    @staticmethod
    def default_show_on_board(frequency: str, months: str | None) -> bool:
        """Month-end work (monthly, or at least every second month like VAT) goes on the board;
        year-end and once/twice-a-year work (AFS, CIPC, ITR14, provisional tax, EMP501) does not."""
        if frequency in ("monthly", "salaries", "wages"):
            return True
        if frequency == "months":
            return len(parse_int_list(months)) >= 6
        return False

    @property
    def has_vat_stages(self):
        return any(s["kind"] == "vat" for s in self.stage_defs)

    def applies_to(self, year: int, month: int, client: Client, service_frequency: str | None = None) -> bool:
        if self.frequency == "monthly":
            return True  # monthly work is done every month; only the VAT part depends on the client
        if self.frequency == "months":
            return month in parse_int_list(self.months)
        if self.frequency == "vat":
            return vat_due_in(client, month)
        if self.frequency in ("salaries", "wages"):
            return bool(pay_runs(client, self.frequency, year, month))
        if self.frequency in ("ye_offset", "anniversary"):
            ye = client.year_end_month or 2 if self.frequency == "ye_offset" else client.anniversary_month
            if not ye:
                return False
            for off in parse_int_list(self.months):
                _, m = add_months(2000, ye, off)
                if m == month:
                    return True
        return False

    def due_date_for(self, year: int, month: int, client: Client | None = None) -> date:
        if self.frequency == "vat":
            return vat_due_date(year, month)
        y, m = add_months(year, month, self.due_month_offset or 0)
        wanted = self.due_day or 1
        if self.use_client_deadline and client is not None and client.deadline_day:
            wanted = client.deadline_day
        day = min(max(wanted, 1), calendar.monthrange(y, m)[1])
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
            "vat": "Client's VAT months",
            "salaries": "Every monthly salary pay date",
            "wages": "Every weekly / bi-weekly wage pay date",
            "anniversary": "Registration anniversary + "
            + ", ".join(str(m) for m in parse_int_list(self.months))
            + " months",
        }.get(self.frequency, self.frequency)
        due = f"due day {self.due_day}"
        if self.due_month_offset:
            due += f" of month +{self.due_month_offset}"
        if self.frequency in ("salaries", "wages"):
            due = "due on the pay date"
        elif self.frequency == "vat":
            due = "due last business day of the following month"
        elif self.use_client_deadline:
            due = "due on the client's 15th / 25th deadline"
        return f"{when} · {due}"


class ClientService(db.Model):
    """Links a client to a recurring task template with a default assignee/reviewer."""

    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), nullable=False)
    template_id = db.Column(db.Integer, db.ForeignKey("task_template.id"), nullable=False)
    assignee_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    reviewer_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    frequency = db.Column(db.String(20), default="monthly")  # for monthly services: see SERVICE_FREQUENCIES
    budget_hours = db.Column(db.Float)  # budgeted hours per job (accounting: per month; annual: per engagement)
    active = db.Column(db.Boolean, default=True)

    client = db.relationship("Client", back_populates="services")
    template = db.relationship("TaskTemplate")
    assignee = db.relationship("User", foreign_keys=[assignee_id])
    reviewer = db.relationship("User", foreign_keys=[reviewer_id])

    __table_args__ = (db.UniqueConstraint("client_id", "template_id"),)


def with_job_details(q):
    """For pages that list jobs: load each job's client and review notes in one go, not one query per job."""
    from sqlalchemy.orm import selectinload
    return q.options(selectinload(Task.client), selectinload(Task.review_notes))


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
    run_key = db.Column(db.String(30), nullable=False, default="")  # pay runs: one job per pay date
    planned_month = db.Column(db.String(7))  # annual planning: the month the work is scheduled for (YYYY-MM)
    budget_hours = db.Column(db.Float)  # budgeted hours for this job (copied from the client's service)
    pay_date = db.Column(db.Date)
    returned = db.Column(db.Boolean, default=False)  # sent back to the trainee with review notes
    vat_due = db.Column(db.Boolean, default=False)  # a VAT return falls due in this period
    vat_due_date = db.Column(db.Date)
    partner_id = db.Column(db.Integer, db.ForeignKey("user.id"))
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
    partner = db.relationship("User", foreign_keys=[partner_id])
    review_notes = db.relationship(
        "ReviewNote", back_populates="task", cascade="all, delete-orphan", order_by="ReviewNote.id"
    )
    updates = db.relationship(
        "TaskUpdate",
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="desc(TaskUpdate.created_at)",
    )

    __table_args__ = (db.UniqueConstraint("service_id", "period", "run_key", name="uq_service_period_run"),)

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

    def stage_applies(self, idx: int) -> bool:
        defs = self.stage_defs
        return 0 <= idx < len(defs) and (defs[idx]["kind"] != "vat" or self.vat_due)

    def next_stage_index(self, idx: int | None = None) -> int | None:
        """The next stage after `idx` (default: current), skipping VAT stages outside VAT periods."""
        i = self.stage_index if idx is None else idx
        defs = self.stage_defs
        for j in range(i + 1, len(defs)):
            if self.stage_applies(j):
                return j
        return None

    @property
    def current_stage(self) -> dict | None:
        i = self.stage_index
        return self.stage_defs[i] if i >= 0 else None

    @property
    def is_done(self):
        return self.status in DONE_STATUSES

    @property
    def action_by(self) -> str:
        """Who has to act next: Trainee / Manager / Partner / Client."""
        if self.is_done:
            return ""
        st = self.current_stage
        if st is None or self.returned:
            return "Trainee"
        return STAGE_ACTOR.get(st["kind"], "Trainee")

    @property
    def next_actor(self) -> str:
        """Who takes the next step: Trainee / Manager / Partner / Client ('' when done). Jobs without stages
        follow their status (In review -> manager, Awaiting client -> client)."""
        if self.is_done:
            return ""
        if not self.stage_defs:
            return {"review": "Manager", "awaiting_client": "Client"}.get(self.status, "Trainee")
        return self.action_by

    @property
    def next_person_id(self):
        """The one person whose plate the job is on right now (None while waiting on the client)."""
        actor = self.next_actor
        client_partner = self.client.partner_id if self.client else None
        if actor == "Trainee":
            return self.assignee_id
        if actor == "Manager":
            return self.reviewer_id or self.partner_id or client_partner
        if actor == "Partner":
            return self.partner_id or client_partner
        return None

    def on_plate(self, user) -> bool:
        return user is not None and self.next_person_id == user.id

    @property
    def next_step(self) -> str:
        """Short description of the next step, e.g. 'Manager review' or 'Capturing & reconciliations'."""
        st = self.current_stage
        if self.returned:
            return "Clear review notes"
        if st is None:
            return {"Manager": "Review", "Client": "Waiting on client"}.get(self.next_actor, "Start")
        return st["name"]

    def stage_checklist(self, stage_name: str):
        return [(i, c) for i, c in enumerate(self.checklist) if c.get("stage") == stage_name]

    def stage_checklist_open(self, stage_name: str) -> int:
        """Required items still to tick (optional / 'if applicable' items don't block the stage)."""
        return sum(1 for _, c in self.stage_checklist(stage_name) if not c.get("done") and not c.get("optional"))

    def can_work_on_stage(self, user, idx: int) -> bool:
        """Comment on / tick a stage. Managers and partners: every stage. Trainees: only the trainee
        stages (not the manager or partner review stages) of jobs allocated to them."""
        if user.is_manager:
            return True
        defs = self.stage_defs
        if not (0 <= idx < len(defs)) or user.id != self.assignee_id:
            return False
        return defs[idx]["kind"] not in ("review", "partner")

    def can_comment_on_stage(self, user, idx: int) -> bool:
        """Comment on a stage: whoever may work on it, plus anyone @mentioned in that stage's comments (so a
        trainee tagged on a review stage can answer there - ticking it stays with the reviewer)."""
        if self.can_work_on_stage(user, idx):
            return True
        defs = self.stage_defs
        if not (0 <= idx < len(defs)) or user is None:
            return False
        from notify import find_mentions
        name = defs[idx]["name"]
        return any(u.stage == name and u.comment and "@" in u.comment
                   and any(m.id == user.id for m in find_mentions(u.comment)) for u in self.updates)

    @property
    def open_review_notes(self):
        return [n for n in self.review_notes if not n.cleared_at]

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
    stage = db.Column(db.String(120))  # the stage this comment/update relates to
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


class ReviewNote(db.Model):
    """A review point raised by the manager/partner, answered and cleared by the trainee."""

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), nullable=False, index=True)
    stage = db.Column(db.String(120))
    round = db.Column(db.Integer, default=1)
    text = db.Column(db.Text, nullable=False)
    raised_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=utcnow)
    response = db.Column(db.Text, default="")
    cleared_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    cleared_at = db.Column(db.DateTime)

    task = db.relationship("Task", back_populates="review_notes")
    raised_by = db.relationship("User", foreign_keys=[raised_by_id])
    cleared_by = db.relationship("User", foreign_keys=[cleared_by_id])


class ReminderLog(db.Model):
    """One row per deadline reminder email sent, so a reminder is never sent twice."""

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), index=True)
    due_date = db.Column(db.Date)
    sent_at = db.Column(db.DateTime, default=utcnow)
    delivered = db.Column(db.Boolean, default=True)  # False = mail not configured, logged only
    error = db.Column(db.Text, default="")

    user = db.relationship("User")
    task = db.relationship("Task")


# --------------------------------------------------------------------------- services (what the firm does for a client)
service_templates = db.Table(
    "service_template",
    db.Column("service_id", db.Integer, db.ForeignKey("service.id"), primary_key=True),
    db.Column("template_id", db.Integer, db.ForeignKey("task_template.id"), primary_key=True),
)


class Service(db.Model):
    """A service the firm sells, e.g. Accounting, Tax, VAT submissions only. Bundles recurring jobs."""

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    description = db.Column(db.String(500), default="")
    # services sharing an exclusive_group can't both be on the same client (e.g. Accounting vs VAT only)
    exclusive_group = db.Column(db.String(40), default="")
    sort_order = db.Column(db.Integer, default=0)
    active = db.Column(db.Boolean, default=True)

    templates = db.relationship("TaskTemplate", secondary=service_templates, order_by="TaskTemplate.name",
                                backref="services")


class ClientSubscription(db.Model):
    """A service a client is signed up for."""

    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), nullable=False, index=True)
    service_id = db.Column(db.Integer, db.ForeignKey("service.id"), nullable=False)
    active = db.Column(db.Boolean, default=True)
    started_at = db.Column(db.DateTime, default=utcnow)

    client = db.relationship("Client", backref=db.backref("subscriptions", cascade="all, delete-orphan"))
    service = db.relationship("Service")

    __table_args__ = (db.UniqueConstraint("client_id", "service_id"),)


class Attachment(db.Model):
    """A screenshot / file attached to a comment or stage update (e.g. the client's email with changes)."""

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), nullable=False, index=True)
    update_id = db.Column(db.Integer, db.ForeignKey("task_update.id"), index=True)
    filename = db.Column(db.String(255), nullable=False)
    stored_name = db.Column(db.String(80), nullable=False, unique=True)
    content_type = db.Column(db.String(120), default="")
    size = db.Column(db.Integer, default=0)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=utcnow)

    uploaded_by = db.relationship("User")
    update = db.relationship("TaskUpdate", backref=db.backref("attachments", order_by="Attachment.id"))

    @property
    def is_image(self):
        return (self.content_type or "").startswith("image/") and not self.filename.lower().endswith(".heic")

    @property
    def size_label(self):
        return f"{self.size / 1024:.0f} KB" if self.size < 1024 * 1024 else f"{self.size / 1024 / 1024:.1f} MB"


# --------------------------------------------------------------------------- whiteboard (weekly trainee plan)
WB_SECTIONS = [("accounting", "Accounting"), ("annual", "Annual"), ("payroll", "Payroll"), ("tax", "Tax"),
               ("other", "Other, unbillable time and leave")]
WB_STATUSES = ["Done", "Carried forward", "Move to next week", "Not planned for", "Client not attended to"]
WB_REASONS = ["Client info late / queries", "Review rework", "Leave / absence", "Unplanned or urgent work", "Other"]
WB_LEAVE_TYPES = ["Annual leave", "Study leave", "Sick leave", "Other leave"]
# Work that can be added on a spare row, per whiteboard section ("Other..." lets you type anything else)
WB_WORK_OPTIONS = {
    "accounting": ["Monthly accounting", "VAT201", "Bank reconciliations", "Management accounts", "Client queries",
                   "Catch-up bookkeeping", "Year-end journals"],
    "annual": ["Audit", "Compilation", "Independent review", "Body corporate", "Attorneys trust", "Clear review notes",
               "Finalisation", "Senior review"],
    "payroll": ["Salaries pay run", "Wages pay run", "EMP201 submissions", "EMP501 reconciliation", "UIF / COIDA",
                "Payroll queries"],
    "tax": ["ITR14", "ITR12", "Provisional tax (IRP6)", "SARS queries / audits", "Tax clearance", "Tax registrations"],
    "other": ["Training", "Office admin", "Meetings", "Travel", "Internal work", "Study"],
}


def week_ending(d: date) -> date:
    """The Friday that names the week (Monday to Sunday) containing d."""
    return date.fromordinal(d.toordinal() - d.weekday() + 4)


class WhiteboardEntry(db.Model):
    """What a manager planned for a trainee in one week: hours on a job, a spare row, leave, review or unbillable time."""

    id = db.Column(db.Integer, primary_key=True)
    week_end = db.Column(db.Date, nullable=False, index=True)  # Friday
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), index=True)  # None for spare / leave / review rows
    section = db.Column(db.String(20), nullable=False, default="other")
    kind = db.Column(db.String(20), nullable=False, default="job")  # job, spare, leave, review, unbillable
    label = db.Column(db.String(255), default="")  # spare-row description or leave type
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"))
    planned_hours = db.Column(db.Float)
    status = db.Column(db.String(40), default="")
    reason = db.Column(db.String(60), default="")
    note = db.Column(db.Text, default="")
    updated_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    user = db.relationship("User", foreign_keys=[user_id])
    task = db.relationship("Task", lazy="selectin")
    client = db.relationship("Client", lazy="selectin")
    updated_by = db.relationship("User", foreign_keys=[updated_by_id])


class Setting(db.Model):
    """Firm-wide settings changed in the app (branding)."""

    key = db.Column(db.String(60), primary_key=True)
    value = db.Column(db.Text, default="")


# Default branding (AddFlo). Colours can be changed under Manage -> Branding.
# Colours taken from the Addfin logo: dark green-charcoal menu, the logo's mid green for buttons and links.
BRAND_DEFAULTS = {"name": "AddFlo", "primary": "#1e2a22", "accent": "#357a38", "logo": "",
                  "contact": ""}  # who people ask for access (shown on the login page)


def get_brand() -> dict:
    vals = dict(BRAND_DEFAULTS)
    try:
        for s in Setting.query.filter(Setting.key.like("brand_%")).all():
            if s.value:
                vals[s.key[6:]] = s.value
    except Exception:  # noqa: BLE001 - table may not exist yet during start-up
        pass
    return vals


class InvoiceReminder(db.Model):
    """'Invoice the client' for the client's partner, created when an annual job reaches its invoice stage."""

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), nullable=False, unique=True)
    partner_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    status = db.Column(db.String(10), default="open")  # open / done
    created_at = db.Column(db.DateTime, default=utcnow)
    sent_at = db.Column(db.DateTime)  # added to Google Tasks
    done_at = db.Column(db.DateTime)
    google_task_id = db.Column(db.String(200))
    google_list_id = db.Column(db.String(200))
    error = db.Column(db.Text, default="")

    task = db.relationship("Task")
    partner = db.relationship("User")


class EmailOutbox(db.Model):
    """Every notification email (comments, reviews, @mentions): kept for the record and retried if sending failed."""

    id = db.Column(db.Integer, primary_key=True)
    to_email = db.Column(db.String(255), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), index=True)
    kind = db.Column(db.String(30), default="")  # your_turn / comment / mention / review_notes
    stage = db.Column(db.String(120), default="")  # the stage the email is about - a reply is added there
    subject = db.Column(db.String(300), nullable=False)
    body_text = db.Column(db.Text, default="")
    body_html = db.Column(db.Text, default="")
    status = db.Column(db.String(10), default="pending", index=True)  # pending / sent / failed / logged
    tries = db.Column(db.Integer, default=0)
    error = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=utcnow)
    sent_at = db.Column(db.DateTime)

    user = db.relationship("User")
    task = db.relationship("Task")


class InboundReply(db.Model):
    """Every email reply AddFlo read from its mailbox, and what it did with it (shown on Manage -> Email)."""

    id = db.Column(db.Integer, primary_key=True)
    gmail_id = db.Column(db.String(64), index=True)
    from_email = db.Column(db.String(255), default="")
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"))
    stage = db.Column(db.String(120), default="")
    result = db.Column(db.String(300), default="")
    added = db.Column(db.Boolean, default=False)
    snippet = db.Column(db.String(300), default="")
    received_at = db.Column(db.DateTime, default=utcnow)

    task = db.relationship("Task")
