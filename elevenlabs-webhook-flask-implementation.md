# Tutorial: ElevenLabs Post-Call Webhook with Flask on PythonAnywhere

Receive an email alert every time an ElevenLabs AI voice agent finishes a call.
This tutorial builds the endpoint from scratch, deploys it on PythonAnywhere (free tier),
and stores every call in SQLite.

```mermaid
sequenceDiagram
    participant Caller as Caller
    participant EL as ElevenLabs
    participant Flask as Your Flask App
    participant DB as SQLite DB
    participant Gmail as Gmail
    participant Dev as You (developer)

    Caller->>EL: voice call
    EL->>EL: transcribes + analyses call
    EL->>Flask: POST /webhook/elevenlabs (HMAC signed)
    Flask->>Flask: verify HMAC signature
    Flask->>DB: save call record
    Flask->>Gmail: send email alert
    Gmail-->>Dev: email alert arrives
    Flask-->>EL: 200 OK
```

---

## What you will build

```
POST /webhook/elevenlabs
  ↳ verifies HMAC signature
  ↳ inserts call record into SQLite
  ↳ sends you an email alert via Gmail
  ↳ returns 200 {"status": "ok"}
```

Stack: **Flask · python-dotenv · elevenlabs SDK · SQLite · smtplib (Gmail)**

---

> ### What is HMAC?
>
> **Hash-based Message Authentication Code (HMAC)** is a way to verify that a
> request actually came from ElevenLabs (and was not tampered with) by using a
> shared secret key combined with a cryptographic hash of the request body.
> ElevenLabs signs every webhook POST with a secret you configure. Your endpoint
> re-computes the signature from the raw body and the same secret; if the two
> values match, the request is authentic.
>
> One ElevenLabs env var is used in this tutorial:
>
> - `ELEVENLABS_HMAC_KEY`: the webhook signing secret generated when you create the webhook. It is used both to instantiate the SDK client and to verify the HMAC signature on every incoming request.

---

## Prerequisites

| Requirement | Notes |
|---|---|
| Python 3.13 | Up to version 3.13 works |
| PythonAnywhere account | free tier is enough |
| ElevenLabs account | any plan with a voice agent |
| Gmail account | needs an App Password (see step 3) |

---

## Step 1: Project structure

```
my_project/
├── app.py
├── requirements.txt
├── .env                  ← never commit this
└── db/                   ← created automatically at runtime
```

---

## Step 2: Install dependencies

```bash
pip install flask python-dotenv elevenlabs
```

**`requirements.txt`**

```
flask
python-dotenv
elevenlabs
```

---

## Step 3: Gmail App Password

Gmail blocks plain-password access from scripts. You need an **App Password**:

