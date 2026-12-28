# Palomar Monitor API: Development Guide

How to set up the Django API on your own machine and work on it. To run it on a server, see
[DEPLOYMENT.md](DEPLOYMENT.md).

- [How the pieces fit together](#how-the-pieces-fit-together)
- [Requirements](#requirements)
- [Setup](#setup)
- [Everyday commands](#everyday-commands)
- [Troubleshooting](#troubleshooting)

## How the pieces fit together

```
Client ──► Django (127.0.0.1:8000) ──► MySQL
```

The backend is **two processes**: the API and the scan job (`run_scan_job`). Exactly one scan job must run, because
two would submit every scan twice.

Clients send a shared key in the `X-API-Key` header. The API accepts the keys listed in `SERVICENOW_API_KEYS`, which is
`local-dev-key` in the example file. Configuration lives in `.env.local`, which is not committed to git.

## Requirements

- Python 3.10 or later, and `make`
- MySQL 8 or later
- To compile `mysqlclient`: `pkg-config`, a C compiler and the MySQL or MariaDB headers
  (on Ubuntu: `python3-dev default-libmysqlclient-dev build-essential pkg-config`)
- Optional: Mailpit on port 1025, to read outgoing email at `http://localhost:8025`

## Setup

### 1. Database

Run this in MySQL as an administrator, with your own password:

```sql
CREATE DATABASE palomar_monitor CHARACTER SET utf8mb4;
CREATE USER 'palomar_monitor'@'%' IDENTIFIED BY 'YOUR_PASSWORD';
GRANT ALL PRIVILEGES ON palomar_monitor.* TO 'palomar_monitor'@'%';
-- Database that the tests create and drop
GRANT ALL PRIVILEGES ON test_palomar_monitor.* TO 'palomar_monitor'@'%';
```

The host is `'%'` because, when MySQL runs in Docker, connections do not arrive from `localhost`.

### 2. Backend

```bash
cd palomar_monitor_backend
make setup          # creates .venv, installs dependencies and copies the .env files
```

Set the database password in `DB_PASSWORD`, inside `.env.local`. Then run one of these:

```bash
make local-demo     # with a sample brand and a first scan
make local          # with no brand configured
```

Both apply the migrations and start the API and the scan job. `Ctrl-C` stops both processes.

Scans use simulated data (`SCANNER_USE_STUBS=true`) and spend no credit.

### 3. Check that it works

```bash
curl http://127.0.0.1:8000/api/health      # {"ok": true, "environment": "local"}
make test
```

## Everyday commands

| Command | What it does |
| --- | --- |
| `make local` | Starts the API and the scan job with simulated data. |
| `make local-demo` | Same, with a sample brand. |
| `make local-dev` | Starts the API and the scan job with the real engines. **Spends credit.** |
| `make migrate` | Applies the database migrations. |
| `make test` | Runs the tests, with the external service keys blanked. |
| `make reset-local` | **Deletes all data** in the local database, and `data/local`. |

`make local-dev` spends DataForSEO and Anthropic credit and posts to Slack if a webhook is set. It needs the service
keys in `.env.local` and a `palomar_monitor_dev` database with the same permissions as the main one. It also tries to
start the dashboard from `../palomar_monitor_frontend`; the API runs without it.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `Access denied for user 'palomar_monitor'` | `DB_PASSWORD` is empty or wrong, or the user cannot connect from that host. |
| `bad interpreter` when using `.venv/bin/pip` | The `.venv` was moved or copied. Delete it and create it again. |
| `A scan job is already running` | Another `make local` is open. Close it. |
| `DJANGO_SECRET_KEY must be set` | `PALOMAR_MONITOR_ENV=local` is missing. Without it, production is used. |
| `401` on API calls | The `X-API-Key` header does not match any key in `SERVICENOW_API_KEYS`. |
