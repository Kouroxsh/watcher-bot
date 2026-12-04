"""Configuration for the watcher.

Settings come from three places, in this order (highest wins):
CLI flag > WATCHER_* environment variable > watcher.toml > built-in default.
"""

import os
import tomllib

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(BASE_DIR, "watcher.toml")
DEFAULT_SEEN_FILE = os.path.join(BASE_DIR, "seen.json")
DEFAULT_LOG_FILE = os.path.join(BASE_DIR, "watcher.log")

DEFAULTS = {
    "source_url": "http://127.0.0.1:8765",
    "keyword": None,
    "max_price": None,
    "city": None,
    "interval": 300,
    "seen_file": DEFAULT_SEEN_FILE,
    "log_file": DEFAULT_LOG_FILE,
    "log_json": False,
    "status_port": 0,
    "status_host": "0.0.0.0",
    "notifier": None,  # None = auto: telegram when credentials are set, else console
    "notify_file": "notifications.log",
}

ENV_VARS = {
    "source_url": "WATCHER_SOURCE_URL",
    "keyword": "WATCHER_KEYWORD",
    "max_price": "WATCHER_MAX_PRICE",
    "city": "WATCHER_CITY",
    "interval": "WATCHER_INTERVAL",
    "seen_file": "WATCHER_SEEN_FILE",
    "log_file": "WATCHER_LOG_FILE",
    "log_json": "WATCHER_LOG_JSON",
    "status_port": "WATCHER_STATUS_PORT",
    "status_host": "WATCHER_STATUS_HOST",
    "notifier": "WATCHER_NOTIFIER",
    "notify_file": "WATCHER_NOTIFY_FILE",
}

# setting -> (toml section, toml key)
CONFIG_KEYS = {
    "source_url": ("source", "url"),
    "keyword": ("filters", "keyword"),
    "max_price": ("filters", "max-price"),
    "city": ("filters", "city"),
    "interval": ("watcher", "interval"),
    "seen_file": ("watcher", "seen-file"),
    "log_file": ("watcher", "log-file"),
    "log_json": ("watcher", "log-json"),
    "status_port": ("watcher", "status-port"),
    "status_host": ("watcher", "status-host"),
    "notifier": ("notifier", "type"),
    "notify_file": ("notifier", "file"),
}

_BOOL_TRUE = {"1", "true", "yes", "on"}
_BOOL_FALSE = {"0", "false", "no", "off"}


def _coerce(key, value):
    """Convert a raw (string or TOML) value to the setting's type."""
    if value is None:
        return None
    if key in ("interval", "status_port"):
        return int(value)
    if key == "max_price":
        return float(value)
    if key == "log_json":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in _BOOL_TRUE:
            return True
        if text in _BOOL_FALSE:
            return False
        raise ValueError("cannot parse boolean: %r" % (value,))
    return value


def load_config_file(path):
    """Read a TOML config file. Returns a flat dict of known settings."""
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    settings = {}
    for key, (section, toml_key) in CONFIG_KEYS.items():
        value = data.get(section, {}).get(toml_key)
        if value is not None:
            try:
                settings[key] = _coerce(key, value)
            except ValueError as exc:
                raise ValueError(
                    "invalid value for [%s] %s in %s: %s" % (section, toml_key, path, exc))
    return settings


def find_config_file(explicit=None, env=None):
    """Path of the config file to use, or None when there is none."""
    env = os.environ if env is None else env
    if explicit:
        return explicit
    if env.get("WATCHER_CONFIG"):
        return env["WATCHER_CONFIG"]
    if os.path.exists(DEFAULT_CONFIG_PATH):
        return DEFAULT_CONFIG_PATH
    return None


def resolve_settings(args, env=None):
    """Merge defaults, config file, env vars and CLI flags into one dict.

    `args` is the argparse namespace; any attribute that is None counts
    as "not given on the CLI" and does not override a lower layer.
    """
    env = os.environ if env is None else env
    settings = dict(DEFAULTS)

    config_path = find_config_file(getattr(args, "config", None), env)
    if config_path:
        if not os.path.exists(config_path):
            raise FileNotFoundError("config file not found: %s" % config_path)
        settings.update(load_config_file(config_path))

    for key, var in ENV_VARS.items():
        if env.get(var) not in (None, ""):
            try:
                settings[key] = _coerce(key, env[var])
            except ValueError as exc:
                raise ValueError("invalid value for %s: %s" % (var, exc))

    for key in DEFAULTS:
        value = getattr(args, key, None)
        if value is not None:
            settings[key] = value

    # interval 0 (or negative) would make the poll loop spin with no
    # sleep, hammering the source API. Clamp it here, wherever it came from.
    settings["interval"] = max(1, settings["interval"])
    return settings
