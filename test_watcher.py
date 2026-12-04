"""Tests for the listing watcher (stdlib unittest only).

Run:  python3 -m unittest -v
"""

import json
import logging
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from types import SimpleNamespace

from config import load_config_file, resolve_settings
from mock_listings import MockListingStore, start_server
from notifiers import ConsoleNotifier, FileNotifier, TelegramNotifier, build_notifier
from watcher import (HttpListingSource, JsonFormatter, MAX_SEEN_IDS,
                     SEEN_TTL_SECONDS, StatusServer, Watcher, matches)


def make_listing(listing_id, title="گوشی سامسونگ A54", price=12000000, city="تهران"):
    return {"id": listing_id, "title": title, "price": price, "city": city,
            "url": "https://example.com/listings/" + listing_id}


class FakeSource:
    """In-memory source whose fetch can be made to fail a few times."""

    def __init__(self, listings, fail_times=0):
        self.listings = list(listings)
        self.fail_times = fail_times
        self.calls = 0

    def fetch_listings(self):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ConnectionError("boom (transient)")
        return list(self.listings)


class CapturingNotifier:
    def __init__(self, fail_times=0):
        self.name = "capturing"
        self.sent = []
        self.fail_times = fail_times
        self.calls = 0

    def send(self, message):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("notify boom (transient)")
        self.sent.append(message)
        return True


class WatcherTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.seen_file = os.path.join(self.tmp.name, "seen.json")

    def tearDown(self):
        self.tmp.cleanup()

    def make_watcher(self, source, notifier=None, **kwargs):
        kwargs.setdefault("seen_file", self.seen_file)
        kwargs.setdefault("max_retries", 3)
        kwargs.setdefault("backoff_base", 0.01)  # keep tests fast
        return Watcher(source, notifier or CapturingNotifier(), **kwargs)


class TestDetection(WatcherTestBase):
    def test_new_item_detected_and_notified(self):
        watcher = self.make_watcher(FakeSource([make_listing("1")]))
        notified = watcher.poll_once()
        self.assertEqual(len(notified), 1)
        self.assertEqual(notified[0]["id"], "1")
        self.assertEqual(len(watcher.notifier.sent), 1)
        self.assertIn("سامسونگ", watcher.notifier.sent[0])

    def test_empty_source_notifies_nothing(self):
        watcher = self.make_watcher(FakeSource([]))
        self.assertEqual(watcher.poll_once(), [])
        self.assertEqual(watcher.notifier.sent, [])


class TestFilters(WatcherTestBase):
    def test_keyword_match_and_rejection(self):
        listings = [make_listing("1", title="گوشی سامسونگ A54"),
                    make_listing("2", title="لپ‌تاپ لنوو")]
        watcher = self.make_watcher(FakeSource(listings), keyword="سامسونگ")
        notified = watcher.poll_once()
        self.assertEqual([n["id"] for n in notified], ["1"])

    def test_max_price_match_and_rejection(self):
        listings = [make_listing("1", price=9000000),
                    make_listing("2", price=20000000)]
        watcher = self.make_watcher(FakeSource(listings), max_price=15000000)
        notified = watcher.poll_once()
        self.assertEqual([n["id"] for n in notified], ["1"])

    def test_filtered_out_listing_not_marked_seen(self):
        # A listing above max_price is not remembered: if its price
        # drops later, the next poll still notifies about it.
        source = FakeSource([make_listing("1", price=20000000)])
        watcher = self.make_watcher(source, max_price=15000000)
        self.assertEqual(watcher.poll_once(), [])
        self.assertNotIn("1", watcher.seen)
        source.listings[0]["price"] = 9000000  # price drop
        notified = watcher.poll_once()
        self.assertEqual([n["id"] for n in notified], ["1"])
        self.assertIn("1", watcher.seen)

    def test_city_filter(self):
        listings = [make_listing("1", city="تهران"),
                    make_listing("2", city="اصفهان")]
        watcher = self.make_watcher(FakeSource(listings), city="تهران")
        notified = watcher.poll_once()
        self.assertEqual([n["id"] for n in notified], ["1"])

    def test_matches_helper_directly(self):
        item = make_listing("1", price=10000000, city="تهران")
        self.assertTrue(matches(item, keyword="سامسونگ", max_price=15000000, city="تهران"))
        self.assertFalse(matches(item, keyword="آیفون"))
        self.assertFalse(matches(item, max_price=5000000))
        self.assertFalse(matches(item, city="شیراز"))
        self.assertTrue(matches(item))  # no filters: everything matches


