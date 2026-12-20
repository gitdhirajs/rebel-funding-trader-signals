# Strict FX · Oracle alert service

I use this scanner to find FX trades I can review for my $5,000 account. I model each candidate at 0.01 lot and check whether the estimated loss to its reported stop fits $5. The Oracle service still has `top10` in its name, but the number of eligible accounts changes as the leaderboard and prices change.

## How an alert qualifies

1. The Windows collector uses each visible trader's public viewing grant. Overall gain must be positive, including floating P/L. At least one completed FX ticket in the competition month must have a loss-side stop within the modeled budget.
2. The server checks the submitted evidence and rejects stale, incomplete or repeated batches. A new ticket must have opened after admission, have a valid stop and be at most 15 minutes old. A supplied target must be valid. A trader cannot stack multiple tickets on the same pair. An alerted pair stays reserved until its earlier ticket resolves.
3. [The risk check](rebel_affordable.py) verifies 0.01 lot and the loss to the stop, including spread and a $0.10 allowance. Open trades use the worse of the original and current distance. The MT5 quote limit is 180 seconds and $5 inclusive. Eligible FXCM references must be at most 90 seconds old and below $5 after buffering. Missing or invalid pricing blocks a new alert.
4. The tracker rechecks age, eligibility and price before delivery. Grades describe performance. They do not waive the checks. A missing ticket alone cannot establish a closure.

```text
EURUSD GBPUSD AUDUSD NZDUSD USDJPY USDCAD USDCHF
EURGBP EURJPY EURAUD EURCAD EURCHF EURNZD GBPJPY
GBPAUD GBPCAD GBPCHF GBPNZD AUDJPY AUDCAD AUDCHF
AUDNZD NZDJPY NZDCAD NZDCHF CADJPY CADCHF CHFJPY
```

**Scope of protection.** The budget is per ticket. Different pairs can lose together. The service cannot constrain total account losses, slippage, gaps, manual entries or the actual fill. It has no broker order route.

## Check the code offline

Use Python 3.12 in this directory. The tests use synthetic feeds and two small [M15 samples](test_data/) for historical checks. The USTEC sample exercises rejection of an unsupported instrument. It does not expand the 28-pair list.

```sh
python -m pip install -r requirements.txt
python -m pytest -q
```

## Deployment layout

- On Oracle, install this directory's contents in `/home/ubuntu/rebel-funding`. Install the dependencies in both the scanner virtual environment at `venv` and the tracker environment at `/home/ubuntu/bot_env`. The [systemd templates](systemd/) mirror the unit and drop-in layout. The scanner, tracker, M15 and FX reference units form the alert path. The reliability timer is a separate history job.
- Set private Discord values from [settings.env.example](settings.env.example) in the server's protected `.env`. Keep the Windows variables below on Windows. The public launchers take IDs and tokens from the environment. OCR also needs Tesseract.
- The Oracle feed directory is `~/.config/rebel-public-fx`. Create a private directory and an empty `enabled` file inside it for a fresh installation. The published strict launcher waits for that mode and a valid dynamic snapshot. It cannot switch to broad alerts when the marker is missing.
- On Windows set `ORACLE_SSH_HOST` to the SSH destination and `ORACLE_SSH_KEY` to the identity path. Verify the host key before unattended use. Run `python publish_public_fx.py` continuously while signed in. The collector checks up to 13 accounts about every five minutes, rotates through the pool and shares a request budget with closure reads. A cooldown or disconnected collector can leave coverage incomplete.
- Optional broker quotes use `python fx_quotes.py --publish`, a connected MT5 terminal and the Windows packages `MetaTrader5` and `psutil`. Set `MT5_LOGIN`, `MT5_SERVER` and optionally `MT5_TERMINAL`. Without broker quotes only qualifying reference prices can pass.
- Check `!timing`, `!rank rules` and `!open` in Discord. Preserve the position, eligibility and delivery records, the entire report queue and collector caches when updating. Never copy live data or environment files into Git.

## Source notes

The core scanner, pricing, reporting and tracker modules come from the Oracle deployment. The collector and quote reader come from the matching Windows tasks. This public package replaces machine-specific settings, points the optional chart reader at FundingPips Swing, removes the unused login requirement and disables the legacy MT4 bridge. The two versions share no working files or queues by default. Use distinct `SIGNAL_MENTION_DB` paths if running both under one OS account.
