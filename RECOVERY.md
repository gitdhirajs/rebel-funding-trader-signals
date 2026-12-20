# Restoring Rebel Funding Trader Signals

I run [Strict FX](strict-fx/) on Oracle and keep [All instruments](all-instruments/) as a separate research version. Recover Strict FX first. The two versions need separate state, queues and Discord destinations.

## Choose the recovery source

| Available backup | What can be recovered |
| --- | --- |
| GitHub checkout or matching source ZIP | Both scanner versions, tests, environment examples and Strict FX service templates. Supply new private configuration before use. |
| Private server snapshot | The deployed Strict FX code, settings, historical state, pending deliveries, service files and dependency versions at the time of the snapshot. |
| Private Windows snapshot | The collector, optional quote reader, support modules, task definitions and local caches. Reconfigure SSH for the replacement host. |

GitHub has no current paper ledger or private feed history. Starting empty loses continuity and may repeat alerts. Avoid mixing the private launchers with the public environment templates.

## Verify a clean checkout

Start in the repository root using Python 3.12, with credentials and live data absent. Keep the virtual environments outside the source tree.

```sh
set -eu
checks="$(mktemp -d)"
for profile in strict-fx all-instruments
do
  python3.12 -m venv "$checks/$profile"
  "$checks/$profile/bin/python" -m pip install -r "$profile/requirements.txt"
  (cd "$profile" && "$checks/$profile/bin/python" -m pytest -q)
done
```

## Restore Strict FX with delivery stopped

1. Confirm the old host cannot send alerts. On a fresh Ubuntu host, check the system clock, install Python 3.12 with venv support and install Tesseract. Use the paths in the [unit files](strict-fx/systemd/) or adjust every service and drop-in consistently.
2. For a public rebuild, put the contents of `strict-fx/` in `/home/ubuntu/rebel-funding`. Build the two environments at `/home/ubuntu/rebel-funding/venv` and `/home/ubuntu/bot_env`. Install [requirements.txt](strict-fx/requirements.txt) in each. Make `start_tracker.sh` executable. Set Discord values in a private `.env` using the [example](strict-fx/settings.env.example). For a private restore, use the matching snapshot and package lists instead.
3. Restore the latest consistent set of open positions, reported closures, sent signals, paper ledger, enrollment and watch state, report queue, reliability records, SQLite databases and M15 data. Keep the original owner and restrict access. Review queued reports against Discord before starting the tracker. A shared mentions database may already contain newer entries on an existing host.
4. Verify that `~/.config/rebel-public-fx/enabled` exists. Create `~/.local/share/rebel-m15` and `~/.local/state` if absent. Restore the service files, timers and both drop-ins under `/etc/systemd/system/`. Reload systemd and verify the unit paths. Keep the retired `rebel-scraper.service` disabled.
5. Follow the [Windows setup](strict-fx/README.md) to reconnect one collector to the replacement host. Verify its SSH host key and configure a valid identity. Reconnect the optional quote reader only if required. Wait for fresh board data and current eligible quotes. Old cached prices are unsuitable for new alerts.
6. Check risk limits, channels and delivery state. When ready, enable the three timers and two services below. Use `!timing`, `!rank rules` and `!open` to verify fresh data, filters and position continuity. A running service alone does not prove that the latest batch succeeded.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now rebel-m15.timer rebel-fx-reference.timer rebel-reliability.timer
sudo systemctl enable --now rebel-scraper-top10.service rebel-tracker.service
```

The optional Bernd chart reader needs the separate [Bernd deployment](https://github.com/gitdhirajs/bernd-blueprint/blob/main/RECOVERY.md). Recover it independently. The all-instruments profile has its own [isolated setup](all-instruments/README.md) and remains unscheduled.