class TestDedup(WatcherTestBase):
    def test_seen_ids_not_renotified(self):
        source = FakeSource([make_listing("1")])
        watcher = self.make_watcher(source)
        watcher.poll_once()
        self.assertEqual(len(watcher.notifier.sent), 1)
        watcher.poll_once()  # same listing again
        self.assertEqual(len(watcher.notifier.sent), 1)

    def test_seen_ids_persist_across_restarts(self):
        source = FakeSource([make_listing("1")])
        self.make_watcher(source).poll_once()
        with open(self.seen_file, encoding="utf-8") as fh:
            self.assertIn("1", json.load(fh))
        # a fresh Watcher instance = a restart: must not re-notify
        watcher2 = self.make_watcher(source)
        watcher2.poll_once()
        self.assertEqual(watcher2.notifier.sent, [])

    def test_only_new_items_notified_after_restart(self):
        source = FakeSource([make_listing("1")])
        self.make_watcher(source).poll_once()
        source.listings.append(make_listing("2", title="گوشی سامسونگ S23"))
        watcher2 = self.make_watcher(source)
        notified = watcher2.poll_once()
        self.assertEqual([n["id"] for n in notified], ["2"])


class TestSeenPruning(WatcherTestBase):
    def test_legacy_list_seen_file_still_loads(self):
        with open(self.seen_file, "w", encoding="utf-8") as fh:
            json.dump(["1"], fh)
        watcher = self.make_watcher(FakeSource([make_listing("1")]))
        self.assertEqual(watcher.poll_once(), [])
        self.assertEqual(watcher.notifier.sent, [])

    def test_expired_seen_entries_pruned_on_save(self):
        now = time.time()
        with open(self.seen_file, "w", encoding="utf-8") as fh:
            json.dump({"old": now - SEEN_TTL_SECONDS - 1, "1": now}, fh)
        watcher = self.make_watcher(FakeSource([make_listing("2")]))
        watcher.poll_once()
        with open(self.seen_file, encoding="utf-8") as fh:
            seen = json.load(fh)
        self.assertNotIn("old", seen)
        self.assertIn("1", seen)
        self.assertIn("2", seen)

    def test_seen_capped_at_max_newest_kept(self):
        now = time.time()
        watcher = self.make_watcher(FakeSource([]))
        total = MAX_SEEN_IDS + 100
        watcher.seen = {str(i): now - (total - i) for i in range(total)}
        watcher._save_seen()
        with open(self.seen_file, encoding="utf-8") as fh:
            seen = json.load(fh)
        self.assertEqual(len(seen), MAX_SEEN_IDS)
        self.assertNotIn("0", seen)
        self.assertIn(str(total - 1), seen)


class TestDryRun(WatcherTestBase):
    def test_dry_run_sends_nothing(self):
        notifier = CapturingNotifier()
        watcher = self.make_watcher(FakeSource([make_listing("1")]),
                                    notifier=notifier, dry_run=True)
        notified = watcher.poll_once()
        self.assertEqual(len(notified), 1)          # it *would* notify
        self.assertEqual(notifier.sent, [])         # ...but sent nothing
        self.assertEqual(notifier.calls, 0)


class TestRetry(WatcherTestBase):
    def test_retry_on_transient_fetch_failure(self):
        source = FakeSource([make_listing("1")], fail_times=2)
        watcher = self.make_watcher(source)
        notified = watcher.poll_once()
        self.assertEqual(len(notified), 1)
        self.assertEqual(source.calls, 3)  # 2 failures + 1 success

    def test_retry_on_transient_notify_failure(self):
        notifier = CapturingNotifier(fail_times=1)
        watcher = self.make_watcher(FakeSource([make_listing("1")]), notifier=notifier)
        watcher.poll_once()
        self.assertEqual(len(notifier.sent), 1)
        self.assertEqual(notifier.calls, 2)

    def test_gives_up_after_max_retries(self):
        source = FakeSource([make_listing("1")], fail_times=99)
        watcher = self.make_watcher(source)
        with self.assertRaises(ConnectionError):
            watcher.poll_once()
        self.assertEqual(source.calls, 3)


