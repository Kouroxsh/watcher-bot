"""Listing watcher: polls a listing source, filters new items, notifies.

    python3 watcher.py --once --dry-run
    python3 watcher.py --keyword سامسونگ --max-price 15000000 --city تهران
    python3 watcher.py --config watcher.toml --status-port 8080 --log-json

Settings come from watcher.toml, overridden by WATCHER_* environment
variables, overridden by CLI flags. Telegram is used when
TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set; otherwise the console
notifier is used. Seen listing IDs persist in seen.json so a restart
does not re-notify old items.
"""

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from config import DEFAULT_LOG_FILE, DEFAULT_SEEN_FILE, resolve_settings
from notifiers import build_notifier


class JsonFormatter(logging.Formatter):
    """One JSON object per log line: timestamp, level, message."""

    def format(self, record):
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "message": record.getMessage(),
        }
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(log_file=None, verbose=False, log_json=False):
    logger = logging.getLogger("watcher")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()
    formatter = JsonFormatter() if log_json else logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s")
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    logger.addHandler(console)
    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    return logger


def format_price(price):
    """Render a price with thousands separators. Listing prices are not
    always numbers (Divar uses "توافقی" for negotiable), so anything
    non-numeric is shown as-is instead of crashing the poll."""
    if price is None:
        return "?"
    try:
        return "{:,}".format(int(price))
    except (TypeError, ValueError):
        return str(price)


def format_listing(listing):
    return "آگهی جدید: {title} — {price} تومان — {city}\n{url}".format(
        title=listing.get("title", "?"),
        price=format_price(listing.get("price", 0)),
        city=listing.get("city", "?"),
        url=listing.get("url", ""),
    )


def matches(listing, keyword=None, max_price=None, city=None):
    """True when a listing passes every filter the user set."""
    if keyword:
        if keyword.lower() not in str(listing.get("title", "")).lower():
            return False
    if max_price is not None:
        try:
            if float(listing.get("price", 0)) > float(max_price):
                return False
        except (TypeError, ValueError):
            return False
    if city:
        if str(listing.get("city", "")).strip().lower() != city.strip().lower():
            return False
    return True


# Cap on a single source response: a broken API returning gigabytes
# must not eat all memory. Tests override this to a small value.
MAX_RESPONSE_BYTES = 10 * 1024 * 1024

# Seen-state bounds: seen.json must not grow forever. Entries older than
# SEEN_TTL_SECONDS are dropped on save, and only the newest MAX_SEEN_IDS
# are kept. A listing that reappears after its entry expired is treated
# as new again — acceptable for a watcher, and far better than a file
# that grows by one ID per listing for the life of the service.
SEEN_TTL_SECONDS = 30 * 24 * 3600
MAX_SEEN_IDS = 5000


class HttpListingSource:
    """Fetches listings from a JSON API: GET {base_url}/listings."""
    def __init__(self, base_url, timeout=10):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def fetch_listings(self):
        try:
            with urllib.request.urlopen(self.base_url + "/listings", timeout=self.timeout) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.URLError as exc:
            raise ConnectionError("fetch failed: %s" % exc.reason)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("response too large: over %d bytes" % MAX_RESPONSE_BYTES)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid JSON from source: %s" % exc)
        listings = data.get("listings", []) if isinstance(data, dict) else data
        if not isinstance(listings, list):
            raise ValueError("unexpected API response: %r" % (data,))
        return listings


