# Palomar Monitor API: Deployment Guide

How to run the Django API in production: server configuration, services and nginx virtual host. To work on it locally,
see [DEVELOPMENT.md](DEVELOPMENT.md).

- [How the pieces fit together](#how-the-pieces-fit-together)
- [Install on the server](#install-on-the-server)
- [Release an update](#release-an-update)
- [Rotate the key without downtime](#rotate-the-key-without-downtime)
- [Troubleshooting](#troubleshooting)

## How the pieces fit together

```
Client (ServiceNow instance) ──► nginx ──► gunicorn ──► Django ──► MySQL
```

The backend is **two processes**: the API and the scan job (`run_scan_job`). Exactly one scan job must run, because
two would submit every scan twice.

Clients send a shared key in the `X-API-Key` header. The API accepts the keys listed in `SERVICENOW_API_KEYS`.
`/api/public/dashboard` also needs the key, but no user: ServiceNow calls it for visitors who are not signed in, so
everything it returns is public. Its fields are listed in `api/public_service.py`.

Configuration lives in `.env.production` on the server, which is not committed to git.

## Install on the server

The services in `deploy/` expect the code in `/var/www/api.palomar-monitor.97dev.com` and a system user named
`palomar-monitor`. If you use another path or user, edit them.

> Comments in some files mention `scripts/setup-server.sh` and `scripts/deploy-backend.sh`. Those scripts are not in
> this repository, so this guide describes the manual steps.

### 1. Prepare the server

Install:

- Python 3.10 or later
- MySQL 8 or later
- nginx
- The packages that compile `mysqlclient` (on Ubuntu:
  `python3-dev default-libmysqlclient-dev build-essential pkg-config`)

Create the database in MySQL as an administrator, with your own password:

```sql
CREATE DATABASE palomar_monitor CHARACTER SET utf8mb4;
CREATE USER 'palomar_monitor'@'localhost' IDENTIFIED BY 'YOUR_PASSWORD';
GRANT ALL PRIVILEGES ON palomar_monitor.* TO 'palomar_monitor'@'localhost';
```

If MySQL is on another machine, replace `'localhost'` with the host the backend connects from, or `'%'`, and set
`DB_HOST` in `.env.production`.

### 2. Install the application

```bash
cd /var/www/api.palomar-monitor.97dev.com
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.production.example .env.production      # first time only
chmod 600 .env.production
```

Create `.venv` on the server. Do not copy it from another machine or folder, because its executables store absolute
paths.

### 3. Configure `.env.production`

| Variable | Value |
| --- | --- |
| `DJANGO_SECRET_KEY` | Required. Generate one with the command below. |
| `SERVICENOW_API_KEYS` | Key for ServiceNow, at least 32 characters. Generate a different one. |
| `API_AUTH_REQUIRED` | `true` by default. `false` lets anyone call the API without a key. Temporary use only. |
| `DJANGO_ALLOWED_HOSTS` | API domains, separated by commas. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | The same domains, with `https://`. |
| `DB_PASSWORD` | MySQL password. |
| `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY` | Scan engine keys. |
| `DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD` | DataForSEO credentials. |
| `MAILGUN_SECRET` | Email delivery. |
| `SLACK_MONITOR_WEBHOOK` | Slack notifications. |

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

`MAX_SCANS_PER_HOUR`, `MANUAL_SCAN_COOLDOWN_HOURS` and `MAX_MANUAL_SCANS_PER_30_DAYS` limit spending. A `0` turns a
limit off.

### 4. Prepare the application

```bash
export PALOMAR_MONITOR_ENV=production
.venv/bin/python manage.py check
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/python manage.py seed_default_user
.venv/bin/python manage.py changepassword admin@palomar-monitor.97dev.com
```

The last two commands are for the first installation only: they create the `/admin/` administrator and set its
password.

The `palomar-monitor` user must be able to read the project and `.env.production`, and write to `data/`:

```bash
sudo chown palomar-monitor:palomar-monitor .env.production
sudo install -d -o palomar-monitor -g palomar-monitor data data/production
```

### 5. Start the services

```bash
sudo cp deploy/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now palomar-monitor-api palomar-monitor-scan-job
sudo systemctl status palomar-monitor-api palomar-monitor-scan-job
```

### 6. Configure the nginx virtual host and HTTPS

gunicorn only listens on `127.0.0.1:8000`. nginx receives the traffic and handles HTTPS. The live nginx configuration
is not in this repository.

Before you start, point the domain's DNS record at this server. In AWS, open ports 80 and 443 and keep 8000 and 3306
closed.

Create `/etc/nginx/sites-available/api.palomar-monitor.97dev.com` with the virtual host on port 80. Do not add the
HTTPS settings by hand, because certbot adds them in the next step:

```nginx
server {
    listen 80;
    server_name api.palomar-monitor.97dev.com;

    location /static/ {
        alias /var/www/api.palomar-monitor.97dev.com/staticfiles/;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }
}
```

Enable the site:

```bash
sudo ln -s /etc/nginx/sites-available/api.palomar-monitor.97dev.com /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

Install certbot and create the certificate (Ubuntu commands):

```bash
sudo apt install certbot python3-certbot-nginx
sudo certbot --nginx --redirect -d api.palomar-monitor.97dev.com
```

Certbot gets the certificate, adds the port 443 settings to the virtual host and redirects HTTP to HTTPS. Check that
automatic renewal works:

```bash
sudo certbot renew --dry-run
```

If you restrict traffic by IP, do it on port 443 only and allow the outbound IPs of the ServiceNow instance. Port 80
must stay open to everyone, because Let's Encrypt uses it to validate the domain when it issues and renews the
certificate.

### 7. Check that it works

```bash
curl https://api.palomar-monitor.97dev.com/api/health
# {"ok": true, "environment": "production"}

read -rs API_KEY    # paste the key and press Enter; it is not shown or saved in the history
curl -H "X-API-Key: $API_KEY" -H "X-Palomar-Instance: test" -H "X-Palomar-User-Id: test" \
     https://api.palomar-monitor.97dev.com/api/auth/me
```

The second call must return `200`. With a wrong key it returns `401`. It creates a test user named
`servicenow.test.test`, which you can delete in `/admin/`.

### 8. Configure the dashboard short link

`palomar-monitor.97dev.com` redirects to the dashboard on ServiceNow. The browser ends up showing the ServiceNow URL.

First check whether another virtual host already uses this domain:

```bash
sudo grep -rnE "server_name.*[[:space:]]palomar-monitor\.97dev\.com" /etc/nginx/
sudo certbot certificates
```

If one does, back it up outside `/etc/nginx/sites-enabled/` and disable it. With two virtual hosts for the same domain,
nginx ignores one of them. If that file also contains `api.palomar-monitor.97dev.com`, remove only the blocks for
`palomar-monitor.97dev.com`, or the API goes down.

Create `/etc/nginx/sites-available/palomar-monitor.97dev.com` with the virtual host on port 80:

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name palomar-monitor.97dev.com;

    proxy_ssl_server_name on;
    proxy_set_header Host dev520494.service-now.com;
    proxy_redirect https://dev520494.service-now.com/ /;
    proxy_read_timeout 120s;

    # La raíz muestra el dashboard
    location = / {
        proxy_pass https://dev520494.service-now.com/x_2352902_palmon_dashboard.do;
    }

    # Scripts, estilos y API de ServiceNow
    location / {
        proxy_pass https://dev520494.service-now.com;
    }
}
```

Enable the site and create the certificate:

```bash
sudo ln -sfn /etc/nginx/sites-available/palomar-monitor.97dev.com /etc/nginx/sites-enabled/palomar-monitor.97dev.com
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx --redirect --cert-name palomar-monitor.97dev.com -d palomar-monitor.97dev.com
```

Check the redirect:

```bash
curl -I https://palomar-monitor.97dev.com
# HTTP/1.1 302, with Location: https://dev520494.service-now.com/x_2352902_palmon_dashboard.do
```

`dev520494` is a developer instance, which hibernates when nobody uses it. The link does not work until it is woken up.
If the instance changes, update the URL in the virtual host and reload nginx.

## Release an update

Back up the database first. After uploading the new code:

```bash
cd /var/www/api.palomar-monitor.97dev.com
export PALOMAR_MONITOR_ENV=production
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput
sudo systemctl restart palomar-monitor-api palomar-monitor-scan-job
```

Restarting the scan job marks any scan in progress as failed. If one is running, wait for it to finish.

## Rotate the key without downtime

1. In `.env.production`, keep both keys: `SERVICENOW_API_KEYS=NEW,OLD`. Restart `palomar-monitor-api`.
2. Switch the ServiceNow instance to the new key and confirm that its calls still work.
3. Remove the old key from `.env.production` and restart again.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `Access denied for user 'palomar_monitor'` | `DB_PASSWORD` is empty or wrong, or the user cannot connect from that host. |
| `bad interpreter` when using `.venv/bin/gunicorn` or `pip` | The `.venv` was moved or copied. Delete it and create it again. |
| `DJANGO_SECRET_KEY must be set` | `DJANGO_SECRET_KEY` is empty in `.env.production`. |
| `Every key in SERVICENOW_API_KEYS must have at least 32 characters` | The production key is too short. |
| `401` on API calls | The `X-API-Key` header does not match any key in `SERVICENOW_API_KEYS`. |
| `400` on every route | The domain is not in `DJANGO_ALLOWED_HOSTS`. |
| `502` from nginx | gunicorn is not running. Check `palomar-monitor-api`. |
| Scans do not start | The scan job is not running, or the scanner has not been connected yet. |

Server logs:

```bash
sudo journalctl -u palomar-monitor-api -f
sudo journalctl -u palomar-monitor-scan-job -f
```
