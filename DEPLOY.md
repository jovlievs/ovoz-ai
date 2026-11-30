# Deploying Ovoza

Written for: whoever is putting this on a server — assumes Ubuntu or Debian,
a domain pointing at it, and root access.

Two processes, one database, nginx in front. Nothing else.

```
internet ──▶ nginx :443 ──▶ uvicorn :8000 (127.0.0.1)
                 │                 │
                 │                 ▼
                 └─ /static     Postgres ◀── worker
```

---

## 1. System packages

```bash
sudo apt update
sudo apt install -y python3-venv python3-pip postgresql nginx ffmpeg certbot python3-certbot-nginx
```

**ffmpeg is not optional.** Audio recorded in a browser arrives as a WebM
stream whose header usually carries no duration, so the length has to be
decoded rather than read — and the length decides whether a visitor is inside
their allowance. Without ffmpeg every upload is refused.

## 2. A user and a place to live

The service runs as its own user with no login shell, so a flaw in it does
not reach the rest of the machine.

```bash
sudo adduser --system --group --home /srv/ovoza --shell /usr/sbin/nologin ovoza
sudo mkdir -p /srv/ovoza
sudo chown ovoza:ovoza /srv/ovoza
```

## 3. The code

```bash
sudo -u ovoza git clone <your-repo-url> /srv/ovoza
cd /srv/ovoza
sudo -u ovoza python3 -m venv .venv
sudo -u ovoza .venv/bin/pip install -r requirements.txt
```

## 4. The database

```bash
sudo -u postgres psql -c "CREATE USER ovoza WITH PASSWORD 'pick-a-strong-one';"
sudo -u postgres psql -c "CREATE DATABASE ovoza OWNER ovoza;"
```

## 5. Configuration

```bash
sudo -u ovoza cp .env.example .env
sudo -u ovoza .venv/bin/python -c "import secrets; print(secrets.token_urlsafe(48))"
sudo -u ovoza nano .env
sudo chmod 600 .env
```

Fill in:

| Setting | Value |
| --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://ovoza:<password>@127.0.0.1:5432/ovoza` |
| `SECRET_KEY` | the string you just generated — **a new one, not the development key** |
| `ALLOWED_HOSTS` | `ovoza.example,www.ovoza.example` |
| `STT_API_URL`, `STT_API_KEY` | your transcription endpoint and key |
| `ADMIN_EMAIL` | the address you will register with |
| `SUPPORT_TELEGRAM` | where users ask for more minutes |
| `DEBUG` | `false` |

If the password contains `@ : / # ? %`, percent-encode it in the URL —
`@` is `%40`, and so on.

`ALLOWED_HOSTS` matters: left empty, the app answers to any `Host` header,
which lets another domain be pointed at your server and served as if it were
yours.

### Which secrets to copy and which to make new

Your development `.env` and the server's are not the same file and should not
hold the same values.

| Setting | On the server |
| --- | --- |
| `SECRET_KEY` | **Generate a new one.** It signs session and device cookies. Sharing it means a cookie minted on your laptop is valid in production. |
| `DATABASE_URL` password | **New.** The server's database is a different database. |
| `STT_API_KEY` | **Copy** — it is the same upstream account. Issue a separate key for the server if your provider allows it, so one can be revoked without taking the other down. |
| `ADMIN_EMAIL`, `SUPPORT_TELEGRAM`, `ALLOWED_HOSTS`, the limits | Not secret. Set them for the server's own circumstances. |

Type them straight into `nano /srv/ovoza/.env` over SSH. Do not commit the
file, do not email it to yourself, and do not put any of it in the systemd
unit: a value in `ExecStart` or `Environment=` is readable by every user on
the machine through `ps` and `systemctl show`. The application reads `.env`
itself, from its working directory.

```bash
sudo chown ovoza:ovoza /srv/ovoza/.env
sudo chmod 600 /srv/ovoza/.env      # owner only, nobody else on the box
```

