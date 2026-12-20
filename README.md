# Rebel Funding Trader Signals

**Oracle release · 20 December 2026 UTC** · [Strict FX](strict-fx/) is the current small-instrument scanner. Open that folder for the collector, scanner, Discord tracker, tests and systemd files.

| Version | Coverage | Alert checks | Deployment |
| --- | --- | --- | --- |
| [Strict FX](strict-fx/) | 28 currency pairs across qualifying public accounts | Valid stop, fresh quote, 0.01 lot, estimated loss up to $5 per ticket, maximum age 15 minutes | Active on Oracle with a Windows public feed |
| [All instruments](all-instruments/) | All symbols returned for the top 10 traders by gain | Reports broad activity, including tickets outside the strict budget | Separate research version based on the earlier Oracle scanner |

Both published folders are read-only alert services. Run them from separate working directories with separate Discord destinations. The strict screen estimates each ticket individually. It cannot enforce account-wide exposure, daily drawdown or actual execution prices.

For the strict service, use `!timing` for freshness, `!rank rules` for membership and `!open` for watched tickets. A missing signal can mean the public source is delayed or a risk check failed.

## Earlier code at the repository root

The original code, research data, optional trading bridge and GitHub workflows remain available for compatibility. The historical setup below applies to those root files. Use the linked profile directories above for this release.

## Main components

| Component | Responsibility |
|---|---|
| rebel_feed.py | Fetches and validates leaderboard, open-position, history, and closure data. |
| live_signals_scraper_top10.py | Runs the earlier direct-feed top-10 scan. |
| trade_tracker_bot.py | Tracks owner positions and delivers reports. |
| discord_messages.py | Formats signal, position, and closure messages. |
| gemini_tracker.py | Reads MT5 screenshots and natural-language trade updates. |
| report_store.py | Stores report jobs safely until delivery succeeds. |
| signal_mentions.py | Prevents duplicate Discord mentions. |
| reliability_runner.py and trader_reliability.py | Measure trader signal reliability. |
| paper_trading.py | Simulates account rules without placing broker orders. |
| mt4_bridge.py and RebelGOAT_Bridge.mq4 | Optional terminal command and account-state bridge. |
| analyze.py and filtered_analysis.py | Analyze historical trader data. |

## Setup

Use Python 3.12. Install the research and scanner dependencies with:

~~~bash
pip install -r requirements.txt
~~~

For the Discord tracker, also install the OCR and image dependencies:

~~~bash
pip install discord.py requests Pillow pytesseract
~~~

Set credentials through environment variables. Never commit .env files, bot
tokens, webhooks, or saved trading state.

## Useful commands

Run the focused regression suite:

~~~bash
python -m unittest test_fast_feed test_message_cards test_scanner_messages test_trade_tracker test_completed_reports test_gemini_tracker -q
~~~

Inspect the Oracle service using its historical unit name.

~~~bash
systemctl status rebel-scraper-top10.service
journalctl -u rebel-scraper-top10.service
~~~

## Data directories

- trader_trades/ — historical trader workbooks.
- candle_data/ — OHLCV candles for research.
- summary*.csv — aggregated analysis outputs.
- trading_journal* — journal exports and reports.

## Safety

Paper trading is the default research path. Review risk limits, credentials, and
the target terminal before enabling any execution bridge.
