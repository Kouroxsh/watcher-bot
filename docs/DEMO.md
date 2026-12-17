# Demo

## Scenario

Watch a mock listing feed for Samsung phones in Tehran costing at most 15,000,000 toman. A matching item is present on the first poll; a new matching item arrives later. A listing outside Tehran is filtered out.

## Run

```sh
python3 -m unittest
python3 demo.py
```

## Recorded result

Local run on 2026-12-17, Python 3.12.16; source commit `6cc45eb69b34`.

| Poll | Fetched listings | New alerts |
| --- | ---: | ---: |
| 1 | 3 | 1 (A54) |
| 2 | 5 | 1 (S23) |
| 3 | 5 | 0 |

All 46 unit tests passed. Two notifications were printed by the console notifier; no Telegram message was sent.

![Recorded polling result](preview.png)

## Before connecting a real data source

- Use an authorized listing API.
- Configure a bot token and a consenting destination chat. Keep credentials outside Git.
- Verify message delivery and failure recovery in a test chat. Run one watcher per configured source/user as intended by the prototype.

The mock feed and local notification output demonstrate filtering and deduplication, not a live marketplace integration.
