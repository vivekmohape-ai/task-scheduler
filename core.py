"""Shared engine: database, deadline checks, Gmail sending.

Used by the Streamlit app (app.py) and by the headless checker (check_overdue.py),
so both behave the same way. Everything except the Gmail address, app password and
recipient is fixed here in code.
"""
import base64
import hashlib
import html as _html
import json
import os
import smtplib
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import create_engine, text

# ---------- fixed settings ----------
TZ_NAME = "Asia/Kolkata"
TZ = ZoneInfo(TZ_NAME)
TZ_LABEL = "IST"
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
DEFAULT_RECIPIENT = "ashish@anotheridea.in"
APP_URL = "https://tasks-scheduler.streamlit.app/"
PRIORITIES = ["Low", "Medium", "High", "Critical"]
PRIORITY_RANK = {p: i for i, p in enumerate(PRIORITIES)}
REMINDERS = {"h1": ("1 hour before", -3600), "m30": ("30 minutes before", -1800),
             "at": ("At the deadline", 0), "after": ("1 hour after", 3600)}
REMINDER_WINDOW = timedelta(minutes=10)   # a reminder missed by more than this is skipped
STALE_CLAIM = timedelta(minutes=10)       # a crashed sender's claim is released after this
MAX_ATTEMPTS = 5

SCHEMA = [
    """create table if not exists tasks (
        id text primary key, title text not null, description text, priority text not null,
        assigned_to text, notes text, created_at text not null, deadline_at text not null,
        completed_at text, status text not null default 'pending', reminders text not null default '{}')""",
    """create table if not exists notifications (
        id text primary key, task_id text not null, kind text not null, deadline_at text not null,
        status text not null default 'pending', attempts integer not null default 0, error text,
        created_at text not null, claimed_at text, sent_at text,
        unique (task_id, kind, deadline_at))""",
    "create table if not exists settings (key text primary key, value text not null)",
]


# ---------- time helpers ----------
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def local(s: str) -> datetime:
    return parse(s).astimezone(TZ)


def fmt_date(s: str) -> str:
    return local(s).strftime("%d %b %Y")


def fmt_time(s: str) -> str:
    return local(s).strftime("%-I:%M %p")


def fmt_span(seconds: float) -> str:
    t = int(abs(seconds))
    d, h, m, sec = t // 86400, t % 86400 // 3600, t % 3600 // 60, t % 60
    if d:
        return f"{d}d {h}h {m:02d}m"
    if h:
        return f"{h}h {m:02d}m {sec:02d}s"
    return f"{m:02d}m {sec:02d}s"


# ---------- database ----------
def get_engine(url: str | None = None):
    url = url or os.getenv("DATABASE_URL") or "sqlite:///tasks.db"
    for old in ("postgres://", "postgresql://"):
        if url.startswith(old):
            url = "postgresql+psycopg2://" + url[len(old):]
    kwargs = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    eng = create_engine(url, **kwargs)
    with eng.begin() as con:
        for stmt in SCHEMA:
            con.execute(text(stmt))
    return eng


def is_local_file_db(engine) -> bool:
    return engine.dialect.name == "sqlite"


def list_tasks(engine) -> list[dict]:
    with engine.connect() as con:
        return [dict(r) for r in con.execute(text("select * from tasks")).mappings()]


def get_task(engine, task_id: str) -> dict | None:
    with engine.connect() as con:
        r = con.execute(text("select * from tasks where id=:i"), {"i": task_id}).mappings().first()
    return dict(r) if r else None


def add_task(engine, title, description, priority, deadline: datetime, assigned_to, notes, reminders: list[str]) -> str:
    tid = uuid.uuid4().hex
    with engine.begin() as con:
        con.execute(text(
            "insert into tasks (id,title,description,priority,assigned_to,notes,created_at,deadline_at,status,reminders) "
            "values (:id,:t,:d,:p,:a,:n,:c,:dl,'pending',:r)"),
            dict(id=tid, t=title, d=description, p=priority, a=assigned_to, n=notes, c=iso(now_utc()),
                 dl=iso(deadline), r=json.dumps({k: True for k in reminders})))
    return tid


def update_task(engine, task_id, title, description, priority, deadline: datetime, assigned_to, notes, reminders):
    with engine.begin() as con:
        con.execute(text(
            "update tasks set title=:t, description=:d, priority=:p, assigned_to=:a, notes=:n, deadline_at=:dl, "
            "reminders=:r, status=case when completed_at is not null then 'completed' "
            "when :dl <= :now then 'overdue' else 'pending' end where id=:id"),
            dict(id=task_id, t=title, d=description, p=priority, a=assigned_to, n=notes, dl=iso(deadline),
                 r=json.dumps({k: True for k in reminders}), now=iso(now_utc())))


def set_completed(engine, task_id: str, done: bool):
    with engine.begin() as con:
        if done:
            con.execute(text("update tasks set completed_at=:n, status='completed' where id=:i"), {"n": iso(now_utc()), "i": task_id})
        else:
            con.execute(text("update tasks set completed_at=null, status=case when deadline_at <= :n then 'overdue' else 'pending' end where id=:i"),
                        {"n": iso(now_utc()), "i": task_id})