class TestNotifiers(unittest.TestCase):
    def test_fallback_used_when_no_telegram_token(self):
        old_token = os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        old_chat = os.environ.pop("TELEGRAM_CHAT_ID", None)
        try:
            notifier = build_notifier()
            self.assertIsInstance(notifier, ConsoleNotifier)
        finally:
            if old_token is not None:
                os.environ["TELEGRAM_BOT_TOKEN"] = old_token
            if old_chat is not None:
                os.environ["TELEGRAM_CHAT_ID"] = old_chat

    def test_telegram_notifier_used_when_token_set(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "fake-token"
        os.environ["TELEGRAM_CHAT_ID"] = "12345"
        try:
            notifier = build_notifier()
            self.assertIsInstance(notifier, TelegramNotifier)
        finally:
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)
            os.environ.pop("TELEGRAM_CHAT_ID", None)

    def test_file_notifier_appends_to_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "notes.log")
            notifier = FileNotifier(path)
            notifier.send("hello")
            with open(path, encoding="utf-8") as fh:
                self.assertIn("hello", fh.read())


class TestMockApi(unittest.TestCase):
    def test_http_source_reads_mock_server(self):
        store = MockListingStore()
        server, store, url = start_server(store)
        try:
            listings = HttpListingSource(url).fetch_listings()
            self.assertEqual(len(listings), 3)
            self.assertEqual(listings[0]["id"], "divar-1001")
            store.add_listing(make_listing("divar-1004", title="گوشی سامسونگ S23"))
            listings = HttpListingSource(url).fetch_listings()
            self.assertEqual(len(listings), 4)
        finally:
            server.shutdown()
            server.server_close()


SAMPLE_TOML = """
[source]
url = "http://example.com:9999"

[filters]
keyword = "سامسونگ"
max-price = 15000000
city = "تهران"

[watcher]
interval = 60
log-json = true
status-port = 8080

[notifier]
type = "file"
file = "notes.log"
"""


def _blank_args(**overrides):
    args = SimpleNamespace(
        config=None, source_url=None, keyword=None, max_price=None, city=None,
        interval=None, seen_file=None, log_file=None, log_json=None,
        status_port=None, status_host=None, notifier=None, notify_file=None)
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


