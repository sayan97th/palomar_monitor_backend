# Guía de despliegue de Palomar Monitor

Cómo poner en marcha el proyecto en local y en producción.

- [Cómo encajan las piezas](#cómo-encajan-las-piezas)
- [Entorno local](#entorno-local)
- [Producción: backend en AWS](#producción-backend-en-aws)
- [Producción: frontend en ServiceNow](#producción-frontend-en-servicenow)
- [Actualizar una versión](#actualizar-una-versión)
- [Cambiar la clave sin cortes](#cambiar-la-clave-sin-cortes)
- [Solución de problemas](#solución-de-problemas)

## Cómo encajan las piezas

```
LOCAL        Navegador ──► Vite (localhost:5173) ─────────► Django (127.0.0.1:8000) ──► MySQL

PRODUCCIÓN   Navegador ──► Instancia ServiceNow (proxy) ──► nginx ──► gunicorn ──► MySQL
                                                             └──────── AWS ───────────┘
```

El navegador nunca llama directamente al backend. Un intermediario (Vite en local, el proxy de ServiceNow en
producción) reenvía cada llamada con una clave compartida y los datos del usuario.

El backend son **dos procesos**: la API y el proceso de escaneos (`run_scan_job`). Debe haber exactamente un
proceso de escaneos, porque dos enviarían cada escaneo por duplicado.

| Configuración | Local | Producción |
| --- | --- | --- |
| Backend | `.env.local` | `.env.production` en el servidor |
| Clave en el backend | `SERVICENOW_API_KEYS` | `SERVICENOW_API_KEYS` |
| URL del backend en el frontend | `BACKEND_BASE_URL` en `.env.local` | propiedad `x_2352902_palmon.backend.base_url` |
| Clave en el frontend | `BACKEND_API_KEY` en `.env.local` | propiedad `x_2352902_palmon.backend.api_key` |

La clave del frontend y la del backend deben coincidir. Los archivos `.env.local` y `.env.production` no se suben
a git.

## Entorno local

No hace falta una instancia de ServiceNow.

### Requisitos

- Python 3.10 o superior y `make`
- Node.js 20.19 o superior de la rama 20, o 22.12 o superior
- MySQL 8 o superior
- Para compilar `mysqlclient`: `pkg-config`, un compilador de C y las cabeceras de MySQL o MariaDB
  (en Ubuntu: `python3-dev default-libmysqlclient-dev build-essential pkg-config`)
- Opcional: Mailpit en el puerto 1025, para ver los correos en `http://localhost:8025`

### 1. Base de datos

Ejecuta esto en MySQL como administrador, con tu propia contraseña:

```sql
CREATE DATABASE palomar_monitor CHARACTER SET utf8mb4;
CREATE USER 'palomar_monitor'@'%' IDENTIFIED BY 'TU_CONTRASEÑA';
GRANT ALL PRIVILEGES ON palomar_monitor.* TO 'palomar_monitor'@'%';
-- Base de datos que crean y borran los tests
GRANT ALL PRIVILEGES ON test_palomar_monitor.* TO 'palomar_monitor'@'%';
```

Se usa `'%'` porque, con MySQL en Docker, la conexión no llega desde `localhost`.

### 2. Backend

```bash
cd palomar_monitor_backend
make setup          # crea .venv, instala dependencias y copia los archivos .env
```

Escribe la contraseña de la base de datos en `DB_PASSWORD`, dentro de `.env.local`. Después:

```bash
make local-demo     # con una marca de ejemplo y un primer escaneo
# o bien
make local          # sin marca: el dashboard muestra el asistente inicial
```

Cada comando aplica las migraciones y arranca la API y el proceso de escaneos. `Ctrl-C` detiene ambos.

Los escaneos usan datos simulados (`SCANNER_USE_STUBS=true`) y no gastan crédito. `make local-dev` usa los motores
reales y **sí gasta crédito** de DataForSEO y Anthropic. Necesita sus claves en `.env.local` y una base de datos
`palomar_monitor_dev`, con los mismos permisos que la anterior.

### 3. Frontend

En otra terminal:

```bash
cd palomar_monitor_frontend
npm install
cp .env.example .env.local
npm run dev:local
```

Abre **http://localhost:5173**. Para ver el dashboard sin permisos de administrador, pon
`DEV_USER_IS_ADMIN=false` en `.env.local` y reinicia el comando.

### 4. Comprobar

```bash
curl http://127.0.0.1:8000/api/health      # {"ok": true, "environment": "local"}
make test                                  # en palomar_monitor_backend
```

## Producción: backend en AWS

Los servicios de `deploy/` esperan el código en `/var/www/api.palomar-monitor.97dev.com/backend` y un usuario de sistema
`palomar-monitor`. Si usas otra ruta u otro usuario, edítalos.

> Los comentarios de algunos archivos mencionan `scripts/setup-server.sh` y `scripts/deploy-backend.sh`. Esos scripts
> no están en este repositorio, así que aquí se describen los pasos manuales.

### 1. Preparar el servidor

Instala Python, MySQL, nginx y los paquetes de compilación indicados en los requisitos locales. Crea la base de datos
con el mismo SQL, sin el permiso de `test_palomar_monitor`. Si MySQL está en el mismo servidor, usa `'localhost'` en
lugar de `'%'`.

### 2. Instalar

```bash
cd /var/www/api.palomar-monitor.97dev.com/backend
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.production.example .env.production      # solo la primera vez
chmod 600 .env.production
```

Crea el `.venv` en el servidor. No lo copies de otra máquina ni de otra carpeta, porque sus ejecutables guardan rutas
absolutas.

### 3. Configurar `.env.production`

| Variable | Valor |
| --- | --- |
| `DJANGO_SECRET_KEY` | Obligatoria. Genera una con el comando de abajo. |
| `SERVICENOW_API_KEYS` | Clave para ServiceNow, de 32 caracteres como mínimo. Genera otra distinta. |
| `DJANGO_ALLOWED_HOSTS` | Dominios de la API, separados por comas. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Los mismos dominios, con `https://`. |
| `DB_PASSWORD` | Contraseña de MySQL. |
| `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY` | Claves de los motores de escaneo. |
| `DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD` | Acceso a DataForSEO. |
| `MAILGUN_SECRET` | Envío de correo. |
| `SLACK_MONITOR_WEBHOOK` | Avisos en Slack. |

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

`MAX_SCANS_PER_HOUR`, `MANUAL_SCAN_COOLDOWN_HOURS` y `MAX_MANUAL_SCANS_PER_30_DAYS` limitan el gasto. Un `0` quita el
límite.

### 4. Preparar la aplicación

```bash
export PALOMAR_MONITOR_ENV=production
.venv/bin/python manage.py check
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/python manage.py seed_default_user
.venv/bin/python manage.py changepassword admin@palomar-monitor.97dev.com
```

Los dos últimos comandos son para la primera instalación: crean el administrador de `/admin/` y le ponen una
contraseña propia.

El usuario `palomar-monitor` debe poder leer el proyecto y `.env.production`, y escribir en `data/`:

```bash
sudo chown palomar-monitor:palomar-monitor .env.production
sudo install -d -o palomar-monitor -g palomar-monitor data data/production
```

### 5. Arrancar los servicios

```bash
sudo cp deploy/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now palomar-monitor-api palomar-monitor-scan-job
sudo systemctl status palomar-monitor-api palomar-monitor-scan-job
```

### 6. nginx y HTTPS

gunicorn solo escucha en `127.0.0.1:8000`; nginx recibe el tráfico y gestiona HTTPS. La configuración real de nginx no
está en el repositorio. Este es un punto de partida, con las rutas de los certificados por completar:

```nginx
server {
    listen 443 ssl;
    server_name api.palomar-monitor.97dev.com;

    ssl_certificate     /ruta/al/fullchain.pem;
    ssl_certificate_key /ruta/al/privkey.pem;

    location /static/ {
        alias /var/www/api.palomar-monitor.97dev.com/backend/staticfiles/;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }
}
```

```bash
sudo nginx -t && sudo systemctl reload nginx
```

En AWS, abre el puerto 443 y deja cerrados el 8000 y el 3306. Si limitas el tráfico por IP, permite las IP de salida
de la instancia de ServiceNow.

### 7. Comprobar

```bash
curl https://api.palomar-monitor.97dev.com/api/health
# {"ok": true, "environment": "production"}

read -rs CLAVE      # pega la clave y pulsa Enter; no se muestra ni queda en el historial
curl -H "X-API-Key: $CLAVE" -H "X-Palomar-Instance: prueba" -H "X-Palomar-User-Id: prueba" \
     https://api.palomar-monitor.97dev.com/api/auth/me
```

La segunda llamada debe responder `200`. Con una clave incorrecta responde `401`. Crea un usuario de prueba
`servicenow.prueba.prueba`, que puedes borrar en `/admin/`.

## Producción: frontend en ServiceNow

Hazlo después de que el backend responda. Necesitas un usuario administrador de la instancia.

### 1. Conectar con la instancia (una vez por instancia)

```bash
cd palomar_monitor_frontend
npm ci
npx now-sdk auth --add https://TU_INSTANCIA.service-now.com --type basic --alias produccion
```

### 2. Compilar e instalar

```bash
npm run build
npm run deploy -- --auth produccion
```

Indica siempre `--auth` si tienes varias instancias, para no instalar en la equivocada. No añadas `--reinstall`:
desinstala la aplicación antes de instalarla y se pierde lo configurado en la instancia.

### 3. Configurar la conexión

En la instancia, abre **Palomar Monitor > Backend Settings**:

| Propiedad | Valor |
| --- | --- |
| `x_2352902_palmon.backend.base_url` | `https://api.palomar-monitor.97dev.com`, sin `/` final ni `/api` |
| `x_2352902_palmon.backend.api_key` | La misma clave que `SERVICENOW_API_KEYS` |
| `x_2352902_palmon.backend.api_key_header` | `X-API-Key` (no lo cambies) |
| `x_2352902_palmon.backend.timeout_ms` | `30000` |

Si la aplicación ya estaba instalada, `base_url` puede seguir vacía.

> **Instancias de desarrollo y pruebas:** `base_url` apunta por defecto a producción. El backend guarda una sola marca
> y configuración, así que dos instancias conectadas al mismo backend comparten y modifican los mismos datos. Usa un
> backend distinto para pruebas.

### 4. Dar acceso

- `x_2352902_palmon.user`: ver el dashboard y trabajar las recomendaciones.
- `x_2352902_palmon.admin`: además, cambiar la configuración y conectar el escáner.

### 5. Comprobar

1. Abre `https://TU_INSTANCIA.service-now.com/x_2352902_palmon_dashboard.do`.
2. Con un usuario administrador, guarda un cambio en **Scan Settings** y recarga para ver que se conserva.
3. Tras la primera actualización, confirma que las propiedades mantienen sus valores.

## Actualizar una versión

**Backend.** Haz antes una copia de la base de datos. Después de subir el código nuevo:

```bash
cd /var/www/api.palomar-monitor.97dev.com/backend
export PALOMAR_MONITOR_ENV=production
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput
sudo systemctl restart palomar-monitor-api palomar-monitor-scan-job
```

Reiniciar el proceso de escaneos marca como fallido el escaneo que esté en curso. Espera a que termine si lo hay.

**Frontend.** `npm ci`, `npm run build` y `npm run deploy -- --auth produccion`.

Si cambian los dos, despliega primero el backend.

## Cambiar la clave sin cortes

1. En `.env.production`, deja las dos claves: `SERVICENOW_API_KEYS=NUEVA,ANTERIOR`. Reinicia `palomar-monitor-api`.
2. Pon la clave nueva en la propiedad `backend.api_key` de la instancia y comprueba el dashboard.
3. Quita la anterior de `.env.production` y reinicia de nuevo.

## Solución de problemas

| Síntoma | Causa probable |
| --- | --- |
| `Access denied for user 'palomar_monitor'` | `DB_PASSWORD` vacía o incorrecta, o el usuario no admite conexiones desde ese host. |
| `bad interpreter` al usar `.venv/bin/gunicorn` o `pip` | El `.venv` se movió o copió. Bórralo y créalo de nuevo. |
| `A scan job is already running` | Hay otro `make local` abierto. Ciérralo. |
| `DJANGO_SECRET_KEY must be set` en local | Falta `PALOMAR_MONITOR_ENV=local`. Sin esa variable se usa producción. |
| `Every key in SERVICENOW_API_KEYS must have at least 32 characters` | La clave de producción es demasiado corta. |
| El dashboard muestra un error de autenticación (`401`) | Las claves del frontend y del backend no coinciden. |
| `400` en todas las rutas del backend | El dominio no está en `DJANGO_ALLOWED_HOSTS`. |
| `502` desde el proxy de ServiceNow | La instancia no llega al backend: revisa la URL, el cortafuegos y el certificado. |
| `503` desde el proxy de ServiceNow | `backend.base_url` está vacía. |
| Los escaneos no empiezan | El proceso de escaneos no está activo, o falta conectar el escáner en **Scan Settings**. |

Registros del servidor:

```bash
sudo journalctl -u palomar-monitor-api -f
sudo journalctl -u palomar-monitor-scan-job -f
```

En ServiceNow, busca `[Palomar Monitor]` en **System Logs**.
