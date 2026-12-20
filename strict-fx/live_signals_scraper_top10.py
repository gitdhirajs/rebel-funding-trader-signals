import os
import time
import json
import requests
import discord_messages as cards
import report_store
import report_timing
from pathlib import Path
from datetime import datetime, timezone, timedelta
import rebel_stop_risk
import rebel_feed
import paper_trading as paper
import mt4_bridge as mt4

# --- CONFIGURATION ---
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK")

if __name__ == "__main__" and not DISCORD_WEBHOOK:
    print("Set DISCORD_WEBHOOK before starting.")
    exit(1)

# The optional bridge keeps its original pool. New research is read-only.
SCAN_INTERVAL_SECONDS = 300

def has_symbol(symbol):
    """Accept every instrument; reject only missing symbol placeholders."""
    return symbol is not None and str(symbol).strip().upper() not in {
        '', 'N/A', 'NA', 'NONE', 'NULL', '-', '--'
    }

# We will track already sent signals so we don't spam the same open trade
STATE_FILE = "sent_signals.json"

def load_sent_signals():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, 'r') as f:
                return set(json.load(f))
        except:
            return set()
    return set()

def save_sent_signals(signals):
    report_store.atomic_json(STATE_FILE, list(signals))

SENT_SIGNALS = load_sent_signals()
SIGNALS_SENT_THIS_RUN = 0
NOTIFIED_THIS_RUN_GROUPS = set()
REPORT_SIGNAL_CARDS = []
SCAN_CLOSURES = {}
SCAN_TRADERS = {}
CHECKED_TRADERS = set()


def closure_record(key, closed, trader, saved=None):
    saved = saved or {}
    return dict(closed, symbol=saved.get('symbol') or closed.get('Symbol', 'N/A'),
                direction=saved.get('direction') or closed.get('Direction', 'N/A'),
                entry=saved.get('entry') or closed.get('Open price', 'N/A'),
                trader=trader['name'], rank=trader.get('rank', saved.get('rank', '?')),
                order=key.rsplit('_', 1)[-1],
                reported_signal=any(key + '_' + status in SENT_SIGNALS for status in ('OPEN', 'PENDING','NO_SL')))


def reconcile_missing_position(key, closed_trades, trader):
    """Missing is not closed. Retain the order until its own history confirms closure."""
    order = key.rsplit('_', 1)[-1]
    closed = next((t for t in closed_trades if str(t.get('Order number')) == order), None)
    if closed is None:
        OPEN_POSITIONS[key]['status'] = 'UNCONFIRMED'
        return None
    SCAN_CLOSURES[key] = closure_record(key, closed, trader, OPEN_POSITIONS[key])
    return closed

# We also track which open/pending trades we've already notified about, per
# trader, so we can tell when one of them disappears (i.e. gets closed).
POSITIONS_FILE = "open_positions.json"

def load_open_positions():
    if os.path.exists(POSITIONS_FILE):
        try:
            with open(POSITIONS_FILE, 'r') as f:
                return json.load(f)
        except:
            return {}
    return {}

def save_open_positions(positions):
    report_store.atomic_json(POSITIONS_FILE, positions)

OPEN_POSITIONS = load_open_positions()

MT4_ANCHOR_FILE = "mt4_anchors.json"

def load_mt4_anchors():
    if os.path.exists(MT4_ANCHOR_FILE):
        try:
            with open(MT4_ANCHOR_FILE, 'r') as f:
                return json.load(f)
        except:
            return {}
    return {}

def save_mt4_anchors(anchors):
    with open(MT4_ANCHOR_FILE, 'w') as f:
        json.dump(anchors, f)

MT4_ANCHORS = load_mt4_anchors()

PAPER_LEDGER = paper.load_ledger()