class TestConfig(unittest.TestCase):
    def test_toml_file_loads(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as fh:
            fh.write(SAMPLE_TOML)
            path = fh.name
        try:
            settings = load_config_file(path)
            self.assertEqual(settings["source_url"], "http://example.com:9999")
            self.assertEqual(settings["keyword"], "سامسونگ")
            self.assertEqual(settings["max_price"], 15000000.0)
            self.assertEqual(settings["city"], "تهران")
            self.assertEqual(settings["interval"], 60)
            self.assertTrue(settings["log_json"])
            self.assertEqual(settings["status_port"], 8080)
            self.assertEqual(settings["notifier"], "file")
            self.assertEqual(settings["notify_file"], "notes.log")
        finally:
            os.unlink(path)

    def test_env_overrides_config(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as fh:
            fh.write(SAMPLE_TOML)
            path = fh.name
        try:
            settings = resolve_settings(_blank_args(config=path),
                                        env={"WATCHER_INTERVAL": "120", "WATCHER_CITY": "اصفهان"})
            self.assertEqual(settings["interval"], 120)      # env wins over TOML
            self.assertEqual(settings["city"], "اصفهان")
            self.assertEqual(settings["keyword"], "سامسونگ")  # untouched: TOML kept
        finally:
            os.unlink(path)

    def test_cli_overrides_env_and_config(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as fh:
            fh.write(SAMPLE_TOML)
            path = fh.name
        try:
            settings = resolve_settings(
                _blank_args(config=path, interval=5, keyword="آیفون"),
                env={"WATCHER_INTERVAL": "120", "WATCHER_KEYWORD": "لنوو"})
            self.assertEqual(settings["interval"], 5)        # CLI wins over env + TOML
            self.assertEqual(settings["keyword"], "آیفون")
            self.assertEqual(settings["city"], "تهران")      # untouched: TOML kept
        finally:
            os.unlink(path)

    def test_defaults_without_config_or_env(self):
        import config as config_module
        old_path = config_module.DEFAULT_CONFIG_PATH
        config_module.DEFAULT_CONFIG_PATH = "/no/such/watcher.toml"
        try:
            settings = resolve_settings(_blank_args(), env={})
        finally:
            config_module.DEFAULT_CONFIG_PATH = old_path
        self.assertEqual(settings["source_url"], "http://127.0.0.1:8765")
        self.assertEqual(settings["interval"], 300)
        self.assertIsNone(settings["keyword"])
        self.assertFalse(settings["log_json"])
        self.assertEqual(settings["status_port"], 0)
        self.assertEqual(settings["status_host"], "0.0.0.0")

    def test_status_host_flag_overrides_default(self):
        settings = resolve_settings(_blank_args(status_host="127.0.0.1"), env={})
        self.assertEqual(settings["status_host"], "127.0.0.1")
        settings = resolve_settings(_blank_args(),
                                    env={"WATCHER_STATUS_HOST": "127.0.0.1"})
        self.assertEqual(settings["status_host"], "127.0.0.1")

    def test_missing_explicit_config_file_errors(self):
        with self.assertRaises(FileNotFoundError):
            resolve_settings(_blank_args(config="/no/such/watcher.toml"), env={})


class TestJsonLogging(unittest.TestCase):
    def test_json_formatter_emits_one_json_object_per_line(self):
        formatter = JsonFormatter()
        record = logging.LogRecord("watcher", logging.INFO, __file__, 1,
                                   "poll done: %d new matching item(s)", (2,), None)
        line = formatter.format(record)
        parsed = json.loads(line)
        self.assertEqual(parsed["level"], "INFO")
        self.assertEqual(parsed["message"], "poll done: 2 new matching item(s)")
        self.assertIn("timestamp", parsed)
        self.assertNotIn("\n", line)


class TestStatusEndpoint(WatcherTestBase):
    def test_status_server_defaults_to_all_interfaces(self):
        watcher = self.make_watcher(FakeSource([]))
        server = StatusServer(watcher, port=0)
        self.assertEqual(server.host, "0.0.0.0")
        port = server.start()
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/status" % port, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            server.stop()

    def test_status_json_reports_poll_stats(self):
        watcher = self.make_watcher(FakeSource([make_listing("1")]))
        watcher.poll_once()
        server = StatusServer(watcher, port=0)
        port = server.start()
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/status" % port, timeout=5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["seen_count"], 1)
            self.assertEqual(payload["notified_count"], 1)
            self.assertEqual(payload["polls"], 1)
            self.assertIsNotNone(payload["last_poll"])
            self.assertGreaterEqual(payload["uptime_seconds"], 0)
        finally:
            server.stop()

    def test_status_unknown_path_is_404(self):
        watcher = self.make_watcher(FakeSource([]))
        server = StatusServer(watcher, port=0)
        port = server.start()
        try:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen("http://127.0.0.1:%d/nope" % port, timeout=5)
            self.assertEqual(ctx.exception.code, 404)
        finally:
            server.stop()


class TestGracefulShutdown(WatcherTestBase):
    def test_stop_event_ends_run_loop(self):
        watcher = self.make_watcher(FakeSource([make_listing("1")]))
        stop = threading.Event()
        thread = threading.Thread(target=watcher.run,
                                  kwargs={"interval": 60, "stop_event": stop})
        thread.start()
        time.sleep(0.5)  # let at least one poll happen
        stop.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(watcher.poll_count, 1)

    def test_run_once_exits_after_one_poll(self):
        watcher = self.make_watcher(FakeSource([make_listing("1")]))
        watcher.run(interval=60, once=True)
        self.assertEqual(watcher.poll_count, 1)


class TestNotifierSelection(unittest.TestCase):
    def test_file_notifier_selected_by_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "notes.log")
            notifier = build_notifier("file", path)
            self.assertIsInstance(notifier, FileNotifier)
            notifier.send("hello")
            with open(path, encoding="utf-8") as fh:
                self.assertIn("hello", fh.read())

    def test_telegram_type_without_credentials_errors(self):
        old_token = os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        old_chat = os.environ.pop("TELEGRAM_CHAT_ID", None)
        try:
            with self.assertRaises(ValueError):
                build_notifier("telegram")
        finally:
            if old_token is not None:
                os.environ["TELEGRAM_BOT_TOKEN"] = old_token
            if old_chat is not None:
                os.environ["TELEGRAM_CHAT_ID"] = old_chat


class TestRobustness(WatcherTestBase):
    def test_non_numeric_price_does_not_crash(self):
        # Divar prices are often "توافقی" (negotiable), not a number.
        listings = [make_listing("1", price="توافقی"),
                    make_listing("2", price=None)]
        watcher = self.make_watcher(FakeSource(listings))
        notified = watcher.poll_once()
        self.assertEqual([n["id"] for n in notified], ["1", "2"])
        self.assertIn("توافقی", watcher.notifier.sent[0])

    def test_non_dict_listings_skipped(self):
        listings = [make_listing("1"), "garbage-string", 42, None]
        watcher = self.make_watcher(FakeSource(listings))
        notified = watcher.poll_once()
        self.assertEqual([n["id"] for n in notified], ["1"])

    def test_notify_failure_continues_to_next_item(self):
        # The first item fails every send attempt; the poll must still
        # notify about items 2 and 3, and item 1 stays unmarked so the
        # next poll retries it instead of losing it.
        listings = [make_listing("1"), make_listing("2"), make_listing("3")]
        notifier = CapturingNotifier(fail_times=2)
        watcher = self.make_watcher(FakeSource(listings), notifier=notifier,
                                    max_retries=2)
        notified = watcher.poll_once()
        self.assertEqual([n["id"] for n in notified], ["2", "3"])
        self.assertEqual(len(notifier.sent), 2)
        with open(self.seen_file, encoding="utf-8") as fh:
            seen = json.load(fh)
        self.assertNotIn("1", seen)
        self.assertIn("2", seen)
        # Next poll, with a working notifier, retries item 1.
        watcher2 = self.make_watcher(FakeSource(listings))
        self.assertEqual([n["id"] for n in watcher2.poll_once()], ["1"])

    def test_seen_file_missing_parent_dir_created(self):
        nested = os.path.join(self.tmp.name, "nested", "deep", "seen.json")
        watcher = self.make_watcher(FakeSource([make_listing("1")]),
                                    seen_file=nested)
        watcher.poll_once()
        self.assertTrue(os.path.exists(nested))

    def test_interval_clamped_to_at_least_one(self):
        settings = resolve_settings(_blank_args(interval=0), env={})
        self.assertEqual(settings["interval"], 1)
        settings = resolve_settings(_blank_args(),
                                    env={"WATCHER_INTERVAL": "-5"})
        self.assertEqual(settings["interval"], 1)

    def test_invalid_env_value_names_the_variable(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_settings(_blank_args(), env={"WATCHER_INTERVAL": "abc"})
        self.assertIn("WATCHER_INTERVAL", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            resolve_settings(_blank_args(), env={"WATCHER_LOG_JSON": "maybe"})
        self.assertIn("WATCHER_LOG_JSON", str(ctx.exception))

    def test_invalid_toml_value_names_the_setting(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as fh:
            fh.write('[watcher]\ninterval = "abc"\n')
            path = fh.name
        try:
            with self.assertRaises(ValueError) as ctx:
                resolve_settings(_blank_args(config=path), env={})
            self.assertIn("interval", str(ctx.exception))
        finally:
            os.unlink(path)

    def test_oversized_response_rejected(self):
        import watcher as watcher_module
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class BigHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = json.dumps({"listings": [{"id": "1"}] * 100}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), BigHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        old_cap = watcher_module.MAX_RESPONSE_BYTES
        watcher_module.MAX_RESPONSE_BYTES = 50
        try:
            url = "http://127.0.0.1:%d" % server.server_address[1]
            with self.assertRaises(ValueError):
                HttpListingSource(url).fetch_listings()
        finally:
            watcher_module.MAX_RESPONSE_BYTES = old_cap
            server.shutdown()
            server.server_close()

    def test_status_server_busy_port_returns_none(self):
        import watcher as watcher_module
        watcher = self.make_watcher(FakeSource([]))
        first = StatusServer(watcher, port=0)
        port = first.start()
        try:
            logger = logging.getLogger("test")
            result = watcher_module.start_status_server(watcher, port, logger)
            self.assertIsNone(result)
        finally:
            first.stop()

    def test_telegram_non_dict_response_is_notifier_error(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from notifiers import NotifierError

        class ListHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = b"[1, 2]"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), ListHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        old_url = TelegramNotifier.API_URL
        TelegramNotifier.API_URL = "http://127.0.0.1:%d/bot%%s/sendMessage" % server.server_address[1]
        try:
            notifier = TelegramNotifier("fake-token", "123")
            with self.assertRaises(NotifierError):
                notifier.send("hello")
        finally:
            TelegramNotifier.API_URL = old_url
            server.shutdown()
            server.server_close()

    def test_mock_api_accepts_query_string(self):
        store = MockListingStore()
        server, store, url = start_server(store)
        try:
            with urllib.request.urlopen(url + "/listings?x=1", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(len(json.loads(resp.read())["listings"]), 3)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