def delete_task(engine, task_id: str):
    with engine.begin() as con:
        con.execute(text("delete from notifications where task_id=:i"), {"i": task_id})
        con.execute(text("delete from tasks where id=:i"), {"i": task_id})


def status_of(task: dict, now: datetime | None = None) -> str:
    if task["completed_at"]:
        return "completed"
    return "overdue" if parse(task["deadline_at"]) <= (now or now_utc()) else "pending"


def notifications(engine) -> list[dict]:
    with engine.connect() as con:
        rows = con.execute(text(
            "select n.*, t.title from notifications n left join tasks t on t.id=n.task_id order by n.created_at desc")).mappings()
        return [dict(r) for r in rows]


def overdue_notice(engine) -> dict[str, dict]:
    """task_id -> the overdue notification for that task's current deadline."""
    with engine.connect() as con:
        rows = con.execute(text(
            "select n.* from notifications n join tasks t on t.id=n.task_id "
            "where n.kind='overdue' and n.deadline_at=t.deadline_at")).mappings()
        return {r["task_id"]: dict(r) for r in rows}


# ---------- credentials (only three things come from the user) ----------
def _fernet() -> Fernet:
    secret = os.getenv("SECRET_KEY")
    if not secret:
        p = Path(".secret_key")
        if p.exists():
            secret = p.read_text().strip()
        else:
            secret = Fernet.generate_key().decode()
            p.write_text(secret)
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def _put(con, key: str, value: str):
    con.execute(text("insert into settings (key,value) values (:k,:v) on conflict (key) do update set value=excluded.value"), {"k": key, "v": value})


def save_credentials(engine, email: str, app_password: str, recipient: str):
    data = {"email": email, "password": _fernet().encrypt(app_password.encode()).decode(),
            "recipient": recipient, "verified_at": iso(now_utc())}
    with engine.begin() as con:
        _put(con, "gmail", json.dumps(data))


def credentials_from_env() -> dict | None:
    """Streamlit/GitHub secrets: GMAIL_ADDRESS, GMAIL_APP_PASSWORD, ALERT_TO (optional)."""
    email = (os.getenv("GMAIL_ADDRESS") or "").strip()
    pw = "".join((os.getenv("GMAIL_APP_PASSWORD") or "").split())
    if not email or not pw:
        return None
    return {"email": email, "password": pw, "recipient": (os.getenv("ALERT_TO") or DEFAULT_RECIPIENT).strip(), "from_secrets": True}


def load_credentials(engine) -> dict | None:
    env = credentials_from_env()
    if env:
        return env
    with engine.connect() as con:
        row = con.execute(text("select value from settings where key='gmail'")).first()
    if not row:
        return None
    data = json.loads(row[0])
    try:
        data["password"] = _fernet().decrypt(data["password"].encode()).decode()
    except (InvalidToken, ValueError):
        return None   # key changed or lost: ask for the app password again
    return data


# ---------- email ----------
def html_version(body: str) -> str:
    """Same text as the plain email, plus a button that opens the app."""
    paras = []
    for p in body.split("\n\n"):
        lines = _html.escape(p).split("\n")
        lines = [f"<strong>{l.split(': ', 1)[0]}:</strong> {l.split(': ', 1)[1]}" if ": " in l and l.split(": ", 1)[0] in
                 ("Task", "Description", "Priority", "Deadline", "Current Status") else l for l in lines]
        paras.append('<p style="margin:0 0 14px;line-height:1.55">' + "<br>".join(lines) + "</p>")
    button = (f'<table role="presentation" cellspacing="0" cellpadding="0" style="margin:22px 0 6px"><tr>'
              f'<td style="background:#1E2227;border-radius:10px"><a href="{APP_URL}" target="_blank" '
              f'style="display:inline-block;padding:13px 26px;color:#ffffff;font-weight:600;font-size:15px;'
              f'text-decoration:none;font-family:Arial,Helvetica,sans-serif">Open Task Scheduler</a></td></tr></table>')
    return ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;color:#1E2227;max-width:560px">'
            + "".join(paras) + button + "</div>")


def send_mail(creds: dict, to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = creds["email"]
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body + f"\n\nOpen Task Scheduler: {APP_URL}")
    msg.add_alternative(html_version(body), subtype="html")
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
        s.starttls()
        s.login(creds["email"], creds["password"])
        s.send_message(msg)


def friendly_error(e: Exception) -> str:
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return "Gmail rejected the login. Use the 16-letter app password, not your normal password."
    if isinstance(e, (smtplib.SMTPConnectError, TimeoutError, OSError)):
        return f"Could not reach Gmail: {e}"
    return str(e)[:300]


