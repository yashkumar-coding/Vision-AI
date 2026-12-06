# VISION AI

**See Beyond. Understand Everything.**

VISION AI is a local-first FastAPI application for multimodal conversations with Google's Gemini API. It supports user-chosen username and password accounts, text and image prompts, private image storage, SQLite conversation history, Markdown answers, and a responsive command-center interface. Google OAuth is not used; the Google SDK dependency is only for Gemini.

## Requirements

- Windows 10 or later
- Python 3.11 or later (Python 3.12 recommended)
- A Google Gemini API key for AI responses

The app's core pages, account flow, conversation history, and settings load without an API key. Sending prompts requires a working key.

## Install and run on Windows

Open PowerShell in the project directory:

```powershell
cd "E:\VISION AI"
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

If PowerShell blocks virtual-environment activation, use the interpreter directly instead:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Configure Gemini

1. Create a Gemini API key in [Google AI Studio](https://aistudio.google.com/apikey).
2. Open `.env` and set `VISION_API_KEY` to that key. Do not commit `.env` or paste the key into frontend code.
3. Generate a persistent cookie-signing secret:

   ```powershell
   .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

4. Copy the generated value into `.env` as `SECRET_KEY=...`. Keep it private and unchanged between restarts so sessions remain valid.
5. `SESSION_COOKIE_SECURE=auto` uses secure cookies on HTTPS and ordinary cookies on local HTTP. Set it to `true` when HTTPS terminates at a reverse proxy; set it to `false` only for local HTTP development.
6. Optionally set `GEMINI_MODEL`. The default is `gemini-4-hydrogen`, Google's current general-purpose multimodal model. You can override it with another model available to your API key.

`GEMINI_API_KEY` is also accepted as an alias for `VISION_API_KEY`. The application never returns the API key to the browser. The Settings panel reports whether a key is configured; Gemini connectivity is only confirmed when a request succeeds.

## Start the application

From the project directory with the virtual environment active:

```powershell
uvicorn main:app --reload
```

Or without activating the environment:

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --reload
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The first visitor is directed to registration, where they choose a unique username and password; subsequent visitors sign in with those credentials. Usernames must be 3–50 characters and may contain letters, numbers, dots, underscores, and hyphens. The interactive API reference is available at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

## Deploy a demo to GitHub and Vercel

This project includes a Vercel FastAPI entrypoint (`main.py`). Use a private GitHub repository unless you intend to publish the source. `.env`, the local SQLite database, and uploaded files are excluded from Git.

1. Push the project to a GitHub repository and import that repository in Vercel.
2. In Vercel Project Settings → Environment Variables, add:
   - `VISION_API_KEY`: your Gemini API key.
   - `SECRET_KEY`: a long random value generated with `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
   - `SESSION_COOKIE_SECURE`: `true`.
   - `GEMINI_MODEL`: optional; defaults to `gemini-4-hydrogen`.
3. Deploy the project. Vercel detects the FastAPI app in `main.py`.

For this demo configuration, SQLite and uploads are written under `/tmp` when running on Vercel. Vercel function storage is ephemeral and may be isolated between instances, so accounts, chat history, and images can disappear. Do not use this configuration for real users or important data; use a persistent database and object storage for production.

## Features

- **Multimodal Gemini chat:** asks questions about text, images, screenshots, diagrams, and documents visible in images.
- **Context-aware conversations:** each request includes at most the latest 20 saved messages, including prior images still available on disk.
- **Persistent history:** conversations and messages are stored in `vision_ai.db`; titles are created from the first prompt and can be renamed.
- **Conversation controls:** create, search, rename, delete, regenerate an answer, and clear all history.
- **Image handling:** JPG, PNG, WEBP, and BMP uploads are validated by decoding the file, limited to 10 MB, and stored outside the public static directory.
- **Private image delivery:** images are served only to the authenticated owner of the conversation.
- **Markdown and code:** model output is rendered with a server-side allowlist sanitizer; response and code copy buttons are available.
- **Settings:** displays the configured model and key status, offers local theme choices, and clears history.
- **Username/password authentication:** user-chosen unique usernames, password confirmation, bcrypt password hashes, username-only sign-in, timed sessions, and logout. Registration does not ask for email, phone, or verification.
- **Authentication safeguards:** HttpOnly and SameSite=Lax signed cookies, Secure cookies over HTTPS, time-limited sessions, and a per-IP limit of five failed sign-ins per 15 minutes.
- **Legacy database migration:** on startup, the app migrates existing password hashes and conversation history, removes legacy email/password columns from the SQLite user table, and preserves account IDs and chat ownership.

## Data and privacy

- `.env` contains secrets and is excluded from Git.
- `vision_ai.db` stores account and conversation records.
- Existing usernames and password hashes are retained when the database migrates; old email values are removed from the user table.
- New uploads are stored in `data\uploads` and are not exposed through the public static mount.
- Prompts and attached images are sent to Google Gemini when you submit them for AI processing. Avoid submitting sensitive information unless appropriate for your use case.
- This project is intended for local development. Before exposing it to a network, deploy behind HTTPS, configure a durable `SECRET_KEY`, configure trusted proxy headers correctly, and use an appropriate production server configuration. The built-in login limiter is in-process; use a shared rate-limit store when deploying multiple workers or replicas.

## Run tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The tests use an isolated in-memory SQLite database and a mocked Gemini service; they do not send prompts or images to Google.

## Project layout

```text
VISION AI/
├── main.py
├── database.py
├── services/
│   ├── gemini_service.py
│   ├── image_validation.py
│   └── markdown_renderer.py
├── templates/
│   ├── index.html
│   ├── login.html
│   └── register.html
├── static/
│   ├── app.js
│   ├── command-center.css
│   └── style.css
├── tests/
├── .env.example
├── requirements.txt
└── vision_ai.db
```
