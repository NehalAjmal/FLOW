<div align="center">

<img src="frontend/macos/Runner/Assets.xcassets/AppIcon.appiconset/app_icon_128.png" alt="FLOW app icon" width="88" height="88" />

# FLOW

**Stop tracking time. Start tracking you.**

An AI-powered cognitive alignment system that adapts work sessions to behavioral signals, personal focus rhythms and user-defined intent.

![Python](https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![Flutter](https://img.shields.io/badge/Desktop-Flutter-02569B?style=flat-square&logo=flutter&logoColor=white)
![MySQL](https://img.shields.io/badge/Database-MySQL-4479A1?style=flat-square&logo=mysql&logoColor=white)
![Gemini](https://img.shields.io/badge/AI-Gemini-6366f1?style=flat-square&logo=googlegemini&logoColor=white)
![Status](https://img.shields.io/badge/Status-Experimental%20Beta-a16207?style=flat-square)

Built by **Team Error 011** · Hacknovate 7.0

[Features](#features) · [Architecture](#architecture) · [Quick start](#quick-start) · [Validation](#validation)

</div>

---

## Why FLOW?

Time spent at a desk is not necessarily time spent working effectively. A person can remain in front of a screen while struggling to concentrate, repeatedly switching contexts, becoming fatigued, or continuing beyond a useful point of focus.

Conventional productivity tools primarily measure time, tasks and output. FLOW explores a different question: **is the way a person is working aligned with what they intended to do?**

FLOW combines desktop activity, optional webcam-derived signals, personal session history and task context to estimate changes in focus and suggest timely interventions. Its purpose is to support the user's decisions, not to diagnose health conditions or measure employee performance.

## How it works

1. **Set an intention.** Choose a task, its cognitive demand and a planned session duration.
2. **Observe signals.** A separate local agent samples behavioral activity and, when enabled, camera-derived features.
3. **Estimate state.** The backend combines available evidence with personalized rhythm and intervention models.
4. **Respond.** FLOW can recommend a break or offer contextual assistance, with controls for accepting, snoozing, dismissing and reviewing interventions.
5. **Learn.** Completed sessions and feedback contribute to user-specific patterns and future recommendations.

## Features

### Adaptive focus and intervention engine

- Personalized ultradian-inspired focus cycles and capacity forecasts.
- Behavioral signals including typing activity, idle duration, application category and context switching.
- Intent-aware state estimation, adaptive intervention thresholds and explainable decision snapshots.
- Break suggestions, snoozing, quiet hours, overrides, feedback and post-break ratings.
- Missing or unavailable signals are treated as such rather than presented as measured values.

### Local sensing and experimental biometrics

- A separate local WebSocket agent with pairing and session-scoped sensing.
- Platform-specific foreground application tracking through Win32 and Quartz, with a best-effort Linux tracker using xdotool.
- Optional MediaPipe/OpenCV-based facial landmark and eye-aspect-ratio processing.
- Experimental webcam pulse estimation using remote photoplethysmography (rPPG), signal resampling, detrending, a Hann window, FFT and confidence filtering.
- Behavioral tracking uses activity counts and application categories rather than recording typed text or collecting window titles.

### Personal workspace

- Flutter desktop interface for Windows and macOS.
- Live session controls, pause/resume, session history and replay.
- Personal focus patterns, daily and monthly insights and forecasts.
- Calendar context and Gemini-assisted task support where configured and consented.
- Focus DNA export, account settings and data management.

### Security and privacy

- JWT authentication, hashed refresh-token storage, token rotation and revocation.
- Role-based access, ownership checks, login rate limiting, administrator MFA and audit logging mechanisms.
- Versioned consent scopes for behavioral monitoring, camera, calendar, LLM and team aggregation.
- Team analytics designed to suppress small-group aggregates; admin aggregate metrics require at least five consenting members.
- Personal data summary, export and account deletion endpoints.
- Optional beta-study uploads are disabled by default in ordinary installations. Configured study builds send participant-coded session counts, times and ratings; the study uploader excludes task text, window titles, raw keystroke logs, camera data, names and email addresses.

These controls are under active development and do not constitute a security certification or a guarantee against all unauthorized access.

## Architecture

```mermaid
flowchart LR
    subgraph DEVICE[User device]
        U[Flutter desktop client]
        A[Local sensor agent]
        B[Behavioral activity]
        C[Optional camera features]
        B --> A
        C --> A
        A <-->|Paired local WebSocket| U
    end
    subgraph BACKEND[FastAPI backend]
        R[REST API and session events]
        P[Authentication and consent]
        E[State estimation and interventions]
        L[Personalized learning and insights]
        R --> P --> E
        E --> L
    end
    U <-->|HTTP / SSE| R
    L <--> DB[(SQLAlchemy database)]
    R <--> DB
    E -.->|Configured AI assistance| G[Gemini API]
    R -.->|Configured calendar context| CAL[Google Calendar]
```

The diagram describes the logical architecture. The desktop client communicates with the separate sensor agent over a local connection and forwards session signals to the backend. Availability of individual integrations depends on configuration, permissions and platform support.

### Decision pipeline

```mermaid
flowchart TD
    A[Task intent and available signals] --> B[Behavioral and rhythm features]
    B --> C[State estimation and score fusion]
    C --> D[Personal thresholds and intervention policy]
    D --> E{Intervention warranted?}
    E -->|No| F[Continue session]
    E -->|Yes| G[Explain and offer intervention]
    G --> H[User response and break feedback]
    F --> I[Session history]
    H --> I
    I --> J[Personalized learning]
    J -.-> D
```

## Technology stack

| Layer | Technologies |
|---|---|
| Desktop client | Flutter, Dart, Riverpod, go_router |
| API | Python 3.11, FastAPI, Uvicorn, Pydantic |
| Persistence | SQLAlchemy, MySQL, SQLite for tests and packaged beta configurations |
| AI and numerical processing | Gemini API, NumPy, MediaPipe, OpenCV |
| Local sensing | pynput, WebSockets, Win32, Quartz, xdotool (best effort) |
| Identity and access | PyJWT, bcrypt, TOTP, Google OAuth integration |
| Testing and packaging | pytest, Flutter Test, GitHub Actions, desktop beta packaging |

## Repository structure

```text
FLOW/
├── .env.example              # Local configuration template
├── Backend/
│   ├── main.py               # FastAPI entry point and route registration
│   ├── config.py             # Environment-backed settings
│   ├── setup.py              # Database initialization and model download
│   ├── create_team.py        # Team provisioning and admin key generation
│   ├── agent/                # Local sensor agent and pairing protocol
│   ├── engine/               # Cognitive state and decision components
│   ├── ml_models/            # Camera fatigue and rPPG processing
│   ├── learning/             # Personalized learning
│   ├── sessions/             # Session processing and signal ingestion
│   ├── session_control/      # Session lifecycle controls
│   ├── interventions/        # Intervention logic and explanation
│   ├── auth/                 # Authentication, MFA and rate limiting
│   ├── consent/              # Versioned consent scopes
│   ├── privacy/              # Personal data management
│   ├── admin/                # Administrative services and audit logging
│   ├── team/                 # Team operations
│   ├── db_models/            # SQLAlchemy models
│   ├── migrations/           # Database migration helpers
│   ├── insights/             # Personal analytics and forecasts
│   ├── study/                # Configured beta-study reporting
│   └── tests/                # Backend regression tests
├── frontend/
│   ├── lib/                  # Flutter application
│   ├── test/                 # Flutter test suite
│   ├── .fvmrc                # Flutter SDK version
│   └── CONTRACT_NOTES.md      # Frontend/backend API contract notes
├── beta/                     # Desktop beta packaging
└── .github/workflows/        # Build automation
```

## Quick start

### Prerequisites

- Python 3.11 and pip
- Flutter SDK 3.50.0 (the version recorded in `frontend/.fvmrc`)
- MySQL for the regular developer setup
- Windows desktop build tools or Xcode and CocoaPods on macOS
- Optional: webcam and appropriate camera/input-monitoring permissions
- Optional: Gemini API key and Google OAuth configuration for the relevant integrations

### 1. Clone and configure

```bash
git clone https://github.com/NehalAjmal/FLOW.git
cd FLOW
cp .env.example .env
```

On Windows PowerShell, use `Copy-Item .env.example .env` instead of `cp` if preferred.

Generate a strong development JWT secret:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Edit the root `.env` file with your own values:

```dotenv
DATABASE_URL=mysql+pymysql://YOUR_USER:YOUR_PASSWORD@localhost:3306/flow_db
JWT_SECRET_KEY=YOUR_GENERATED_SECRET
GEMINI_API_KEY=none
GOOGLE_CLIENT_ID=none
```

Replace the integration placeholders with real credentials only when you intend to use those features. The configuration currently expects these fields to be present. Keep study configuration unset for ordinary development.

### 2. Install and initialize the backend

From the repository root:

```bash
python3.11 -m venv venv
source venv/bin/activate
python -m pip install -r Backend/requirements.txt
cd Backend
python setup.py
```

On Windows, create the environment with `py -3.11 -m venv venv` and activate it with `.\venv\Scripts\Activate.ps1` before installing dependencies.

Ensure MySQL is running and the configured database account can create or access the database. The setup script initializes the database and tables and attempts to download required vision assets.

For team development only, provision a team and keep the generated admin key private:

```bash
python create_team.py "Your team name"
```

Start the API:

```bash
python -m uvicorn main:app --host 127.0.0.1 --port 8002
```

- Swagger UI: <http://127.0.0.1:8002/docs>
- Health check: <http://127.0.0.1:8002/api/ping>

### 3. Start the local sensor agent

Open another terminal, activate the same virtual environment, and navigate to `Backend/`:

```bash
python -m agent.main
```

The agent listens on `ws://127.0.0.1:8765` and prints a short-lived pairing code. Pair the desktop client with the agent when prompted. Grant OS permissions only for features you choose to enable.

### 4. Launch the desktop client

From the repository root in a separate terminal:

```bash
cd frontend
flutter pub get
flutter run -d macos --dart-define=FLOW_API_URL=http://127.0.0.1:8002
```

For Windows, replace `macos` with `windows`.

For development-only mock scenarios and the developer panel, use `--dart-define=FLOW_DEV=true`. Do not enable this flag in a release build.

See [frontend/README.md](frontend/README.md) and [frontend/CONTRACT_NOTES.md](frontend/CONTRACT_NOTES.md) for client configuration and API contracts.

## API overview

The API registers both legacy routes and `/api/v1` routes used by the desktop client. The following is a representative subset; consult the running OpenAPI documentation for request schemas and complete endpoint coverage.

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/ping` | Backend availability |
| POST | `/api/v1/auth/login` | Account sign-in |
| POST | `/api/v1/auth/refresh` | Refresh token exchange |
| POST | `/api/v1/auth/mfa/verify` | Administrator MFA verification |
| GET | `/api/v1/auth/me` | Current account profile |
| GET / PUT | `/api/v1/consent` / `/api/v1/consent/{scope}` | Consent retrieval and updates |
| POST | `/api/v1/session/start` | Start a work session |
| GET | `/api/v1/session/active` | Active session retrieval |
| GET | `/api/v1/session/status` | Session status |
| GET | `/api/v1/session/stream` | Live session event stream |
| POST | `/api/v1/session/{id}/end` | End a session |
| GET | `/api/v1/user/dashboard` | Personal dashboard |
| GET | `/api/v1/user/patterns` | Learned patterns |
| GET | `/api/v1/me/data-summary` | Personal data summary |
| GET | `/api/v1/admin/dashboard` | Administrative aggregate dashboard |

## Validation

Run backend regression tests from `Backend/` with the development environment activated. Explicit test-only configuration prevents accidentally using the normal database or enabling beta-study uploads:

```bash
DATABASE_URL='sqlite://' JWT_SECRET_KEY='test-only-secret-not-for-production-12345' \
GEMINI_API_KEY='test-only' GOOGLE_CLIENT_ID='test-only' \
STUDY_URL='' STUDY_TOKEN='' PARTICIPANT_CODE='' \
python -m pytest tests/ -q
```

On PowerShell, set the corresponding `$env:` variables before invoking pytest.

From `frontend/`:

```bash
flutter pub get
flutter analyze
flutter test
flutter test --dart-define=FLOW_DEV=true
```

### Recorded integration baseline

Local integration validation on 17 December 2026, against reconciliation commit [`ff22616`](https://github.com/NehalAjmal/FLOW/commit/ff22616) (source tree identical to the audited `main` commit):

| Check | Recorded result |
|---|---|
| Backend regression tests (SQLite) | 590 passed |
| Standard Flutter tests | 218 passed |
| Flutter static analysis | No issues reported |
| Development-mode Flutter tests | Known layout overflow failures; not fully passing |
| Physical camera and platform runtime | Further validation required |

These are historical local results, not live CI badges, a complete security audit, clinical validation or a guarantee that subsequent commits pass.

## Research and limitations

FLOW is an experimental cognitive alignment and productivity-support system. It explores personalized focus rhythms, behavioral deviations, adaptive interventions and non-contact physiological signal estimation.

- Webcam-based estimates depend on lighting, motion, camera quality and signal availability. They are not medical measurements.
- Personalized insights require sufficient session history; new users may have limited forecasts and patterns.
- Runtime consent withdrawal, hardware sensing, desktop permissions and release packaging require continued platform-specific verification.
- Security controls require further review before deployment beyond a trusted development or controlled beta environment. Do not expose the local API directly to untrusted networks.
- AI and calendar integrations depend on external service availability and configured credentials. Review consent and data-sharing implications before enabling them.

## Contributing

FLOW originated at Hacknovate 7.0 as a collaborative project by **Team Error 011**. Contributions span the backend, learning and explainability engine, sensing architecture, Flutter application, security, privacy and integration testing.

Use focused feature branches and pull requests. Preserve the API contract, avoid unrelated changes and run the relevant regression tests before proposing a merge. Never commit credentials, personal session data or private study artifacts.

See the [repository contributors](https://github.com/NehalAjmal/FLOW/graphs/contributors) and [commit history](https://github.com/NehalAjmal/FLOW/commits/main/) for individual contributions.

---

<div align="center">

**Your brain. Your rhythm. Your FLOW.**

Team Error 011 · Hacknovate 7.0 · 2026

</div>
