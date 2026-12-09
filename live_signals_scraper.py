import os
import time
import json
import requests
import discord_messages as cards
import report_store
from pathlib import Path
import pandas as pd
from datetime import datetime, timezone, timedelta
from playwright.sync_api import sync_playwright
import paper_trading as paper
import mt4_bridge as mt4

# --- CONFIGURATION ---
EMAIL = os.environ.get("REBEL_EMAIL")
PASSWORD = os.environ.get("REBEL_PASSWORD")
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK")

if not all([EMAIL, PASSWORD, DISCORD_WEBHOOK]):
    print("Missing environment variables. Please set REBEL_EMAIL, REBEL_PASSWORD, and DISCORD_WEBHOOK.")
    exit(1)

# Check the top N traders by %Gain first. Only if NONE of them currently have
# an open/pending trade in an allowed symbol (Safest/Moderate tier - see
# paper.ALLOWED_SYMBOLS) do we fall back to the next M traders. This keeps
# runtime bounded (at most PRIMARY+FALLBACK traders, not the whole leaderboard)
# while still finding a signal when the very top of the leaderboard has
# nothing open in a symbol we actually trade.
PRIMARY_POOL_SIZE = 50
FALLBACK_POOL_SIZE = 0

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
    with open(STATE_FILE, 'w') as f:
        json.dump(list(signals), f)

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
                reported_signal=any(key + '_' + status in SENT_SIGNALS for status in ('OPEN', 'PENDING')))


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
    ping = "<@1363959528194052118>" if notify else None
    size = sum(len(e.get('title', '')) + len(e.get('description', '')) +
               len(e.get('footer', {}).get('text', '')) +
               sum(len(f['name']) + len(f['value']) for f in e.get('fields', [])) for e in embeds)
    try:
        if len(embeds) <= 10 and size <= 5900:
            response = requests.post(DISCORD_WEBHOOK,
                                     json=cards.payload(embeds, ping, 1363959528194052118 if ping else None), timeout=20)
        else:
            # Discord limits long messages; keep every order in a same-message attachment.
            report = '\n\n'.join(e['title'] + '\n' + e['description'] + '\n' +
                                  '\n\n'.join(f['name'] + '\n' + f['value'] for f in e.get('fields', [])) +
                                  '\n' + e.get('footer', {}).get('text', '') for e in embeds)
            summary = dict(embeds[0])
            summary.pop('fields', None)
            summary['description'] += '\n\n**All order details are attached in full_trade_report.txt.**'
            response = requests.post(DISCORD_WEBHOOK,
                                     data={'payload_json': json.dumps(cards.payload([summary], ping, 1363959528194052118 if ping else None))},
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


def extract_visible_trade_tables(page):
    """Read every currently-visible table whose headers include 'Order number'."""
    try:
        return page.evaluate('''() => {
            const trades = [];
            const tables = Array.from(document.querySelectorAll('table')).filter(t => {
                const style = window.getComputedStyle(t);
                return style.display !== 'none' && style.visibility !== 'hidden' && t.offsetParent !== null;
            });
            for (const t of tables) {
                const ths = Array.from(t.querySelectorAll('th'));
                const headers = ths.map(th => th.innerText.trim());
                if (!headers.includes("Order number")) continue;
                const trs = Array.from(t.querySelectorAll('tbody > tr'));
                for (const tr of trs) {
                    const tds = Array.from(tr.querySelectorAll('td'));
                    if (tds.length !== headers.length) continue;
                    const tradeData = {};
                    headers.forEach((colName, idx) => {
                        let cleanCol = colName;
                        if (cleanCol.includes('Volume')) {
                            cleanCol = cleanCol.replace(/\\n/g, '').replace(/i/g, '').trim();
                        }
                        tradeData[cleanCol] = tds[idx].innerText.trim();
                    });
                    trades.push(tradeData);
                }
            }
            return trades;
        }''')
    except Exception as e:
        trades = []
        for t in page.locator("table:visible").all():
            headers = [th.inner_text().strip() for th in t.locator("th").all()]
            if "Order number" not in headers:
                continue
            for tr in t.locator("tbody > tr").all():
                t_cells = tr.locator("td").all()
                if len(t_cells) != len(headers):
                    continue
                trade_data = {}
                for col_idx, col_name in enumerate(headers):
                    clean_col = col_name.replace('\n', '').replace('i', '').strip() if 'Volume' in col_name else col_name
                    trade_data[clean_col] = t_cells[col_idx].inner_text().strip()
                trades.append(trade_data)
        return trades

def group_and_send_signals(signals_list):
    global SIGNALS_SENT_THIS_RUN

    new_ids = {f"{trader['name']}_{td.get('Order number', '')}_{td.get('Status', '')}"
               for trader, td in signals_list} - SENT_SIGNALS
    changed_symbols = {str(td.get('Symbol', 'N/A')).upper().replace('/', '').strip()
                       for trader, td in signals_list
                       if f"{trader['name']}_{td.get('Order number', '')}_{td.get('Status', '')}" in new_ids}
    report_groups = {}
    for trader, td in signals_list:
        symbol = str(td.get('Symbol', 'N/A')).upper().replace('/', '').strip()
        if symbol in changed_symbols:
            key = (symbol, str(td.get('Direction', 'N/A')).upper(), str(td.get('Status', 'N/A')).upper())
            report_groups.setdefault(key, []).append((trader, td))
    REPORT_SIGNAL_CARDS.extend(cards.signal_report_cards(report_groups))

    # --- MAJORITY VOTING ---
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


def run_scraper():
    print(f"[{datetime.now()}] Starting scraping cycle...")
    
    global SIGNALS_SENT_THIS_RUN, SENT_SIGNALS
    SENT_SIGNALS = load_sent_signals()
    SIGNALS_SENT_THIS_RUN = 0
    REPORT_SIGNAL_CARDS.clear()
    SCAN_CLOSURES.clear()
    SCAN_TRADERS.clear()
    CHECKED_TRADERS.clear()
    try:
        tracked = json.loads((Path(__file__).parent / 'my_open_trades.json').read_text())
    except (OSError, ValueError):
        tracked = []
    NEW_SIGNALS_TO_SEND = []

    # Update worst/best excursion for every still-open paper position using a
    # live market price, independent of anything the scraper finds this run.
    paper.poll_open_positions(PAPER_LEDGER)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        SESSION_FILE = "rebel_session.json"
        storage = SESSION_FILE if os.path.exists(SESSION_FILE) else None
        try:
            context = browser.new_context(storage_state=storage)
        except Exception:
            context = browser.new_context()
        page = context.new_page()
        page.set_default_navigation_timeout(45000)

        def do_login():
            print("Logging in to Rebel Funding...")
            page.goto("https://rf-zone.rebelsfunding.com/login", wait_until="domcontentloaded", timeout=30000)
            page.get_by_label("E-mail").wait_for(state="visible", timeout=20000)
            page.get_by_label("E-mail").fill(EMAIL)
            page.get_by_label("Password").fill(PASSWORD)
            page.get_by_role("button", name="Sign in", exact=True).click()
            try:
                page.wait_for_url(re.compile(r"rf-zone\.rebelsfunding\.com/(?!login)"), timeout=25000)
            except Exception:
                pass
            time.sleep(1.5)
            try:
                context.storage_state(path=SESSION_FILE)
            except Exception:
                pass
        
        try:
            if not storage:
                do_login()

            print("Navigating to Leaderboard...")
            page.goto("https://rf-zone.rebelsfunding.com/leaderboard", wait_until="domcontentloaded", timeout=30000)
            time.sleep(1)

            # If not authenticated / redirected to login
            if "login" in page.url:
                print("Session expired. Re-authenticating...")
                do_login()
                print("Navigating to Leaderboard...")
                page.goto("https://rf-zone.rebelsfunding.com/leaderboard", wait_until="domcontentloaded", timeout=30000)

            # Wait for leaderboard table rows to be visible (Rebel Funding backend API takes ~35-45s)
            page.locator("tbody.p-datatable-tbody > tr").first.wait_for(state="visible", timeout=60000)
            try:
                context.storage_state(path=SESSION_FILE)
            except Exception:
                pass
            time.sleep(1)
            rows = page.locator("tbody.p-datatable-tbody > tr").all()
            if not rows:
                print("No rows found on the leaderboard!")
                return

            # Rank every trader by %Gain.
            def parse_gain(text):
                try:
                    return float(text.replace('%', '').replace(',', '').strip())
                except (ValueError, AttributeError):
                    return float('-inf')

            candidates = []
            for i in range(len(rows)):
                cells = rows[i].locator("td").all()
                if len(cells) < 4:
                    continue
                name = cells[1].inner_text().strip()
                gain_text = cells[2].inner_text().strip()  # %Gain
                candidates.append({'index': i, 'name': name, 'gain_text': gain_text,
                                    'gain_val': parse_gain(gain_text)})

            ranked = sorted(candidates, key=lambda c: c['gain_val'], reverse=True)
            primary_traders = ranked[:PRIMARY_POOL_SIZE]
            fallback_traders = ranked[PRIMARY_POOL_SIZE:PRIMARY_POOL_SIZE + FALLBACK_POOL_SIZE]
            primary_indices = {t['index'] for t in primary_traders}
            fallback_indices = {t['index'] for t in fallback_traders}
            rank_by_index = {t['index']: rank for rank, t in enumerate(ranked, start=1)}
            # Keep following previously reported open trades after their trader drops in rank.
            watched_names = {key.rsplit('_', 1)[0] for key in OPEN_POSITIONS}
            watched_names.update(t.get('matched_master') for t in tracked if t.get('matched_master'))
            watched_indices = {t['index'] for t in ranked if t['name'] in watched_names}
            print(f"Leaderboard has {len(rows)} traders - checking top {len(primary_traders)} by %Gain first: "
                  + ", ".join(f"#{rank} {t['name']} ({t['gain_text']})"
                              for rank, t in enumerate(primary_traders, start=1)))

            def close_trader_modal():
                try:
                    close_btn = page.locator(".p-dialog-header-close, button[aria-label='Close'], .p-dialog-header-icons button").first
                    if close_btn.is_visible():
                        close_btn.click(timeout=1000)
                except Exception:
                    pass
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass
                try:
                    page.locator(".p-dialog-mask").first.wait_for(state="hidden", timeout=1200)
                except Exception:
                    time.sleep(0.2)

            def scan_pool(indices, pool_name):
                """Scrapes the given trader row indices. Returns True if any
                currently open/pending trade among them is in an allowed
                symbol (Safest/Moderate tier)."""
                nonlocal rows
                found_allowed_signal = False
                for i in range(len(rows)):
                    if i not in indices:
                        continue
                    try:
                        cand = candidate_by_index.get(i)
                        name = cand['name'] if cand else f"Trader_{i}"
                        gain_text = cand['gain_text'] if cand else ""
                        profit_text = cand.get('profit_text', '') if cand else ""

                        close_trader_modal()
                        print(f"Clicking trader row {i} ({pool_name}): {name}...")
                        row = page.locator("tbody.p-datatable-tbody > tr").nth(i)
                        try:
                            row.locator("td").nth(1).click(timeout=2500)
                        except Exception:
                            try:
                                row.click(timeout=1500)
                            except Exception:
                                page.evaluate("(idx) => { const tr = document.querySelectorAll('tbody.p-datatable-tbody > tr')[idx]; if(tr) { const td = tr.querySelectorAll('td')[1] || tr; td.click(); } }", i)

                        # Wait for modal dialog container or tables to appear (max 3s)
                        try:
                            page.wait_for_function(
                                "() => document.querySelectorAll('table').length > 1 || document.querySelectorAll('.p-dialog, [role=dialog]').length > 0",
                                timeout=3000
                            )
                        except Exception:
                            print(f"No modal opened for {name}")
                            close_trader_modal()
                            continue

                        # Allow brief moment for tables inside open dialog to populate if present
                        try:
                            page.wait_for_function("() => document.querySelectorAll('table').length > 1", timeout=1200)
                        except Exception:
                            pass

                        time.sleep(0.3)

                        # Default tab is "Closed Trades" - use it for win-rate/profit stats
                        closed_trades = extract_visible_trade_tables(page)

                        # Calculate win rate based on closed trades
                        total_closed = 0
                        wins = 0
                        for td in closed_trades:
                            pl_val = td.get('P/L')
                            if pl_val and str(pl_val).strip() and str(pl_val).strip() != '-':
                                try:
                                    val_str = str(pl_val).replace(',', '').replace('$', '').replace(' ', '').strip()
                                    val = float(val_str)
                                    total_closed += 1
                                    if val > 0:
                                        wins += 1
                                except ValueError:
                                    pass

                        win_rate_pct = (wins / total_closed) * 100 if total_closed > 0 else 0.0
                        win_rate_str = f"{win_rate_pct:.1f}%" if total_closed > 0 else "N/A"

                        profit_val = profit_text.replace('$', '').replace(',', '').strip()

                        trader_info = {
                            'name': name,
                            'rank': rank_by_index.get(i, 'N/A'),
                            'win_rate': win_rate_str,
                            'total_return': profit_val,
                            'gain': gain_text
                        }

                        SCAN_TRADERS[name] = trader_info
                        # Recover closures of previously reported signals, including legacy
                        # positions removed before closed-history evidence became visible.
                        for closed in closed_trades:
                            key = f"{name}_{closed.get('Order number', '')}"
                            if key + '_OPEN' in SENT_SIGNALS:
                                SCAN_CLOSURES[key] = closure_record(key, closed, trader_info, OPEN_POSITIONS.get(key))
                        # Recover closure evidence even for a previously removed master key.
                        for saved_trade in tracked:
                            if saved_trade.get('matched_master') == name:
                                key = saved_trade.get('matched_key', '')
                                order = key.rsplit('_', 1)[-1]
                                closed = next((t for t in closed_trades if t.get('Order number') == order), None)
                                if closed:
                                    SCAN_CLOSURES[key] = closure_record(key, closed, trader_info, OPEN_POSITIONS.get(key))

                        # Open Trades and Pending Orders are separate tabs, not columns in
                        # the default (Closed Trades) table - each needs its own tab click.
                        current_position_keys = set()
                        for tab_name, status_label in [("Open Trades", "OPEN"), ("Pending Orders", "PENDING")]:
                            tab_clicked = page.evaluate('''(name) => {
                                const tabs = Array.from(document.querySelectorAll('[role=tab], .p-tabview-nav li, .p-tabmenuitem a, .p-tabmenu-item'));
                                const target = tabs.find(el => el.innerText.trim().toLowerCase().includes(name.toLowerCase()));
                                if (target) {
                                    target.click();
                                    return true;
                                }
                                return false;
                            }''', tab_name)
                            if not tab_clicked:
                                try:
                                    tab = page.get_by_role("tab", name=tab_name)
                                    if tab.count() > 0:
                                        tab.first.click(timeout=1500)
                                except Exception:
                                    pass
                            time.sleep(0.4)
                            for td in extract_visible_trade_tables(page):
                                td['Status'] = status_label
                                order_num = td.get('Order number', '')
                                pos_key = f"{name}_{order_num}"
                                current_position_keys.add(pos_key)
                                # A pool "has a signal" if it currently holds any open/pending
                                # trade in an allowed symbol - whether brand new or already
                                # known - since that's what decides whether we need to fall
                                # back to the next pool at all.
                                if paper.is_symbol_allowed(td.get('Symbol', 'N/A')):
                                    found_allowed_signal = True
                                if pos_key not in OPEN_POSITIONS:
                                    OPEN_POSITIONS[pos_key] = {
                                        'symbol': td.get('Symbol', 'N/A'),
                                        'direction': td.get('Direction', 'N/A'),
                                        'rank': trader_info.get('rank', 'N/A'),
                                        'win_rate': trader_info.get('win_rate', 'N/A')
                                    }
                                    if status_label == 'OPEN':
                                        paper.record_open(
                                            PAPER_LEDGER, pos_key,
                                            td.get('Symbol', 'N/A'),
                                            td.get('Direction', 'N/A'),
                                            td.get('Open price', 'N/A'),
                                        )
                                        paper.save_ledger(PAPER_LEDGER)
                                OPEN_POSITIONS[pos_key].update(status=status_label,
                                    rank=trader_info['rank'], win_rate=win_rate_str, gain=gain_text,
                                    entry=td.get('Open price', 'N/A'),
                                    stop_loss=td.get('Stop loss', 'N/A'), take_profit=td.get('Take profit', 'N/A'),
                                    checked_at=datetime.now(timezone.utc).isoformat())
                                # Only alert on symbols this account actually trades
                                # (metals/crypto filtered out - see paper.ALLOWED_SYMBOLS).
                                if paper.is_symbol_allowed(td.get('Symbol', 'N/A')):
                                    NEW_SIGNALS_TO_SEND.append((trader_info, td))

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
                            if paper.is_symbol_allowed(OPEN_POSITIONS[pos_key].get('symbol', 'N/A')):
                                send_discord_close(name, OPEN_POSITIONS[pos_key], closed_match, order_num)
                                
                                # Close MT4 ONLY IF this was the anchor trader for this symbol
                                sym = OPEN_POSITIONS[pos_key].get('symbol', 'N/A')
                                mt4_sym = mt4.normalize_symbol(sym)
                                if mt4.is_configured() and MT4_ANCHORS.get(mt4_sym) == pos_key:
                                    success, mt4_msg, pl = mt4.execute_close(sym, OPEN_POSITIONS[pos_key].get('direction', 'N/A'))
                                    print(f"[MT4] {mt4_msg}")
                                    if success:
                                        post_discord(f"🤖 **AUTO-CLOSE**: {mt4_msg}")
                                    else:
                                        post_discord(f"⚠️ **MT4 CLOSE ERROR**: {mt4_msg} (Symbol: {sym})")
                                    if mt4_sym in MT4_ANCHORS:
                                        del MT4_ANCHORS[mt4_sym]
                                        save_mt4_anchors(MT4_ANCHORS)
                                
                            if closed_match:
                                paper_msg = paper.record_close(PAPER_LEDGER, pos_key, closed_match.get('Close price', 'N/A'))
                                if paper_msg:
                                    post_discord(paper_msg)
                            del OPEN_POSITIONS[pos_key]

                        save_open_positions(OPEN_POSITIONS)

                        # Close modal
                        page.keyboard.press("Escape")
                        time.sleep(2)

                    except Exception as e:
                        print(f"Error extracting data for trader {i}: {e}")
                        page.keyboard.press("Escape")
                        time.sleep(2)

                return found_allowed_signal

            found_in_primary = scan_pool(primary_indices | watched_indices, f"top {len(primary_traders)} and watched traders")
            if not found_in_primary and fallback_traders:
                print(f"No allowed-symbol open/pending trades among the top {len(primary_traders)} - "
                      f"checking next {len(fallback_traders)} (#{len(primary_traders) + 1}-#{len(primary_traders) + len(fallback_traders)})...")
                scan_pool(fallback_indices, f"next {len(fallback_traders)}")
            elif found_in_primary:
                print(f"Found allowed-symbol open/pending trade(s) in the top {len(primary_traders)} - skipping fallback pool.")
                
            if NEW_SIGNALS_TO_SEND:
                group_and_send_signals(NEW_SIGNALS_TO_SEND)
            report_store.enqueue({
                'id': datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'),
                'completed_at': datetime.now(timezone.utc).isoformat(),
                'masters': {key: dict(value, status=value.get('status', 'OPEN')
                            if key.rsplit('_', 1)[0] in CHECKED_TRADERS else 'STALE')
                            for key, value in OPEN_POSITIONS.items()},
                'closed': dict(SCAN_CLOSURES),
                'traders': dict(SCAN_TRADERS),
                'checked_traders': sorted(CHECKED_TRADERS),
                'signals': list(REPORT_SIGNAL_CARDS),
            })
            save_sent_signals(SENT_SIGNALS)
        except Exception as e:
            print(f"An error occurred during scraping: {e}")
        finally:
            browser.close()
            
    print(f"[{datetime.now()}] Scraping cycle complete.")
    
    if SIGNALS_SENT_THIS_RUN == 0:
        now_str = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime('%d %b %Y   %H:%M IST')
        heartbeat_msg = (f"REBEL FUNDING: Checked Leaderboard at {now_str}. No new open signals found.\n"
                          f"{paper.status_line(PAPER_LEDGER)}")
        try:
            # post_cards([cards.scan_status_card(PAPER_LEDGER)])
            pass
        except:
            pass

    summary_msg = paper.week_summary_if_due(PAPER_LEDGER)
    if summary_msg:
        post_discord(summary_msg)

    # Post MT4 dashboard if executor is configured
    if mt4.is_configured():
        try:
            dashboard = mt4.get_dashboard_text()
            post_discord(dashboard)
        except Exception as e:
            print(f"[MT4] Dashboard error: {e}")

if __name__ == "__main__":
    if not os.path.exists(STATE_FILE):
        save_sent_signals(SENT_SIGNALS)
    if not os.path.exists(POSITIONS_FILE):
        save_open_positions(OPEN_POSITIONS)
    if not os.path.exists(paper.LEDGER_FILE):
        paper.save_ledger(PAPER_LEDGER)

    if not os.path.exists(MT4_ANCHOR_FILE):
        save_mt4_anchors(MT4_ANCHORS)

    print("Rebel Funding Scraper starting in daemon mode (runs every 5 minutes)...")
    while True:
        try:
            run_scraper()
        except Exception as e:
            print(f"Error in main loop: {e}")
        
        # Sleep for 5 minutes (300 seconds)
        time.sleep(300)

