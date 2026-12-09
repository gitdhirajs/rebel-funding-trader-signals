# Rebel Funding — Production Architecture

## Overview
This system reads Rebel Funding leaderboard activity, detects live trader signals,
tracks matching MT5 positions, and delivers Discord reports. It is designed to run
24/7 on an Oracle Linux Cloud Server. The optional MT4 bridge can copy selected
majority signals to a terminal, but report generation and execution are separate paths.

## Active Oracle path

The production service is rebel-scraper-top10.service, running
live_signals_scraper_top10.py. It uses rebel_feed.py to fetch the current top 10
traders and their open, history, and closed-trade data. Four bounded request workers
replace browser rendering. Each scan:

1. validates the leaderboard and source timestamp;
2. checks the current top 10 across all symbols;
3. records new orders and pending-to-open status changes;
4. preserves saved positions when a source request fails;
5. writes one atomic report job for the Discord tracker.

Scans run every five minutes without overlap. trade_tracker_bot.py consumes the
queue, matches the owner's saved MT5 positions, and reports signals and confirmed
closures. The original Playwright scanner remains in live_signals_scraper.py as a
rollback path.

## Core Components

### 1. live_signals_scraper_top10.py
The active direct-feed scanner.
- **Top 10 pool**: Checks the current top 10 traders by percentage gain.
- **All symbols**: Includes FX, metals, indices, and crypto; it does not use the paper simulator's symbol allowlist.
- **State safety**: A failed source request keeps the previous saved position and marks that trader STALE; an entirely failed scan emits no success report.
- **Signal events**: Reports only new order/status events while retaining earlier positions for closure tracking.

### 2. live_signals_scraper.py
The legacy Playwright scanner. It remains available for rollback and uses the older
leaderboard browser workflow.
- **Daemon Mode**: Runs continuously in a `while True` loop, sleeping 5 minutes between cycles.
- **Top 50 Filter**: Scrapes the top 50 traders by %Gain (`PRIMARY_POOL_SIZE = 50`).
- **Majority Voting**: Groups open trades by symbol. If a symbol has multiple conflicting signals (e.g. 3 Buys and 1 Sell), it discards the minority direction and only trades the majority.
- **Anchor Logic**: When trading a symbol, it finds the **Highest Ranked Trader** in the majority group and "anchors" the MT4 trade to their specific `trade_id` (`MT4_ANCHORS`). It ignores when other lower-ranked traders close, and only closes the MT4 trade when that specific anchor trader closes theirs.

### 3. rebel_feed.py
Fetches the direct Rebel Funding API data and validates the response before the scanner
changes saved state.

### 4. trade_tracker_bot.py
Matches owner positions to master positions, handles explicit and Gemini-assisted
updates, and delivers queued reports to a configured Discord server channel.

### 5. mt4_bridge.py (Local File Bridge)
Handles the communication between the Python scraper and the MT4 Terminal *without* using MetaAPI or webhooks.
- **Writing Commands**: Python writes `OPEN` or `CLOSE` actions to `commands.csv`.
- **Reading State**: Python reads `account_state.csv` (written by MT4) to get live floating equity, balance, and currently open positions.
- **Risk Reporting**: Calculates current Daily Drawdown (4% limit) and Max Drawdown (10% limit) using floating equity. **It does NOT halt trading if breached** (by user request for demo testing), but it accurately reports the breach percentage on the Discord dashboard.
- **Anti-Hedging Rule**: Prevents opening a trade if ANY position is already open for that symbol.
- **Unlimited Positions**: There is no limit on the maximum number of concurrent open positions (removed `MAX_OPEN_POSITIONS`).

### 6. RebelGOAT_Bridge.mq4 (MT4 Expert Advisor)
Runs inside the MT4 terminal on the Oracle server.
- Triggers every 1 second via `OnTimer()`.
- Writes live account data and open trades to `account_state.csv` in the `MQL4/Files` directory.
- Reads `commands.csv`. If it finds a new command, it executes the trade (always `0.01` lots) and acknowledges it by replacing the command file with `ACK`.

### 7. setup_oracle_mt4.sh
A bash script for setting up the Oracle Ubuntu Cloud server. 
- Installs `wine` (Windows emulator for Linux) and `tightvncserver` (lightweight graphical desktop).
- Allows the user to connect via VNC Viewer to visually open MT4 and attach the EA, while Python runs in the background.

## Running the Bot on Oracle
1. Run `setup_oracle_mt4.sh` on the Oracle server to install Wine/VNC.
2. Connect via VNC Viewer (port 5901) and install MT4 (`wine mt4setup.exe`).
3. Place `RebelGOAT_Bridge.mq4` into the `MQL4/Experts` folder and drag it onto a chart.
4. Set environment variables in the SSH terminal:
   ```bash
   export MT4_FILES_DIR="$HOME/.wine/drive_c/Program Files (x86)/MetaTrader 4/MQL4/Files"
   export REBEL_EMAIL="..."
   export REBEL_PASSWORD="..."
   export DISCORD_WEBHOOK="..."
   ```
5. Run the scraper: `python3 live_signals_scraper.py`
