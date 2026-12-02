"""Notifiers: Telegram Bot API + no-credential fallbacks.

TelegramNotifier talks to api.telegram.org with urllib (stdlib only).
If no bot token / chat id is configured, build_notifier() returns the
console notifier, so the watcher runs with zero credentials.
"""

import json
import os
import urllib.error
import urllib.request


class NotifierError(Exception):
    pass


class TelegramNotifier:
    """Sends messages through a Telegram bot (needs a real token + chat id)."""

    API_URL = "https://api.telegram.org/bot%s/sendMessage"

    def __init__(self, token, chat_id, timeout=10):
        if not token or not chat_id:
            raise ValueError("TelegramNotifier needs both token and chat_id")
        self.token = token
        self.chat_id = chat_id
        self.timeout = timeout
        self.name = "telegram"

    def send(self, message):
        payload = json.dumps(
            {"chat_id": self.chat_id, "text": message}
        ).encode("utf-8")
        request = urllib.request.Request(
            self.API_URL % self.token,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                data = json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raise NotifierError("Telegram API error %s: %s" % (exc.code, exc.read().decode("utf-8", "replace")))
        except urllib.error.URLError as exc:
            raise NotifierError("Telegram request failed: %s" % exc.reason)
        if not isinstance(data, dict) or not data.get("ok"):
            raise NotifierError("Telegram API refused: %s" % data)
        return True


class ConsoleNotifier:
    """Fallback notifier: prints the notification to stdout."""

    def __init__(self):
        self.name = "console"
        self.sent = []  # keeps a copy, handy for tests and the demo

    def send(self, message):
        self.sent.append(message)
        print("[NOTIFY] %s" % message)
        return True


class FileNotifier:
    """Fallback notifier: appends each notification to a text file."""

    def __init__(self, path="notifications.log"):
        self.name = "file"
        self.path = path
        self.sent = []

    def send(self, message):
        self.sent.append(message)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(message + "\n")
        return True


def build_notifier(notifier_type=None, file_path=None):
    """Pick a notifier.

    "telegram" needs TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID in the
    environment. "file" appends to `file_path`. When `notifier_type` is
    None, telegram is used if credentials are set, else the console.
    """
    if notifier_type == "file":
        return FileNotifier(file_path or "notifications.log")
    if notifier_type == "console":
        return ConsoleNotifier()
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if notifier_type == "telegram":
        if not token or not chat_id:
            raise ValueError("telegram notifier needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
        return TelegramNotifier(token, chat_id)
    if notifier_type:
        raise ValueError("unknown notifier type: %r" % (notifier_type,))
    if token and chat_id:
        return TelegramNotifier(token, chat_id)
    return ConsoleNotifier()
