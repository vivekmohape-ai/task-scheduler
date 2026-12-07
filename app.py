import html
import json
import os
import threading
import time
from datetime import datetime, timedelta

import streamlit as st

# Secrets from Streamlit Cloud become environment variables before the engine starts.
for _k in ("DATABASE_URL", "SECRET_KEY", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "ALERT_TO"):
    try:
        if _k in st.secrets and not os.getenv(_k):
            os.environ[_k] = str(st.secrets[_k])
    except Exception:
        pass

import core  # noqa: E402

st.set_page_config(page_title="Task Scheduler", layout="wide", initial_sidebar_state="collapsed")

CSS = """
<style>
html, body, [data-testid="stAppViewContainer"], .stApp { background:#F4F5F7; color:#1E2227; }
[data-testid="stHeader"] { background:transparent; }
.block-container { max-width:1240px; padding-top:2rem; }
h1 { letter-spacing:-.02em; font-weight:650; }
.stat { background:#fff; border-radius:16px; padding:18px 20px; box-shadow:0 1px 2px rgba(20,24,30,.05),0 6px 20px rgba(20,24,30,.05); border-left:3px solid #CBD0D8; }
.stat .l { color:#5B6470; font-size:13px; } .stat .v { font-size:32px; font-weight:650; letter-spacing:-.03em; line-height:1.1; }
.stat.pending { border-color:#C75A00 } .stat.pending .v { color:#C75A00 }
.stat.completed { border-color:#15803D } .stat.completed .v { color:#15803D }
.stat.overdue { border-color:#C81E1E } .stat.overdue .v { color:#C81E1E }
.split { display:flex; height:8px; border-radius:99px; overflow:hidden; background:#EEF0F3; margin:14px 0 4px; }
.split i { display:block; height:100%; }
div[data-testid="stVerticalBlockBorderWrapper"] { background:#fff; border-radius:16px !important; border:1px solid rgba(20,24,30,.05) !important; box-shadow:0 1px 2px rgba(20,24,30,.05),0 6px 20px rgba(20,24,30,.05); }
.t-top { display:flex; justify-content:space-between; gap:12px; align-items:flex-start; flex-wrap:wrap; }
.t-title { font-size:16px; font-weight:620; letter-spacing:-.01em; } .t-title.done { text-decoration:line-through; color:#5B6470; }
.pill { display:inline-block; padding:3px 10px; border-radius:99px; font-size:12px; font-weight:600; margin-left:6px; }
.pill.pending { background:#FFF0DF; color:#C75A00 } .pill.completed { background:#E7F5EC; color:#15803D } .pill.overdue { background:#FDE8E8; color:#C81E1E }
.prio { display:inline-block; font-size:12px; font-weight:600; padding:2px 9px; border-radius:7px; border:1px solid currentColor; }
.prio.Low{color:#64748B}.prio.Medium{color:#2563EB}.prio.High{color:#7C3AED}.prio.Critical{color:#BE123C}
.desc { color:#38404A; margin:6px 0 0; }
.meta { display:flex; flex-wrap:wrap; gap:4px 22px; margin-top:10px; }
.meta div { display:flex; flex-direction:column; font-weight:540; font-size:14px; }
.meta small { font-size:11px; text-transform:uppercase; letter-spacing:.06em; color:#8A929E; font-weight:500; }
.cd { text-align:right; } .cd small { display:block; font-size:11px; text-transform:uppercase; letter-spacing:.06em; color:#8A929E; }
.cd b { font-size:24px; font-weight:650; letter-spacing:-.02em; font-variant-numeric:tabular-nums; }
.cd.pending b { color:#C75A00 } .cd.overdue b { color:#C81E1E } .cd.completed b { color:#15803D }
.bar { height:6px; background:#EEF0F3; border-radius:99px; overflow:hidden; margin-top:12px; } .bar i { display:block; height:100%; border-radius:99px; }
.mail { display:inline-block; margin-top:10px; font-size:12.5px; font-weight:540; padding:4px 10px; border-radius:9px; background:#EEF0F3; color:#5B6470; }
.mail.ok { background:#E7F5EC; color:#15803D } .mail.bad { background:#FDE8E8; color:#C81E1E } .mail.wait { background:#FFF0DF; color:#C75A00 }
.stButton > button, .stFormSubmitButton > button { border-radius:11px; font-weight:580; }
.stFormSubmitButton > button[kind="primary"], .stButton > button[kind="primary"] { background:#1E2227; border-color:#1E2227; }
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)


@st.cache_resource
def engine():
    return core.get_engine()


@st.cache_resource
def start_background_checker():
    """Checks every 30 s while this app is awake. check_overdue.py covers the times it is not."""
    eng = engine()

    def loop():
        while True:
            try:
                core.run_check(eng)
            except Exception as e:  # keep the loop alive
                print("check failed:", e)
            time.sleep(30)

    t = threading.Thread(target=loop, daemon=True, name="deadline-checker")
    t.start()
    return t


eng = engine()
start_background_checker()
creds = core.load_credentials(eng)


# ---------------------------------------------------------------- email setup
def setup_screen(existing: bool):
    _, mid, _ = st.columns([1, 2, 1])
    with mid:
        st.title("Connect your email")
        st.caption("Overdue alerts are sent from this Gmail account. One real test email goes out before anything is saved.")
        with st.form("email_setup"):
            email = st.text_input("Gmail address", value=(creds or {}).get("email", ""), placeholder="you@gmail.com")
            st.markdown("**App password** · [Create one](https://myaccount.google.com/apppasswords)")
            pw = st.text_input("App password", type="password", placeholder="abcd efgh ijkl mnop", label_visibility="collapsed")
            to = st.text_input("Send alerts to", value=(creds or {}).get("recipient", core.DEFAULT_RECIPIENT))
            go = st.form_submit_button("Save and send test email", type="primary", use_container_width=True)
        if existing and st.button("Cancel"):
            st.session_state.pop("edit_email", None)
            st.rerun()
        if go:
            pw_clean = "".join(pw.split())
            email, to = email.strip(), to.strip()
            if "@" not in email or "@" not in to:
                st.error("Enter valid email addresses.")
            elif len(pw_clean) != 16 or not pw_clean.isalpha():
                st.error("An app password is 16 letters, shown by Google in four groups of four. Your normal Gmail password will not work.")
            else:
                try:
                    with st.spinner("Sending test email…"):
                        core.verify_and_save(eng, email, pw_clean, to)
                    st.session_state.pop("edit_email", None)
                    st.toast(f"Connected. Test email sent to {to}")
                    st.rerun()
                except Exception as e:
                    st.error(core.friendly_error(e))


if creds is None or (st.session_state.get("edit_email") and not creds.get("from_secrets")):
    setup_screen(existing=creds is not None)
    st.stop()

# ---------------------------------------------------------------- header + sidebar
head_l, head_r = st.columns([3, 2])
with head_l:
    st.title("Task Scheduler")
with head_r:
    st.markdown(f"<div style='text-align:right;color:#5B6470;padding-top:22px'>{datetime.now(core.TZ).strftime('%A, %-d %B · %-I:%M %p')} {core.TZ_LABEL}</div>", unsafe_allow_html=True)

with st.sidebar:
    st.subheader("Email")
    st.write(f"Sending from **{creds['email']}**")
    st.write(f"Alerts to **{creds['recipient']}**")
    if st.button("Send test email", use_container_width=True):
        try:
            core.send_mail(creds, creds["recipient"], "[TEST] Task Scheduler email check", "This is a test message from the Task Scheduler.")
            st.success("Gmail accepted the message.")
        except Exception as e:
            st.error(core.friendly_error(e))
    if creds.get("from_secrets"):
        st.caption("Email settings come from Streamlit Secrets. Edit them there to change them.")
    elif st.button("Change email settings", use_container_width=True):
        st.session_state["edit_email"] = True
        st.rerun()
    st.divider()
    st.subheader("Storage")
    if core.is_local_file_db(eng):
        st.warning("Local file. Tasks reset when the app is redeployed or rebuilt. Add DATABASE_URL in Secrets to keep them.")
    else:
        st.success("Database connected")

# ---------------------------------------------------------------- summary
tasks = core.list_tasks(eng)
now = core.now_utc()
counts = {"pending": 0, "completed": 0, "overdue": 0, "upcoming": 0, "ontime": 0}
for t in tasks:
    s = core.status_of(t, now)
    counts[s] += 1
    if s == "pending" and (core.parse(t["deadline_at"]) - now).total_seconds() <= 86400:
        counts["upcoming"] += 1
    if s == "completed" and t["completed_at"] <= t["deadline_at"]:
        counts["ontime"] += 1
total = len(tasks)
cards = [("Total tasks", total, ""), ("Pending", counts["pending"], "pending"), ("Completed", counts["completed"], "completed"),
         ("Overdue", counts["overdue"], "overdue"), ("Due in 24 hours", counts["upcoming"], "pending")]
for col, (label, val, cls) in zip(st.columns(5), cards):
    col.markdown(f"<div class='stat {cls}'><div class='l'>{label}</div><div class='v'>{val}</div></div>", unsafe_allow_html=True)
if total:
    w = lambda n: f"{n / total * 100:.1f}%"
    rate = f"{round(counts['ontime'] / counts['completed'] * 100)}% of completed tasks were finished on time" if counts["completed"] else "No completed tasks yet"
    st.markdown(f"<div class='split'><i style='width:{w(counts['completed'])};background:#15803D'></i><i style='width:{w(counts['pending'])};background:#C75A00'></i><i style='width:{w(counts['overdue'])};background:#C81E1E'></i></div><div style='color:#5B6470;font-size:13px'>{rate}</div>", unsafe_allow_html=True)
st.write("")

tab_tasks, tab_log = st.tabs(["Tasks", "Email delivery"])

# ---------------------------------------------------------------- tasks
with tab_tasks:
    left, right = st.columns([1, 2], gap="large")

    with left:
        eid = st.session_state.get("editing")
        cur = core.get_task(eng, eid) if eid else None
        if eid and not cur:
            st.session_state.pop("editing", None)
            eid = None
        k = eid or "new"
        dl_now = (cur and core.local(cur["deadline_at"])) or (datetime.now(core.TZ) + timedelta(hours=1)).replace(second=0, microsecond=0)
        with st.container(border=True):
            st.subheader("Edit task" if cur else "Add new task")
            with st.form(f"task_form_{k}", clear_on_submit=not cur, border=False):
                title = st.text_input("Task title", value=cur["title"] if cur else "", max_chars=140)
                desc = st.text_area("Task description", value=(cur["description"] or "") if cur else "", height=80)
                prio = st.segmented_control("Priority", core.PRIORITIES, default=cur["priority"] if cur else "Medium") or "Medium"
                c1, c2 = st.columns(2)
                d = c1.date_input("Deadline date", value=dl_now.date())
                tm = c2.time_input(f"Deadline time ({core.TZ_LABEL})", value=dl_now.time().replace(second=0, microsecond=0))
                quick = st.checkbox("Due in 2 minutes (for testing)", value=False)
                who = st.text_input("Assigned to", value=(cur["assigned_to"] or "") if cur else "")
                notes = st.text_area("Additional notes", value=(cur["notes"] or "") if cur else "", height=70)
                cur_rem = [r for r, on in json.loads(cur["reminders"]).items() if on] if cur else []
                rem = st.pills("Reminders", list(core.REMINDERS), selection_mode="multi", default=cur_rem, format_func=lambda x: core.REMINDERS[x][0])
                submitted = st.form_submit_button("Save changes" if cur else "Add task", type="primary", use_container_width=True)
            if cur and st.button("Cancel editing"):
                st.session_state.pop("editing", None)
                st.rerun()
            if submitted:
                deadline = (datetime.now(core.TZ) + timedelta(minutes=2)) if quick else datetime.combine(d, tm, tzinfo=core.TZ)
                changed = not cur or core.iso(deadline) != cur["deadline_at"]
                if not title.strip():
                    st.error("Give the task a title.")
                elif changed and deadline <= datetime.now(core.TZ):
                    st.error("The deadline needs to be in the future.")
                else:
                    args = (title.strip(), desc.strip(), prio, deadline, who.strip(), notes.strip(), list(rem or []))
                    if cur:
                        core.update_task(eng, eid, *args)
                        st.session_state.pop("editing", None)
                        st.toast("Task updated")
                    else:
                        core.add_task(eng, *args)
                        st.toast("Task added")
                    st.rerun()

    with right:
        f1, f2 = st.columns([3, 2])
        flt = f1.segmented_control("Filter", ["All", "Pending", "Overdue", "Completed"], default="All", label_visibility="collapsed") or "All"
        sort = f2.selectbox("Sort", ["Deadline: soonest first", "Deadline: latest first", "Priority: highest first", "Priority: lowest first"], label_visibility="collapsed")

        @st.fragment(run_every="1s")
        def task_list(flt: str, sort: str):
            now = core.now_utc()
            items = core.list_tasks(eng)
            if flt != "All":
                items = [t for t in items if core.status_of(t, now) == flt.lower()]
            key = {"Deadline: soonest first": (lambda t: t["deadline_at"], False), "Deadline: latest first": (lambda t: t["deadline_at"], True),
                   "Priority: highest first": (lambda t: (core.PRIORITY_RANK[t["priority"]], t["deadline_at"]), True),
                   "Priority: lowest first": (lambda t: (core.PRIORITY_RANK[t["priority"]], t["deadline_at"]), False)}[sort]
            items.sort(key=key[0], reverse=key[1])
            if not items:
                st.info("No tasks yet. Add the first one." if not core.list_tasks(eng) else "Nothing in this view.")
                return
            notices = core.overdue_notice(eng)
            for t in items:
                s = core.status_of(t, now)
                dl = core.parse(t["deadline_at"])
                rem_s = (dl - now).total_seconds()
                late = s == "completed" and t["completed_at"] > t["deadline_at"]
                total_s = max((dl - core.parse(t["created_at"])).total_seconds(), 1)
                pct = 100 if s == "completed" else min(100, max(0, (1 - rem_s / total_s) * 100))
                color = {"pending": "#C75A00", "completed": "#15803D", "overdue": "#C81E1E"}[s]
                label = "Completed late" if late else s.capitalize()
                cd_label = "Finished" if s == "completed" else "Overdue by" if s == "overdue" else "Time remaining"
                cd_val = ("Late" if late else "On time") if s == "completed" else core.fmt_span(rem_s)
                mail = ""
                n = notices.get(t["id"])
                if n and (s == "overdue" or late):
                    txt, cls = {"sent": (f"Email sent · {core.fmt_time(n['sent_at'])}" if n["sent_at"] else "Email sent", "ok"),
                                "failed": (f"Email failed: {n['error']}", "bad"), "skipped": ("No email, task was completed", "")}.get(n["status"], ("Email queued · not sent yet", "wait"))
                    mail = f"<div class='mail {cls}'>{html.escape(txt)}</div>"
                e = html.escape
                meta = (f"<div><small>Created</small>{core.fmt_date(t['created_at'])}</div>"
                        f"<div><small>Deadline</small>{core.fmt_date(t['deadline_at'])}, {core.fmt_time(t['deadline_at'])} {core.TZ_LABEL}</div>"
                        + (f"<div><small>Assigned to</small>{e(t['assigned_to'])}</div>" if t["assigned_to"] else "")
                        + (f"<div><small>Completed</small>{core.fmt_date(t['completed_at'])}, {core.fmt_time(t['completed_at'])}</div>" if t["completed_at"] else ""))
                desc_html = f"<p class='desc'>{e(t['description'])}</p>" if t["description"] else ""
                notes_html = f"<p class='desc' style='color:#5B6470'>{e(t['notes'])}</p>" if t["notes"] else ""
                done_cls = "done" if s == "completed" else ""
                with st.container(border=True):
                    st.markdown(
                        f"<div class='t-top'><div><span class='t-title {done_cls}'>{e(t['title'])}</span>"
                        f"<span class='pill {s}'>{label}</span> <span class='prio {t['priority']}'>{t['priority']}</span>"
                        f"{desc_html}<div class='meta'>{meta}</div>{notes_html}{mail}</div>"
                        f"<div class='cd {s}'><small>{cd_label}</small><b>{cd_val}</b></div></div>"
                        f"<div class='bar'><i style='width:{pct:.1f}%;background:{color}'></i></div>", unsafe_allow_html=True)
                    b1, b2, b3 = st.columns([2, 1, 1])
                    if b1.button("Reopen" if s == "completed" else "Mark complete", key=f"done_{t['id']}", use_container_width=True):
                        core.set_completed(eng, t["id"], s != "completed")
                        st.rerun()
                    if b2.button("Edit", key=f"edit_{t['id']}", use_container_width=True):
                        st.session_state["editing"] = t["id"]
                        st.rerun()
                    if st.session_state.get("confirm_delete") == t["id"]:
                        if b3.button("Delete?", key=f"del_{t['id']}", type="primary", use_container_width=True):
                            core.delete_task(eng, t["id"])
                            st.session_state.pop("confirm_delete", None)
                            st.rerun()
                    elif b3.button("Delete", key=f"del_{t['id']}", use_container_width=True):
                        st.session_state["confirm_delete"] = t["id"]
                        st.rerun()

        task_list(flt, sort)

# ---------------------------------------------------------------- email log
with tab_log:
    rows = core.notifications(eng)
    if not rows:
        st.info("Nothing has crossed its deadline yet.")
    else:
        kinds = {"overdue": "Overdue"} | {k: v[0] for k, v in core.REMINDERS.items()}
        st.dataframe(
            [{"Task": r["title"] or "(deleted)", "Type": kinds.get(r["kind"], r["kind"]),
              "Deadline": f"{core.fmt_date(r['deadline_at'])}, {core.fmt_time(r['deadline_at'])}",
              "Status": r["status"].capitalize(), "Sent at": f"{core.fmt_date(r['sent_at'])}, {core.fmt_time(r['sent_at'])}" if r["sent_at"] else "",
              "Attempts": r["attempts"], "Error": r["error"] or ""} for r in rows],
            use_container_width=True, hide_index=True)
    with st.expander("Email template"):
        sample = {"title": "Sample task title", "description": "Sample description", "priority": "High", "deadline_at": core.iso(core.now_utc())}
        subj, body = core.overdue_email(sample)
        st.code(f"To: {creds['recipient']}\nSubject: {subj}\n\n{body}", language=None)
