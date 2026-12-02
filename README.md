# watcher-bot

A bot that watches listings and messages you on Telegram when a new listing matches your filters. Just Python, no extra dependencies.

## Run

```bash
python3 demo.py
```

`demo.py` runs three polling rounds against a fake API and shows that only new listings trigger a notification. For real use:

```bash
python3 watcher.py --once --keyword سامسونگ --max-price 15000000 --city تهران
```

Pass the Telegram token with `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`; without them notifications go to the console and the bot still works.

Tests:

```bash
python3 -m unittest
```

## What's inside

- Filters by title keyword, max price and city
- Remembers listings it has seen and doesn't notify twice
- Retries a few times if the source or Telegram fails
- A `watcher.toml` config file (CLI flags beat env vars, env vars beat the config file)
- JSON logging, a `GET /status` endpoint, a systemd unit for a Linux server, a Dockerfile
- 40 tests

## What it's not

The listing API is fake; Divar has no public API and nothing here scrapes Divar. Telegram hasn't been tested with a real token. Built for one user and one source, not hundreds.
