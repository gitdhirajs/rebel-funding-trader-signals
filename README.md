# Rebel Funding Trader Signals

I follow traders on the public RebelsFunding competition leaderboard. I want to see which positions they open, where they put their stops and how those trades close. A trader can rank highly while taking risks that are too large for my $5,000 account, so I use two scanners for different questions.

| What I want to know | Scanner | What it covers |
| --- | --- | --- |
| Which trades fit my small-account rules? | **[Strict FX](strict-fx/)** | The 28 currency pairs I monitor for Discord alerts. This is the version I run on Oracle. |
| What are the leading traders doing across markets? | [All instruments](all-instruments/) | FX, gold, indices, crypto, oil and other symbols traded by the top 10 accounts by gain. I keep this version for separate research. |

## How I use Strict FX

I start with visible accounts showing positive overall gain. Each needs a completed FX trade this competition month with a reported stop that fits my risk budget. The Windows collector rotates through these accounts roughly every five minutes. Oracle checks the data and sends qualifying alerts to Discord.

For each new ticket, I check the following rules.

- The pair must be on the [FX list](strict-fx/README.md), with a valid stop and a fresh quote.
- At **0.01 lot**, estimated loss to the stop must stay within **$5 per ticket** including modeled costs. Reference quotes must come in below $5.
- The position must be at most **15 minutes old** and opened after the account qualified. Duplicate exposure on the same pair is filtered out.

I use `!timing` to check how fresh the feed is, `!rank rules` to review the selection criteria and `!open` to follow previously alerted tickets. The tracker looks for evidence of a close before reporting an outcome.

**I review every decision manually.** Neither scanner places orders. The $5 estimate applies to one ticket. It cannot enforce my account-wide daily loss limit or prevent losses from gaps, slippage or several correlated trades.

## Recovery and testing

I keep a [recovery checklist](RECOVERY.md) for rebuilding the Oracle services, reconnecting Windows and verifying alert history after a move.

Use Python 3.12. Start in either [strict-fx](strict-fx/) or [all-instruments](all-instruments/) and run the tests in that folder. Each profile has its own dependencies, setup guide and queue.

```sh
python -m pip install -r requirements.txt
python -m pytest -q
```

The Oracle service runs independently of GitHub. Keep credentials, account records and deployment state private.
