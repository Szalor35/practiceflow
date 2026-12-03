"""Builds the client-data import workbook (Excel) from the app's own catalogue, so the drop-downs always
match the services, jobs and departments configured in the app."""
from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
VAT_CHOICES = ["Not registered", "Monthly", "Two-monthly (Jan, Mar, May...)", "Two-monthly (Feb, Apr, Jun...)",
               "Six-monthly (Feb & Aug)", "Annually"]
ROLE_CHOICES = ["Trainee", "Manager", "Partner", "Admin"]
YES_NO = ["Yes", "No"]
WAGES_CHOICES = ["None", "Weekly", "Bi-weekly"]
WEEKDAY_CHOICES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
TIMING_CHOICES = ["In the due week", "Spread to the due date"]
ENTITY_CHOICES = ["Company", "Close Corporation", "Trust", "Sole proprietor", "Partnership", "Individual", "NPC",
                  "Body corporate / HOA"]

# (header, width, required, note)
STAFF_COLS = [
    ("Email", 34, True, "Their Google Workspace work email - this is how they sign in."),
    ("Name", 26, True, None),
    ("Role", 12, True, "Trainee, Manager, Partner or Admin."),
    ("Department", 22, False, "Their own department (optional)."),
    ("Planned on whiteboard", 12, False, "Yes for trainees who are planned on the whiteboard. Default: Yes for trainees, No for others."),
    ("Hours per week", 10, False, "Planning hours per week. Default 40."),
    ("Accounting timing", 20, False, "In the due week, or spread to the due date. Default: in the due week."),
    ("Lead weeks - due 15th", 11, False, "Weeks before the due week that accounting work for clients due on the 15th starts. Default 1."),
    ("Lead weeks - other due days", 11, False, "Same for clients due on the 25th / month end. Default 0."),
    ("Standing review hrs / week", 11, False, "Default 0."),
    ("Unbillable hrs / week", 11, False, "Default 1."),
]
CLIENT_COLS = [
    ("Client code", 12, True, "Unique code, e.g. C0258. Importing again with the same code updates the client."),
    ("Client name", 36, True, None),
    ("Entity type", 18, False, None),
    ("Registration no.", 16, False, None),
    ("Income tax no.", 14, False, None),
    ("VAT no.", 14, False, None),
    ("PAYE ref.", 14, False, None),
    ("Financial year-end month", 14, True, "Drives the annual engagements, provisional tax and ITR due dates."),
    ("CIPC anniversary month", 14, False, "Month the company was registered - drives the CIPC annual return. Leave empty if not a company."),
    ("Monthly deadline", 10, True, "The firm's monthly deadline for this client: 15 or 25."),
    ("VAT submissions", 26, False, "How often VAT201 is submitted. Two-monthly: choose the cycle."),
    ("Responsible partner (email)", 30, False, "Email of the client's partner (does the partner review)."),
    ("Contact person", 20, False, None),
    ("Contact email", 26, False, None),
    ("Payroll: monthly salaries", 12, False, "Yes if the client has monthly salaried staff (only needed with the Payroll service)."),
    ("Salary pay day", 10, False, "Day of the month salaries are paid, e.g. 25."),
    ("Payroll: wages", 12, False, "None, Weekly or Bi-weekly."),
    ("Wages pay day", 12, False, "Weekday wages are paid, e.g. Friday."),
    ("Bi-weekly: one pay date", 14, False, "Any one bi-weekly pay date (yyyy-mm-dd), so we know which weeks are pay weeks."),
    ("Active", 8, False, "Default Yes."),
    ("Notes", 30, False, None),
]
SERVICE_COLS = [
    ("Client code", 12, True, "Must match a code on the Clients tab (or a client already in AddFlo)."),
    ("Service", 26, True, "One row per service the client gets."),
    ("Job (optional)", 32, False, "Leave empty to apply the row to every job in the service. Fill in a job to set a different trainee / budget for just that job."),
    ("Trainee (email)", 30, False, "Who does the work. For Payroll, leave empty to use the client's accounting trainee."),
    ("Manager (email)", 30, False, "Who reviews. For Payroll, leave empty to use the client's accounting manager."),
    ("Budget hours", 10, False, "Budget hours per job: accounting per month, payroll per pay run, annual per engagement."),
]

