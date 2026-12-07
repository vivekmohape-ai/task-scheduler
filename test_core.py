import os, tempfile
from datetime import timedelta
os.chdir(tempfile.mkdtemp())
os.environ["SECRET_KEY"] = "test-secret"
import core
from core import *
eng = get_engine("sqlite:///t.db")
sent = []
def mail(creds, to, s, b): sent.append((to, s, b))
now = now_utc()
def mk(title, delta, **k): return add_task(eng, title, "desc", "High", now + timedelta(**delta), "me", "", k.get("rem", []))
late, future, early, flaky = mk("late", dict(minutes=-1)), mk("future", dict(hours=1)), mk("early", dict(minutes=-1)), mk("flaky", dict(minutes=-1))
set_completed(eng, early, True)

# no credentials yet: queued, nothing sent, nothing lost
r = run_check(eng, mail); assert r["sent"] == 0 and not sent
assert load_credentials(eng) is None

# bad login is refused and nothing is saved
def bad(*a): raise smtplib.SMTPAuthenticationError(535, b"no")
import smtplib
try: verify_and_save(eng, "me@gmail.com", "abcdefghijklmnop", "ashish@anotheridea.in", bad); assert False
except smtplib.SMTPAuthenticationError as e: assert "app password" in friendly_error(e)
assert load_credentials(eng) is None
verify_and_save(eng, "me@gmail.com", "abcdefghijklmnop", "ashish@anotheridea.in", mail)
assert sent[-1][1].startswith("[SETUP]"); sent.clear()
c = load_credentials(eng); assert c["password"] == "abcdefghijklmnop" and c["recipient"] == "ashish@anotheridea.in"
with eng.connect() as con: assert "abcdefgh" not in con.execute(text("select value from settings")).scalar()

# queued mail goes out once, repeated passes add nothing
for _ in range(3): run_check(eng, mail)
subs = sorted(s for _, s, _ in sent)
assert subs == ["[TASK OVERDUE] flaky", "[TASK OVERDUE] late"], subs
assert all(to == "ashish@anotheridea.in" for to, _, _ in sent)
body = [b for _, s, b in sent if s.endswith("late")][0]
assert "Current Status: OVERDUE" in body and "IST" in body and "Hi Ashish," in body
notes = {n["title"]: n for n in notifications(eng)}
assert notes["late"]["status"] == "sent" and notes["late"]["sent_at"] and "early" not in notes and "future" not in notes
assert get_task(eng, late)["status"] == "overdue" and status_of(get_task(eng, future)) == "pending"

# failures are recorded and retried, still one email in the end
sent.clear(); t2 = mk("retry", dict(minutes=-1))
def down(*a): raise OSError("network down")
r = run_check(eng, down); assert r["failed"] == 1
n = [x for x in notifications(eng) if x["title"] == "retry"][0]; assert n["status"] == "failed" and "network down" in n["error"]
run_check(eng, mail); run_check(eng, mail); assert [s for _, s, _ in sent] == ["[TASK OVERDUE] retry"]

# a second sender cannot grab a notification that is already claimed
t3 = mk("claimed", dict(minutes=-1))
run_check(eng, lambda *a: None)  # sends it
with eng.begin() as con:
    con.execute(text("update notifications set status='sending', claimed_at=:n where task_id=:t"), {"n": iso(now_utc()), "t": t3})
sent.clear(); run_check(eng, mail); assert not sent
with eng.begin() as con:   # stale claim (crashed sender) is released
    con.execute(text("update notifications set claimed_at=:n where task_id=:t"), {"n": iso(now_utc() - timedelta(hours=1)), "t": t3})
run_check(eng, mail); assert len(sent) == 1

# completing late, before the email leaves, cancels it
t4 = mk("lastminute", dict(minutes=-1))
run_check(eng, mail, now=now) if False else None
with eng.begin() as con: con.execute(text("update settings set key='gmail_off' where key='gmail'"))
sent.clear(); run_check(eng, mail); set_completed(eng, t4, True)
with eng.begin() as con: con.execute(text("update settings set key='gmail' where key='gmail_off'"))
run_check(eng, mail); assert not [s for _, s, _ in sent if "lastminute" in s]

# new deadline => new cycle
sent.clear(); update_task(eng, late, "late", "desc", "High", now_utc() + timedelta(hours=2), "me", "", [])
assert get_task(eng, late)["status"] == "pending"; run_check(eng, mail); assert not sent

# reminders: fire inside their window only, once
t5 = add_task(eng, "remind", "", "Low", now_utc() + timedelta(minutes=30, seconds=-5), "", "", ["m30", "h1"])
sent.clear(); run_check(eng, mail); run_check(eng, mail)
assert [s for _, s, _ in sent] == ["[REMINDER] remind"], sent   # m30 due now; h1 is long past -> skipped
# time helpers
assert fmt_span(90061) == "1d 1h 01m" and fmt_span(3725) == "1h 02m 05s"
assert local("2026-11-21T04:45:00Z").strftime("%H:%M") == "10:15"
print("core tests passed")
