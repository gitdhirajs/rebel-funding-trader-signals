# All instruments · research scanner

I use this version to see how the top 10 public traders by gain spread their open and pending trades across markets. For example, I can see whether several traders are buying gold while others are selling an index. I also track confirmed closures to review how those positions ended. The scanner includes every reported instrument, even when it would fall outside my small-account rules.

The core scanner, ranking, Discord tracker and chart code are based on the 16 December Oracle copy saved before the FX switch. The reader uses the current public leaderboard format and per-trader viewing grants. The historical risk annotations use stored reference assumptions. They do not enforce the [strict FX](../strict-fx/) $5 ticket limit.

**This is a separate research version.** No second all-instrument service was observed on Oracle at publication. The included MT4 module cannot submit an order. This folder has no production schedule.

## Run in isolation

Use Python 3.12 and run the following commands from this directory.

```sh
python -m pip install -r requirements.txt
python -m pytest -q
```

For an independent instance, supply private environment values as listed in [settings.env.example](settings.env.example). Use separate Discord credentials, a separate channel and a separate `SIGNAL_MENTION_DB` path. Start `python -u live_signals_scraper_top10.py` and `python -u trade_tracker_bot.py` as separate processes in this directory. The scanner targets a five-minute interval. The tracker consumes completed reports from its own queue. Never reuse the strict version's state or queue.

The [all-symbol smoke test](test_all_symbols.py) processes five instrument types from a synthetic feed with network posting disabled. Optional historical replay utilities need a local archive, which is excluded from this package.
