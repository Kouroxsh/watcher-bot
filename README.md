# watcher-bot

Watches listings for you and pings you on Telegram when a new one matches what you're looking for. Plain Python, nothing to install.

```bash
python3 demo.py
```

That runs three rounds against a fake listings API so you can see it only notifies about new matches. For real use it looks like this:

```bash
python3 watcher.py --once --keyword سامسونگ --max-price 15000000 --city تهران
```

Give it `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` and the notifications go to Telegram; without them they just print to the console and everything else still works.

Tests:

```bash
python3 -m unittest
```

It filters on the title, a max price and a city, remembers what it's already seen so it doesn't message you twice, and retries if the source or Telegram has a hiccup. Settings live in `watcher.toml` — a CLI flag beats an env var, an env var beats the file. There's JSON logging, a `GET /status` endpoint if you want to check on it, a systemd unit and a Dockerfile if you want it running on a server. 40 tests.

Fair warning: the listings API here is fake. Divar doesn't have a public API and nothing in here scrapes it. Telegram hasn't been tried with a real token yet, and this is built for one person watching one source, not a hundred users.
