# Task Scheduler (Streamlit)

Add tasks with deadlines. If a task is still open when its deadline passes, an email goes to the alert address.
The only things you type in the app are the **Gmail address**, the **app password** and **who gets the alerts**.
Everything else (Gmail server, timezone Asia/Kolkata, email template) is in `core.py`.

## Deploy
1. Push this folder to a GitHub repo.
2. On share.streamlit.io, create an app from the repo with `app.py` as the main file.
3. Open the app, enter the Gmail address and app password. A real test email is sent before anything is saved.
   (Google only offers app passwords once 2-step verification is on.)

## Make it reliable (recommended)
Streamlit Cloud puts idle apps to sleep and wipes local files on redeploy. Two fixes:

1. **Free Postgres** (Supabase or Neon). Copy its connection string into the app's *Secrets*:
   ```
   DATABASE_URL = "postgresql://..."
   SECRET_KEY   = "any-long-random-string"
   ```
2. **Scheduled checker** so emails go out when nobody has the app open. In the GitHub repo add two
   *Actions secrets* with the same `DATABASE_URL` and `SECRET_KEY`. The workflow in
   `.github/workflows/check-overdue.yml` then runs `check_overdue.py` every 10 minutes.

Without these, alerts only go out while the app is awake.

## Run locally
```
pip install -r requirements.txt
streamlit run app.py
python test_core.py
```