HEAD_FILL = PatternFill("solid", start_color="12233D")
REQ_FILL = PatternFill("solid", start_color="1B64BE")
INPUT_FILL = PatternFill("solid", start_color="FFF8D6")
EXAMPLE_FONT = Font(name="Arial", size=10, italic=True, color="7A7A7A")
BASE_FONT = Font(name="Arial", size=10)
THIN = Side(style="thin", color="D5D9DF")


def _sheet(wb, title, cols, example, rows=500):
    ws = wb.create_sheet(title)
    ws.freeze_panes = "A2"
    for i, (head, width, req, note) in enumerate(cols, 1):
        c = ws.cell(row=1, column=i, value=head + (" *" if req else ""))
        c.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        c.fill = REQ_FILL if req else HEAD_FILL
        c.alignment = Alignment(wrap_text=True, vertical="center")
        c.border = Border(bottom=THIN)
        if note:
            c.comment = Comment(note, "AddFlo")
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[1].height = 42
    for i, v in enumerate(example, 1):
        c = ws.cell(row=2, column=i, value=v)
        c.font = EXAMPLE_FONT
    for r in range(3, rows + 2):
        for i in range(1, len(cols) + 1):
            c = ws.cell(row=r, column=i)
            c.fill = INPUT_FILL
            c.font = BASE_FONT
            c.border = Border(bottom=THIN, right=THIN)
    return ws


def _list_validation(ws, col_letter, list_range, rows=500, allow_blank=True):
    dv = DataValidation(type="list", formula1=list_range, allow_blank=allow_blank, showErrorMessage=True,
                        errorTitle="Choose from the list", error="Please pick a value from the drop-down list.")
    dv.add(f"{col_letter}2:{col_letter}{rows + 1}")
    ws.add_data_validation(dv)


