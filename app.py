"""AddFlo - monthly workflow tracker for accounting, payroll, annual financials and tax teams."""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import os
import secrets
from datetime import date, datetime, timedelta
from functools import wraps
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import click
from authlib.integrations.flask_client import OAuth
from dotenv import load_dotenv
from flask import (
    jsonify,
    Flask,
    Response,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import or_
from werkzeug.middleware.proxy_fix import ProxyFix

from models import (
    period_long,
    with_job_details,
    ENTITY_SHORT,
    ENTITY_TYPES,
    normalize_entity_type,
    DONE_STATUSES,
    FREQUENCIES,
    OPEN_STATUSES,
    PRIORITIES,
    ROLES,
    ROLE_LABELS,
    STATUS_LABELS,
    STATUSES,
    BOARD_TYPES,
    DEADLINE_DAYS,
    SERVICE_FREQUENCIES,
    VAT_CATEGORIES,
    VAT_FREQUENCY,
    WB_WORK_OPTIONS,
    WEEKDAYS,
    WAGES_FREQUENCIES,
    payroll_summary,
    VAT_SHORT,
    vat_category_from_form,
    ReminderLog,
    Setting,
    Attachment,
    Service,
    ClientSubscription,
    Client,
    ClientService,
    Division,
    GenerationLog,
    Task,
    TaskTemplate,
    TaskUpdate,
    User,
    db,
    parse_period,
    period_label,
    period_str,
    add_months,
    status_for_stage,
    utcnow,
)
from services import (
    upcoming_jobs,
    close_jobs_for_service,
    close_jobs_of_removed_services,
    reopen_jobs_for_service,
    involved_tasks,
    my_plate,
    available_periods,
    can_edit_task,
    can_manage_task,
    dashboard_data,
    ensure_period_generated,
    generate_tasks_for_period,
    StageError,
    available_actions,
    pipeline_columns,
    pipeline_summary,
    refresh_client_due_dates,
    refresh_client_vat,
    can_view_task,
    scope_tasks,
    VIEW_SCOPES,
    valid_scope,
    headed_division_ids,
    view_scope,
    visible_client_ids,
    permitted_client_ids,
    visible_division_ids,
    send_deadline_reminders,
    pending_reminders,
    stage_action,
    move_to_stage,
    status_change_error,
    workload_summary,
    annual_templates,
    planning_items,
    plan_engagement,
    wb_reallocate,
    wb_save,
    wb_trainee_week,
    wb_trainees,
)

from storage import UploadError, extension as storage_ext, load as storage_load, save as storage_save

load_dotenv()


def _csv_env(name):
    return [x.strip().lower() for x in os.environ.get(name, "").split(",") if x.strip()]


def _ensure_services():
    """Databases created before services existed get the catalogue, the new standalone jobs and
    subscriptions derived from what each client already receives."""
    from models import Service
    from seed import backfill_subscriptions, seed_defaults

    if TaskTemplate.query.count() == 0:
        return  # empty database: `flask seed` sets everything up
    first_time = Service.query.count() == 0
    from seed import TEMPLATES
    have = {n for (n,) in db.session.query(TaskTemplate.name)}
    if first_time or any(t[0] not in have for t in TEMPLATES):
        seed_defaults()  # adds any missing default jobs and links them to the services catalogue
    if first_time:
        backfill_subscriptions()
    from seed import upgrade_payroll
    upgrade_payroll()
    from seed import retire_generic_afs
    retire_generic_afs()
    from seed import upgrade_stage_templates
    upgrade_stage_templates()


def _migrate_task_unique_key():
    """Pay runs need several jobs per client per month: the unique key on task changes from
    (service_id, period) to (service_id, period, run_key)."""
    from sqlalchemy import inspect, text

    old = [uc for uc in inspect(db.engine).get_unique_constraints("task")
           if uc["column_names"] == ["service_id", "period"]]
    if not old:
        return
    if db.engine.dialect.name == "sqlite":
        # SQLite can't drop a constraint: rebuild the table, keeping every row.
        with db.engine.connect() as conn:
            conn.execute(text("PRAGMA foreign_keys=OFF"))
            conn.execute(text("PRAGMA legacy_alter_table=ON"))
            idx = [r[0] for r in conn.execute(text(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='task' AND name NOT LIKE 'sqlite_%'"))]
            for name in idx:
                conn.execute(text(f'DROP INDEX "{name}"'))
            conn.execute(text("ALTER TABLE task RENAME TO task_old"))
            Task.__table__.create(conn)
            cols = [c.name for c in Task.__table__.columns]
            have = {r[1] for r in conn.execute(text("PRAGMA table_info(task_old)"))}
            keep = ", ".join(c for c in cols if c in have)
            conn.execute(text(f"INSERT INTO task ({keep}) SELECT {keep} FROM task_old"))
            conn.execute(text("DROP TABLE task_old"))
            conn.execute(text("PRAGMA legacy_alter_table=OFF"))
            conn.execute(text("PRAGMA foreign_keys=ON"))
            conn.commit()
    else:
        with db.engine.begin() as conn:
            conn.execute(text(f'ALTER TABLE task DROP CONSTRAINT "{old[0]["name"]}"'))
            conn.execute(text("ALTER TABLE task ADD CONSTRAINT uq_service_period_run UNIQUE (service_id, period, run_key)"))


def _normalize_entity_types():
    """Tidy entity types typed differently ('cc', 'Pty Ltd', 'NPO') so the Clients filter groups them."""
    changed = False
    for (value,) in db.session.query(Client.entity_type).distinct().all():
        fixed = normalize_entity_type(value)
        if value and fixed != value:
            Client.query.filter(Client.entity_type == value).update({"entity_type": fixed}, synchronize_session=False)
            changed = True
    if changed:
        db.session.commit()


def _migrate(app):
    """Add columns introduced after the first release to an existing database."""
    from sqlalchemy import inspect, text

    new_columns = [
        ("task_template", "show_on_board", "BOOLEAN DEFAULT TRUE"),
        ("task_template", "stages", "TEXT DEFAULT ''"),
        ("task", "stage", "VARCHAR(120)"),
        ("task_update", "new_stage", "VARCHAR(120)"),
        ("division", "board_type", "VARCHAR(20) DEFAULT 'monthly'"),
        ("client", "anniversary_month", "INTEGER"),
        ("client", "vat_category", "VARCHAR(1) DEFAULT ''"),
        ("client", "deadline_day", "INTEGER"),
        ("task_template", "use_client_deadline", "BOOLEAN DEFAULT FALSE"),
        ("client_service", "frequency", "VARCHAR(20) DEFAULT 'monthly'"),
        ("task", "returned", "BOOLEAN DEFAULT FALSE"),
        ("task", "vat_due", "BOOLEAN DEFAULT FALSE"),
        ("task", "vat_due_date", "DATE"),
        ("task", "partner_id", "INTEGER"),
        ("task_update", "stage", "VARCHAR(120)"),
        ("task", "run_key", "VARCHAR(30) NOT NULL DEFAULT ''"),
        ("task", "pay_date", "DATE"),
        ("task", "planned_month", "VARCHAR(7)"),
        ("task", "budget_hours", "FLOAT"),
        ("client_service", "budget_hours", "FLOAT"),
        ("user", "wb_planned", "BOOLEAN"),
        ("user", "wb_hours_week", "FLOAT DEFAULT 40"),
        ("user", "wb_timing", "VARCHAR(10) DEFAULT 'due'"),
        ("user", "wb_lead_15", "INTEGER DEFAULT 1"),
        ("user", "wb_lead_other", "INTEGER DEFAULT 0"),
        ("user", "wb_review_hours", "FLOAT DEFAULT 0"),
        ("user", "wb_unbillable_hours", "FLOAT DEFAULT 1"),
        ("user", "gtasks_refresh_token", "TEXT"),
        ("user", "gtasks_list_id", "VARCHAR(200)"),
        ("user", "gtasks_connected_at", "TIMESTAMP"),
        ("email_outbox", "stage", "VARCHAR(120) DEFAULT ''"),
        ("client", "pay_salaries", "BOOLEAN DEFAULT FALSE"),
        ("client", "salary_pay_day", "INTEGER"),
        ("client", "wages_frequency", "VARCHAR(10) DEFAULT ''"),
        ("client", "wages_weekday", "INTEGER"),
        ("client", "wages_anchor", "DATE"),
    ]
    insp = inspect(db.engine)
    existing = {t: {c["name"] for c in insp.get_columns(t)} for t in {n[0] for n in new_columns}}
    for table, col, ddl in new_columns:
        if col in existing[table]:
            continue
        with db.engine.begin() as conn:
            conn.execute(text(f'ALTER TABLE "{table}" ADD COLUMN {col} {ddl}'))
        app.logger.info("Migrated: added %s.%s", table, col)
        if (table, col) == ("task_template", "show_on_board"):
            for t in TaskTemplate.query.all():
                t.show_on_board = TaskTemplate.default_show_on_board(t.frequency, t.months)
            db.session.commit()
    _migrate_task_unique_key()
    # Monthly work is always done every month (only VAT varies), so no per-client frequency any more.
    with db.engine.begin() as conn:
        conn.execute(text("UPDATE client_service SET frequency = 'monthly' "
                          "WHERE frequency IS NULL OR frequency <> 'monthly'"))


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)

    db_url = os.environ.get("DATABASE_URL") or f"sqlite:///{os.path.join(app.instance_path, 'practiceflow.db')}"
    # PostgreSQL: always use the psycopg2 driver that the Docker image installs
    for prefix in ("postgres://", "postgresql://"):
        if db_url.startswith(prefix):
            db_url = "postgresql+psycopg2://" + db_url[len(prefix):]

    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        SQLALCHEMY_DATABASE_URI=db_url,
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
        MAX_CONTENT_LENGTH=40 * 1024 * 1024,  # whole request; each file is limited to 10 MB
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "1" if not os.environ.get("DEV_LOGIN") == "1" else "0") == "1",
        # Stay signed in for SESSION_DAYS (default 30) since the last visit - each visit renews it.
        # Deactivated users are still signed out on their next request.
        PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * max(1, int(os.environ.get("SESSION_DAYS", "30") or 30)),
        SESSION_REFRESH_EACH_REQUEST=True,
        GOOGLE_CLIENT_ID=os.environ.get("GOOGLE_CLIENT_ID", ""),
        GOOGLE_CLIENT_SECRET=os.environ.get("GOOGLE_CLIENT_SECRET", ""),
        ALLOWED_DOMAINS=_csv_env("ALLOWED_DOMAINS"),
        ADMIN_EMAILS=_csv_env("ADMIN_EMAILS"),
        DEV_LOGIN=os.environ.get("DEV_LOGIN") == "1",
        FIRM_NAME=os.environ.get("FIRM_NAME", ""),  # optional override; normally set under Manage -> Branding
        TIMEZONE=os.environ.get("TIMEZONE", "Africa/Johannesburg"),
    )
    if test_config:
        app.config.update(test_config)

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    db.init_app(app)

    oauth = OAuth(app)
    oauth.register(
        name="google",
        client_id=app.config["GOOGLE_CLIENT_ID"],
        client_secret=app.config["GOOGLE_CLIENT_SECRET"],
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )

    with app.app_context():
        db.create_all()
        _migrate(app)
        _ensure_services()
        _normalize_entity_types()
        close_jobs_of_removed_services()
        # A brand-new (production) database sets itself up with the default workflows, jobs and services.
        if not Division.query.first() and os.environ.get("AUTO_SEED", "1") == "1":
            from seed import seed_defaults
            seed_defaults()
        # Gunicorn starts the app once (--preload) and then forks worker processes. Connections opened during
        # start-up must not be shared with the workers - two processes on one connection garble each other's
        # replies ("lost synchronization with server"). Close them here, and give each worker a fresh pool.
        db.session.remove()
        engine = db.engine
        engine.dispose()
        if hasattr(os, "register_at_fork"):
            os.register_at_fork(after_in_child=lambda: engine.dispose(close=False))

    # ------------------------------------------------------------------ helpers
    def today() -> date:
        return datetime.now(ZoneInfo(app.config["TIMEZONE"])).date()

    def current_period() -> str:
        return period_str(today())

    def login_required(view):
        @wraps(view)
        def wrapped(*a, **kw):
            if g.user is None:
                return redirect(url_for("login", next=request.full_path))
            return view(*a, **kw)

        return wrapped

    def manager_required(view):
        @wraps(view)
        @login_required
        def wrapped(*a, **kw):
            if not g.user.is_manager:
                abort(403)
            return view(*a, **kw)

        return wrapped

    def admin_required(view):
        @wraps(view)
        @login_required
        def wrapped(*a, **kw):
            if not g.user.is_admin:
                abort(403)
            return view(*a, **kw)

        return wrapped

    def safe_next(target: str | None) -> str:
        if target and urlparse(target).netloc == "" and target.startswith("/") and not target.startswith("//"):
            return target
        return url_for("dashboard")

    def int_or_none(v):
        try:
            return int(v) if v not in (None, "") else None
        except ValueError:
            return None

    def parse_date(v):
        try:
            return date.fromisoformat(v) if v else None
        except ValueError:
            return None

    def valid_period(p):
        try:
            y, m = parse_period(p)
            return 2000 <= y <= 2100 and 1 <= m <= 12
        except (ValueError, AttributeError):
            return False

    def sign_in(user: User):
        session.clear()
        session.permanent = True
        session["uid"] = user.id
        user.last_login = utcnow()
        db.session.commit()

    def invited_outsiders_exist() -> bool:
        domains = app.config["ALLOWED_DOMAINS"]
        try:
            return any(u.email.rsplit("@", 1)[-1] not in domains
                       for u in User.query.filter_by(active=True).with_entities(User.email))
        except Exception:  # noqa: BLE001
            return False

    def find_or_create_user(email: str, name: str, picture: str | None):
        email = email.lower()
        user = User.query.filter_by(email=email).first()
        if user is None:
            first_user = User.query.count() == 0
            role = "admin" if (email in app.config["ADMIN_EMAILS"] or first_user) else "staff"
            user = User(email=email, name=name or "", picture=picture, role=role)
            db.session.add(user)
        else:
            if name:
                user.name = name
            if picture:
                user.picture = picture
            if email in app.config["ADMIN_EMAILS"]:
                user.role = "admin"
        db.session.commit()
        return user

    # ------------------------------------------------------------------ request hooks
    @app.before_request
    def canonical_host():
        """Cloud Run answers on two addresses; Google sign-in only accepts the registered one.
        Send visitors on any other address to APP_URL (the official address) so sign-in always matches."""
        app_url = os.environ.get("APP_URL", "").rstrip("/")
        if not app_url or request.path.startswith("/cron/") or request.method != "GET":
            return None
        want = urlparse(app_url).netloc
        if want and request.host != want:
            qs = ("?" + request.query_string.decode()) if request.query_string else ""
            return redirect(app_url + request.path + qs, code=301)
        return None

    @app.before_request
    def load_user_and_csrf():
        g.user = None
        uid = session.get("uid")
        if uid:
            u = db.session.get(User, uid)
            if u and u.active:
                g.user = u
                u.view_scope = session.get("view_scope") if valid_scope(session.get("view_scope")) else None
            else:
                session.clear()
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        if request.method == "POST" and request.path != "/cron/reminders":
            token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
            if not token or not secrets.compare_digest(token, session["csrf"]):
                abort(400, "Invalid or missing form token - please reload the page and try again.")

    _asset_versions: dict = {}

    def asset_url(filename: str) -> str:
        """Static file URL with a content hash, so browsers can keep it for a year and still get every update."""
        path = os.path.join(app.static_folder, filename)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return url_for("static", filename=filename)
        cached = _asset_versions.get(filename)
        if not cached or cached[0] != mtime:
            with open(path, "rb") as fh:
                cached = (mtime, hashlib.sha256(fh.read()).hexdigest()[:12])
            _asset_versions[filename] = cached
        return url_for("static", filename=filename, v=cached[1])

    app.jinja_env.globals["asset_url"] = asset_url

    @app.after_request
    def security_headers(resp):
        if request.path.startswith("/static/") and request.args.get("v") and resp.status_code == 200:
            # Versioned URL: the content never changes, so no re-checking on every page.
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        # Compress pages (HTML/CSV/JSON): a big whiteboard goes from ~2 MB to ~150 KB over the wire
        if (resp.status_code == 200 and not resp.direct_passthrough and "gzip" in request.headers.get("Accept-Encoding", "")
                and "Content-Encoding" not in resp.headers
                and (resp.mimetype or "").split("/")[0] in ("text", "application")
                and (resp.mimetype.startswith("text/") or resp.mimetype in ("application/json", "application/javascript"))):
            data = resp.get_data()
            if len(data) > 1400:
                resp.set_data(gzip.compress(data, compresslevel=5))
                resp.headers["Content-Encoding"] = "gzip"
                resp.headers["Content-Length"] = str(len(resp.get_data()))
                resp.vary.add("Accept-Encoding")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    def mention_people():
        """Everyone who can be @mentioned (active staff), for the comment boxes."""
        return [{"name": u.display_name, "handle": u.email.split("@", 1)[0].lower(), "role": u.role_label}
                for u in User.query.filter_by(active=True).order_by(User.name).all()]

    @app.route("/people/mentions.json")
    @login_required
    def mention_people_json():
        return jsonify(mention_people())

    @app.context_processor
    def inject():
        return {
            "csrf_token": session.get("csrf", ""),
            "firm_name": brand()["name"],
            "brand": brand(),
            "STATUSES": STATUSES,
            "STATUS_LABELS": STATUS_LABELS,
            "OPEN_STATUSES": OPEN_STATUSES,
            "PRIORITIES": PRIORITIES,
            "period_label": period_label,
            "period_long": period_long,
            "today": today(),
            "can_edit_task": (lambda t: g.user is not None and can_edit_task(g.user, t)),
            "can_manage_task": (lambda t: g.user is not None and can_manage_task(g.user, t)),
            "VAT_CATEGORIES": VAT_CATEGORIES,
            "ENTITY_TYPES": ENTITY_TYPES,
            "VAT_FREQUENCY": VAT_FREQUENCY,
            "WEEKDAYS": WEEKDAYS,
            "WAGES_FREQUENCIES": WAGES_FREQUENCIES,
            "payroll_summary": payroll_summary,
            "VAT_SHORT": VAT_SHORT,
            "DEADLINE_DAYS": DEADLINE_DAYS,
            "SERVICE_FREQUENCIES": SERVICE_FREQUENCIES,
            "ROLE_LABELS": ROLE_LABELS,
            "nav_workflows": nav_workflows(),
            "view_choices": view_choices(),
        }

    def brand():
        """Branding for this request (name, colours, logo), cached on g."""
        if "brand" not in g:
            from models import get_brand
            b = get_brand()
            if app.config["FIRM_NAME"] and not Setting.query.get("brand_name"):
                b["name"] = app.config["FIRM_NAME"]
            g.brand = b
        return g.brand

    def nav_workflows():
        """Workflow menu. Trainees only see the workflows where work is allocated to them."""
        if not g.get("user"):
            return []
        divs = Division.query.filter_by(active=True).order_by(Division.sort_order, Division.name).all()
        allowed = visible_division_ids(g.user)
        return divs if allowed is None else [d for d in divs if d.id in allowed]

    def view_choices():
        """Options for the 'Showing' switch (managers, partners, admins)."""
        u = g.get("user")
        if not u or u.is_trainee:
            return []
        out = [("mine", "My clients")]
        own = headed_division_ids(u)
        divs = Division.query.filter_by(active=True).order_by(Division.sort_order, Division.name).all()
        divs.sort(key=lambda d: (d.id not in own, d.sort_order, d.name))  # own / headed department first
        out += [(f"dept:{d.id}", f"{d.name} department") for d in divs]
        out.append(("all", "Whole firm"))
        return out

    @app.route("/view", methods=["POST"])
    @login_required
    def set_view():
        v = request.form.get("view")
        if valid_scope(v) and not g.user.is_trainee:
            session["view_scope"] = v
        return redirect(safe_next(request.form.get("next")))

    def visible_clients_query():
        q = Client.query.filter_by(active=True)
        ids = visible_client_ids(g.user)
        return q if ids is None else q.filter(Client.id.in_(ids or {-1}))

    @app.template_filter("dt")
    def fmt_dt(v):
        if not v:
            return ""
        local = v.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(app.config["TIMEZONE"]))
        return local.strftime("%d %b %Y %H:%M")

    @app.template_filter("d")
    def fmt_d(v):
        return v.strftime("%d %b %Y") if v else ""

    @app.template_filter("dshort")
    def fmt_dshort(v):
        # one date format everywhere (en-ZA): 25 Dec 2026
        return v.strftime("%d %b %Y") if v else ""

    @app.template_filter("mentions")
    def fmt_mentions(v):
        from markupsafe import Markup
        import notify
        return Markup(notify.render_mentions(v or ""))

    @app.template_filter("zar")
    def fmt_zar(v):
        """Rand amounts, one format everywhere: R 13 000,00"""
        if v is None or v == "":
            return ""
        txt = f"{float(v):,.2f}".replace(",", " ").replace(".", ",")
        return "R " + txt

    # ------------------------------------------------------------------ auth
    @app.route("/login")
    def login():
        if g.user:
            return redirect(url_for("dashboard"))
        session["next"] = safe_next(request.args.get("next"))
        configured = bool(app.config["GOOGLE_CLIENT_ID"] and app.config["GOOGLE_CLIENT_SECRET"])
        dev_users = User.query.filter_by(active=True).order_by(User.name).all() if app.config["DEV_LOGIN"] else []
        return render_template("login.html", configured=configured, dev_login=app.config["DEV_LOGIN"], dev_users=dev_users)

    @app.route("/auth/google")
    def auth_google():
        session.pop("oauth_purpose", None)
        redirect_uri = url_for("auth_callback", _external=True)
        kwargs = {"prompt": "select_account"}
        # Only hint the company domain when no outside people have been invited (they use other domains)
        if len(app.config["ALLOWED_DOMAINS"]) == 1 and not invited_outsiders_exist():
            kwargs["hd"] = app.config["ALLOWED_DOMAINS"][0]
        return oauth.google.authorize_redirect(redirect_uri, **kwargs)

    def oauth_error_message(exc) -> str:
        """Plain-language reason for a failed Google sign-in (no secrets are shown)."""
        code = (getattr(exc, "error", "") or "").lower()
        text = f"{code} {exc}".lower()
        if "mismatching_state" in text or "state" in code:
            return ("Google sign-in failed: the sign-in session was lost (mismatching_state). Close other AddFlo tabs, "
                    "allow cookies for this site and try again.")
        if "invalid_client" in text or "unauthorized_client" in text:
            return ("Google sign-in failed: Google rejected the app's client ID or secret (invalid_client). An admin "
                    "needs to re-enter the OAuth client secret in the setup script.")
        if "redirect_uri_mismatch" in text:
            return ("Google sign-in failed: the redirect URI isn't registered on the OAuth client "
                    "(redirect_uri_mismatch). Add this site's /auth/callback address in Google Cloud Console.")
        if "invalid_grant" in text:
            return "Google sign-in failed: the sign-in code expired (invalid_grant). Please try again."
        if "access_denied" in text:
            return "Google sign-in was cancelled."
        return f"Google sign-in failed ({code or type(exc).__name__}). Please try again; if it keeps failing, tell an admin."

    @app.route("/auth/callback")
    def auth_callback():
        nxt = session.get("next")
        if session.get("oauth_purpose") == "gtasks" and g.user:
            return gtasks_callback()
        if session.get("oauth_purpose") == "mailbox" and g.user and g.user.is_admin:
            return mailbox_callback()
        try:
            token = oauth.google.authorize_access_token()
        except Exception as exc:  # noqa: BLE001 - surface any OAuth failure to the user
            app.logger.warning("Google sign-in failed: %s: %s", type(exc).__name__, exc)
            flash(oauth_error_message(exc), "error")
            return redirect(url_for("login"))
        info = token.get("userinfo") or {}
        email = (info.get("email") or "").lower()
        if not email or not info.get("email_verified"):
            flash("Your Google account email is not verified.", "error")
            return redirect(url_for("login"))
        domains = app.config["ALLOWED_DOMAINS"]
        domain = email.rsplit("@", 1)[-1]
        hd = (info.get("hd") or "").lower()
        if not domains:
            flash("Sign-in is disabled: ALLOWED_DOMAINS is not configured on the server.", "error")
            return redirect(url_for("login"))
        company = domain in domains and hd in domains
        # People outside the company domain may sign in only if an admin invited that exact address
        invited = User.query.filter_by(email=email, active=True).first() if not company else None
        if not company and not invited:
            flash("Please sign in with your company Google Workspace account. No access? Contact "
                  + (brand().get("contact") or "your AddFlo administrator") + ".", "error")
            return redirect(url_for("login"))
        user = find_or_create_user(email, info.get("name", ""), info.get("picture"))
        if not user.active:
            flash("Your account has been deactivated. Please contact an administrator.", "error")
            return redirect(url_for("login"))
        sign_in(user)
        return redirect(safe_next(nxt))

    # ---- Google Tasks (partners connect their own task list in Gmail)
    @app.route("/integrations/google-tasks/connect", methods=["POST"])
    @login_required
    def gtasks_connect():
        import gtasks
        session["oauth_purpose"] = "gtasks"
        return oauth.google.authorize_redirect(
            url_for("auth_callback", _external=True), scope=f"openid email {gtasks.TASKS_SCOPE}",
            access_type="offline", prompt="consent", include_granted_scopes="true", login_hint=g.user.email)

    def gtasks_callback():
        import gtasks
        session.pop("oauth_purpose", None)
        try:
            token = oauth.google.authorize_access_token()
        except Exception as exc:  # noqa: BLE001
            app.logger.warning("Google Tasks connect failed: %s", exc)
            flash("Connecting Google Tasks didn't work: " + oauth_error_message(exc), "error")
            return redirect(url_for("dashboard"))
        email = ((token.get("userinfo") or {}).get("email") or "").lower()
        if email != g.user.email:
            flash(f"Please connect your own Google account ({g.user.email}).", "error")
            return redirect(url_for("dashboard"))
        if gtasks.TASKS_SCOPE not in (token.get("scope") or "") or not token.get("refresh_token"):
            flash("Google didn't give AddFlo access to your tasks – please try again and tick “See, edit, create and "
                  "delete your Google Tasks”.", "error")
            return redirect(url_for("dashboard"))
        g.user.gtasks_refresh_token = gtasks.encrypt(token["refresh_token"])
        g.user.gtasks_list_id, g.user.gtasks_connected_at = None, utcnow()
        db.session.commit()
        sent = gtasks.push_pending(os.environ.get("APP_URL", request.host_url))
        flash("Google Tasks connected. Invoice reminders now appear in Gmail's task list “AddFlo – to invoice”."
              + (f" {sent['sent']} waiting reminder(s) were added." if sent["sent"] else ""), "success")
        return redirect(url_for("dashboard"))

    @app.route("/integrations/google-tasks/disconnect", methods=["POST"])
    @login_required
    def gtasks_disconnect():
        import gtasks
        refresh = gtasks.decrypt(g.user.gtasks_refresh_token or "")
        if refresh:
            try:
                import requests as _rq
                _rq.post("https://oauth2.googleapis.com/revoke", params={"token": refresh}, timeout=10)
            except Exception:  # noqa: BLE001 - disconnect locally regardless
                pass
        g.user.gtasks_refresh_token = g.user.gtasks_list_id = g.user.gtasks_connected_at = None
        db.session.commit()
        flash("Google Tasks disconnected.", "success")
        return redirect(url_for("dashboard"))

    @app.route("/invoices/<int:rem_id>/done", methods=["POST"])
    @login_required
    def invoice_done(rem_id):
        import gtasks
        from models import InvoiceReminder
        rem = db.session.get(InvoiceReminder, rem_id) or abort(404)
        if g.user.id != rem.partner_id and not g.user.is_admin:
            abort(403)
        gtasks.mark_done(rem, g.user, "marked invoiced in AddFlo")
        db.session.commit()
        flash(f"{rem.task.client.name if rem.task.client else rem.task.title}: marked as invoiced.", "success")
        return redirect(url_for("dashboard"))

    @app.route("/auth/dev", methods=["POST"])
    def auth_dev():
        if not app.config["DEV_LOGIN"]:
            abort(404)
        email = (request.form.get("email") or "").strip().lower()
        if "@" not in email:
            flash("Enter an email address.", "error")
            return redirect(url_for("login"))
        user = find_or_create_user(email, request.form.get("name", "").strip(), None)
        if not user.active:
            flash("Account deactivated.", "error")
            return redirect(url_for("login"))
        nxt = session.get("next")
        sign_in(user)
        return redirect(safe_next(nxt))

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        flash("You have been signed out.", "info")
        return redirect(url_for("login"))

    # ------------------------------------------------------------------ dashboard
    @app.route("/")
    @login_required
    def dashboard():
        ensure_period_generated(current_period())
        period = request.args.get("period") or current_period()
        if not valid_period(period):
            period = current_period()
        division_id = int_or_none(request.args.get("division"))
        data = dashboard_data(period, today(), division_id, g.user)
        plate, _ = my_plate(g.user)
        my_tasks = [t for t in plate if t.next_actor == "Trainee"][:8]
        to_review = [t for t in plate if t.next_actor in ("Manager", "Partner")]
        return render_template(
            "dashboard.html",
            period=period,
            periods=available_periods(today()),
            divisions=nav_workflows(),
            division_id=division_id,
            my_tasks=my_tasks,
            to_review=to_review,
            pipelines=pipeline_summary(today(), g.user),
            my_week=wb_trainee_week(g.user, wb_this_week()) if g.user.on_whiteboard else None,
            to_invoice=to_invoice_list(),
            **data,
        )

    # ------------------------------------------------------------------ tasks
    def filtered_tasks():
        a = request.args
        if a.get("assignee") == "me":
            # My work: everything I'm involved in (narrowed to what's on my plate in the view), whatever 'Showing' is
            my_clients = db.session.query(Client.id).filter(Client.partner_id == g.user.id)
            q = Task.query.outerjoin(Client).filter(or_(
                Task.assignee_id == g.user.id, Task.reviewer_id == g.user.id, Task.partner_id == g.user.id,
                Task.client_id.in_(my_clients)))
        else:
            q = scope_tasks(Task.query.outerjoin(Client), g.user)
        period = a.get("period", "")
        if period == "" and not any(a.get(k) for k in ("overdue", "q", "client")):
            period = current_period()
        if period and period != "all" and valid_period(period):
            q = q.filter(Task.period == period)
        if a.get("division"):
            q = q.filter(Task.division_id == int_or_none(a["division"]))
        if a.get("status") == "open":
            q = q.filter(Task.status.in_(OPEN_STATUSES))
        elif a.get("status") == "done":
            q = q.filter(Task.status.in_(DONE_STATUSES))
        elif a.get("status") in STATUS_LABELS:
            q = q.filter(Task.status == a["status"])
        if a.get("assignee") == "none":
            q = q.filter(Task.assignee_id.is_(None))
        elif a.get("assignee") and a["assignee"] != "me":
            q = q.filter(Task.assignee_id == int_or_none(a["assignee"]))
        if a.get("client"):
            q = q.filter(Task.client_id == int_or_none(a["client"]))
        if a.get("overdue"):
            q = q.filter(Task.status.in_(OPEN_STATUSES), Task.due_date < today())
        if a.get("q"):
            like = f"%{a['q'].strip()}%"
            q = q.filter(or_(Task.title.ilike(like), Client.name.ilike(like), Client.code.ilike(like)))
        sort = a.get("sort", "due")
        order = {
            "due": [Task.due_date.is_(None), Task.due_date, Client.name],
            "client": [Client.name, Task.due_date],
            "status": [Task.status, Task.due_date],
            "updated": [Task.updated_at.desc()],
        }.get(sort, [Task.due_date])
        return with_job_details(q).order_by(*order), period

    @app.route("/tasks")
    @login_required
    def tasks():
        ensure_period_generated(current_period())
        q, period = filtered_tasks()
        plate = request.args.get("assignee") == "me" and request.args.get("status") != "done"
        if plate:
            # My work: only jobs where I take the next step. Jobs with the client stay on the workflow boards.
            items = my_plate(g.user, q.filter(Task.status.in_(OPEN_STATUSES)).all())[0]
        else:
            items = q.limit(1000).all()
        # group by client or by due date (toggle), 50 rows a page
        group = request.args.get("group") if request.args.get("group") in ("client", "due") else "due"
        t0 = today()
        cname = lambda t: (t.client.name if t.client else "~Internal").lower()
        if group == "client":
            items = sorted(items, key=lambda t: (cname(t), t.due_date is None, t.due_date or date.max))
        elif request.args.get("sort", "due") == "due":
            items = sorted(items, key=lambda t: (t.due_date is None, t.due_date or date.max, cname(t)))

        def due_bucket(t):
            if not t.due_date:
                return "No due date"
            if t.is_overdue(t0):
                return "Overdue"
            if t.due_date <= t0 + timedelta(days=7):
                return "Due in the next 7 days"
            if t.due_date <= t0 + timedelta(days=31):
                return "Due in the next month"
            return "Later"
        per_page = 50
        total = len(items)
        pages = max(1, -(-total // per_page))
        page = min(max(1, int_or_none(request.args.get("page")) or 1), pages)
        shown = items[(page - 1) * per_page: page * per_page]
        groups = []
        for t in shown:
            key = (t.client.name if t.client else "Internal") if group == "client" else due_bucket(t)
            if not groups or groups[-1][0] != key:
                groups.append((key, []))
            groups[-1][1].append(t)
        return render_template(
            "tasks.html",
            tasks=shown,
            groups=groups,
            group=group,
            total=total,
            page=page,
            pages=pages,
            per_page=per_page,
            plate=plate,
            period=period,
            periods=available_periods(today()),
            divisions=nav_workflows(),
            users=[g.user] if g.user.is_trainee else User.query.filter_by(active=True).order_by(User.name).all(),
            clients=visible_clients_query().order_by(Client.name).all(),
            args=request.args,
        )

    @app.route("/tasks/export.csv")
    @login_required
    def tasks_export():
        q, _ = filtered_tasks()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["ID", "Period", "Client", "Client code", "Task", "Division", "Assignee", "Reviewer",
                    "Status", "Priority", "Due date", "Overdue", "Completed at", "Completed by"])
        t0 = today()
        rows = q.all()
        if request.args.get("assignee") == "me" and request.args.get("status") != "done":
            rows = my_plate(g.user, [t for t in rows if t.status in OPEN_STATUSES])[0]
        for t in rows:
            w.writerow([
                t.id, t.period, t.client.name if t.client else "", t.client.code if t.client else "",
                t.title, t.division.name, t.assignee.display_name if t.assignee else "",
                t.reviewer.display_name if t.reviewer else "", t.status_label, t.priority,
                t.due_date.isoformat() if t.due_date else "", "yes" if t.is_overdue(t0) else "",
                fmt_dt(t.completed_at), t.completed_by.display_name if t.completed_by else "",
            ])
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=tasks-{today().isoformat()}.csv"})

    @app.route("/tasks/new", methods=["GET", "POST"])
    @login_required
    def task_new():
        if request.method == "POST":
            f = request.form
            period = f.get("period") or current_period()
            division_id = int_or_none(f.get("division_id"))
            if not f.get("title", "").strip() or not division_id or not valid_period(period):
                flash("Title, division and a valid period are required.", "error")
                return redirect(url_for("task_new"))
            if not g.user.is_manager and g.user.division_id and division_id != g.user.division_id:
                abort(403)
            client_id = int_or_none(f.get("client_id"))
            allowed = permitted_client_ids(g.user)
            if allowed is not None and client_id and client_id not in allowed:
                abort(403)
            t = Task(
                title=f["title"].strip(),
                period=period,
                client_id=int_or_none(f.get("client_id")),
                division_id=division_id,
                assignee_id=g.user.id if g.user.is_trainee else (int_or_none(f.get("assignee_id")) or g.user.id),
                reviewer_id=int_or_none(f.get("reviewer_id")),
                due_date=parse_date(f.get("due_date")),
                priority=f.get("priority") if f.get("priority") in dict(PRIORITIES) else "normal",
                notes=f.get("notes", ""),
            )
            t.checklist = [{"item": l.strip(), "done": False} for l in f.get("checklist", "").splitlines() if l.strip()]
            db.session.add(t)
            db.session.flush()
            db.session.add(TaskUpdate(task_id=t.id, user_id=g.user.id, new_status="not_started", comment="Task created"))
            db.session.commit()
            flash("Task created.", "success")
            return redirect(url_for("task_detail", task_id=t.id))
        return render_template(
            "task_form.html",
            period=current_period(),
            periods=available_periods(today()),
            divisions=Division.query.filter_by(active=True).order_by(Division.sort_order, Division.name).all(),
            users=[g.user] if g.user.is_trainee else User.query.filter_by(active=True).order_by(User.name).all(),
            clients=visible_clients_query().order_by(Client.name).all(),
            preset_client=int_or_none(request.args.get("client")),
        )

    def get_task_or_404(task_id):
        t = db.session.get(Task, task_id)
        if not t:
            abort(404)
        if not can_view_task(g.user, t):
            abort(403)
        return t

    @app.route("/tasks/<int:task_id>")
    @login_required
    def task_detail(task_id):
        t = get_task_or_404(task_id)
        return render_template(
            "task_detail.html",
            task=t,
            actions=available_actions(g.user, t) if t.stage_defs else set(),
            users=User.query.filter_by(active=True).order_by(User.name).all(),
            back=safe_next(request.args.get("back")) if request.args.get("back") else url_for("tasks"),
        )

    @app.route("/tasks/<int:task_id>/status", methods=["POST"])
    @login_required
    def task_status(task_id):
        t = get_task_or_404(task_id)
        if not can_edit_task(g.user, t):
            abort(403)
        new_status = request.form.get("status") or t.status
        comment = (request.form.get("comment") or "").strip()
        back = safe_next(request.form.get("next")) if request.form.get("next") else url_for("task_detail", task_id=t.id)
        if new_status not in STATUS_LABELS:
            abort(400)
        if new_status == t.status and not comment:
            return redirect(back)
        err = status_change_error(g.user, t, new_status)
        if err:
            flash(err, "error")
            return redirect(back)
        if new_status == "awaiting_client" and not comment and new_status != t.status:
            flash("Please add a note describing what is outstanding from the client.", "error")
            return redirect(url_for("task_detail", task_id=t.id))
        old = t.status
        if new_status != old and t.stage_defs:
            if (new_status == "not_applicable" or old == "not_applicable") and not g.user.is_manager:
                flash("Only a manager or partner can mark a job as not applicable or re-open it.", "error")
                return redirect(url_for("task_detail", task_id=t.id))
            if new_status == "not_applicable":
                pass
            elif old == "not_applicable":  # reopen: status follows the stage again
                new_status = status_for_stage(t.stage_defs, t.stage_index, t.returned)
            else:
                flash("This job follows a workflow – use the stage buttons on the job page.", "error")
                return redirect(url_for("task_detail", task_id=t.id))
        before_person = t.next_person_id
        if new_status != old:
            t.status = new_status
            if new_status in DONE_STATUSES:
                t.completed_at = utcnow()
                t.completed_by_id = g.user.id
            else:
                t.completed_at = None
                t.completed_by_id = None
        db.session.add(TaskUpdate(task_id=t.id, user_id=g.user.id,
                                  old_status=old if new_status != old else None,
                                  new_status=new_status if new_status != old else None, comment=comment))
        t.updated_at = utcnow()
        notify_job(t, "status" if new_status != old else "comment", before_person, comment, before_status=old)
        db.session.commit()
        send_notifications()
        flash(f"“{t.title}” updated to {t.status_label}." if new_status != old else "Note added.", "success")
        return redirect(back)

    @app.route("/tasks/<int:task_id>/action", methods=["POST"])
    @login_required
    def task_action(task_id):
        """Workflow actions on a staged job: start, complete, approve, send back, clear note, resubmit, move back, comment."""
        t = get_task_or_404(task_id)
        if not can_edit_task(g.user, t) and not g.user.is_manager:
            abort(403)
        f = request.form
        back = safe_next(f.get("next")) if f.get("next") else url_for("task_detail", task_id=t.id)
        files = [fs for fs in request.files.getlist("files") if fs and fs.filename]
        action, comment = f.get("action", ""), f.get("comment", "")
        if action == "comment" and files and not comment.strip():
            comment = "📎 Attached " + ", ".join(fs.filename for fs in files)
        before_person, before_stage, before_status = t.next_person_id, t.stage or "", t.status
        try:
            msg = stage_action(g.user, t, action, comment=comment,
                               notes=f.get("notes", "").splitlines(), note_id=int_or_none(f.get("note_id")),
                               target=int_or_none(f.get("target")))
            if files:
                attach_files(t, files, action, int_or_none(f.get("note_id")))
                msg += f" {len(files)} file(s) attached."
        except (StageError, UploadError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
            return redirect(back)
        after_stage_change(t)
        notify_job(t, action, before_person, comment, f.get("notes", "").splitlines(), before_stage, before_status)
        db.session.commit()
        send_notifications()
        flash(msg, "success")
        return redirect(back)

    def notify_job(t, action, before_person, comment, notes=None, before_stage=None, before_status=None):
        """Queue the emails for this action (whose turn it is now, progress for the trainee, @mentions, comments)."""
        import notify
        try:
            notify.queue_job_event(t, g.user, action, before_person, comment=comment, notes=notes,
                                   app_url=os.environ.get("APP_URL", request.host_url), app_name=brand()["name"],
                                   before_stage=before_stage, before_status=before_status)
        except Exception as exc:  # noqa: BLE001 - a notification problem must never block the work itself
            app.logger.warning("Could not queue notifications: %s", exc)

    def send_notifications():
        import notify
        try:
            notify.send_pending(app_name=brand()["name"])
        except Exception as exc:  # noqa: BLE001 - retried by the daily run
            app.logger.warning("Notification emails not sent yet: %s", exc)
            db.session.rollback()

    def after_stage_change(t):
        """Side effects of a job changing stage: the partner's invoice reminder (Google Tasks)."""
        import gtasks
        if gtasks.on_stage_entered(t):
            db.session.flush()
            try:
                gtasks.push_pending(os.environ.get("APP_URL", request.host_url))
            except Exception as exc:  # noqa: BLE001 - the reminder stays open and is retried by the daily job
                app.logger.warning("Invoice reminder not sent yet: %s", exc)

    def attach_files(t: Task, files, action: str, note_id: int | None):
        """Store uploaded files and link them to the update this action just logged."""
        new_updates = [o for o in db.session.new if isinstance(o, TaskUpdate) and o.task_id == t.id]
        if new_updates:
            upd = new_updates[-1]
        else:  # e.g. clearing a review note: log the evidence as its own entry
            from models import ReviewNote
            note = db.session.get(ReviewNote, note_id or 0)
            upd = TaskUpdate(task_id=t.id, user_id=g.user.id, stage=note.stage if note else t.stage,
                             comment=f"Evidence for review note: {note.text}" if note else "Attached file(s)")
            db.session.add(upd)
        db.session.flush()
        upload_dir = os.path.join(app.instance_path, "uploads")
        for fs in files:
            stored, size, ctype = storage_save(fs, upload_dir)
            db.session.add(Attachment(task_id=t.id, update_id=upd.id, filename=fs.filename[:255],
                                      stored_name=stored, size=size, content_type=ctype, uploaded_by_id=g.user.id))

    @app.route("/attachments/<int:att_id>")
    @login_required
    def attachment(att_id):
        a = db.session.get(Attachment, att_id) or abort(404)
        get_task_or_404(a.task_id)  # same permission as the job itself
        data = storage_load(a.stored_name, os.path.join(app.instance_path, "uploads"))
        if data is None:
            abort(404)
        inline = a.is_image or a.content_type == "application/pdf"
        disp = "inline" if inline else "attachment"
        safe_name = a.filename.replace('"', "")
        return Response(data, mimetype=a.content_type or "application/octet-stream",
                        headers={"Content-Disposition": f'{disp}; filename="{safe_name}"',
                                 "Cache-Control": "private, max-age=3600",
                                 "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"})

    @app.route("/tasks/<int:task_id>/move", methods=["POST"])
    @login_required
    def task_move(task_id):
        """Drag-and-drop between stage columns on a workflow board."""
        t = get_task_or_404(task_id)
        if not can_edit_task(g.user, t) and not g.user.is_manager:
            abort(403)
        f = request.form
        target = int_or_none(f.get("target"))
        before_person, before_stage, before_status = t.next_person_id, t.stage or "", t.status
        notes = [n for n in f.get("notes", "").splitlines() if n.strip()]
        try:
            if target is None:
                raise StageError("Unknown stage.")
            msg = move_to_stage(g.user, t, target, comment=f.get("comment", "").strip(), notes=notes)
        except StageError as exc:
            db.session.rollback()
            return {"ok": False, "error": str(exc)}, 400
        after_stage_change(t)
        notify_job(t, "send_back" if notes else "move", before_person, f.get("comment", "").strip(), notes,
                   before_stage, before_status)
        db.session.commit()
        send_notifications()
        flash(f"{t.client.name if t.client else t.title}: {msg}", "success")
        return {"ok": True, "message": msg}

    @app.route("/workflows/<int:division_id>")
    @login_required
    def workflow(division_id):
        d = db.session.get(Division, division_id) or abort(404)
        templates = [tp for tp in TaskTemplate.query.filter_by(division_id=d.id, active=True).order_by(TaskTemplate.name)
                     if tp.stage_defs]
        if not d.is_pipeline and (not templates or not request.args.get("t")):
            return redirect(url_for("board", division=d.id, all=1, period=request.args.get("period") or None))
        ensure_period_generated(current_period())
        if not templates:
            return render_template("workflow.html", division=d, templates=[], tpl=None, columns=[], args=request.args,
                                   users=[], counts={}, summary=[], periods=[], period="", overview=False)
        # the main job first (e.g. Monthly accounting before VAT only)
        order = {"salaries": 0, "wages": 1, "monthly": 2, "vat": 3, "months": 4, "ye_offset": 5, "anniversary": 6}
        in_use = {tid for (tid,) in db.session.query(ClientService.template_id).filter(ClientService.active.is_(True))}
        templates.sort(key=lambda tp: (tp.id not in in_use, "only" in tp.name.lower(), order.get(tp.frequency, 9), tp.name))
        tpl = next((tp for tp in templates if str(tp.id) == request.args.get("t")), templates[0])
        show = request.args.get("show", "open")
        period = request.args.get("period", "")
        # Trainees only see their own work; managers, partners and admins see everything.
        overview = g.user.is_manager

        def scoped(q):
            return scope_tasks(q, g.user)

        q = with_job_details(scoped(Task.query.outerjoin(Client).filter(Task.template_id == tpl.id)))
        if show == "open":
            q = q.filter(Task.status.in_(OPEN_STATUSES))
        elif show == "done":
            q = q.filter(Task.status.in_(DONE_STATUSES))
        if period and valid_period(period):
            q = q.filter(Task.period == period)
        if request.args.get("assignee") == "me":
            q = q.filter(or_(Task.assignee_id == g.user.id, Task.reviewer_id == g.user.id, Task.partner_id == g.user.id))
        elif request.args.get("assignee") == "none":
            q = q.filter(Task.assignee_id.is_(None))
        elif request.args.get("assignee"):
            q = q.filter(Task.assignee_id == int_or_none(request.args["assignee"]))
        state = request.args.get("state", "")
        if request.args.get("action") or state:
            q = q.filter(Task.status.in_(OPEN_STATUSES))
        if request.args.get("q"):
            like = f"%{request.args['q'].strip()}%"
            q = q.filter(or_(Client.name.ilike(like), Client.code.ilike(like)))
        tasks_ = q.order_by(Task.due_date.is_(None), Task.due_date, Client.name).limit(2000).all()
        if request.args.get("action"):
            tasks_ = [x for x in tasks_ if x.action_by == request.args["action"]]
        if state == "not_started":
            tasks_ = [x for x in tasks_ if x.stage_index < 0]
        elif state == "returned":
            tasks_ = [x for x in tasks_ if x.returned]
        elif state == "overdue":
            tasks_ = [x for x in tasks_ if x.is_overdue(today())]
        # Drill-down from the 'Outstanding by trainee' figures: show the matching jobs as a client list
        drill = None
        if request.args.get("assignee") or request.args.get("action") or state:
            who = request.args.get("assignee", "")
            parts = []
            if who == "me":
                parts.append("Me")
            elif who == "none":
                parts.append("Unassigned")
            elif who:
                u = db.session.get(User, int_or_none(who) or 0)
                parts.append(u.display_name if u else "Unknown")
            else:
                parts.append("All trainees")
            if request.args.get("action"):
                parts.append(f"waiting on {request.args['action'].lower()}")
            parts.append({"not_started": "not started", "returned": "with review notes",
                          "overdue": "overdue"}.get(state, ""))
            drill = " · ".join(p for p in parts if p)
        counts = {tp.id: scoped(Task.query.filter(Task.template_id == tp.id, Task.status.in_(OPEN_STATUSES))).count()
                  for tp in templates}
        summary = workload_summary(tpl, today(), g.user) if overview else []
        task_periods = sorted({p for (p,) in db.session.query(Task.period).filter(Task.template_id == tpl.id).distinct()},
                              reverse=True)
        return render_template("workflow.html", division=d, templates=templates, tpl=tpl,
                               columns=pipeline_columns(tpl, tasks_), args=request.args, show=show,
                               users=User.query.filter_by(active=True).order_by(User.name).all(), counts=counts,
                               summary=summary, periods=task_periods, period=period, overview=overview,
                               tasks=tasks_, drill=drill, state=state)

    @app.route("/tasks/<int:task_id>/checklist", methods=["POST"])
    @login_required
    def task_checklist(task_id):
        t = get_task_or_404(task_id)
        if not can_edit_task(g.user, t):
            abort(403)
        auto = request.headers.get("X-AddFlo-Autosave") == "1"  # ticked on the page: saved straight away
        done = set(request.form.getlist("done"))
        scope = request.form.get("scope")  # a stage name: only that stage's items are on the form
        if scope is not None and t.stage_defs:
            idx = next((i for i, s in enumerate(t.stage_defs) if s["name"] == scope), -1)
            if not t.can_work_on_stage(g.user, idx):
                if auto:
                    return {"ok": False, "error": "Only the manager or partner can tick items on this stage."}, 403
                flash("Only the manager or partner can tick items on this stage.", "error")
                return redirect(url_for("task_detail", task_id=t.id))
        items = t.checklist
        ticked, unticked = [], []
        for i, item in enumerate(items):
            if scope is not None and item.get("stage", "") != scope:
                continue
            now = str(i) in done
            if now != bool(item.get("done")):
                (ticked if now else unticked).append(item["item"])
            item["done"] = now
        t.checklist = items
        if ticked or unticked:
            log = [f"☑ {x}" for x in ticked] + [f"☐ {x} (unticked)" for x in unticked]
            db.session.add(TaskUpdate(task_id=t.id, user_id=g.user.id, stage=scope, comment="\n".join(log)))
        import gtasks
        gtasks.on_checklist_saved(t, g.user)
        if t.status == "not_started" and done and not t.stage_defs:
            db.session.add(TaskUpdate(task_id=t.id, user_id=g.user.id, old_status=t.status, new_status="in_progress",
                                      comment="Checklist started"))
            t.status = "in_progress"
        db.session.commit()
        if auto:
            here = t.current_stage
            in_scope = [it for it in t.checklist if scope is None or it.get("stage", "") == scope]
            return {"ok": True, "done": sum(1 for it in in_scope if it.get("done")), "total": len(in_scope),
                    "progress": list(t.checklist_progress or (0, 0)),
                    "current_open": t.stage_checklist_open(here["name"]) if here else 0}
        flash("Checklist saved.", "success")
        return redirect(url_for("task_detail", task_id=t.id))

    @app.route("/tasks/<int:task_id>/edit", methods=["POST"])
    @login_required
    def task_edit(task_id):
        t = get_task_or_404(task_id)
        if not can_manage_task(g.user, t):
            abort(403)
        f = request.form
        changes = []
        new_assignee = int_or_none(f.get("assignee_id"))
        if new_assignee != t.assignee_id:
            u = db.session.get(User, new_assignee) if new_assignee else None
            changes.append(f"Assigned to {u.display_name if u else 'nobody'}")
            t.assignee_id = new_assignee
        new_reviewer = int_or_none(f.get("reviewer_id"))
        if new_reviewer != t.reviewer_id:
            u = db.session.get(User, new_reviewer) if new_reviewer else None
            changes.append(f"Reviewer set to {u.display_name if u else 'nobody'}")
            t.reviewer_id = new_reviewer
        new_due = parse_date(f.get("due_date"))
        if new_due != t.due_date:
            changes.append(f"Due date changed to {fmt_d(new_due) or 'none'}")
            t.due_date = new_due
        if f.get("priority") in dict(PRIORITIES) and f["priority"] != t.priority:
            changes.append(f"Priority set to {f['priority']}")
            t.priority = f["priority"]
        if "budget_hours" in f:
            try:
                b = float(f["budget_hours"].replace(",", ".")) if f["budget_hours"].strip() else None
            except ValueError:
                b = t.budget_hours
            if b != t.budget_hours:
                changes.append(f"Budget set to {b:g} hrs" if b is not None else "Budget cleared")
                t.budget_hours = b
        if "notes" in f and f["notes"] != (t.notes or ""):
            t.notes = f["notes"]
            changes.append("Notes updated")
        if changes:
            db.session.add(TaskUpdate(task_id=t.id, user_id=g.user.id, comment="; ".join(changes)))
            db.session.commit()
            flash("Task updated.", "success")
        return redirect(url_for("task_detail", task_id=t.id))

    @app.route("/tasks/<int:task_id>/delete", methods=["POST"])
    @login_required
    def task_delete(task_id):
        t = get_task_or_404(task_id)
        if not can_manage_task(g.user, t):
            abort(403)
        db.session.delete(t)
        db.session.commit()
        flash("Task deleted.", "success")
        return redirect(url_for("tasks"))

    @app.route("/tasks/bulk", methods=["POST"])
    @login_required
    def tasks_bulk():
        ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
        new_status = request.form.get("status")
        assignee = request.form.get("assignee_id")
        back = safe_next(request.form.get("next"))
        if not ids:
            flash("Select at least one task.", "error")
            return redirect(back)
        updated, skipped = 0, 0
        for t in Task.query.filter(Task.id.in_(ids)).all():
            if new_status in STATUS_LABELS and new_status != t.status:
                if (not can_edit_task(g.user, t) or status_change_error(g.user, t, new_status)
                        or (t.stage_defs and new_status != "not_applicable")):
                    skipped += 1
                    continue
                db.session.add(TaskUpdate(task_id=t.id, user_id=g.user.id, old_status=t.status, new_status=new_status,
                                          comment="Bulk update"))
                t.status = new_status
                if new_status in DONE_STATUSES:
                    t.completed_at, t.completed_by_id = utcnow(), g.user.id
                else:
                    t.completed_at, t.completed_by_id = None, None
                updated += 1
            elif assignee and can_manage_task(g.user, t):
                aid = int_or_none(assignee) if assignee != "none" else None
                if aid != t.assignee_id:
                    u = db.session.get(User, aid) if aid else None
                    db.session.add(TaskUpdate(task_id=t.id, user_id=g.user.id,
                                              comment=f"Assigned to {u.display_name if u else 'nobody'} (bulk)"))
                    t.assignee_id = aid
                    updated += 1
            else:
                skipped += 1
        db.session.commit()
        msg = f"{updated} task(s) updated."
        if skipped:
            msg += f" {skipped} skipped (no permission, unchanged, or need review first)."
        flash(msg, "success" if updated else "error")
        return redirect(back)

    # ------------------------------------------------------------------ month-end board
    @app.route("/board")
    @login_required
    def board():
        ensure_period_generated(current_period())
        period = request.args.get("period") or current_period()
        if not valid_period(period):
            period = current_period()
        divisions = nav_workflows()
        division_id = int_or_none(request.args.get("division"))
        show_all = request.args.get("all") == "1"
        q = with_job_details(scope_tasks(Task.query.filter(Task.period == period, Task.client_id.isnot(None)), g.user))
        if division_id:
            q = q.filter(Task.division_id == division_id)
        if not show_all:
            q = q.join(TaskTemplate, Task.template_id == TaskTemplate.id).filter(TaskTemplate.show_on_board.is_(True))
        tasks_ = q.all()
        hidden = 0
        if not show_all:
            hq = scope_tasks(Task.query, g.user).outerjoin(TaskTemplate, Task.template_id == TaskTemplate.id).filter(
                Task.period == period, Task.client_id.isnot(None),
                or_(Task.template_id.is_(None), TaskTemplate.show_on_board.is_(False)))
            if division_id:
                hq = hq.filter(Task.division_id == division_id)
            hidden = hq.count()
        cells = {}
        for t in tasks_:
            key = t.template_id or f"adhoc-{t.title}"
            cells.setdefault((t.client_id, key), []).append(t)
        columns = {}
        for t in tasks_:
            key = t.template_id or f"adhoc-{t.title}"
            columns.setdefault(key, (t.division.sort_order, t.division.name, t.title))
        cols = sorted(columns.items(), key=lambda kv: kv[1])
        clients_ = sorted({t.client for t in tasks_}, key=lambda c: (c.name or "").lower())  # A–Z
        staged = []
        if division_id:
            staged = [tp for tp in TaskTemplate.query.filter_by(division_id=division_id, active=True)
                      .order_by(TaskTemplate.name) if tp.stage_defs]
        return render_template("board.html", period=period, periods=available_periods(today()), staged=staged,
                               divisions=divisions, division_id=division_id, cols=cols, clients=clients_, cells=cells,
                               show_all=show_all, hidden=hidden)

    # ------------------------------------------------------------------ clients
    @app.route("/clients")
    @login_required
    def clients():
        show = request.args.get("show", "active")
        q = Client.query
        allowed = visible_client_ids(g.user)
        if allowed is not None:
            q = q.filter(Client.id.in_(allowed or {-1}))
        if show == "active":
            q = q.filter_by(active=True)
        elif show == "inactive":
            q = q.filter_by(active=False)
        if request.args.get("q"):
            like = f"%{request.args['q'].strip()}%"
            q = q.filter(or_(Client.name.ilike(like), Client.code.ilike(like), Client.tax_number.ilike(like),
                             Client.vat_number.ilike(like)))
        # Entity-type chips: counts for the current search, standard types first, then any others in use
        type_counts = {}
        for (et,) in q.with_entities(Client.entity_type).all():
            et = et or "Not set"
            type_counts[et] = type_counts.get(et, 0) + 1
        entity_chips = [(e, type_counts[e]) for e in ENTITY_TYPES if e in type_counts]
        entity_chips += sorted((e, n) for e, n in type_counts.items() if e not in ENTITY_TYPES)
        entity = request.args.get("type", "")
        if entity == "Not set":
            q = q.filter(or_(Client.entity_type.is_(None), Client.entity_type == ""))
        elif entity:
            q = q.filter(Client.entity_type == entity)
        from sqlalchemy.orm import selectinload
        items = q.options(selectinload(Client.subscriptions).selectinload(ClientSubscription.service)) \
            .order_by(Client.name).all()
        open_counts = dict(
            scope_tasks(db.session.query(Task.client_id, db.func.count(Task.id)), g.user)
            .filter(Task.status.in_(OPEN_STATUSES)).group_by(Task.client_id).all()
        )
        overdue_counts = dict(
            scope_tasks(db.session.query(Task.client_id, db.func.count(Task.id)), g.user)
            .filter(Task.status.in_(OPEN_STATUSES), Task.due_date < today()).group_by(Task.client_id).all()
        )
        return render_template("clients.html", clients=items, show=show, open_counts=open_counts,
                               overdue_counts=overdue_counts, args=request.args, entity=entity,
                               entity_chips=entity_chips, entity_total=sum(type_counts.values()),
                               ENTITY_SHORT=ENTITY_SHORT)

    def save_client_from_form(c: Client):
        f = request.form
        c.name = f.get("name", "").strip()
        c.code = f.get("code", "").strip() or None
        c.entity_type = normalize_entity_type(f.get("entity_type")) or "Company"
        c.registration_number = f.get("registration_number", "").strip()
        c.tax_number = f.get("tax_number", "").strip()
        c.vat_number = f.get("vat_number", "").strip()
        c.paye_number = f.get("paye_number", "").strip()
        c.year_end_month = int_or_none(f.get("year_end_month")) or 2
        c.anniversary_month = int_or_none(f.get("anniversary_month"))
        c.vat_category = vat_category_from_form(f.get("vat_frequency"), f.get("vat_cycle"))
        day = int_or_none(f.get("deadline_day"))
        c.deadline_day = day if day in DEADLINE_DAYS else None
        c.contact_name = f.get("contact_name", "").strip()
        c.contact_email = f.get("contact_email", "").strip()
        c.partner_id = int_or_none(f.get("partner_id"))
        c.notes = f.get("notes", "")
        c.active = f.get("active") == "on"

    def reallocate_open_jobs(svc: ClientService, assignee_id, reviewer_id) -> int:
        """When a client's service is allocated to someone else, their open jobs follow."""
        n = 0
        for t in Task.query.filter(Task.service_id == svc.id, Task.status.in_(OPEN_STATUSES)).all():
            changes = []
            if t.assignee_id != assignee_id:
                u = db.session.get(User, assignee_id) if assignee_id else None
                changes.append(f"Re-allocated to {u.display_name if u else 'nobody'}")
                t.assignee_id = assignee_id
            if t.template and t.template.requires_review and t.reviewer_id != reviewer_id:
                u = db.session.get(User, reviewer_id) if reviewer_id else None
                changes.append(f"Reviewer changed to {u.display_name if u else 'nobody'}")
                t.reviewer_id = reviewer_id
            if changes:
                db.session.add(TaskUpdate(task_id=t.id, user_id=g.user.id, comment="; ".join(changes)))
                n += 1
        return n

    def client_form(c, is_new):
        return render_template("client_form.html", client=c, is_new=is_new,
                               users=User.query.filter_by(active=True).order_by(User.name).all())

    @app.route("/clients/new", methods=["GET", "POST"])
    @manager_required
    def client_new():
        c = Client(active=True, year_end_month=2)
        if request.method == "POST":
            save_client_from_form(c)
            if not c.name or not c.deadline_day:
                flash("Client name and the monthly deadline (15th or 25th) are required.", "error")
                return client_form(c, True)
            if c.code and Client.query.filter_by(code=c.code).first():
                flash("That client code is already in use.", "error")
                return client_form(c, True)
            db.session.add(c)
            db.session.commit()
            flash("Client added. Now choose which recurring services apply.", "success")
            return redirect(url_for("client_detail", client_id=c.id))
        return client_form(c, True)

    @app.route("/clients/<int:client_id>/edit", methods=["GET", "POST"])
    @manager_required
    def client_edit(client_id):
        c = db.session.get(Client, client_id) or abort(404)
        if request.method == "POST":
            code_before, deadline_before, vat_before = c.code, c.deadline_day, c.vat_category or ""
            save_client_from_form(c)
            if not c.name:
                flash("Client name is required.", "error")
                return client_form(c, False)
            if c.code and c.code != code_before and Client.query.filter(Client.code == c.code, Client.id != c.id).first():
                db.session.rollback()
                flash("That client code is already in use.", "error")
                return redirect(url_for("client_edit", client_id=client_id))
            moved = refresh_client_due_dates(c) if c.deadline_day != deadline_before else 0
            vat_msg = ""
            if (c.vat_category or "") != vat_before:
                st = refresh_client_vat(c, current_period(), g.user)
                vat_msg = (f" VAT changed to {VAT_SHORT[c.vat_category or '']}: {st['updated']} open job(s) updated"
                           f", {st['created']} VAT job(s) added, {st['removed']} removed from this month on.")
            db.session.commit()
            flash("Client saved." + (f" Due dates of {moved} open job(s) moved to the {c.deadline_day}th." if moved else "")
                  + vat_msg, "success")
            return redirect(url_for("client_detail", client_id=c.id))
        return client_form(c, False)

    @app.route("/clients/<int:client_id>")
    @login_required
    def client_detail(client_id):
        c = db.session.get(Client, client_id) or abort(404)
        allowed = permitted_client_ids(g.user)
        if allowed is not None and c.id not in allowed:
            abort(403)
        templates = TaskTemplate.query.filter_by(active=True).join(Division).order_by(Division.sort_order, Division.name, TaskTemplate.name).all()
        services = {s.template_id: s for s in c.services}
        if g.user.is_trainee:  # only the services allocated to them
            templates = [tp for tp in templates if services.get(tp.id) and services[tp.id].active
                         and g.user.id in (services[tp.id].assignee_id, services[tp.id].reviewer_id)]
        catalogue = Service.query.filter_by(active=True).order_by(Service.sort_order, Service.name).all()
        subscribed = {s.service_id for s in c.subscriptions if s.active}
        books_jobs = [services[t.id] for sv in catalogue if sv.exclusive_group == "books" and sv.id in subscribed
                      for t in sv.templates if services.get(t.id) and services[t.id].active]
        books_trainee = next((s.assignee for s in books_jobs if s.assignee), None)
        books_manager = next((s.reviewer for s in books_jobs if s.reviewer), None)
        in_services = {tpl.id for sv in catalogue for tpl in sv.templates}
        extras = [tp for tp in templates if tp.id not in in_services]
        history = (scope_tasks(Task.query.filter_by(client_id=c.id), g.user) if g.user.is_trainee
                   else Task.query.filter_by(client_id=c.id)).order_by(
            Task.period.desc(), Task.due_date).limit(200).all()
        upcoming = upcoming_jobs(c, current_period())
        return render_template("client_detail.html", client=c, templates=templates, services=services, history=history,
                               upcoming=upcoming,
                               catalogue=catalogue, subscribed=subscribed, extras=extras, books_trainee=books_trainee,
                               books_manager=books_manager,
                               users=User.query.filter_by(active=True).order_by(User.name).all())

    @app.route("/clients/<int:client_id>/services", methods=["POST"])
    @manager_required
    def client_services(client_id):
        """Sign a client up for services and allocate each recurring job (managers and partners only)."""
        c = db.session.get(Client, client_id) or abort(404)
        f = request.form
        services = Service.query.filter_by(active=True).order_by(Service.sort_order, Service.name).all()
        chosen = [sv for sv in services if f.get(f"service_{sv.id}") == "on"]
        # payroll set-up (salaries and/or weekly / bi-weekly wages)
        if any(t.frequency in ("salaries", "wages") for sv in chosen for t in sv.templates):
            c.pay_salaries = f.get("pay_salaries") == "on"
            c.salary_pay_day = max(1, min(31, int_or_none(f.get("salary_pay_day")) or 25))
            c.wages_frequency = f.get("wages_frequency") if f.get("wages_frequency") in ("weekly", "biweekly") else ""
            wd = int_or_none(f.get("wages_weekday"))
            c.wages_weekday = wd if wd is not None and 0 <= wd <= 6 else 4
            c.wages_anchor = parse_date(f.get("wages_anchor"))
            if not c.pay_salaries and not c.wages_frequency:
                db.session.rollback()
                flash("Payroll: choose monthly salaries and/or weekly / bi-weekly wages.", "error")
                return redirect(url_for("client_detail", client_id=c.id))
            if c.wages_frequency == "biweekly":
                if not c.wages_anchor:
                    db.session.rollback()
                    flash("Bi-weekly wages: enter one pay date so we know which weeks are pay weeks.", "error")
                    return redirect(url_for("client_detail", client_id=c.id))
                c.wages_weekday = c.wages_anchor.weekday()
        groups = {}
        for sv in chosen:
            if sv.exclusive_group and sv.exclusive_group in groups:
                flash(f"“{sv.name}” and “{groups[sv.exclusive_group]}” can't both be selected – choose one.", "error")
                return redirect(url_for("client_detail", client_id=c.id))
            groups[sv.exclusive_group] = sv.name

        # subscriptions
        subs = {s.service_id: s for s in c.subscriptions}
        for sv in services:
            on = sv in chosen
            if on and sv.id not in subs:
                db.session.add(ClientSubscription(client_id=c.id, service_id=sv.id, active=True))
            elif sv.id in subs:
                subs[sv.id].active = on

        # the jobs to run: every job of a chosen service (form fields are per service + job),
        # plus any extra recurring jobs ticked individually
        budgets = {}
        wanted = {}  # template_id -> (assignee, reviewer, frequency)
        for sv in chosen:
            for tpl in sv.templates:
                if tpl.active and tpl.id not in wanted:
                    key = f"{sv.id}_{tpl.id}"
                    budgets[tpl.id] = f.get(f"budget_{key}")
                    wanted[tpl.id] = (int_or_none(f.get(f"assignee_{key}")), int_or_none(f.get(f"reviewer_{key}")),
                                      f.get(f"freq_{key}"))
        # Payroll is normally done by the client's accounting trainee and reviewed by the accounting manager:
        # payroll jobs left empty take those people.
        books = [(wanted[t.id][0], wanted[t.id][1]) for sv in chosen if sv.exclusive_group == "books"
                 for t in sv.templates if t.id in wanted]
        books_trainee = next((a for a, _ in books if a), None)
        books_manager = next((r for _, r in books if r), None)
        for sv in chosen:
            if sv.exclusive_group == "payroll":
                for t in sv.templates:
                    if t.id in wanted:
                        a, r, fq = wanted[t.id]
                        wanted[t.id] = (a or books_trainee, r or (books_manager if t.requires_review else None), fq)
        in_services = {tpl.id for sv in services for tpl in sv.templates}
        for tpl in TaskTemplate.query.filter_by(active=True).all():
            if tpl.id not in in_services and f.get(f"extra_{tpl.id}") == "on":
                budgets[tpl.id] = f.get(f"budget_x_{tpl.id}")
                wanted[tpl.id] = (int_or_none(f.get(f"assignee_x_{tpl.id}")), int_or_none(f.get(f"reviewer_x_{tpl.id}")),
                                  f.get(f"freq_x_{tpl.id}"))

        existing = {s.template_id: s for s in c.services}
        touched, moved_jobs, closed_jobs, reopened_jobs = [], 0, 0, 0
        freqs = {k for k, _, _ in SERVICE_FREQUENCIES}
        for tpl_id, (assignee, reviewer, freq) in wanted.items():
            s = existing.get(tpl_id)
            if s is None:
                s = ClientService(client_id=c.id, template_id=tpl_id)
                db.session.add(s)
            elif s.active and (s.assignee_id != assignee or s.reviewer_id != reviewer):
                moved_jobs += reallocate_open_jobs(s, assignee, reviewer)
            if s.id and not s.active:
                reopened_jobs += reopen_jobs_for_service(s, g.user)
            s.active = True
            s.assignee_id, s.reviewer_id = assignee, reviewer
            if tpl_id in budgets:
                try:
                    b = float(str(budgets[tpl_id]).replace(",", ".")) if str(budgets[tpl_id] or "").strip() else None
                except ValueError:
                    b = s.budget_hours
                if b != s.budget_hours:
                    s.budget_hours = b
                    # open jobs without their own budget follow the service budget
                    for t in Task.query.filter(Task.service_id == s.id, Task.status.in_(OPEN_STATUSES)).all():
                        t.budget_hours = b
            s.frequency = "monthly"  # monthly work is always monthly; only VAT varies
            db.session.flush()
            touched.append(s.id)
        for tpl_id, s in existing.items():
            if tpl_id not in wanted:
                if s.active:
                    closed_jobs += close_jobs_for_service(s, g.user)
                s.active = False
        db.session.commit()
        created = generate_tasks_for_period(current_period(), g.user, service_ids=touched) if touched else 0
        flash("Services saved." + (f" {created} job(s) created for this month." if created else "")
              + (f" {moved_jobs} open job(s) moved to the new allocation." if moved_jobs else "")
              + (f" {closed_jobs} open job(s) of unticked services removed from the workflows." if closed_jobs else "")
              + (f" {reopened_jobs} job(s) reopened." if reopened_jobs else ""), "success")
        return redirect(url_for("client_detail", client_id=c.id))

    # ------------------------------------------------------------------ templates
    @app.route("/templates")
    @manager_required
    def templates_list():
        tpls = TaskTemplate.query.join(Division).order_by(Division.sort_order, Division.name, TaskTemplate.name).all()
        usage = dict(db.session.query(ClientService.template_id, db.func.count(ClientService.id))
                     .filter(ClientService.active.is_(True)).group_by(ClientService.template_id).all())
        return render_template("templates_list.html", templates=tpls, usage=usage)

    def template_form(t, is_new):
        return render_template("template_form.html", tpl=t, is_new=is_new, frequencies=FREQUENCIES,
                               all_services=Service.query.order_by(Service.sort_order, Service.name).all(),
                               divisions=Division.query.order_by(Division.sort_order, Division.name).all())

    def save_template_from_form(t: TaskTemplate):
        f = request.form
        t.name = f.get("name", "").strip()
        t.division_id = int_or_none(f.get("division_id"))
        t.description = f.get("description", "")
        t.frequency = f.get("frequency") if f.get("frequency") in dict(FREQUENCIES) else "monthly"
        t.months = f.get("months", "").strip()
        t.due_day = max(1, min(31, int_or_none(f.get("due_day")) or 25))
        t.due_month_offset = max(0, min(12, int_or_none(f.get("due_month_offset")) or 0))
        t.requires_review = f.get("requires_review") == "on"
        t.checklist = f.get("checklist", "")
        t.active = f.get("active") == "on"
        t.show_on_board = f.get("show_on_board") == "on"
        t.use_client_deadline = f.get("use_client_deadline") == "on"
        chosen = {int(x) for x in f.getlist("service_ids") if x.isdigit()}
        t.services = Service.query.filter(Service.id.in_(chosen)).all() if chosen else []
        t.stages = "\n".join(l.strip() for l in f.get("stages", "").splitlines() if l.strip())

    @app.route("/templates/new", methods=["GET", "POST"])
    @manager_required
    def template_new():
        t = TaskTemplate(active=True, requires_review=True, frequency="monthly", due_day=25, due_month_offset=0)
        if request.method == "POST":
            save_template_from_form(t)
            if not t.name or not t.division_id:
                flash("Name and division are required.", "error")
                return template_form(t, True)
            db.session.add(t)
            db.session.commit()
            flash("Recurring task created. Link it to clients from each client's page.", "success")
            return redirect(url_for("templates_list"))
        return template_form(t, True)

    @app.route("/templates/<int:tpl_id>/edit", methods=["GET", "POST"])
    @manager_required
    def template_edit(tpl_id):
        t = db.session.get(TaskTemplate, tpl_id) or abort(404)
        if request.method == "POST":
            save_template_from_form(t)
            if not t.name or not t.division_id:
                flash("Name and division are required.", "error")
                return template_form(t, False)
            db.session.commit()
            flash("Recurring task saved. Changes apply to tasks generated from now on.", "success")
            return redirect(url_for("templates_list"))
        return template_form(t, False)

    # ------------------------------------------------------------------ admin: divisions, users, generation
    @app.route("/divisions", methods=["GET", "POST"])
    @admin_required
    def divisions():
        if request.method == "POST":
            f = request.form
            did = int_or_none(f.get("id"))
            d = db.session.get(Division, did) if did else Division()
            d.name = f.get("name", "").strip()
            d.description = f.get("description", "").strip()
            d.head_id = int_or_none(f.get("head_id"))
            d.sort_order = int_or_none(f.get("sort_order")) or 0
            d.board_type = f.get("board_type") if f.get("board_type") in dict(BOARD_TYPES) else "monthly"
            d.active = f.get("active") == "on" if did else True
            if not d.name:
                flash("Division name is required.", "error")
                return redirect(url_for("divisions"))
            clash = Division.query.filter(Division.name == d.name, Division.id != (did or 0)).first()
            if clash:
                db.session.rollback()
                flash("A division with that name already exists.", "error")
                return redirect(url_for("divisions"))
            if not did:
                db.session.add(d)
            db.session.commit()
            flash("Division saved.", "success")
            return redirect(url_for("divisions"))
        return render_template("divisions.html",
                               divisions=Division.query.order_by(Division.sort_order, Division.name).all(),
                               users=User.query.filter_by(active=True).order_by(User.name).all(),
                               board_types=BOARD_TYPES)

    @app.route("/users", methods=["GET", "POST"])
    @admin_required
    def users():
        if request.method == "POST":
            f = request.form
            if f.get("action") == "invite":
                email = f.get("email", "").strip().lower()
                domains = app.config["ALLOWED_DOMAINS"]
                if "@" not in email or "." not in email.rsplit("@", 1)[-1]:
                    flash("Enter a valid email address.", "error")
                    return redirect(url_for("users"))
                if domains and email.rsplit("@", 1)[-1] not in domains and f.get("outside") != "on":
                    flash(f"{email} is outside {', '.join(domains)}. Tick “Outside the firm” to give this person "
                          "access anyway.", "error")
                    return redirect(url_for("users"))
                if User.query.filter_by(email=email).first():
                    flash("That person already has an account.", "error")
                    return redirect(url_for("users"))
                db.session.add(User(email=email, name=f.get("name", "").strip(),
                                    role=f.get("role") if f.get("role") in ROLES else "staff",
                                    division_id=int_or_none(f.get("division_id"))))
                db.session.commit()
                flash(f"{email} added. They can now sign in with Google.", "success")
                return redirect(url_for("users"))
            u = db.session.get(User, int_or_none(f.get("id"))) or abort(404)
            role = f.get("role") if f.get("role") in ROLES else u.role
            active = f.get("active") == "on"
            if u.id == g.user.id and (role != "admin" or not active):
                flash("You cannot remove your own admin access.", "error")
                return redirect(url_for("users"))
            u.role, u.active = role, active
            u.division_id = int_or_none(f.get("division_id"))
            if f.get("name") is not None:
                u.name = f.get("name").strip() or u.name
            db.session.commit()
            flash(f"{u.display_name} updated.", "success")
            return redirect(url_for("users"))
        return render_template("users.html", users=User.query.order_by(User.active.desc(), User.name).all(),
                               divisions=Division.query.order_by(Division.sort_order, Division.name).all(),
                               roles=ROLES,
                               outside=lambda u: bool(app.config["ALLOWED_DOMAINS"])
                               and u.email.rsplit("@", 1)[-1] not in app.config["ALLOWED_DOMAINS"])

    @app.route("/generate", methods=["GET", "POST"])
    @manager_required
    def generate():
        if request.method == "POST":
            period = request.form.get("period", "")
            if not valid_period(period):
                flash("Choose a valid month.", "error")
                return redirect(url_for("generate"))
            n = generate_tasks_for_period(period, g.user)
            flash(f"{n} new task(s) created for {period_label(period)}.", "success")
            return redirect(url_for("tasks", period=period))
        logs = GenerationLog.query.order_by(GenerationLog.created_at.desc()).limit(24).all()
        return render_template("generate.html", logs=logs, periods=available_periods(today()), period=current_period())

    # ------------------------------------------------------------------ annual planning
    @app.route("/planning")
    @manager_required
    def planning():
        months = max(3, min(12, int_or_none(request.args.get("months")) or 6))
        tpl_id = int_or_none(request.args.get("t"))
        trainee_id = int_or_none(request.args.get("trainee"))
        items = planning_items(g.user, today(), months - 1, tpl_id, trainee_id)
        cols = []
        for i in range(months):
            y, m = add_months(today().year, today().month, i)
            cols.append(f"{y:04d}-{m:02d}")
        # anything planned for an earlier month that isn't done yet shows in the current month column
        grouped = {"": [], **{p: [] for p in cols}}
        for it in items:
            pm = it.planned_month
            if pm and pm < cols[0]:
                pm = cols[0]
            grouped.setdefault(pm if pm in grouped else ("" if not pm else cols[-1]), []).append(it)
        load = {p: {} for p in cols}
        for p in cols:
            for it in grouped[p]:
                name = it.assignee.display_name if it.assignee else "Unallocated"
                load[p][name] = load[p].get(name, 0) + 1
        soon = date.fromordinal(today().toordinal() + 60)
        return render_template("planning.html", cols=cols, grouped=grouped, load=load, months=months,
                               templates=annual_templates(), tpl_id=tpl_id, trainee_id=trainee_id,
                               users=User.query.filter_by(active=True).order_by(User.name).all(), soon=soon)

    # ------------------------------------------------------------------ whiteboard (managers plan trainees per week)
    def wb_week_param():
        from models import week_ending
        d = parse_date(request.values.get("week")) or today()
        return week_ending(d)

    @app.route("/whiteboard/mine")
    @login_required
    def whiteboard_mine():
        """A trainee's own whiteboard: what the managers planned for them, read-only."""
        return whiteboard(readonly=True)

    @app.route("/whiteboard")
    @login_required
    def whiteboard(readonly: bool = False):
        from models import WB_LEAVE_TYPES, WB_REASONS, WB_SECTIONS, WB_STATUSES
        if not g.user.is_manager:
            readonly = True  # trainees only ever see their own block, read-only
        week = wb_week_param()
        trainees = wb_trainees()
        only = g.user.id if readonly else int_or_none(request.args.get("trainee"))
        shown = [g.user] if readonly else [u for u in trainees if not only or u.id == only]
        blocks = [wb_trainee_week(u, week) for u in shown]
        allowed = visible_client_ids(g.user)
        cq = Client.query.filter_by(active=True)
        if allowed is not None:
            cq = cq.filter(Client.id.in_(allowed or {-1}))
        return render_template("whiteboard.html", week=week, week_start=week - timedelta(days=4),
                               prev_week=week - timedelta(days=7),
                               next_week=week + timedelta(days=7), this_week=wb_this_week(), trainees=trainees,
                               only=only, blocks=blocks, sections=WB_SECTIONS, statuses=WB_STATUSES,
                               reasons=WB_REASONS, leave_types=WB_LEAVE_TYPES,
                               clients=Client.query.filter_by(active=True).order_by(Client.name).all(),
                               section_clients=wb_section_clients(), work_options=WB_WORK_OPTIONS,
                               reallocate=wb_reallocate(today()) if not only and not readonly else [],
                               all_trainees=trainees, readonly=readonly)

    def to_invoice_list():
        """Open invoice reminders for this partner (synced with Gmail at most every 10 minutes)."""
        from models import InvoiceReminder
        if not g.user.is_manager:
            return None
        if g.user.gtasks_refresh_token:
            last = session.get("gtasks_synced", 0)
            now = datetime.utcnow().timestamp()
            if now - last > 600:
                session["gtasks_synced"] = now
                try:
                    import gtasks
                    gtasks.sync_from_google(g.user)
                except Exception as exc:  # noqa: BLE001
                    app.logger.warning("Google Tasks sync failed: %s", exc)
        return (InvoiceReminder.query.filter_by(partner_id=g.user.id, status="open")
                .order_by(InvoiceReminder.created_at).all())

    def wb_section_clients():
        """Clients offered on a spare row: those with a service in that section's department."""
        from services import WB_DIVISION_SECTIONS
        rows = (db.session.query(Division.name, Client.id, Client.name)
                .join(TaskTemplate, TaskTemplate.division_id == Division.id)
                .join(ClientService, ClientService.template_id == TaskTemplate.id)
                .join(Client, Client.id == ClientService.client_id)
                .filter(ClientService.active.is_(True), Client.active.is_(True)).distinct().all())
        out = {sec: {} for sec in ("accounting", "annual", "payroll", "tax", "other")}
        for div, cid, name in rows:
            sec = WB_DIVISION_SECTIONS.get(div)
            if sec:
                out[sec][cid] = name
        out["other"] = {c.id: c.name for c in Client.query.filter_by(active=True)}  # any client (optional)
        return {sec: sorted(v.items(), key=lambda kv: kv[1].lower()) for sec, v in out.items()}

    def wb_this_week():
        from models import week_ending
        return week_ending(today())

    @app.route("/whiteboard/mine/save", methods=["POST"])
    @login_required
    def whiteboard_mine_save():
        """A trainee updates status, reason and note on their own rows."""
        week = wb_week_param()
        n = wb_save(g.user, g.user, week, request.form, trainee_mode=True)
        db.session.commit()
        flash(f"{n} row(s) updated." if n else "Nothing changed.", "success")
        return redirect(url_for("whiteboard_mine", week=week.isoformat()))

    @app.route("/whiteboard/save", methods=["POST"])
    @manager_required
    def whiteboard_save():
        week = wb_week_param()
        trainee = db.session.get(User, int_or_none(request.form.get("trainee_id")) or 0) or abort(404)
        n = wb_save(g.user, trainee, week, request.form)
        db.session.commit()
        flash(f"{trainee.display_name}: {n} row(s) saved for the week ending {week:%d %b %Y}." if n else "Nothing changed.",
              "success")
        return redirect(url_for("whiteboard", week=week.isoformat(), trainee=request.form.get("only") or None)
                        + f"#tr-{trainee.id}")

    @app.route("/whiteboard/assign", methods=["POST"])
    @manager_required
    def whiteboard_assign():
        t = db.session.get(Task, int_or_none(request.form.get("task_id")) or 0) or abort(404)
        uid = int_or_none(request.form.get("assignee_id"))
        u = db.session.get(User, uid) if uid else None
        if u:
            t.assignee_id = u.id
            db.session.add(TaskUpdate(task_id=t.id, user_id=g.user.id, comment=f"Reallocated to {u.display_name} (whiteboard)"))
            db.session.commit()
            flash(f"{t.client.name if t.client else t.title} – {t.title} reallocated to {u.display_name}.", "success")
        return redirect(url_for("whiteboard", week=request.form.get("week")) + "#reallocate")

    @app.route("/whiteboard/month-ahead")
    @manager_required
    def whiteboard_month_ahead():
        week = wb_week_param()
        n = max(4, min(12, int_or_none(request.args.get("weeks")) or 6))
        weeks = [week + timedelta(days=7 * i) for i in range(n)]
        rows = [{"trainee": u, "weeks": [wb_trainee_week(u, w) for w in weeks]} for u in wb_trainees()]
        return render_template("whiteboard_month.html", weeks=weeks, rows=rows, n=n, week=week)

    @app.route("/whiteboard/settings", methods=["GET", "POST"])
    @manager_required
    def whiteboard_settings():
        staff = User.query.filter_by(active=True).order_by(User.name).all()
        if request.method == "POST":
            f = request.form
            for u in staff:
                if f"present_{u.id}" not in f:
                    continue
                u.wb_planned = f.get(f"planned_{u.id}") == "on"
                def fl(name, default):
                    try:
                        return max(0.0, float(f.get(f"{name}_{u.id}", default)))
                    except ValueError:
                        return default
                u.wb_hours_week = fl("hours", 40.0)
                u.wb_review_hours = fl("review", 0.0)
                u.wb_unbillable_hours = fl("unbill", 1.0)
                u.wb_timing = "spread" if f.get(f"timing_{u.id}") == "spread" else "due"
                u.wb_lead_15 = max(0, min(4, int_or_none(f.get(f"lead15_{u.id}")) or 0))
                u.wb_lead_other = max(0, min(4, int_or_none(f.get(f"leadother_{u.id}")) or 0))
            db.session.commit()
            flash("Whiteboard settings saved.", "success")
            return redirect(url_for("whiteboard_settings"))
        return render_template("whiteboard_settings.html", staff=staff)

    @app.route("/planning/plan", methods=["POST"])
    @manager_required
    def planning_plan():
        f = request.form
        pm = f.get("planned_month", "")
        if pm and not valid_period(pm):
            abort(400)
        key = f.get("key", "")
        kwargs = {"planned_month": pm or None}
        if "assignee_id" in f:
            kwargs["assignee_id"] = int_or_none(f.get("assignee_id"))
        if "reviewer_id" in f:
            kwargs["reviewer_id"] = int_or_none(f.get("reviewer_id"))
        try:
            if key.startswith("t"):
                t = plan_engagement(g.user, task_id=int_or_none(key[1:]), **kwargs)
            elif key.startswith("s") and "-" in key:
                sid, period = key[1:].split("-", 1)
                if not valid_period(period):
                    abort(400)
                t = plan_engagement(g.user, service_id=int_or_none(sid), period=period, **kwargs)
            else:
                abort(400)
        except StageError as exc:
            db.session.rollback()
            if request.headers.get("X-Requested-With") == "fetch":
                return {"ok": False, "error": str(exc)}, 400
            flash(str(exc), "error")
            return redirect(safe_next(f.get("next")))
        db.session.commit()
        if request.headers.get("X-Requested-With") == "fetch":
            return {"ok": True, "task_id": t.id}
        flash(f"{t.client.name if t.client else t.title}: " + (f"planned for {period_label(t.planned_month)}"
              if t.planned_month else "not planned") + (f", {t.assignee.display_name}" if t.assignee else "") + ".",
              "success")
        return redirect(safe_next(f.get("next")))

    # ------------------------------------------------------------------ branding
    HEX = __import__("re").compile(r"^#[0-9a-fA-F]{6}$")

    LOGO_TYPES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp",
                  "svg": "image/svg+xml"}

    def sniff_logo(data: bytes) -> str | None:
        """What kind of image the bytes really are (by content, not by file name)."""
        head = data[:512].lstrip()
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return "png"
        if data[:3] == b"\xff\xd8\xff":
            return "jpg"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "webp"
        if b"<svg" in data[:4096].lower() and (head.startswith(b"<") or head.startswith(b"\xef\xbb\xbf<")):
            return "svg"
        return None

    @app.route("/brand/logo")
    def brand_logo():
        """The firm's logo (public - it's shown on the sign-in page). Falls back to the built-in logo."""
        b = brand()
        fallback = redirect(url_for("static", filename="brand/logo.svg"))
        if not b.get("logo"):
            return fallback
        try:
            data = storage_load(b["logo"], os.path.join(app.instance_path, "uploads"))
        except Exception as exc:  # noqa: BLE001 - never show a broken logo
            app.logger.warning("Logo could not be read from storage (%s): %s", b["logo"], exc)
            return fallback
        kind = sniff_logo(data or b"")
        if not kind:
            app.logger.warning("Uploaded logo %s is missing or not a PNG/JPG/WEBP/SVG image", b["logo"])
            return fallback
        return Response(data, mimetype=LOGO_TYPES[kind],
                        headers={"Cache-Control": "no-cache",
                                 # SVG logos often embed their picture as data: - allow that, nothing else
                                 "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:",
                                 "X-Content-Type-Options": "nosniff"})

    def set_setting(key, value):
        s = db.session.get(Setting, key)
        if s is None:
            s = Setting(key=key)
            db.session.add(s)
        s.value = value

    @app.route("/branding", methods=["GET", "POST"])
    @admin_required
    def branding():
        if request.method == "POST":
            f = request.form
            if f.get("action") == "reset":
                for k in ("brand_name", "brand_primary", "brand_accent", "brand_logo", "brand_contact"):
                    s = db.session.get(Setting, k)
                    if s:
                        db.session.delete(s)
                db.session.commit()
                flash("Branding reset to the default.", "success")
                return redirect(url_for("branding"))
            name = (f.get("name") or "").strip()[:60]
            if name:
                set_setting("brand_name", name)
            set_setting("brand_contact", (f.get("contact") or "").strip()[:80])
            for k in ("primary", "accent"):
                v = (f.get(k) or "").strip()
                if v and HEX.match(v):
                    set_setting(f"brand_{k}", v.lower())
            fs = request.files.get("logo")
            if fs and fs.filename:
                data = fs.read()
                kind = sniff_logo(data)
                if not kind:
                    flash("That file isn't a PNG, JPG, WEBP or SVG image, so it can't be used as the logo. "
                          "Tip: export the logo as PNG (transparent background) and upload that.", "error")
                    return redirect(url_for("branding"))
                if len(data) > 2 * 1024 * 1024:
                    flash("The logo is larger than 2 MB – please use a smaller version.", "error")
                    return redirect(url_for("branding"))
                from werkzeug.datastructures import FileStorage
                clean = FileStorage(io.BytesIO(data), filename=f"logo.{kind}")
                try:
                    stored, _size, _ct = storage_save(clean, os.path.join(app.instance_path, "uploads"), allow_svg=True)
                except Exception as exc:  # noqa: BLE001
                    app.logger.warning("Logo upload failed: %s", exc)
                    flash("The logo couldn't be saved to the file storage – see the server log.", "error")
                    return redirect(url_for("branding"))
                set_setting("brand_logo", stored)
            db.session.commit()
            flash("Branding saved.", "success")
            return redirect(url_for("branding"))
        return render_template("branding.html")

    # ------------------------------------------------------------------ client data import (Excel)
    def import_dir():
        d = os.path.join(app.instance_path, "imports")
        os.makedirs(d, exist_ok=True)
        return d

    @app.route("/import")
    @admin_required
    def import_page():
        return render_template("import.html", result=None, token=None)

    @app.route("/import/template.xlsx")
    @admin_required
    def import_template_download():
        from import_template import build_template
        services = [(s.name, [t.name for t in s.templates if t.active])
                    for s in Service.query.filter_by(active=True).order_by(Service.sort_order, Service.name)]
        departments = [d.name for d in Division.query.filter_by(active=True).order_by(Division.sort_order)]
        data = build_template(services, departments, brand()["name"])
        fname = f'{brand()["name"]} client import.xlsx'.replace('"', "")
        return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"'})

    @app.route("/import/preview", methods=["POST"])
    @admin_required
    def import_preview():
        from importer import parse
        fs = request.files.get("file")
        if not fs or not fs.filename.lower().endswith((".xlsx", ".xlsm")):
            flash("Choose the filled-in import sheet (.xlsx).", "error")
            return redirect(url_for("import_page"))
        token = secrets.token_hex(12)
        path = os.path.join(import_dir(), f"{token}.xlsx")
        fs.save(path)
        result = parse(path, app.config["ALLOWED_DOMAINS"])
        session["import_token"] = token
        return render_template("import.html", result=result, token=token, filename=fs.filename)

    @app.route("/import/apply", methods=["POST"])
    @admin_required
    def import_apply():
        from importer import apply, parse
        token = request.form.get("token", "")
        if not token or token != session.get("import_token") or not token.isalnum():
            flash("The upload has expired – please upload the file again.", "error")
            return redirect(url_for("import_page"))
        path = os.path.join(import_dir(), f"{token}.xlsx")
        if not os.path.exists(path):
            flash("The upload has expired – please upload the file again.", "error")
            return redirect(url_for("import_page"))
        result = parse(path, app.config["ALLOWED_DOMAINS"])
        if not result.ok:
            return render_template("import.html", result=result, token=token, filename="(same file)")
        out = apply(result, g.user)
        db.session.commit()
        created = generate_tasks_for_period(current_period(), g.user, service_ids=out["service_ids"]) if out["service_ids"] else 0
        os.remove(path)
        session.pop("import_token", None)
        flash(f"Imported {out['staff']} staff, {out['clients']} clients and {out['services']} client services; "
              f"{created} job(s) created for {period_label(current_period())}.", "success")
        return redirect(url_for("clients"))

    # ------------------------------------------------------------------ deadline reminders
    def app_url():
        return os.environ.get("APP_URL") or request.host_url if request else os.environ.get("APP_URL", "")

    # ------------------------------------------------------------------ email (the AddFlo mailbox)
    @app.route("/email", methods=["GET", "POST"])
    @admin_required
    def email_settings():
        import addflo_mailbox
        import notify
        from mailer import mail_configured
        from models import EmailOutbox
        f = request.form
        if request.method == "POST":
            if f.get("action") == "disconnect":
                addflo_mailbox.disconnect(); db.session.commit()
                flash("Mailbox disconnected. Notification emails are no longer sent from it.", "success")
            elif f.get("action") in ("check", "recheck"):
                try:
                    st = addflo_mailbox.fetch_replies(os.environ.get("APP_URL", request.host_url), brand()["name"],
                                                      recheck=f.get("action") == "recheck")
                    notify.send_pending(app_name=brand()["name"])
                    db.session.commit()
                    flash(f"Checked the mailbox: {st['comments']} reply(ies) added as comments, {st['ignored']} ignored.", "success")
                except Exception as exc:  # noqa: BLE001
                    db.session.rollback()
                    flash(f"Couldn't read the mailbox: {exc}", "error")
            elif f.get("action") == "test":
                db.session.add(EmailOutbox(to_email=g.user.email, user_id=g.user.id, kind="test",
                                           subject=f"[{brand()['name']}] Test email",
                                           body_text="This is a test from AddFlo. Notification emails will look like this.",
                                           body_html="<p>This is a test from AddFlo. Notification emails will look like this.</p>"))
                db.session.commit()
                st = notify.send_pending(app_name=brand()["name"])
                flash(f"Test email to {g.user.email}: " + ("sent ✓" if st["sent"] else "not sent – see the log below"),
                      "success" if st["sent"] else "error")
            return redirect(url_for("email_settings"))
        from models import InboundReply
        recent = EmailOutbox.query.order_by(EmailOutbox.id.desc()).limit(40).all()
        replies = InboundReply.query.order_by(InboundReply.id.desc()).limit(40).all()
        return render_template("email_settings.html", box=addflo_mailbox.address(), connected=addflo_mailbox.connected(),
                               replies=replies,
                               smtp=mail_configured(), recent=recent,
                               example=addflo_mailbox.reply_address(123) if addflo_mailbox.address() else "")

    @app.route("/email/connect", methods=["POST"])
    @admin_required
    def mailbox_connect():
        import addflo_mailbox
        session["oauth_purpose"] = "mailbox"
        hint = (request.form.get("email") or "").strip().lower()
        return oauth.google.authorize_redirect(
            url_for("auth_callback", _external=True), scope=f"openid email {addflo_mailbox.SCOPES}",
            access_type="offline", prompt="consent select_account", **({"login_hint": hint} if hint else {}))

    def mailbox_callback():
        import addflo_mailbox
        session.pop("oauth_purpose", None)
        try:
            token = oauth.google.authorize_access_token()
        except Exception as exc:  # noqa: BLE001
            app.logger.warning("Mailbox connect failed: %s", exc)
            flash("Connecting the mailbox didn't work: " + oauth_error_message(exc), "error")
            return redirect(url_for("email_settings"))
        email = ((token.get("userinfo") or {}).get("email") or "").lower()
        granted = token.get("scope") or ""
        if not email or "gmail.send" not in granted or "gmail.modify" not in granted or not token.get("refresh_token"):
            flash("Google didn't give AddFlo access to that mailbox – try again and allow sending and reading email.", "error")
            return redirect(url_for("email_settings"))
        domains = app.config["ALLOWED_DOMAINS"]
        if domains and email.rsplit("@", 1)[-1] not in domains:
            flash(f"Use a mailbox on your firm's domain ({', '.join(domains)}), not {email}.", "error")
            return redirect(url_for("email_settings"))
        addflo_mailbox.save_connection(email, token["refresh_token"])
        db.session.commit()
        flash(f"Connected {email}. Notification emails are sent from it, and replies become comments.", "success")
        return redirect(url_for("email_settings"))

    @app.route("/cron/mail", methods=["POST"])
    def cron_mail():
        """Every few minutes (Cloud Scheduler, header X-Cron-Token): send waiting emails, turn replies into comments."""
        expected = os.environ.get("CRON_TOKEN", "")
        if not expected or not secrets.compare_digest(request.headers.get("X-Cron-Token", ""), expected):
            abort(403)
        import addflo_mailbox
        import notify
        out = {"sent": notify.send_pending(limit=200, retry_failed=True, app_name=brand()["name"])}
        try:
            out["replies"] = addflo_mailbox.fetch_replies(os.environ.get("APP_URL", request.host_url), brand()["name"])
            out["sent_after_replies"] = notify.send_pending(app_name=brand()["name"])
        except Exception as exc:  # noqa: BLE001
            db.session.rollback()
            app.logger.warning("Reading the mailbox failed: %s", exc)
            out["replies"] = {"error": str(exc)[:200]}
        return out

    @app.route("/reminders", methods=["GET", "POST"])
    @manager_required
    def reminders():
        from mailer import mail_configured
        from services import reminder_date

        if request.method == "POST":
            stats = send_deadline_reminders(today(), app_url(), brand()["name"])
            flash(f"{stats['emails']} reminder email(s) covering {stats['tasks']} job(s): "
                  f"{stats['delivered']} sent, {stats['failed']} not sent"
                  + ("" if mail_configured() else " (email isn't configured yet – logged only)") + ".",
                  "success" if stats["failed"] == 0 else "error")
            return redirect(url_for("reminders"))
        upcoming = (Task.query.filter(Task.status.in_(OPEN_STATUSES), Task.assignee_id.isnot(None),
                                      Task.due_date >= today(), Task.due_date <= today() + timedelta(days=21))
                    .order_by(Task.due_date).all())
        log = ReminderLog.query.order_by(ReminderLog.sent_at.desc()).limit(100).all()
        return render_template("reminders.html", pending=pending_reminders(today()), upcoming=upcoming, log=log,
                               reminder_date=reminder_date, mail_ok=mail_configured())

    @app.route("/cron/reminders", methods=["GET", "POST"])
    def cron_reminders():
        """Called daily by a scheduler (e.g. Google Cloud Scheduler) with header X-Cron-Token."""
        expected = os.environ.get("CRON_TOKEN", "")
        got = request.headers.get("X-Cron-Token", "")
        if not expected or not secrets.compare_digest(got, expected):
            abort(403)
        import gtasks
        # back-fill: any job due this month that wasn't created yet (safe to repeat - existing jobs are skipped)
        created = generate_tasks_for_period(current_period())
        out = send_deadline_reminders(today(), os.environ.get("APP_URL", request.host_url), brand()["name"])
        out["jobs_created"] = created
        import notify
        out["notification_emails"] = notify.send_pending(limit=500, retry_failed=True)
        try:
            out["invoice_reminders"] = gtasks.push_pending(os.environ.get("APP_URL", request.host_url))
            out["invoiced_in_gmail"] = gtasks.sync_from_google()
        except Exception as exc:  # noqa: BLE001
            app.logger.warning("Invoice reminder sync failed: %s", exc)
        return out

    @app.cli.command("send-reminders")
    def cli_send_reminders():
        """Email trainees about jobs due in 2 days (run once a day, e.g. 07:00)."""
        click.echo(send_deadline_reminders(today(), os.environ.get("APP_URL", ""), brand()["name"]))

    # ------------------------------------------------------------------ errors
    @app.errorhandler(403)
    def forbidden(e):
        return render_template("error.html", code=403, message="You don't have permission to do that."), 403

    @app.errorhandler(404)
    def not_found(e):
        return render_template("error.html", code=404, message="That page doesn't exist."), 404

    @app.errorhandler(413)
    def too_large(e):
        flash("That upload is too large – each file can be at most 10 MB.", "error")
        return redirect(request.referrer or url_for("dashboard"))

    @app.errorhandler(500)
    def server_error(e):
        # The real error and its traceback are already in the server log; give the user a reference to quote.
        ref = secrets.token_hex(3).upper()
        orig = getattr(e, "original_exception", None)
        app.logger.error("Error reference %s on %s %s: %r", ref, request.method, request.path, orig or e)
        try:
            db.session.rollback()
            return render_template("error.html", code=500,
                                   message=f"Something went wrong on our side. Please try again, and if it keeps "
                                           f"happening send the support person this reference: {ref}"), 500
        except Exception:  # noqa: BLE001 - the error page itself must never fail
            return (f"<!doctype html><meta charset=utf-8><title>Error</title><body style='font-family:sans-serif;"
                    f"padding:40px'><h1>Something went wrong</h1><p>Please go back and try again. "
                    f"Reference: <b>{ref}</b></p><p><a href='/'>Home</a></p>"), 500

    @app.errorhandler(400)
    def bad_request(e):
        return render_template("error.html", code=400, message=getattr(e, "description", "Bad request")), 400

    # ------------------------------------------------------------------ CLI
    @app.cli.command("generate")
    @click.option("--period", default=None, help="YYYY-MM (default: current month)")
    def cli_generate(period):
        """Create this month's recurring tasks (run from a scheduler on the 1st)."""
        p = period or current_period()
        click.echo(f"{generate_tasks_for_period(p)} task(s) created for {p}")

    @app.cli.command("seed")
    @click.option("--demo", is_flag=True, help="Also create demo staff, clients and activity")
    def cli_seed(demo):
        """Load default divisions and South African compliance task templates."""
        from seed import seed_defaults, seed_demo

        seed_defaults()
        click.echo("Default divisions and recurring tasks loaded.")
        if demo:
            seed_demo(today())
            from seed import seed_demo_whiteboard
            seed_demo_whiteboard(today())
            click.echo("Demo data loaded.")

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=int(os.environ.get("PORT", 5001)))
