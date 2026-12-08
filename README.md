

# Ovoza

Uzbek speech-to-text. Record in the browser or upload a file, get the text
back. Three transcriptions without an account, then sign up.

```
browser ──POST /jobs──▶ web (FastAPI)
                          │  writes audio to disk, measures it,
                          │  checks the limits, queues a row
                          ▼
                     ┌─────────┐
                     │  jobs   │  Postgres
                     └─────────┘
                          ▲  SELECT … FOR UPDATE SKIP LOCKED
                          │
                       worker ──▶ transcription backend
browser ◀─GET status──  web
```

The web process never calls the backend. It accepts audio, decides whether the
caller is allowed to send it, and returns. A separate worker picks the job up,
submits it, and polls until there is an answer. That split is why closing the
tab does not abandon a transcription, and why a slow backend cannot tie up a
request handler.

## Running it

Requires **Python 3.11+**, **PostgreSQL 14+** and **ffmpeg**.

ffmpeg is not optional. Audio recorded in a browser arrives as a WebM stream
whose header usually carries no duration, so the length has to be decoded
rather than read — and the length is what decides whether a visitor is inside
their free allowance.

```bash
# 1. dependencies
python -m venv .venv
.venv/Scripts/activate        # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

# 2. ffmpeg
winget install Gyan.FFmpeg    # Debian/Ubuntu: sudo apt install ffmpeg

# 3. database
createdb ovoza

# 4. configuration
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"   # SECRET_KEY
# then set DATABASE_URL, STT_API_URL and STT_API_KEY in .env

# 5. schema
alembic upgrade head

# 6. run both processes
uvicorn app.main:app --reload       # terminal one
python -m app.worker                # terminal two
```

Then open <http://localhost:8000>.

`GET /healthz` reports whether ffmpeg was found, which is the first thing to
check when uploads start failing.

## How the limits work

Transcription is billed per minute upstream, so an open endpoint is an open
bill. Four checks run on every upload, cheapest first, and **all of them are
decided on the server**:

| Check | Default | What it stops |
| --- | --- | --- |
| Audio length | 60 s guest, 10 min signed in | One huge file draining the budget |
| Free trials | 3 per device | Casual repeat use without signing up |
| Per-address daily cap | 12 jobs | Clearing cookies to mint a new device |
| Account balance | 10 min at sign-up | A signed-in account spending without limit |
| Whole-service daily minutes | 120 | Everything else, as a backstop |

Free trials are counted in the `devices` table against a signed, HttpOnly
cookie — never in the browser, where anyone with devtools could reset them.
Clearing cookies does hand out a fresh device; that is what the per-address cap
is for.

Tune every one of these in `.env` without touching code.

## Accounts and the minute balance

A signed-in account spends from a balance of minutes. The minutes are **held
when a job is accepted**, not when it finishes: checking at the start and
charging at the end leaves a window where the work is already done and the
balance has since gone. A job that produces no transcript is refunded, once —
retries do not pay out again.

No balance ever moves on its own. Every movement writes a row to
`ledger_entries` in the same transaction, recording the amount, the resulting
balance, the reason, the job it belongs to and, for a grant, which
administrator made it. The number on the account is a cache of that ledger, so
any balance can be explained. The account row is locked for the length of a
change, so two uploads arriving together cannot both read the same balance and
both find it sufficient.

### The administrator

Set `ADMIN_EMAIL` in `.env` **before** registering that address; it is read at
sign-up, so editing it later promotes nobody. The admin pages live under
`/admin`:

- what the service has spent in the last day, against its budget, and what
  recently failed — the two things worth opening a dashboard for
- the accounts, their balances and their last week's usage, with a form to add
  minutes
- every transcription, filterable by status, for when somebody reports a
  problem

To anyone who is not an administrator, those pages return 404 rather than 403:
an account that may not use them has no business learning they exist.

## Layout

```
app/
  main.py            app wiring, middleware, error pages
  config.py          settings, all from the environment
  models.py          users, devices, jobs
  security.py        password hashing, signed cookies, CSRF
  deps.py            who is asking, and from where
  worker.py          claim → submit → poll
  routers/           pages, auth, jobs
  services/
    audio.py         duration and format normalisation via ffmpeg
    quotas.py        the limits above
    stt/
      base.py        the contract a backend implements
      hosted.py      a backend reached over HTTP
      registry.py    which one is active
  templates/ static/
migrations/          alembic
tests/
```

### Replacing the transcription backend

`services/stt/base.py` defines two methods: submit audio, poll for a result.
A provider is a transport — it does not touch the database and knows nothing
about retries, so swapping one for another (an in-house model, say) means
writing one class and adding a line to `registry.PROVIDERS`. No caller
changes.

## Tests

```bash
pytest
```

The suite needs no database and no network: SQLAlchemy builds its engine
lazily and the backend is faked at the HTTP boundary. It covers the
translation of a backend's answers into the application's own vocabulary, the
difference between a transport failure and a failed transcription, and every
quota rule.

## Security notes

- Passwords are hashed with Argon2id and re-hashed on sign-in when the
  parameters change.
- The session cookie is signed and HttpOnly; it carries a user id and nothing
  else.
- Every state-changing form carries a CSRF token, checked against a cookie.
- Uploaded audio is written outside the static directory and served only
  through the application, so a stored file cannot be fetched by guessing a
  URL. Jobs are addressed by a random public id, not a counter.
- The uploaded filename is never used as a path: only its extension is read,
  and only from a fixed list.
- Sign-in reports one message for every failure, so the form cannot be used to
  discover which addresses are registered.
- No credential is in this repository. `.env` is gitignored.


##Demo



https://github.com/user-attachments/assets/9521b564-95f5-442e-87ca-ca63d4d0a5bf


