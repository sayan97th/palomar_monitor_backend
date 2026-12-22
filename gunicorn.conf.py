"""Production server settings. Host and port come from backend/.env.production."""
import multiprocessing
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'scanner'))

import environment  # noqa: E402,F401  loads .env.<PALOMAR_MONITOR_ENV> before the settings below are read

# Loopback only, because nginx is the only client.
bind = f"{os.environ.get('HOST', '127.0.0.1')}:{os.environ.get('PORT', '8000')}"

# The scan job is a separate process (manage.py run_scan_job), so the API can run
# several workers.
workers = int(os.environ.get('GUNICORN_WORKERS', min(multiprocessing.cpu_count() * 2 + 1, 5)))
threads = int(os.environ.get('GUNICORN_THREADS', 4))
timeout = 120
graceful_timeout = 30
max_requests = 2000
max_requests_jitter = 200
# Heartbeat files on tmpfs, so a slow EBS disk cannot make a worker look stuck.
worker_tmp_dir = '/dev/shm'

# systemd sends these to the journal.
accesslog = '-'
errorlog = '-'