def build_template(services, departments, app_name: str = "AddFlo") -> bytes:
    """services: list of (service name, [job names]); departments: list of names."""
    wb = Workbook()
    readme = wb.active
    readme.title = "Read me"
    lines = [
        (f"{app_name} – client data import", Font(name="Arial", size=14, bold=True)),
        ("", None),
        ("How to fill it in", Font(name="Arial", size=11, bold=True)),
        ("1. Staff tab – one row per person (trainees, managers, partners). Email is their Google work email.", None),
        ("2. Clients tab – one row per client. Client code must be unique; importing again with the same code updates that client.", None),
        ("3. Services tab – one row per service per client (Accounting, Payroll, Audit, Tax …) with the trainee, manager and budget hours.", None),
        ("   Leave 'Job' empty to apply the row to every job in the service; add an extra row with a Job to give one job a different trainee or budget.", None),
        (f"4. Upload the file in {app_name} → Manage → Import data. You see a preview with any problems per row before anything is saved.", None),
        ("", None),
        ("Which cells to fill in", Font(name="Arial", size=11, bold=True)),
        ("• Yellow cells are for you to fill in. Columns with a blue heading and * are required.", None),
        ("• Hover over a heading to see what it means. Use the drop-down lists where there is one.", None),
        ("• Row 2 on each tab is an EXAMPLE (grey italic). It is ignored on import – overwrite it or leave it.", None),
        ("", None),
        ("Good to know", Font(name="Arial", size=11, bold=True)),
        ("• A client can have one of Audit, Compilation, Independent review or Body corporate; Attorneys trust can be added next to it.", None),
        ("• Accounting and 'VAT submissions only' can't both be selected; neither can Payroll and 'EMP submissions only'.", None),
        ("• Payroll needs 'monthly salaries' and/or 'wages' on the Clients tab.", None),
        ("• Months can be typed as names (February) or numbers (2). Dates as yyyy-mm-dd.", None),
        (f"• Services already on a client in {app_name} are kept; the import adds or updates, it doesn't remove.", None),
    ]
    for i, (text, font) in enumerate(lines, 1):
        c = readme.cell(row=i, column=1, value=text)
        c.font = font or BASE_FONT
    readme.column_dimensions["A"].width = 130

    staff = _sheet(wb, "Staff", STAFF_COLS, ["EXAMPLE.trainee@yourfirm.co.za", "Example Trainee", "Trainee", "Accounting",
                                             "Yes", 40, "In the due week", 1, 0, 0, 1])
    clients = _sheet(wb, "Clients", CLIENT_COLS, [
        "EXAMPLE-1", "Example Trading (Pty) Ltd", "Company", "2015/123456/07", "9123456789", "4123456789", "7123456789",
        "February", "June", 25, "Two-monthly (Feb, Apr, Jun...)", "EXAMPLE.partner@yourfirm.co.za", "Jane Client",
        "jane@exampleclient.co.za", "Yes", 25, "Weekly", "Friday", None, "Yes", "Example – this row is ignored"])
    svc = _sheet(wb, "Services", SERVICE_COLS, ["EXAMPLE-1", "Accounting", None, "EXAMPLE.trainee@yourfirm.co.za",
                                                "EXAMPLE.manager@yourfirm.co.za", 6])

    # ---- Lists (drop-down values)
    lists = wb.create_sheet("Lists")
    columns = {
        "Services": [s for s, _ in services],
        "Jobs": sorted({j for _, jobs in services for j in jobs}),
        "Departments": departments, "Roles": ROLE_CHOICES, "YesNo": YES_NO, "Months": MONTHS,
        "VAT": VAT_CHOICES, "Wages": WAGES_CHOICES, "Weekdays": WEEKDAY_CHOICES, "Timing": TIMING_CHOICES,
        "Entity": ENTITY_CHOICES, "Deadline": [15, 25],
    }
    ref = {}
    for i, (name, values) in enumerate(columns.items(), 1):
        col = get_column_letter(i)
        lists.cell(row=1, column=i, value=name).font = Font(name="Arial", size=10, bold=True)
        for r, v in enumerate(values, 2):
            lists.cell(row=r, column=i, value=v).font = BASE_FONT
        lists.column_dimensions[col].width = max(14, max((len(str(v)) for v in values), default=10) + 2)
        ref[name] = f"Lists!${col}$2:${col}${max(2, len(values) + 1)}"
    # what each service includes, for reference
    start = len(columns) + 2
    lists.cell(row=1, column=start, value="Service").font = Font(name="Arial", size=10, bold=True)
    lists.cell(row=1, column=start + 1, value="Jobs it sets up").font = Font(name="Arial", size=10, bold=True)
    for r, (s, jobs) in enumerate(services, 2):
        lists.cell(row=r, column=start, value=s).font = BASE_FONT
        lists.cell(row=r, column=start + 1, value=", ".join(jobs)).font = BASE_FONT
    lists.column_dimensions[get_column_letter(start)].width = 26
    lists.column_dimensions[get_column_letter(start + 1)].width = 110

    # ---- drop-downs
    _list_validation(staff, "C", ref["Roles"]); _list_validation(staff, "D", ref["Departments"])
    _list_validation(staff, "E", ref["YesNo"]); _list_validation(staff, "G", ref["Timing"])
    _list_validation(clients, "C", ref["Entity"]); _list_validation(clients, "H", ref["Months"])
    _list_validation(clients, "I", ref["Months"]); _list_validation(clients, "J", ref["Deadline"])
    _list_validation(clients, "K", ref["VAT"]); _list_validation(clients, "O", ref["YesNo"])
    _list_validation(clients, "Q", ref["Wages"]); _list_validation(clients, "R", ref["Weekdays"])
    _list_validation(clients, "T", ref["YesNo"])
    _list_validation(svc, "B", ref["Services"]); _list_validation(svc, "C", ref["Jobs"])
    for ws, col in ((clients, "S"),):
        for r in range(2, 502):
            ws[f"{col}{r}"].number_format = "yyyy-mm-dd"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
