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
                lines.append(
                    f"  - {k.replace('_', ' ').capitalize()}: {value}")
    return "\n".join(lines) if lines else "  (none)"


def send_alert_email(conversation_id, event_ts_str, call_successful,
                     transcript_summary, data_collected,
                     agent_id, user_id, call_duration_secs, cost):
    """Send a plain-text alert email via Gmail SMTP with an App Password."""
    gmail_user = os.getenv("GMAIL_USER", "")
    gmail_password = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "")
    recipient = os.getenv("ALERT_EMAIL", "")
    smtp_port = int(os.getenv("GMAIL_SMTP_PORT", "587"))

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
    msg["From"] = gmail_user
    msg["To"] = recipient
    msg.set_content(body)

    try:
        if smtp_port == 465:
            # Port 465 uses Implicit SSL
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as smtp:
                smtp.login(gmail_user, gmail_password)
                smtp.send_message(msg)
        else:
            # Port 587 (or others) uses explicit STARTTLS
            with smtplib.SMTP("smtp.gmail.com", smtp_port, timeout=10) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.login(gmail_user, gmail_password)
                smtp.send_message(msg)

        print(
            f"Alert email sent for conversation {conversation_id} successfully.")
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
    else:
        print("Skipping HMAC signature during local dev testing")

    # Parse and validate payload
    payload = json.loads(raw_body)
    if not payload or "data" not in payload:
        return jsonify({"error": "Invalid payload"}), 400

    data = payload["data"]
    analysis = data.get("analysis", {})
    metadata = data.get("metadata", {})

    raw_ts = payload.get("event_timestamp", 0)
    event_ts_str = (
        datetime.fromtimestamp(raw_ts, tz=timezone.utc)
        .strftime("%B %d, %Y at %I:%M %p UTC")
    )
    received_at = datetime.now(timezone.utc).isoformat()

    conversation_id = data.get("conversation_id", "")
    agent_id = data.get("agent_id", "")
    user_id = data.get("user_id", "")
    status = data.get("status", "")
    call_duration_secs = metadata.get("call_duration_secs", None)
    cost = metadata.get("cost", None)
    call_successful = analysis.get("call_successful", "")
    transcript_summary = analysis.get("transcript_summary", "")
    evaluation_results = analysis.get("evaluation_criteria_results", {})
    data_collected = analysis.get("data_collection_results", {})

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