If a key does leak, the order is: revoke it at the provider, put the new one
in `.env`, restart both services. Rotating `SECRET_KEY` signs everybody out,
which is the correct response to a leak and merely inconvenient otherwise.

```bash
sudo -u ovoza .venv/bin/alembic upgrade head
sudo -u ovoza mkdir -p /srv/ovoza/storage
```

## 6. The services

```bash
sudo cp deploy/ovoza-web.service deploy/ovoza-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ovoza-web ovoza-worker
sudo systemctl status ovoza-web ovoza-worker
```

The web unit runs uvicorn with `--proxy-headers --forwarded-allow-ips=127.0.0.1`.
Both flags matter. Without them every request looks like plain HTTP from
127.0.0.1, which stops session cookies being marked `Secure` and makes the
per-address rate limit count the whole internet as a single visitor.

Logs:

```bash
journalctl -u ovoza-web -f
journalctl -u ovoza-worker -f
```

## 7. nginx and TLS

```bash
sudo cp deploy/nginx.conf /etc/nginx/sites-available/ovoza
sudo nano /etc/nginx/sites-available/ovoza      # replace ovoza.example
```

Create `/etc/nginx/ovoza_proxy` with the five lines listed at the bottom of
that file. Use `$remote_addr` for `X-Forwarded-For`, **not** the
`$proxy_add_x_forwarded_for` that Debian's stock `proxy_params` uses: that
one appends to whatever the caller sent, which lets anyone claim any address
and walk past the per-address limit.

```bash
sudo ln -s /etc/nginx/sites-available/ovoza /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d ovoza.example -d www.ovoza.example
```

Check `client_max_body_size` in the site file is at least `MAX_UPLOAD_MB`,
or nginx rejects large uploads with its own error page before the
application can explain the limit.

## 8. First run

```bash
curl -s https://ovoza.example/healthz
# {"ok":true,"ffmpeg":true}
```

Then register in a browser **with the address in `ADMIN_EMAIL`**. Admin
rights are resolved on every request, so the order does not matter — but
nothing marks you as an administrator except that setting.

---

## Opening and closing the port

For a demo you may want the site reachable only when you are showing it.

```bash
sudo systemctl stop ovoza-web      # site goes down, work in flight is kept
sudo systemctl start ovoza-web
```

Stopping the web service leaves the worker running, so anything already
queued still finishes. To stop accepting work as well, stop both.

A firewall is the other way round the same problem:

```bash
sudo ufw allow 443/tcp    # open
sudo ufw delete allow 443/tcp
```

## Keeping the spend in check

Transcription is billed per minute, so the limits in `.env` are the budget.
Before an open demo, decide what you are willing to spend and set
`GLOBAL_DAILY_MINUTES` to it. The admin dashboard shows what has gone
against it in the last day.

## Disk

Audio is kept; transcripts are small, recordings are not. Prune weekly:

```bash
sudo -u ovoza /srv/ovoza/.venv/bin/python -m app.prune --days 7 --dry-run
```

Drop `--dry-run` once the output looks right, then add it to cron:

```cron
0 4 * * * cd /srv/ovoza && .venv/bin/python -m app.prune --days 7
```

Jobs survive pruning — only the audio goes, so history and balances still
read correctly.

## Updating

```bash
cd /srv/ovoza
sudo -u ovoza git pull
sudo -u ovoza .venv/bin/pip install -r requirements.txt
sudo -u ovoza .venv/bin/alembic upgrade head
sudo systemctl restart ovoza-web ovoza-worker
```

## Backups

The database holds everything that cannot be regenerated: accounts,
transcripts and the ledger.

```cron
0 3 * * * pg_dump -Fc ovoza > /var/backups/ovoza-$(date +\%F).dump
```

Keep `.env` somewhere safe too, and separately. Losing `SECRET_KEY` signs
everyone out; losing the database loses the work.