def post_cards(embeds, notify=False):
    # One notification and one complete message per pair/report.
    if not embeds:
        return True
    owner = os.environ.get("TRADE_USER_ID", "")
    ping = f"<@{owner}>" if notify and owner.isdecimal() and int(owner) > 0 else None
    size = sum(len(e.get('title', '')) + len(e.get('description', '')) +
               len(e.get('footer', {}).get('text', '')) +
               sum(len(f['name']) + len(f['value']) for f in e.get('fields', [])) for e in embeds)
    try:
        if len(embeds) <= 10 and size <= 5900:
            response = requests.post(DISCORD_WEBHOOK,
                                     json=cards.payload(embeds, ping, int(owner) if ping else None), timeout=20)
        else:
            # Discord limits long messages; keep every order in a same-message attachment.
            report = '\n\n'.join(e['title'] + '\n' + e['description'] + '\n' +
                                  '\n\n'.join(f['name'] + '\n' + f['value'] for f in e.get('fields', [])) +
                                  '\n' + e.get('footer', {}).get('text', '') for e in embeds)
            summary = dict(embeds[0])
            summary.pop('fields', None)
            summary['description'] += '\n\n**All order details are attached in full_trade_report.txt.**'
            response = requests.post(DISCORD_WEBHOOK,
                                     data={'payload_json': json.dumps(cards.payload([summary], ping, int(owner) if ping else None))},
                                     files={'file': ('full_trade_report.txt', report.replace('```', '').encode('utf-8'), 'text/plain')}, timeout=20)
        if response.status_code not in (200, 204):
            print(f"Discord delivery failed: HTTP {response.status_code}")
            return False
    except requests.RequestException as exc:
        print(f"Discord delivery failed: {type(exc).__name__}")
        return False
    return True


def post_discord(msg_text):
    if "[PAPER]" in msg_text:
        return True
    return post_cards(cards.activity_cards(msg_text))


def group_and_send_signals(signals_list):
    global SIGNALS_SENT_THIS_RUN

    # A cohort is one scan's newly detected order/status events, at any price.
    # Older open positions remain tracked for closures but cannot vote or reappear.
    signals_list = [(trader, td) for trader, td in signals_list
                    if f"{trader['name']}_{td.get('Order number', '')}_{td.get('Status', '')}" not in SENT_SIGNALS]
    new_ids = {f"{trader['name']}_{td.get('Order number', '')}_{td.get('Status', '')}"
               for trader, td in signals_list}
    report_groups = {}
    for trader, td in signals_list:
        symbol = str(td.get('Symbol', 'N/A')).upper().replace('/', '').strip()
        key = (symbol, str(td.get('Direction', 'N/A')).upper(), str(td.get('Status', 'N/A')).upper())
        report_groups.setdefault(key, []).append((trader, td))
    REPORT_SIGNAL_CARDS.extend(cards.signal_report_cards(
        report_groups, seen_signal_ids=SENT_SIGNALS))

    # --- MAJORITY VOTING ---
    # Extra traders are visible to Discord only. Never expand the execution universe.
    if mt4.is_configured():
        signals_list = [(t, td) for t, td in signals_list if int(t['rank']) <= 10]
    # For OPEN signals, only alert/trade the direction that has the most traders.
    open_tally = {}
    for trader, td in signals_list:
        stat = str(td.get('Status', 'N/A')).upper()
        if stat == 'OPEN':
            sym = str(td.get('Symbol', 'N/A')).strip()
            dir = str(td.get('Direction', 'N/A')).upper()
            name = trader['name']

            if sym not in open_tally:
                open_tally[sym] = {"BUY": set(), "SELL": set()}
            if dir in ["BUY", "SELL"]:
                open_tally[sym][dir].add(name)

    majority_directions = {}
    for sym, counts in open_tally.items():
        buy_cnt = len(counts["BUY"])
        sell_cnt = len(counts["SELL"])
        if buy_cnt > sell_cnt:
            majority_directions[sym] = "BUY"
        elif sell_cnt > buy_cnt:
            majority_directions[sym] = "SELL"
        else:
            majority_directions[sym] = "NONE" # Tie (discard both)

    filtered_signals = []
    for trader, td in signals_list:
        stat = str(td.get('Status', 'N/A')).upper()
        sym = str(td.get('Symbol', 'N/A')).strip()
        dir = str(td.get('Direction', 'N/A')).upper()

        if stat == 'OPEN':
            if majority_directions.get(sym) == dir:
                filtered_signals.append((trader, td))
            else:
                print(f"Skipping {sym} {dir} by {trader['name']} (Not the majority direction or it's a tie)")
        else:
            filtered_signals.append((trader, td))

    signals_list = filtered_signals
    # ------------------------

    groups = {}
    for trader, td in signals_list:
        name = trader['name']
        trade_id = f"{name}_{td.get('Order number', '')}_{td.get('Status', '')}"
        if trade_id in SENT_SIGNALS:
            continue

        sym = str(td.get('Symbol', 'N/A')).strip()
        dir = str(td.get('Direction', 'N/A')).upper()
        stat = str(td.get('Status', 'N/A')).upper()
        key = (sym, dir, stat)

        if key not in groups:
            groups[key] = []
        groups[key].append((trader, td))

    if not groups:
        SENT_SIGNALS.update(new_ids)
        return

    for (sym, dir, stat), items in groups.items():
        unique_traders = {}
        for trader, td in items:
            name = trader['name']
            if name not in unique_traders:
                unique_traders[name] = (trader, td)
            trade_id = f"{name}_{td.get('Order number', '')}_{td.get('Status', '')}"
            SENT_SIGNALS.add(trade_id)

        # Delivery happens once, through the tracker, after the completed scan.
        SIGNALS_SENT_THIS_RUN += 1

        # Execute trade on MT4 (only for OPEN signals, not PENDING)
        if stat == 'OPEN' and mt4.is_configured():
            # Find the top-ranked trader in this group to use as anchor
            anchor_pos_key = None
            best_rank = float('inf')
            for name, (trader, td) in unique_traders.items():
                try:
                    rank = int(str(trader.get('rank', '999')).replace('#', '').strip())
                except ValueError:
                    rank = 999
                if rank < best_rank:
                    best_rank = rank
                    anchor_pos_key = f"{name}_{td.get('Order number', '')}"

            success, mt4_msg = mt4.execute_open(sym, dir)
            print(f"[MT4] {mt4_msg}")
            if success:
                if anchor_pos_key:
                    MT4_ANCHORS[mt4.normalize_symbol(sym)] = anchor_pos_key
                    save_mt4_anchors(MT4_ANCHORS)
                    anchor_name = anchor_pos_key.split('_')[0]
                    mt4_msg += f"\n*(Anchored to top ranker **{anchor_name.upper()}** - will close only when they close)*"
                post_discord(f"🤖 **AUTO-TRADE**: {mt4_msg}")
            else:
                post_discord(f"⚠️ **MT4 ERROR**: {mt4_msg} (Symbol: {sym})")
    SENT_SIGNALS.update(new_ids)


