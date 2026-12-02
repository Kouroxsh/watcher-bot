"""Demo: run the watcher against the mock listing API.

Poll 1 notifies about the matching sample listing; then a new matching
listing appears and only it is notified on poll 2 (dedup via seen.json);
poll 3 finds nothing new.
"""

import os
import tempfile

from mock_listings import start_server
from notifiers import ConsoleNotifier
from watcher import Watcher, HttpListingSource


def main():
    server, store, url = start_server()
    print("Mock API up at %s  (%d listings)" % (url, store.count()))

    seen_file = os.path.join(tempfile.mkdtemp(prefix="watcher-demo-"), "seen.json")
    notifier = ConsoleNotifier()
    watcher = Watcher(
        HttpListingSource(url),
        notifier,
        seen_file=seen_file,
        keyword="سامسونگ",
        max_price=15000000,
        city="تهران",
    )

    print("\n--- poll 1: keyword=سامسونگ, max_price=15,000,000, city=تهران ---")
    notified = watcher.poll_once()
    print("notified about %d item(s)" % len(notified))

    print("\n--- a new matching listing appears between polls ---")
    store.add_listing({
        "id": "divar-1004",
        "title": "گوشی سامسونگ S23 با گارانتی",
        "price": 14000000,
        "city": "تهران",
        "url": "https://example.com/listings/divar-1004",
    })
    store.add_listing({
        "id": "divar-1005",
        "title": "گوشی سامسونگ A14",
        "price": 9000000,
        "city": "مشهد",  # wrong city: filtered out
        "url": "https://example.com/listings/divar-1005",
    })

    print("\n--- poll 2 ---")
    notified = watcher.poll_once()
    print("notified about %d item(s) (only the new Tehran one)" % len(notified))

    print("\n--- poll 3: nothing new, nothing sent ---")
    notified = watcher.poll_once()
    print("notified about %d item(s)" % len(notified))

    server.shutdown()
    print("\nDone. Total notifications sent: %d" % len(notifier.sent))


if __name__ == "__main__":
    main()
