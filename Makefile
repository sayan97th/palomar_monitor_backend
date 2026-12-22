# Palomar Monitor backend. Every Python command runs from the project venv.
SHELL := /bin/bash
VENV := .venv
PYTHON := $(VENV)/bin/python
MANAGE := $(PYTHON) manage.py

.PHONY: setup migrate check-scan-job local local-demo local-dev production scan-job test scan reset-local seed-brand-keywords

setup:
	python3 -m venv $(VENV)
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install -r requirements-dev.txt
	test -f .env.local || cp .env.local.example .env.local
	test -f .env.production || cp .env.production.example .env.production
	test -f scanner/local/customer.json || cp scanner/local/customer.example.json scanner/local/customer.json
	test -f scanner/local/submit.json || cp scanner/local/submit.example.json scanner/local/submit.json

migrate:
	PALOMAR_MONITOR_ENV=local $(MANAGE) migrate --noinput

# A second scan job would submit and collect every scan twice.
# The brackets stop pgrep from matching this recipe's own shell.
check-scan-job:
	@if pgrep -f '[m]anage.py run_scan_job' > /dev/null; then \
		echo 'A scan job is already running. Stop it first, for example the terminal running "make local".'; \
		exit 1; \
	fi

# The API and the scan job, in one terminal. Ctrl-C stops both.
local: export PALOMAR_MONITOR_ENV = local
local: check-scan-job
	$(MANAGE) migrate --noinput
	$(MANAGE) seed_local
	$(MANAGE) run_scan_job & JOB=$$!; trap "kill $$JOB" EXIT; \
	$(MANAGE) runserver $${HOST:-127.0.0.1}:$${PORT:-8000}

local-demo: export LOCAL_DEMO = 1
local-demo: local

# Real engines and production spend limits, with the keys from .env.local. Runs the API,
# the scan job and the dashboard in one terminal. Scans spend credit and post to Slack.
# Stub data stays out, in the database and folder that "make local" uses.
local-dev: export PALOMAR_MONITOR_ENV = local
local-dev: export SCANNER_USE_STUBS = false
local-dev: export LOCAL_DEMO = 0
local-dev: export DB_NAME = palomar_monitor_dev
local-dev: export DATA_DIR = data/local-dev
local-dev: export MAX_SCANS_PER_HOUR = 6
local-dev: export MANUAL_SCAN_COOLDOWN_HOURS = 24
local-dev: export MAX_MANUAL_SCANS_PER_30_DAYS = 4
local-dev: export SCANNER_MAX_WORKERS = 10
local-dev: check-scan-job
	$(MANAGE) migrate --noinput
	$(MANAGE) seed_local
	$(MANAGE) run_scan_job & JOB=$$!; \
	(cd ../palomar_monitor_frontend && exec node_modules/.bin/vite) & WEB=$$!; \
	trap "kill $$JOB $$WEB" EXIT; \
	$(MANAGE) runserver $${HOST:-127.0.0.1}:$${PORT:-8000}

production:
	PALOMAR_MONITOR_ENV=production $(VENV)/bin/gunicorn --config gunicorn.conf.py palomar_monitor.wsgi:application

scan-job:
	PALOMAR_MONITOR_ENV=production $(MANAGE) run_scan_job

# Blank keys, so no test can reach a paid API, post to Slack or send real email.
test:
	ANTHROPIC_API_KEY= GOOGLE_API_KEY= DATAFORSEO_LOGIN= DATAFORSEO_PASSWORD= SLACK_MONITOR_WEBHOOK= MAILGUN_SECRET= PALOMAR_MONITOR_ENV=local $(PYTHON) -m pytest

scan:
	cd scanner && PALOMAR_MONITOR_ENV=local ../$(PYTHON) run_scan.py

seed-brand-keywords:
	PALOMAR_MONITOR_ENV=local $(MANAGE) seed_brand_keywords

reset-local:
	PALOMAR_MONITOR_ENV=local $(MANAGE) flush --noinput
	rm -rf data/local