def send_discord_close(trader_name, saved_position, closed_match, order_num='N/A'):
    """Alert that a previously-notified open/pending trade is no longer open."""
    global SIGNALS_SENT_THIS_RUN

    # if post_cards([cards.master_close_card(trader_name, saved_position, closed_match, order_num)]):
    if True:
        print(f"[{datetime.now()}] Muted master update for {trader_name} - {saved_position.get('symbol')}")
        SIGNALS_SENT_THIS_RUN += 1


def run_scraper(snapshot=None):
    import pf_priority
    import rebel_affordable as affordable
    import riskmetrics_flow
    import fx_closure_watch
    global SIGNALS_SENT_THIS_RUN, SENT_SIGNALS, OPEN_POSITIONS
    started = time.monotonic()
    print(f"[{datetime.now()}] Starting Forex review...", flush=True)
    SENT_SIGNALS = load_sent_signals()
    OPEN_POSITIONS = load_open_positions()
    SIGNALS_SENT_THIS_RUN = 0
    REPORT_SIGNAL_CARDS.clear()
    SCAN_CLOSURES.clear()
    SCAN_TRADERS.clear()
    CHECKED_TRADERS.clear()
    try:
        tracked = json.loads((Path(__file__).parent / 'my_open_trades.json').read_text())
    except (OSError, ValueError):
        tracked = []
    if snapshot is None:
        snapshot = rebel_feed.fetch_top10(limit=affordable.TOP)
    risk_data = pf_priority.snapshot()
    mark_at = datetime.now(timezone.utc).timestamp()
    marks = affordable.prices(mark_at)
    for error in snapshot['errors']:
        print(f"Trader #{error['rank']} {error['name']} unavailable: {error['error']}; saved positions kept", flush=True)
    if not snapshot['results'] and not snapshot.get('screened_out') and not snapshot.get('fx_pool'):
        raise RuntimeError('No trader data fetched; no successful scan report generated')
    for result in snapshot['results']:
        master = result['trader']
        name, gain_text, profit_text = master['name'], master['gain'], str(master['profit'])
        closed_trades = result['closed'] if result.get('history_refreshed',True) else []
        performance = affordable.fx_performance(result, snapshot['source_updated_at'], marks, mark_at)
        if not result.get('history_verified',True):
            performance = {}
        win = performance.get('win_rate')
        win_rate_str = f'{win:.1%}' if win is not None else 'N/A'

        profit_val = profit_text.replace('$', '').replace(',', '').strip()

        trader_info = {
            'name': name,
            'rank': master['rank'],
            'performance': performance,
            'account_key': affordable.account_key(master.get('id'),snapshot['source_updated_at']),
            'public_id': str(master.get('id') or ''),
            'fx_member': bool(snapshot.get('fx_pool') and result.get('fx_member')),
            'history_verified': result.get('history_verified',True),
            'win_rate': win_rate_str,
            'total_return': profit_val,
            'gain': gain_text
        }

        SCAN_TRADERS[name] = trader_info
        # Recover closures of previously reported signals, including legacy
        # positions removed before closed-history evidence became visible.
        for closed in closed_trades:
            key = f"{name}_{closed.get('Order number', '')}"
            if key + '_OPEN' in SENT_SIGNALS or key + '_NO_SL' in SENT_SIGNALS:
                SCAN_CLOSURES[key] = closure_record(key, closed, trader_info, OPEN_POSITIONS.get(key))
        # Recover closure evidence even for a previously removed master key.
        for saved_trade in tracked:
            if saved_trade.get('matched_master') == name:
                key = saved_trade.get('matched_key', '')
                order = key.rsplit('_', 1)[-1]
                closed = next((t for t in closed_trades if t.get('Order number') == order), None)
                if closed:
                    SCAN_CLOSURES[key] = closure_record(key, closed, trader_info, OPEN_POSITIONS.get(key))

        current_position_keys = set()
        for td in result['current']:
            status_label = td['Status']
            order_num = td.get('Order number', '')
            pos_key = f"{name}_{order_num}"
            current_position_keys.add(pos_key)
            new_ticket = pos_key not in OPEN_POSITIONS
            if new_ticket:
                OPEN_POSITIONS[pos_key] = {
                    'symbol': td.get('Symbol', 'N/A'),
                    'direction': td.get('Direction', 'N/A'),
                    'rank': trader_info.get('rank', 'N/A'),
                    'win_rate': trader_info.get('win_rate', 'N/A')
                }
                # Retain old ledger closures without adding new 0.1-lot paper entries.
            riskmetrics_flow.record_detection(OPEN_POSITIONS[pos_key], td, result.get('observed_at'),
                                              new_ticket=new_ticket)
            OPEN_POSITIONS[pos_key].update(status=status_label,
                symbol=td.get('Symbol'), direction=td.get('Direction'),
                rank=trader_info['rank'], win_rate=win_rate_str, gain=gain_text,
                entry=td.get('Open price', 'N/A'),
                opened_at=td.get('Opened at'),
                stop_loss=td.get('Stop loss', 'N/A'), take_profit=td.get('Take profit', 'N/A'),
                checked_at=datetime.now(timezone.utc).isoformat())

        CHECKED_TRADERS.add(name)
        # Anything we'd previously flagged as open/pending for this trader
        # that isn't in this run's tabs anymore has been closed (or cancelled).
        trader_prefix = f"{name}_"
        known_keys = [k for k in OPEN_POSITIONS if k.rsplit('_', 1)[0] == name]
        for pos_key in known_keys:
            if pos_key in current_position_keys:
                continue
            order_num = pos_key[len(trader_prefix):]
            closed_match = reconcile_missing_position(pos_key, closed_trades, trader_info)
            if not closed_match:
                continue
            if has_symbol(OPEN_POSITIONS[pos_key].get('symbol')):
                send_discord_close(name, OPEN_POSITIONS[pos_key], closed_match, order_num)

            if closed_match:
                paper_msg = paper.record_close(PAPER_LEDGER, pos_key, closed_match.get('Close price', 'N/A'))
                if paper_msg:
                    post_discord(paper_msg)
            del OPEN_POSITIONS[pos_key]

        print(f"Checked #{master['rank']} {name}: {len(result['current'])} open/pending, {len(closed_trades)} closed", flush=True)
    # One atomic publication per scan avoids repeated rewrites and partial snapshots.
    save_open_positions(OPEN_POSITIONS)
    # This scanner is research-only. Never route new observations to MT4.
    completed = datetime.now(timezone.utc)
    status_path = Path(__file__).parent / 'top10_scan_status.json'
    try:
        previous = json.loads(status_path.read_text())
    except (OSError, ValueError):
        previous = {}
    first_seen = completed.timestamp()
    if previous.get('source_updated_at') == snapshot['source_updated_at']:
        first_seen = previous.get('source_first_seen', first_seen)
    report = {
        'id': completed.strftime('%Y%m%dT%H%M%S%fZ'), 'completed_at': completed.isoformat(),
        'masters': {key: dict(value, status=value.get('status', 'OPEN')
                    if key.rsplit('_', 1)[0] in CHECKED_TRADERS else 'STALE')
                    for key, value in OPEN_POSITIONS.items()},
        'closed': dict(SCAN_CLOSURES), 'traders': dict(SCAN_TRADERS),
        'checked_traders': sorted(CHECKED_TRADERS), 'signals': list(REPORT_SIGNAL_CARDS),
        'notify_owner': True, 'source': 'top10',
        'source_updated_at': snapshot['source_updated_at'],
        'source_first_seen': first_seen,
        'selected_count': len(snapshot['selected']), 'errors': snapshot['errors'],
        'fx_pool': snapshot.get('fx_pool'),
        'screened_out': snapshot.get('screened_out',0),'cached_below':snapshot.get('cached_below',0),
        'scan_seconds': round(completed.timestamp()-snapshot['started'] if 'started' in snapshot
                              else time.monotonic()-started, 2),
    }
    # Keep the complete ownership ledger for matched closures. Only fx_keys can reach a signal card.
    pf_priority.annotate(report, risk_data)
    prior = affordable.load_board()
    last = affordable._time(prior.get('completed_at'))
    if 'finished' in snapshot and last and (completed-last).total_seconds()>600:
        # Outages cannot prove continuous membership. Never backfill old openings.
        prior={}
    # A deferred account has no fresh position evidence. Never run reconciliation
    # or detection on it. Retain its last displayed FX statistics by account ID.
    saved={r.get('account_key'):r for r in prior.get('rows',[]) if r.get('account_key')}
    for t in snapshot.get('standby',[]):
        account=affordable.account_key(t['id'],snapshot['source_updated_at'])
        stats=saved.get(account,{})
        report['traders'][t['name']]=dict(name=t['name'],rank=t['rank'],gain=t['gain'],
            account_key=account,public_id=t['id'],fx_member=True,deferred=True,
            performance=dict(stats),history_verified=stats.get('history_verified',False))
    board = affordable.build(report, SENT_SIGNALS, affordable.prices(completed.timestamp()),
                             previous=prior, active=fx_closure_watch.load())
    if 'finished' in snapshot:
        board.update(collection_finished=snapshot['finished'],feed='Windows public snapshot')
    report_store.atomic_json(affordable.BOARD, board)
    report_store.enqueue(report)
    save_sent_signals(SENT_SIGNALS)
    report_store.atomic_json(status_path, {
        key: report[key] for key in ('id', 'completed_at', 'checked_traders', 'selected_count',
                                    'source_updated_at', 'source_first_seen', 'errors', 'scan_seconds',
                                    'screened_out','cached_below','fx_pool')})
    if __name__ == '__main__':
        import risk_research
        try:
            risk_research.observe(report, snapshot, risk_data)
        except Exception as exc:
            print(f"[RESEARCH] Unable to record scan ({type(exc).__name__})", flush=True)
    print(f"[{datetime.now()}] Scan queued in {report['scan_seconds']}s: {len(CHECKED_TRADERS)}/{len(snapshot['selected'])} traders; owner mention enabled", flush=True)
    # Optional paper-price bookkeeping must not hold up signal delivery.
    paper.poll_open_positions(PAPER_LEDGER)
    summary_msg = paper.week_summary_if_due(PAPER_LEDGER)
    if summary_msg:
        post_discord(summary_msg)