class StatusServer:
    """Tiny read-only status endpoint: GET /status returns JSON."""

    def __init__(self, watcher, host="0.0.0.0", port=8080):
        self.watcher = watcher
        self.host = host
        self.port = port
        self._server = None
        self._thread = None

    def status_payload(self):
        watcher = self.watcher
        return {
            "status": "ok",
            "uptime_seconds": round(time.time() - watcher.started_at, 1),
            "last_poll": (datetime.fromtimestamp(watcher.last_poll_at, timezone.utc).isoformat()
                          if watcher.last_poll_at else None),
            "seen_count": len(watcher.seen),
            "notified_count": watcher.notified_count,
            "polls": watcher.poll_count,
        }

    def _make_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep stdout quiet
                pass

            def do_GET(self):
                if self.path != "/status":
                    self.send_error(404)
                    return
                body = json.dumps(server.status_payload(), ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler

    def start(self):
        self._server = ThreadingHTTPServer((self.host, self.port), self._make_handler())
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self._server.server_address[1]

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


class Watcher:
    def __init__(self, source, notifier, seen_file=DEFAULT_SEEN_FILE,
                 keyword=None, max_price=None, city=None, dry_run=False,
                 logger=None, max_retries=3, backoff_base=1.0):
        self.source = source
        self.notifier = notifier
        self.seen_file = seen_file
        self.keyword = keyword
        self.max_price = max_price
        self.city = city
        self.dry_run = dry_run
        self.logger = logger or setup_logging()
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.seen = self._load_seen()
        self.started_at = time.time()
        self.last_poll_at = None
        self.notified_count = 0
        self.poll_count = 0

    # -- seen state ------------------------------------------------------
    # self.seen maps listing ID -> first-seen epoch seconds. The file
    # format is the same dict; a legacy file holding a plain list of IDs
    # still loads (its entries are stamped with the file's mtime, so
    # they survive one more TTL instead of being forgotten at once).
    def _load_seen(self):
        try:
            with open(self.seen_file, encoding="utf-8") as fh:
                data = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}
        if isinstance(data, list):
            stamped = os.path.getmtime(self.seen_file)
            return {str(item): stamped for item in data}
        if isinstance(data, dict):
            return {str(key): float(value) for key, value in data.items()
                    if isinstance(value, (int, float))}
        return {}

    def _mark_seen(self, listing_id):
        self.seen[str(listing_id)] = time.time()

    def _pruned_seen(self):
        now = time.time()
        fresh = {listing_id: seen_at for listing_id, seen_at in self.seen.items()
                 if now - seen_at <= SEEN_TTL_SECONDS}
        if len(fresh) > MAX_SEEN_IDS:
            newest = sorted(fresh.items(), key=lambda item: (item[1], item[0]))
            fresh = dict(newest[-MAX_SEEN_IDS:])
        return fresh

    def _save_seen(self):
        self.seen = self._pruned_seen()
        parent = os.path.dirname(os.path.abspath(self.seen_file))
        os.makedirs(parent, exist_ok=True)
        tmp = self.seen_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(dict(sorted(self.seen.items())), fh, ensure_ascii=False)
        os.replace(tmp, self.seen_file)

    # -- retry helper ----------------------------------------------------
    def _with_retry(self, action, label):
        last_error = None
        for attempt in range(1, self.max_retries + 1):
            try:
                return action()
            except Exception as exc:
                last_error = exc
                self.logger.warning("%s failed (attempt %d/%d): %s",
                                    label, attempt, self.max_retries, exc)
                if attempt < self.max_retries:
                    time.sleep(self.backoff_base * (2 ** (attempt - 1)))
        raise last_error

    # -- polling ---------------------------------------------------------
    def poll_once(self):
        """One poll: fetch, filter, notify about new matching items.

        Returns the list of listings that were notified about.
        """
        listings = self._with_retry(
            lambda: self.source.fetch_listings(), "fetch listings")
        self.logger.info("fetched %d listings", len(listings))
        self.last_poll_at = time.time()
        self.poll_count += 1

        new_matching = []
        for listing in listings:
            if not isinstance(listing, dict):
                self.logger.warning("skipping non-object listing: %r", listing)
                continue
            listing_id = str(listing.get("id", ""))
            if not listing_id or listing_id in self.seen:
                continue
            if not matches(listing, self.keyword, self.max_price, self.city):
                # Not a match yet: leave it unmarked. If its price drops
                # or the filters change, a later poll can still notify.
                continue
            new_matching.append(listing)

        notified = []
        for listing in new_matching:
            listing_id = str(listing.get("id"))
            try:
                message = format_listing(listing)
                if self.dry_run:
                    self.logger.info("[dry-run] would notify: %s", message.replace("\n", " | "))
                else:
                    self._with_retry(lambda m=message: self.notifier.send(m), "notify")
                    self.logger.info("notified: %s", listing.get("title"))
            except Exception as exc:
                # One broken notification must not kill the whole poll:
                # log it, leave the item unmarked so it is retried next poll.
                self.logger.error("notify failed for %s: %s", listing_id, exc)
                continue
            self._mark_seen(listing_id)
            notified.append(listing)

        if self.seen:
            self._save_seen()
        self.notified_count += len(notified)
        self.logger.info("poll done: %d new matching item(s)", len(notified))
        return notified

    def run(self, interval=300, once=False, stop_event=None):
        """Poll loop. Returns when `once` is set or `stop_event` is set."""
        interval = max(1, interval)  # 0 would spin with no sleep at all
        stop = stop_event or threading.Event()
        self.logger.info("watcher started (interval=%ss, notifier=%s, dry_run=%s)",
                         interval, getattr(self.notifier, "name", "?"), self.dry_run)
        while not stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                self.logger.error("poll failed: %s", exc)
            if once or stop.is_set():
                break
            stop.wait(interval)
        self.logger.info("watcher stopped")


