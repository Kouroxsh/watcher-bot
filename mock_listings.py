"""Mock listing API: a fake stand-in for a real site API (e.g. Divar).

Serves GET /listings as JSON, and POST /listings to add a listing, so
tests and the demo can add listings between polls.

Run standalone:  python3 mock_listings.py [--port 8765]
"""

import json
import threading
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SAMPLE_LISTINGS = [
    {
        "id": "divar-1001",
        "title": "گوشی سامسونگ A54 در حد نو",
        "price": 12500000,
        "city": "تهران",
        "url": "https://example.com/listings/divar-1001",
    },
    {
        "id": "divar-1002",
        "title": "لپ‌تاپ لنوو ThinkPad T480",
        "price": 18000000,
        "city": "تهران",
        "url": "https://example.com/listings/divar-1002",
    },
    {
        "id": "divar-1003",
        "title": "دوچرخه شهری سایز ۲۶",
        "price": 6500000,
        "city": "اصفهان",
        "url": "https://example.com/listings/divar-1003",
    },
]


class MockListingStore:
    """Thread-safe in-memory list of listings."""

    def __init__(self, listings=None):
        self._lock = threading.Lock()
        self._listings = deepcopy(listings if listings is not None else SAMPLE_LISTINGS)

    def get_listings(self):
        with self._lock:
            return deepcopy(self._listings)

    def add_listing(self, listing):
        """Add a listing; returns the stored listing (fills a missing id)."""
        with self._lock:
            item = dict(listing)
            if not item.get("id"):
                item["id"] = "divar-%d" % (1000 + len(self._listings) + 1)
            self._listings.append(item)
            return deepcopy(item)

    def count(self):
        with self._lock:
            return len(self._listings)


def make_handler(store):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep stdout quiet
            pass

        def _send_json(self, payload, status=200):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/listings", "/listings/"):
                self._send_json({"listings": store.get_listings()})
            else:
                self._send_json({"error": "not found"}, status=404)

        def do_POST(self):
            if self.path.split("?", 1)[0] in ("/listings", "/listings/"):
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    data = json.loads(self.rfile.read(length) or b"{}")
                except json.JSONDecodeError:
                    self._send_json({"error": "invalid json"}, status=400)
                    return
                self._send_json(store.add_listing(data), status=201)
            else:
                self._send_json({"error": "not found"}, status=404)

    return Handler


def start_server(store=None, host="127.0.0.1", port=0):
    """Start the mock API in a background thread. Returns (server, store, url)."""
    store = store or MockListingStore()
    server = ThreadingHTTPServer((host, port), make_handler(store))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = "http://%s:%d" % (host, server.server_address[1])
    return server, store, url


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Mock listing API server")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    server, store, url = start_server(host=args.host, port=args.port)
    print("Mock listing API running at %s/listings (%d listings)" % (url, store.count()))
    print("Add one with: curl -X POST %s/listings -d '{\"title\": \"...\", \"price\": 1, \"city\": \"تهران\"}'" % url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
