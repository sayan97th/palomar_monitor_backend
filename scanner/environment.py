"""
Palomar Monitor Scanner, environment loader.

Selects the working environment from PALOMAR_MONITOR_ENV and loads the matching
backend/.env.<name> file into os.environ. Two environments exist:

    local       a developer PC. Scans use stub data by default.
    production  the production server. This is the default.

Values already present in the process environment always win over the file,
so a shell export is never overridden.

This module must be imported before anything reads os.environ at import time.
config.py imports it first, and every other scanner module imports config.py.
"""

import os

VALID_ENVIRONMENTS = ('local', 'production')
DEFAULT_ENVIRONMENT = 'production'
SCANNER_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.dirname(SCANNER_DIR)


def parseEnvFile(file_path: str) -> dict:
    """Read KEY=VALUE lines from a dotenv style file. Blank lines and # comments
    are skipped, and matching single or double quotes around a value are removed."""
    values = {}
    with open(file_path, encoding='utf-8') as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            if line.startswith('export '):
                line = line[len('export '):]
            key, value = line.split('=', 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            values[key] = value
    return values


def loadEnvironment() -> str:
    """Resolve the active environment, load its .env file when present and
    return the environment name."""
    env_name = os.environ.get('PALOMAR_MONITOR_ENV', DEFAULT_ENVIRONMENT).strip().lower()
    if env_name not in VALID_ENVIRONMENTS:
        raise ValueError(
            f"PALOMAR_MONITOR_ENV must be one of {', '.join(VALID_ENVIRONMENTS)}, got {env_name!r}")

    env_file = os.path.join(BACKEND_DIR, f'.env.{env_name}')
    if os.path.isfile(env_file):
        for key, value in parseEnvFile(env_file).items():
            os.environ.setdefault(key, value)

    os.environ['PALOMAR_MONITOR_ENV'] = env_name
    return env_name


def isLocal() -> bool:
    return current_environment == 'local'


def resolveScannerPath(file_path: str) -> str:
    """Resolve a relative path against scanner/, so .env values work from any directory."""
    if not file_path or os.path.isabs(file_path):
        return file_path
    return os.path.join(SCANNER_DIR, file_path)


current_environment = loadEnvironment()