def verify_and_save(engine, email: str, app_password: str, recipient: str, mailer=send_mail) -> None:
    """Sends a real test email first. Saves only if Gmail accepts it. Raises on failure."""
    creds = {"email": email, "password": app_password}
    mailer(creds, recipient, "[SETUP] Task Scheduler email is connected",
           "Gmail accepted this message. Overdue-task alerts will now be sent from this account.")
    save_credentials(engine, email, app_password, recipient)


def overdue_email(t: dict) -> tuple[str, str]:
    body = (
        "Hi Ashish,\n\n"
        "This is an automated reminder that the following task has crossed its deadline and is still incomplete.\n\n"
        f"Task: {t['title']}\n\n"
        f"Description: {t['description'] or '-'}\n\n"
        f"Priority: {t['priority']}\n\n"
        f"Deadline: {fmt_date(t['deadline_at'])} at {fmt_time(t['deadline_at'])} {TZ_LABEL}\n\n"
        "Current Status: OVERDUE\n\n"
        "Please review and complete this task as soon as possible.\n\n"
        "This is an automated notification from the Task Scheduler."
    )
    return f"[TASK OVERDUE] {t['title']}", body


def reminder_email(t: dict, kind: str) -> tuple[str, str]:
    when = {"h1": "in 1 hour", "m30": "in 30 minutes", "at": "now", "after": "1 hour ago"}[kind]
    body = (
        "Hi Ashish,\n\n"
        f"Reminder: the task below is due {when}.\n\n"
        f"Task: {t['title']}\n\nPriority: {t['priority']}\n\n"
        f"Deadline: {fmt_date(t['deadline_at'])} at {fmt_time(t['deadline_at'])} {TZ_LABEL}\n\n"
        "This is an automated notification from the Task Scheduler."
    )
    return f"[REMINDER] {t['title']}", body


# ---------- the deadline check ----------
_QUEUE = ("insert into notifications (id,task_id,kind,deadline_at,created_at) values (:id,:t,:k,:dl,:c) "
          "on conflict (task_id,kind,deadline_at) do nothing")


def run_check(engine, mailer=send_mail, now: datetime | None = None) -> dict:
    """One pass. Safe to run from several places at once: the unique key stops duplicate
    notifications and the claim step stops two senders from mailing the same one."""
    now = now or now_utc()
    stamp = iso(now)
    out = {"overdue": 0, "sent": 0, "failed": 0, "skipped": 0}

    with engine.begin() as con:
        late = con.execute(text("select id, deadline_at from tasks where completed_at is null and deadline_at <= :n"), {"n": stamp}).mappings().all()
        for t in late:
            con.execute(text("update tasks set status='overdue' where id=:i and status<>'overdue'"), {"i": t["id"]})
            res = con.execute(text(_QUEUE), dict(id=uuid.uuid4().hex, t=t["id"], k="overdue", dl=t["deadline_at"], c=stamp))
            out["overdue"] += res.rowcount or 0
        for t in con.execute(text("select id, deadline_at, reminders from tasks where completed_at is null")).mappings().all():
            for kind, on in json.loads(t["reminders"] or "{}").items():
                if on and kind in REMINDERS:
                    due = parse(t["deadline_at"]) + timedelta(seconds=REMINDERS[kind][1])
                    if due <= now <= due + REMINDER_WINDOW:
                        con.execute(text(_QUEUE), dict(id=uuid.uuid4().hex, t=t["id"], k=kind, dl=t["deadline_at"], c=stamp))

    creds = load_credentials(engine)
    if not creds:
        return out   # notifications stay queued until the app password is added

    with engine.connect() as con:
        queued = con.execute(text(
            "select n.id, n.kind, n.deadline_at, t.title, t.description, t.priority, t.completed_at "
            "from notifications n join tasks t on t.id=n.task_id "
            "where n.status in ('pending','failed','sending')")).mappings().all()

    for n in queued:
        with engine.begin() as con:
            if n["completed_at"]:   # finished in the meantime: no email
                con.execute(text("update notifications set status='skipped' where id=:i and status<>'sent'"), {"i": n["id"]})
                out["skipped"] += 1
                continue
            claimed = con.execute(text(
                "update notifications set status='sending', claimed_at=:now, attempts=attempts+1 where id=:i and "
                "(status='pending' or (status='failed' and attempts<:max) or (status='sending' and claimed_at<:stale))"),
                dict(now=stamp, i=n["id"], max=MAX_ATTEMPTS, stale=iso(now - STALE_CLAIM))).rowcount
        if claimed != 1:
            continue
        subject, body = overdue_email(dict(n)) if n["kind"] == "overdue" else reminder_email(dict(n), n["kind"])
        try:
            mailer(creds, creds["recipient"], subject, body)
            with engine.begin() as con:
                con.execute(text("update notifications set status='sent', sent_at=:s, error=null where id=:i"), {"s": iso(now_utc()), "i": n["id"]})
            out["sent"] += 1
        except Exception as e:
            with engine.begin() as con:
                con.execute(text("update notifications set status='failed', error=:e where id=:i"), {"e": friendly_error(e), "i": n["id"]})
            out["failed"] += 1
    return out
