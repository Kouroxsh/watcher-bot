# watcher-bot

A bot that watches listings and messages you on Telegram when a new listing matches your filters. Just Python, no extra dependencies.

## Business use case

Instead of repeatedly checking a listing feed, a user can set matching criteria and receive a notification when a relevant new item appears. This is a prototype for alerting workflows using an authorized listing source.

**Demo walkthrough:** run the local demo to see simulated listings arrive across three rounds, matching items trigger notifications, and repeat listings get ignored. The demo uses a fake API, not a live third-party marketplace.

## Run

```bash
python3 demo.py
```

`demo.py` runs three polling rounds against a fake API and shows that only new listings trigger a notification. For real use:

```bash
python3 watcher.py --once --keyword سامسونگ --max-price 15000000 --city تهران
```

Pass the Telegram token with `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`; without them notifications go to the console and the bot still works. For the systemd unit, put them in `/etc/watcher-bot/env` (read by the unit via `EnvironmentFile`):

```bash
TELEGRAM_BOT_TOKEN=123456:ABC-def...
TELEGRAM_CHAT_ID=123456789
```

Tests:

```bash
python3 -m unittest
```

## What's inside

- Filters by title keyword, max price and city; a listing that fails a filter is not remembered, so a later price drop (or a filter change) still notifies
- Remembers listings it has seen and doesn't notify twice (seen entries expire after 30 days, at most 5,000 kept, so `seen.json` never grows forever)
- Retries a few times if the source or Telegram fails
- A `watcher.toml` config file (CLI flags beat env vars, env vars beat the config file)
- JSON logging, a `GET /status` endpoint (listens on all interfaces by default, so it works in Docker; `--status-host` to restrict it), a systemd unit for a Linux server, a Dockerfile
- 46 tests

## What it's not

The listing API is fake; Divar has no public API and nothing here scrapes Divar. Telegram hasn't been tested with a real token. Built for one user and one source, not hundreds.
