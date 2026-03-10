# ElevenLabs Post-Call Webhook Handler

A lightweight Python Flask application designed to receive, verify, and process post-call webhooks from [ElevenLabs](https://elevenlabs.io/). This app captures data from your AI agent phone calls, saves it to a local SQLite database, and instantly sends a summary email straight to your inbox.

It's built with simplicity and deployment in mind, especially for services like [PythonAnywhere](https://www.pythonanywhere.com/).

## Features

- **✅ Secure Webhook Verification:** Uses HMAC signatures (`elevenlabs-signature`) via the official ElevenLabs Python SDK to guarantee requests genuinely come from ElevenLabs.
- **💾 Local SQLite Database:** Automatically creates and updates a `webhooks.db` SQLite database to cleanly log call durations, costs, success metrics, and transcripts.
- **✉️ Instant Email Alerts:** Uses Gmail SMTP to send plain-text email summaries of new calls, including the transcribed conversation summary and neatly formatted collected data (like name, email, time, and custom fields).
- **🚀 WSGI/PythonAnywhere Ready:** Structured specifically to avoid threading issues on WSGI servers (like PythonAnywhere's free tier).

## Prerequisites

- Python 3.8+
- An ElevenLabs account with an active Agent.
- A Gmail account with an App Password (do not use your primary password).

## Quick Setup

### 1. Clone & Set Up Environment

First, clone the repository and navigate into the folder:

```bash
git clone <repository-url>
cd elevenlabs_post-call
```

Create and activate a virtual environment:

```bash
# Windows
python -m venv venv
venv\Scripts\activate

# Mac/Linux
python3 -m venv venv
source venv/bin/activate
```

Install the required dependencies:

```bash
pip install -r requirements.txt
```

### 2. Configure Environment Variables

1. Copy the provided `.env.template` file to a new file named `.env`.

   ```bash
   cp .env.template .env
   ```

2. Open `.env` and fill in your credentials:
   - `ELEVENLABS_HMAC_KEY`: The webhook secret provided in the ElevenLabs dashboard.
   - `GMAIL_USER`: The Gmail address sending the emails.
   - `GMAIL_APP_PASSWORD`: Your 16-character Gmail App Password (no spaces needed, though the app strips them automatically).
   - `ALERT_EMAIL`: The destination email address where alerts should be sent.
   - `LOCAL_DEV`: Set to `true` to skip HMAC verification when testing locally with dummy data.

## Running Locally

To start the Flask development server:

```bash
python eleven_app.py
```

The app will run at `http://localhost:5000/`.

### Local Testing

To test the application without generating real calls, you can use the included `sample_payload.json` file.

Make sure `LOCAL_DEV=true` is set in your `.env` file to skip the signature check, then send a POST request in another terminal:

```bash
curl -X POST -H "Content-Type: application/json" -d @sample_payload.json http://localhost:5000/webhook/elevenlabs
```

If everything is configured correctly, a new SQLite database (`db/webhooks.db`) will be created and you'll receive a test email!

## Deployment (PythonAnywhere)

If you're deploying this on PythonAnywhere:

1. Ensure your WSGI file points the working directory to the path of `eleven_app.py`.
2. Ensure you have installed your requirements in your PythonAnywhere environment.
3. Keep `LOCAL_DEV=false` in production.
4. Note: The application intentionally sends emails synchronously. PythonAnywhere's free tier aggressively kills background daemon threads when the main web request finishes, which can cause asynchronous emails to silently fail.

## License

Feel free to use and modify! This is meant to be a helpful boilerplate for building integrations on top of the ElevenLabs conversational AI tooling.