1. Go to your Google Account → **Security**. (<https://myaccount.google.com/security>)
2. Enable **2-Step Verification** if not already on.
3. Use the **search bar at the top** of the page and type **"App Passwords"**.
4. Choose app: *Mail*, device: *Other* (name it "flask-webhook") → **Generate**.
5. Copy the 16-character password; you will use it in `.env`.

> **Why not smtp2go?**
> smtp2go requires a verified sending domain, which adds extra setup for a simple
> tutorial. Gmail App Passwords work immediately.
> If you upgrade to a PythonAnywhere paid plan you can also use a transactional
> email service (smtp2go, Mailgun, etc.) via their HTTP API. Paid plans unblock
> outbound SMTP ports, or you can POST to the provider's REST API on port 443.

---

## Step 4: Environment variables

Create `.env` in the project root. **Never commit this file.**

```dotenv
# ElevenLabs
# Webhook signing secret from Workspace Settings -> Webhooks.
# Used to verify the HMAC signature on every incoming request.
ELEVENLABS_HMAC_KEY=your_webhook_secret         # set after step 6

# Gmail
GMAIL_USER=you@gmail.com
GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx          # 16-char app password
ALERT_EMAIL=you@gmail.com                       # where alerts are sent
GMAIL_SMTP_PORT=465                             # Port 465 for local dev, 587 for PythonAnywhere

# Local development only; skips HMAC verification
# LOCAL_DEV=true
```

Add `.env` to `.gitignore`:

```
.env
db/
__pycache__/
```

---

## Step 5: The Flask app

**`app.py`**

```python
import os
import json
import sqlite3
import smtplib
from email.message import EmailMessage
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, request, jsonify
from dotenv import load_dotenv
from elevenlabs.client import ElevenLabs


# ── Path setup ──────────────────────────────────────────────────────────────
# Path(__file__).parent is required when running under a WSGI server
# (e.g. PythonAnywhere). The working directory under WSGI is '/', not the
# app folder, so bare load_dotenv() and relative paths will silently fail.
current_directory = Path(__file__).parent
load_dotenv(current_directory / ".env")

# ── App & clients ────────────────────────────────────────────────────────────
app = Flask(__name__)
# ELEVENLABS_HMAC_KEY is the webhook signing secret.
# It is passed to the SDK client here, and then used inside construct_event() to verify signatures.
el_client = ElevenLabs(api_key=os.getenv("ELEVENLABS_HMAC_KEY", ""))


# ── SQLite ───────────────────────────────────────────────────────────────────
DB_PATH = current_directory / "db" / "webhooks.db"

def init_db():
    """Create the calls table if it does not exist."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS calls (
            id                          INTEGER PRIMARY KEY AUTOINCREMENT,
            received_at                 TEXT,
            event_timestamp             TEXT,
            conversation_id             TEXT,
            agent_id                    TEXT,
            user_id                     TEXT,
            status                      TEXT,
            call_duration_secs          INTEGER,
            cost                        INTEGER,
            call_successful             TEXT,
            transcript_summary          TEXT,
            evaluation_criteria_results TEXT,
            data_collection_results     TEXT,
            raw_payload                 TEXT
        )
    """)
    con.commit()
    con.close()

init_db()


# ── Email helpers ─────────────────────────────────────────────────────────────
def _format_data_collected(data: dict) -> str:
    """Extract key fields from data_collection_results as clean bullet lines."""
    keys = ["name", "email", "preferred_time", "message"]
    lines = []
    for k in keys:
        if k in data:
            val = data[k]
            value = val.get("value", "") if isinstance(val, dict) else val
            if value:
                lines.append(f"  - {k.replace('_', ' ').capitalize()}: {value}")
    return "\n".join(lines) if lines else "  (none)"


def send_alert_email(conversation_id, event_ts_str, call_successful,
                     transcript_summary, data_collected,
                     agent_id, user_id, call_duration_secs, cost):
    """Send a plain-text alert email via Gmail SMTP with an App Password."""
    gmail_user     = os.getenv("GMAIL_USER", "")
    gmail_password = os.getenv("GMAIL_APP_PASSWORD", "")
    recipient      = os.getenv("ALERT_EMAIL", "")

    # Use caller name in subject if available, fall back to conversation_id
    caller_name = ""
    if isinstance(data_collected.get("name"), dict):
        caller_name = data_collected["name"].get("value", "")
    subject_name = caller_name if caller_name else conversation_id



    body = f"""Date:            {event_ts_str}
Call Result:     {call_successful.capitalize()}
Duration:        {call_duration_secs}s
Cost:            {cost} credits

Summary
-------
{transcript_summary}

Data Collected
--------------
{_format_data_collected(data_collected)}

---
Conversation ID: {conversation_id}
Agent ID:        {agent_id}
User ID:         {user_id}
"""

    msg = EmailMessage()
    msg["Subject"] = f"New AI Call from {subject_name}"
    msg["From"]    = gmail_user
    msg["To"]      = recipient
    msg.set_content(body)

    try:
        # Gmail uses port 587 with STARTTLS.
        # PythonAnywhere FREE tier allows Gmail SMTP on port 587.
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=10) as smtp:
            smtp.ehlo()
            smtp.starttls()
            smtp.login(gmail_user, gmail_password)
            smtp.send_message(msg)
    except Exception as e:
        app.logger.error("Email send failed: %s", e)

# ── Webhook route ─────────────────────────────────────────────────────────────
@app.route("/webhook/elevenlabs", methods=["POST"])
def elevenlabs_webhook():
    # Read raw body first (required for HMAC verification)
    raw_body = request.get_data(as_text=True)

    # HMAC signature verification via ElevenLabs SDK.
    # Set LOCAL_DEV=true in .env to skip this during local testing.
    if not os.getenv("LOCAL_DEV", "").lower() == "true":
        try:
            # construct_event takes positional args only; do NOT use kwargs
            el_client.webhooks.construct_event(
                raw_body,
                request.headers.get("elevenlabs-signature", ""),
                os.getenv("ELEVENLABS_HMAC_KEY", ""),
            )
        except Exception as e:
            app.logger.error(
                "HMAC FAIL | sig=%s | secret_len=%d | err=%s",
                request.headers.get("elevenlabs-signature", "MISSING"),
                len(os.getenv("ELEVENLABS_HMAC_KEY", "")),
                str(e),
            )
            return jsonify({"error": "Unauthorized"}), 401

    # Parse and validate payload
    payload = json.loads(raw_body)
    if not payload or "data" not in payload:
        return jsonify({"error": "Invalid payload"}), 400

    data     = payload["data"]
    analysis = data.get("analysis", {})
    metadata = data.get("metadata", {})

    raw_ts = payload.get("event_timestamp", 0)
    event_ts_str = (
        datetime.fromtimestamp(raw_ts, tz=timezone.utc)
        .strftime("%B %d, %Y at %I:%M %p UTC")
    )
    received_at = datetime.now(timezone.utc).isoformat()

    conversation_id    = data.get("conversation_id", "")
    agent_id           = data.get("agent_id", "")
    user_id            = data.get("user_id", "")
    status             = data.get("status", "")
    call_duration_secs = metadata.get("call_duration_secs", None)
    cost               = metadata.get("cost", None)
    call_successful    = analysis.get("call_successful", "")
    transcript_summary = analysis.get("transcript_summary", "")
    evaluation_results = analysis.get("evaluation_criteria_results", {})
    data_collected     = analysis.get("data_collection_results", {})

    # Persist to SQLite
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        INSERT INTO calls (
            received_at, event_timestamp, conversation_id, agent_id,
            user_id, status, call_duration_secs, cost,
            call_successful, transcript_summary,
            evaluation_criteria_results, data_collection_results, raw_payload
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        received_at, event_ts_str, conversation_id, agent_id,
        user_id, status, call_duration_secs, cost,
        call_successful, transcript_summary,
        json.dumps(evaluation_results), json.dumps(data_collected),
        json.dumps(payload),
    ))
    con.commit()
    con.close()

    # Send email alert (synchronous; do NOT use a daemon thread;
    # WSGI workers on free tier will kill the thread before it completes)
    send_alert_email(
        conversation_id, event_ts_str, call_successful,
        transcript_summary, data_collected,
        agent_id, user_id, call_duration_secs, cost,
    )

    return jsonify({"status": "ok"}), 200


if __name__ == "__main__":
    app.run(debug=True)
```

---

## Step 6: Configure the ElevenLabs webhook

1. Log in to **ElevenLabs** → click your avatar (top-right) → **Workspace Settings**.
2. Open the **Webhooks** tab → **Create webhook**.
3. Fill in:
   - **Name**: anything descriptive, e.g. `post-call-alert`
   - **URL**: `https://yourusername.pythonanywhere.com/webhook/elevenlabs`
   - **Events**: check `post_call_transcription_completed`
   - **HMAC Authentication**: enable it, then copy the generated secret.
4. Paste the secret into `.env` as `ELEVENLABS_HMAC_KEY=...`.
5. Assign this webhook to your agent:
   - Go to your **Agent** → **Advanced** → **Webhook** → select the one you just created.

> The webhook fires once per call, after transcription is complete.
> The signature header sent by ElevenLabs is `elevenlabs-signature`.
>
> **Credential reminder:**
>
> - `ELEVENLABS_HMAC_KEY`: the signing secret generated on this screen; paste it into `.env` now.

---

## Step 7: Deploy to PythonAnywhere (free tier)

### 7a. Upload files

Use the **Files** tab in PythonAnywhere to upload `app.py`, `requirements.txt`,
and `.env` into a folder like `/home/yourusername/my_project/`.

Or use **Bash** to clone from GitHub:

```bash
git clone https://github.com/yourusername/my_project.git
cd my_project
pip install -r requirements.txt --user
```

### 7b. Create a Web app

1. **Web** tab → **Add a new web app** → Manual configuration → Python 3.10.
2. Set **Source code**: `/home/yourusername/my_project`
3. Set **Working directory**: `/home/yourusername/my_project`

### 7c. Edit the WSGI file

Open the WSGI config file linked in the Web tab. Replace the entire content with:

```python
import sys
sys.path.insert(0, '/home/yourusername/my_project')

from app import app as application   # noqa
```

> The `Path(__file__).parent` pattern in `app.py` handles paths correctly
> regardless of WSGI working directory; you do not need to `os.chdir()`.

### 7d. Reload

Click **Reload** in the Web tab. Check the error log if the app does not start.

---

## Step 8: Local testing

Add `LOCAL_DEV=true` to `.env` locally; this skips HMAC verification so you can
test without a real ElevenLabs signature.

Send a test POST with curl (PowerShell):

```powershell
$body = Get-Content -Raw .\sample_payload.json
Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:5000/webhook/elevenlabs `
  -ContentType "application/json" `
  -Body $body
```

Or with curl (bash/macOS):

```bash
curl -X POST http://127.0.0.1:5000/webhook/elevenlabs \
  -H "Content-Type: application/json" \
  -d @sample_payload.json
```

**`sample_payload.json`** (minimal):

```json
{
  "type": "post_call_transcription",
  "event_timestamp": 1700000000,
  "data": {
    "conversation_id": "test-conv-001",
    "agent_id": "test-agent-001",
    "user_id": "test-user-001",
    "status": "done",
    "metadata": {
      "call_duration_secs": 120,
      "cost": 45
    },
    "analysis": {
      "call_successful": "success",
      "transcript_summary": "The caller asked about pricing.",
      "data_collection_results": {
        "name":           { "value": "Jane Smith" },
        "email":          { "value": "jane@example.com" },
        "preferred_time": { "value": "Tuesday afternoon" },
        "message":        { "value": "Interested in the premium plan." }
      }
    }
  }
}
```

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `load_dotenv()` loads nothing | WSGI cwd is `/`, not the app folder | Use `load_dotenv(Path(__file__).parent / ".env")` |
| 401 Unauthorized on every call | Wrong secret or env var not loaded | Check `ELEVENLABS_HMAC_KEY` in PA env / `.env` |
| Email never arrives | App Password wrong / 2FA not enabled | Regenerate App Password; ensure 2FA is on |
| DB schema mismatch after column change | `CREATE TABLE IF NOT EXISTS` won't ALTER | Delete `db/webhooks.db` and reload |
| `construct_event` TypeError | Called with keyword args | Use positional args only |
