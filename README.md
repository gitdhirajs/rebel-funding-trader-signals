# Rebel Funding Trader Signals

Oracle Cloud services for monitoring Rebel Funding traders, tracking matching MT5
positions, and sending concise Discord reports.

## What it does

- Reads the live Rebel Funding leaderboard and checks the current top 10 traders.
- Detects new orders, pending-to-open changes, and confirmed closures.
- Tracks the owner's positions and matches them with master traders.
- Sends formatted Discord reports with entries, stops, targets, status, and risk.
- Keeps a paper-trading simulator and an optional MT4/MT5 bridge for testing.
- Includes historical trade, candle, and news data for strategy research.

The production flow is:

Rebel Funding feed → top-10 scanner → report queue → Discord tracker → report

The scanner and optional execution bridge are separate. The scanner does not place
broker orders unless the bridge is explicitly enabled.

## Production deployment

The active Oracle service is rebel-scraper-top10.service, running
live_signals_scraper_top10.py. It scans every five minutes without overlapping
runs and preserves saved positions when a source request fails. The legacy
Playwright scanner, live_signals_scraper.py, remains available as a rollback path.

The live project directory is /home/ubuntu/rebel-funding. Runtime state, report
queues, credentials, and service files stay on the server and are not committed.

## Main components

| Component | Responsibility |
|---|---|
| rebel_feed.py | Fetches and validates leaderboard, open-position, history, and closure data. |
| live_signals_scraper_top10.py | Runs the active direct-feed top-10 scan. |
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

Inspect the production scanner on Oracle:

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