if __name__ == "__main__":
    if not os.path.exists(STATE_FILE):
        save_sent_signals(SENT_SIGNALS)
    if not os.path.exists(POSITIONS_FILE):
        save_open_positions(OPEN_POSITIONS)
    if not os.path.exists(paper.LEDGER_FILE):
        paper.save_ledger(PAPER_LEDGER)

    if not os.path.exists(MT4_ANCHOR_FILE):
        save_mt4_anchors(MT4_ANCHORS)

    import rebel_snapshot
    import rebel_affordable as affordable
    print("Rebel Funding Forex research scanner",flush=True)
    while True:
        cycle_started = time.monotonic()
        report_timing.heartbeat()
        # The published strict service must never revert to the legacy scanner.
        try:
            if not rebel_snapshot.enabled():
                raise RuntimeError("Strict FX requires the enabled public snapshot collector")
            board=affordable.load_board()
            snapshot=rebel_snapshot.next_board(board)
            if snapshot is not None:
                if not snapshot.get('fx_pool'):
                    raise ValueError("Missing FX screening data")
                run_scraper(snapshot)
        except Exception as e:
            if time.monotonic()-globals().get('_last_feed_log',-300)>=300:
                print(f"Error in main loop: {e}",flush=True)
                _last_feed_log=time.monotonic()
        report_timing.heartbeat()

        # Poll for the next distinct collector publication every ten seconds.
        time.sleep(max(1, 10 - (time.monotonic() - cycle_started)))