def start_status_server(watcher, port, logger, host="0.0.0.0"):
    """Start the /status endpoint. A busy port must not kill the watcher:
    log a warning and run without it. The endpoint is read-only JSON
    with no secrets, so it listens on all interfaces by default
    (override with --status-host)."""
    server = StatusServer(watcher, host=host, port=port)
    try:
        bound = server.start()
    except OSError as exc:
        logger.warning("status endpoint unavailable (port %d): %s", port, exc)
        return None
    logger.info("status endpoint on http://%s:%d/status", host, bound)
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="Watch listings and notify about new ones")
    parser.add_argument("--config", default=None,
                        help="TOML config file (default: watcher.toml next to this script, if present)")
    parser.add_argument("--source-url", default=None,
                        help="base URL of the listing API (default: http://127.0.0.1:8765)")
    parser.add_argument("--keyword", default=None, help="only notify for titles containing this")
    parser.add_argument("--max-price", type=float, default=None, help="only notify up to this price")
    parser.add_argument("--city", default=None, help="only notify for this city")
    parser.add_argument("--interval", type=int, default=None, help="seconds between polls (default: 300)")
    parser.add_argument("--once", action="store_true", help="poll a single time and exit")
    parser.add_argument("--dry-run", action="store_true", help="show what would be notified, send nothing")
    parser.add_argument("--seen-file", default=None)
    parser.add_argument("--log-file", default=None)
    parser.add_argument("--log-json", action="store_true", default=None,
                        help="log one JSON object per line instead of plain text")
    parser.add_argument("--status-port", type=int, default=None,
                        help="serve GET /status on this port (0 = disabled, default)")
    parser.add_argument("--status-host", default=None,
                        help="interface for GET /status (default: 0.0.0.0)")
    parser.add_argument("--notifier", default=None, choices=["console", "file", "telegram"],
                        help="notifier to use (default: telegram when credentials are set, else console)")
    parser.add_argument("--notify-file", default=None, help="path for the file notifier")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    settings = resolve_settings(args)
    logger = setup_logging(settings["log_file"], args.verbose, settings["log_json"])
    source = HttpListingSource(settings["source_url"])
    notifier = build_notifier(settings["notifier"], settings["notify_file"])
    logger.info("using notifier: %s", getattr(notifier, "name", "?"))
    watcher = Watcher(source, notifier, seen_file=settings["seen_file"],
                      keyword=settings["keyword"], max_price=settings["max_price"],
                      city=settings["city"], dry_run=args.dry_run, logger=logger)

    status_server = None
    if settings["status_port"]:
        status_server = start_status_server(watcher, settings["status_port"],
                                            logger, settings["status_host"])

    stop_event = threading.Event()

    def _handle_signal(signum, _frame):
        logger.info("received signal %d, shutting down", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    try:
        watcher.run(interval=settings["interval"], once=args.once, stop_event=stop_event)
    except KeyboardInterrupt:
        logger.info("interrupted, shutting down")
    finally:
        if status_server is not None:
            status_server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
