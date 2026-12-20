"""
Trade Tracker Bot — FundingPips MT5 Helper
==========================================
Runs on Oracle alongside live_signals_scraper.py.

PURPOSE:
  You manually trade on your FundingPips MT5 (phone/PC). This bot helps you
  track which of YOUR open trades match the Master Traders on the Rebel Funding
  leaderboard, and pings you when a Master closes so you can close yours too.

HOW IT WORKS:
  1. Send your MT5 screenshot (or use !add) to tell the bot what trades you have open
  2. Bot matches your trades with Master Trader entries from open_positions.json
  3. Every scan cycle, it checks if any Master has closed a matching position
  4. Completed scans produce one channel report with one mention.
  5. !trades → see a live table of your open trades + master match status

COMMANDS (DM the bot or use in channel):
  !open                Watched Rebel FX positions and next checks
  !rank                Positions, next checks and FX shortlist in text tables
  !rank rules          Include eligibility and scoring details
  !trades              Show your tracked open trades table
  !add SYM DIR PRICE   Manually add a trade (e.g. !add NZDUSD BUY 0.5598)
  !remove N            Remove trade #N
  !clear               Clear all tracked trades
  SYMBOL SIDE ENTRY closed  Remove a closed position; pasted rows ending - closed work too
  Send MT5 screenshot  Gemini reads positions; OCR is a fallback
  I closed 4 trades on USDJPY and AUDJPY  Update saved positions naturally

SETUP (on Oracle):
  pip install discord.py requests Pillow pytesseract
  sudo apt install tesseract-ocr
  export TRADE_BOT_TOKEN="your_bot_token"
  python trade_tracker_bot.py
"""

import discord
import discord_messages as cards
import rebel_chart
import rebel_affordable as affordable
import riskmetrics_flow
import fx_closure_watch as watch
import rebel_structure
import bernd_chart
import base64
import report_store
import report_timing
import trader_reliability
import pf_priority
import risk_research
import gemini_tracker
import json
import os
import re
import io
import asyncio
import math
import tempfile
from pathlib import Path
from datetime import datetime, timezone, timedelta

try:
    from PIL import Image, ImageOps
    import pytesseract
    OCR_AVAILABLE = True
except ImportError:
    OCR_AVAILABLE = False
    print("Warning: Pillow/pytesseract not installed. Screenshot OCR disabled.")
    print("Install: pip install Pillow pytesseract && sudo apt install tesseract-ocr")

IST = timezone(timedelta(hours=5, minutes=30))

# ── Configuration ─────────────────────────────────────────────────────────
BOT_TOKEN = os.environ.get("TRADE_BOT_TOKEN", "")
BASE_DIR = Path(__file__).resolve().parent
MY_TRADES_FILE = BASE_DIR / "my_open_trades.json"
POSITIONS_FILE = BASE_DIR / "open_positions.json"
os.environ.setdefault("OMP_THREAD_LIMIT", "1")
USER_DISCORD_ID = int(os.environ.get("TRADE_USER_ID", "0"))
AUTHORIZED_USER_IDS = {USER_DISCORD_ID} | {
    int(value.strip()) for value in os.environ.get(
        'TRADE_ALLOWED_USER_IDS', '').split(',') if value.strip()
}
REPORT_CONFIG_FILE = BASE_DIR / 'report_channel.json'
CLOSED_REPORTED_FILE = BASE_DIR / 'closed_reported.json'


def report_channel_id():
    configured = os.environ.get('TRADE_REPORT_CHANNEL_ID')
    if configured:
        return int(configured)
    try:
        return int(json.loads(REPORT_CONFIG_FILE.read_text())['channel_id'])
    except (OSError, ValueError, KeyError):
        return None


# How often (seconds) to re-check master positions for closures
CHECK_INTERVAL = 2

# ── Forex Symbol List (for OCR matching) ──────────────────────────────────
FOREX_SYMBOLS = [
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "NZDUSD",
    "USDCAD", "EURGBP", "EURJPY", "GBPJPY", "AUDJPY", "NZDJPY",
    "EURAUD", "EURNZD", "GBPAUD", "GBPNZD", "AUDNZD", "AUDCAD",
    "CADCHF", "CADJPY", "CHFJPY", "EURCHF", "EURCAD", "GBPCAD",
    "GBPCHF", "NZDCAD", "NZDCHF", "XAUUSD", "XAGUSD",
]


# ── Helpers ───────────────────────────────────────────────────────────────

def normalize_symbol(sym):
    """audjpy.x → AUDJPY, NZD/USD → NZDUSD"""
    s = sym.upper().strip()
    for suffix in [".X", ".V", ".Z", ".PRO", ".STD", "."]:
        if s.endswith(suffix):
            s = s[:-len(suffix)]
    return s.replace("/", "").replace(" ", "")


def is_jpy_pair(symbol):
    return "JPY" in symbol.upper()


def prices_match(p1, p2, symbol):
    """Are two prices close enough to be the same trade entry?"""
    try:
        v1, v2 = float(p1), float(p2)
    except (ValueError, TypeError):
        return False
    tol = 0.30 if is_jpy_pair(symbol) else 0.0030  # ~30 pips tolerance
    return abs(v1 - v2) <= tol


# ── Persistence ───────────────────────────────────────────────────────────

def load_my_trades():
    try:
        with open(MY_TRADES_FILE, 'r') as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def save_my_trades(trades):
    target = Path(MY_TRADES_FILE)
    with tempfile.NamedTemporaryFile(mode='w', dir=target.parent, delete=False) as f:
        json.dump(trades, f, indent=2)
        temp_name = f.name
    os.replace(temp_name, target)


def load_master_positions():
    try:
        with open(POSITIONS_FILE, 'r') as f:
            positions = json.load(f)
        if not isinstance(positions, dict) or any(not isinstance(p, dict) for p in positions.values()):
            raise ValueError("Invalid master position snapshot")
        return positions
    except (OSError, ValueError) as exc:
        print(f"[MASTER] Snapshot unavailable: {exc}")
        return None


# ── Matching Logic ────────────────────────────────────────────────────────

def find_matching_master(trade, master_positions):
    """Find which master trader's open position matches a user trade."""
    user_sym = normalize_symbol(trade["symbol"])
    user_dir = trade["direction"].upper()

    candidates = []
    aliases = {"NAS100":"USTEC", "SPX500":"US500", "US30":"DJ30", "GER40":"DE30",
               "JAP225":"JPN225", "BTCUSDT":"BTCUSD", "ETHUSDT":"ETHUSD"}
    def same_symbol(symbol):
        key = normalize_symbol(symbol)
        return aliases.get(key, key)
    ticket = trade.get("source_order")
    rank_hint = trade.get("source_rank")
    for key, pos in (master_positions or {}).items():
        if pos.get("checked_at"):
            try:
                age = (datetime.now(timezone.utc)-datetime.fromisoformat(pos["checked_at"])).total_seconds()
                if not 0 <= age <= 900:
                    continue
            except (ValueError, TypeError):
                continue
        if pos.get("status", "OPEN") != "OPEN" or pos.get("direction", "").upper() != user_dir:
            continue
        if same_symbol(pos.get("symbol", "")) != same_symbol(user_sym):
            continue
        if ticket and key.rsplit("_", 1)[-1] != str(ticket):
            continue
        if rank_hint and str(pos.get("rank", "")).strip("#") != str(rank_hint):
            continue
        if not ticket and not prices_match(pos.get("entry"), trade.get("entry"), user_sym):
            continue
        candidates.append({"key": key, "trader": key.rsplit("_", 1)[0], "rank": pos.get("rank"),
                           "win_rate": pos.get("win_rate", "?"), "gain": pos.get("gain", "N/A"),
                           "symbol": user_sym, "direction": user_dir})
    return candidates[0] if len(candidates) == 1 else None


def match_all_trades(my_trades, master_positions):
    """Re-match all user trades against current master positions."""
    for t in my_trades:
        if t.get("matched_key"):
            current = (master_positions or {}).get(t['matched_key'])
            if current:
                t['matched_win_rate'] = current.get('win_rate', t.get('matched_win_rate', 'N/A'))
                t['matched_rank'] = current.get('rank', t.get('matched_rank'))
                t['matched_gain'] = current.get('gain', t.get('matched_gain', 'N/A'))
            continue
        if t.get("needs_link"):
            continue
        match = find_matching_master(t, master_positions)
        if match:
            t["matched_master"] = match["trader"]
            t["matched_rank"] = match["rank"]
            t["matched_key"] = match["key"]
            t["matched_win_rate"] = match["win_rate"]
            t["matched_gain"] = match["gain"]
        elif master_positions is not None:
            # Losing one of two possible masters later does not identify the original ticket.
            t["needs_link"] = True
        # Don't clear old match — we want to keep it to know who closed
    return my_trades


# ── OCR: Parse MT5 Screenshot ────────────────────────────────────────────

def parse_mt5_text(text):
    """Read desktop rows and mobile position headers followed by price pairs.

    Never scan the whole row for a plausible number: tickets, dates and
    volume can all look like prices. Mobile header numbers are volume and P/L;
    the entry is the left-hand price on the immediately following nonempty line.
    """
    trades = []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    number = r'\d+[.,]\d+'
    price_pair = re.compile(
        rf'^[|\[]?\s*({number})\s*(?:[-–—−=]+\s*>?|[→➜➝›>]+)\s*({number})\s*[|\]]?$'
    )
    mobile_layout = any(re.match(r'^positions\b', line, re.I) or price_pair.fullmatch(line)
                        for line in lines)
    for index, line in enumerate(lines):
        compact = line.lower().replace(" ", "").replace("/", "")
        compact = compact.replace("usdead", "usdcad").replace("usdipy", "usdjpy")
        symbol = next((sym for sym in FOREX_SYMBOLS if sym.lower() in compact), None)
        direction = re.search(r"\b(buy|sell|scl|sel)\b", line, re.I)
        if not symbol or not direction:
            continue
        # Prefer the mobile price pair, never the profit beside its header.
        following = lines[index + 1] if index + 1 < len(lines) else ''
        pair = price_pair.fullmatch(following)
        fields = line[direction.end():].strip().split()
        if not fields:
            continue
        if pair:
            token = pair.group(1)
        else:
            # A desktop row has a ticket before BUY/SELL. In mobile layouts,
            # an absent/garbled price line must not turn positive P/L into entry.
            desktop_ticket = re.search(r'\b\d{4,}\b', line[:direction.start()])
            if mobile_layout and not desktop_ticket:
                continue
            if len(fields) < 2:
                continue
            token = fields[1].strip("|[]")
        if not re.fullmatch(r"\d+(?:[.,]\d+)?", token):
            continue
        value = float(token.replace(',', '.'))
        if '.' not in token and ',' not in token:
            if symbol.startswith(('XAU', 'XAG')):
                continue  # Decimal precision varies by broker; do not guess.
            if len(token) not in (5, 6):
                continue
            value /= 1000 if is_jpy_pair(symbol) else 100000
        low, high = ((10, 1000) if is_jpy_pair(symbol) else
                     (100, 100000) if symbol == 'XAUUSD' else
                     (1, 1000) if symbol == 'XAGUSD' else (0.05, 10))
        if not low < value < high:
            continue
        # Keep separate rows even when two positions share the same entry.
        trades.append({
            "symbol": symbol,
            "direction": "BUY" if direction.group(1).lower() == 'buy' else "SELL",
            "entry": value, "added": datetime.now(IST).isoformat(),
            "matched_master": None, "matched_rank": None, "matched_key": None,
        })
    return trades


def parse_mt5_screenshot(image_bytes):
    if not OCR_AVAILABLE:
        return None, "pytesseract/Pillow not installed"
    try:
        img = Image.open(io.BytesIO(image_bytes))
        if img.width * img.height > 16000000:
            return None, "Image too large; crop to the open positions table"
        img = img.resize((img.width * 3, img.height * 3), Image.LANCZOS)
        gray = img.convert('L')
        # Strong contrast erased thin strokes (8 became 6) in the MT5 sample.
        inverted = ImageOps.invert(gray)
        text = pytesseract.image_to_string(inverted, config='--psm 6', timeout=30)
        return parse_mt5_text(text), text
    except Exception as exc:
        return None, str(exc)


def read_positions_image(image_bytes):
    """Validate the image and Gemini's values; retain OCR as an offline fallback."""
    if not gemini_tracker.enabled():
        return parse_mt5_screenshot(image_bytes)
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            if img.width * img.height > 16000000:
                return None, 'Image too large. Crop it to the positions table.'
            mime = Image.MIME.get(img.format)
            if mime not in ('image/png', 'image/jpeg', 'image/webp'):
                return None, 'Please send a PNG, JPG or WebP screenshot.'
            img.verify()
        result = gemini_tracker.read_screenshot(image_bytes, mime)
        if result.get('view') != 'positions':
            return [], 'Send the MT5 open positions screen.'
        rows = result.get('positions')
        if not isinstance(rows, list) or len(rows) > 200:
            raise ValueError()
        trades = []
        for row in rows:
            symbol = normalize_symbol(row['symbol'])
            direction = row['direction']
            entry = row['entry']
            if (not re.fullmatch(r'[A-Z0-9]{3,12}', symbol) or direction not in ('BUY', 'SELL')
                    or type(entry) not in (int, float) or not math.isfinite(entry) or entry <= 0):
                raise ValueError()
            trades.append(dict(symbol=symbol, direction=direction, entry=entry,
                               added=datetime.now(IST).isoformat(), matched_master=None,
                               matched_rank=None, matched_key=None))
        note = 'Unclear rows skipped.' if result.get('unclear_rows') else ''
        return trades, note
    except gemini_tracker.GeminiError as exc:
        print(f'[GEMINI] {exc}')
        parsed, _ = parse_mt5_screenshot(image_bytes)
        return parsed, 'Read using OCR; check the entries.' if parsed else str(exc)
    except (ValueError, TypeError, KeyError, OSError, NameError):
        return None, 'Could not read the positions clearly. Please send a clearer screenshot.'


def resolve_update(trades, update, content):
    """Only remove the complete, uniquely identified set; never choose an arbitrary subset."""
    unchanged = (trades, [], 'Please name the closed pairs and their count, or use `!remove N`.')
    if update.get('intent') != 'closed':
        return unchanged
    total = update.get('total_count', 0)
    if type(total) is not int or total < 0:
        return unchanged
    number_words = {'one': 1, 'two': 2, 'both': 2, 'three': 3, 'four': 4, 'five': 5,
                    'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10}
    stated_counts = {int(n) for n in re.findall(r'\b\d+\b', content)}
    stated_counts.update(value for word, value in number_words.items()
                         if re.search(r'\b' + word + r'\b', content, re.I))
    if total and total not in stated_counts:
        return unchanged
    selected = set()
    selectors = update.get('selectors', [])
    if update.get('all_positions') is True:
        if not re.search(r'\b(all|everything)\b', content, re.I):
            return unchanged
        selected = set(range(len(trades)))
    elif not isinstance(selectors, list) or not selectors:
        return unchanged
    else:
        compact = re.sub(r'[^A-Z0-9]', '', content.upper())
        for selector in selectors:
            if not isinstance(selector, dict):
                return unchanged
            symbol = normalize_symbol(str(selector.get('symbol', '')))
            direction = selector.get('direction', '')
            entry = selector.get('entry', 0)
            count = selector.get('count', 0)
            if (not symbol or symbol not in compact or direction not in ('', 'BUY', 'SELL')
                    or type(entry) not in (int, float) or not math.isfinite(entry) or entry < 0
                    or type(count) is not int or count < 0):
                return unchanged
            if count and count not in stated_counts:
                return unchanged
            if direction and not re.search(r'\b' + direction + r'\b', content, re.I):
                return unchanged
            if entry and not any(math.isclose(entry, float(n.replace(',', '.')), rel_tol=0, abs_tol=1e-8)
                                 for n in re.findall(r'\d+(?:[.,]\d+)?', content)):
                return unchanged
            matches = {i for i, t in enumerate(trades)
                       if normalize_symbol(t['symbol']) == symbol
                       and (not direction or t['direction'] == direction)
                       and (not entry or math.isclose(float(t['entry']), entry, rel_tol=0, abs_tol=1e-8))}
            if not matches:
                return trades, [], f'No saved {symbol} position matches that update. Use `!trades` to check the list.'
            if count and len(matches) != count:
                return trades, [], f'Found {len(matches)} matching {symbol} trades, but you said {count}. Which entries did you close?'
            explicit_all = (selector.get('all_for_symbol') is True
                            and re.search(r'\b(all|both)\b', content, re.I))
            if len(matches) > 1 and not (count or total or explicit_all):
                return trades, [], f'Multiple {symbol} trades are saved. Send the entry price or say “all {symbol} trades”.'
            selected.update(matches)
    if total and len(selected) != total:
        return trades, [], f'Found {len(selected)} matching trades, but you said {total}. Please specify the closed entries.'
    return ([t for i, t in enumerate(trades) if i not in selected],
            [t for i, t in enumerate(trades) if i in selected], '')


# ── Formatting ────────────────────────────────────────────────────────────


def parse_pair_closures(text):
    """Recognize complete pair-only closure statements without inventing counts."""
    symbol = r'([A-Z]{3}/?[A-Z]{3}(?:\.[A-Z]+)?)'
    statement = r"I\s+(?:have\s+)?(?:closed|exited)"
    patterns = [symbol + r'\s*[-–—:]?\s*' + statement,
                statement + r'\s+' + symbol]
    selectors = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = next((m for pattern in patterns
                      if (m := re.fullmatch(pattern + r'[.!]?', line.strip(), re.I))), None)
        if not match or normalize_symbol(match[1]) not in FOREX_SYMBOLS:
            return None
        selectors.append(dict(symbol=normalize_symbol(match[1]), direction='', entry=0,
                              count=0, all_for_symbol=False))
    if selectors:
        return dict(intent='closed', selectors=selectors, total_count=0, all_positions=False)
    return None


def is_status_question(content):
    if content.lower() in ('!status', '!gemini'):
        return True
    subject = re.search(r'\b(gemini|api|bot|you|it)\b', content, re.I)
    question = re.search(r'\b(running|working|online|alive|available|responding|status)\b', content, re.I)
    return bool(subject and question and not re.search(
        r'\b(closed|exited|trades?|positions?)\b', content, re.I))


async def reply_gemini_status(message):
    if not gemini_tracker.enabled():
        await reply_notice(message, 'Bot status', 'The bot is online. Gemini is not configured; its API key is missing.')
        return
    try:
        await asyncio.to_thread(gemini_tracker.check_connection)
        await reply_notice(message, 'Bot status', 'The bot is online and Gemini just responded successfully. You can send your trade updates here.')
    except gemini_tracker.GeminiError as exc:
        await reply_notice(message, 'Bot status', f'The bot is online, but the Gemini check failed: {exc}')


def parse_closed_positions(text):
    """Read explicit owner closure statements, not a copied master's CLOSED status."""
    identity = (r'(?:\d+\s+)?(?P<symbol>[A-Z]{3}/?[A-Z]{3}(?:\.[A-Z]+)?)\s+'
                r'(?P<direction>BUY|SELL)\s+(?P<entry>\d+(?:[.,]\d+)?)')
    patterns = [
        # Copied table row with the owner's appended closure annotation.
        identity + r'(?:\s+#[\d—–-]+\s+(?:CLOSED|UNCONFIRMED|NO MATCH|OPEN|PENDING|STALE))?'
                   r'\s*[-–—]\s*closed[.!]?',
        identity + r'\s+closed[.!]?',
        r'(?:I\s+)?closed\s+' + identity + r'[.!]?',
    ]
    requests = []
    for line in text.splitlines():
        line = line.strip().strip('`').strip()
        for pattern in patterns:
            match = re.fullmatch(pattern, line, re.I)
            if match:
                entry = float(match['entry'].replace(',', '.'))
                if math.isfinite(entry) and entry > 0:
                    requests.append(dict(symbol=normalize_symbol(match['symbol']),
                                         direction=match['direction'].upper(), entry=entry))
                break
    return requests


def remove_closed_positions(trades, requests):
    """Resolve against the original snapshot so row renumbering cannot remove a new trade."""
    removed_indices = set()
    unresolved = []
    for request in requests:
        matches = [i for i, trade in enumerate(trades)
                   if normalize_symbol(trade['symbol']) == request['symbol']
                   and trade['direction'].upper() == request['direction']
                   and math.isclose(float(trade['entry']), request['entry'], rel_tol=0, abs_tol=1e-8)]
        if len(matches) == 1:
            removed_indices.add(matches[0])
        else:
            unresolved.append(request)
    return ([t for i, t in enumerate(trades) if i not in removed_indices],
            [t for i, t in enumerate(trades) if i in removed_indices], unresolved)

def format_trades_table(trades, master_positions):
    """Format the user's trades into a nice Discord code-block table."""
    if not trades:
        return ("No trades tracked.\n"
                "Send your MT5 screenshot or use `!add SYMBOL DIR PRICE`")

    header = "YOUR OPEN TRADES (FundingPips MT5)\n"
    header += "═" * 70 + "\n"
    header += f"{'#':<3} {'Symbol':<10} {'Dir':<5} {'Your Entry':<12} {'Master':<16} {'Rank':<6} {'Status'}\n"
    header += "─" * 70 + "\n"

    rows = ""
    for i, t in enumerate(trades, 1):
        sym = t["symbol"]
        dir_ = t["direction"]
        entry = t["entry"]
        master_name = (t.get("matched_master") or "—")[:15]
        rank = str(t.get("matched_rank") or "—")

        # Check if this master is still in open_positions
        matched_key = t.get("matched_key", "")
        if master_positions is None:
            status = "DATA UNAVAILABLE"
        elif matched_key and matched_key in master_positions:
            status = "OPEN"
        elif t.get("matched_master"):
            status = "MASTER MISSING"
        else:
            status = "NO MATCH"

        rows += f"{i:<3} {sym:<10} {dir_:<5} {entry:<12} {master_name:<16} {rank:<6} {status}\n"

    return f"```\n{header}{rows}```"


# ── Discord Bot ───────────────────────────────────────────────────────────

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)


closure_task = None
watch_task = None
chart_task = None

state_lock = asyncio.Lock()
missing_counts = {}


async def send_cards(send, card_data):
    batch = []
    size = 0
    for data in card_data:
        embed = discord.Embed.from_dict(data)
        if batch and (size + len(embed) > 5500 or len(batch) >= 10):
            await send(embeds=batch, allowed_mentions=discord.AllowedMentions.none())
            batch, size = [], 0
        batch.append(embed)
        size += len(embed)
    if batch:
        await send(embeds=batch, allowed_mentions=discord.AllowedMentions.none())


async def reply_notice(message, title, description, color=cards.BLUE):
    await send_cards(message.reply, [cards.card(title.capitalize(), description, color,
                                              'Rebel Funding • Your MT5 tracker')])


async def reply_fx_view(message,active,board,now,show_rank,show_rules=False):
    """Keep Rebel FX reports copyable, including the schedule and shortlist."""
    positions=load_master_positions()
    output=affordable.watched_cards(active,positions,board,now)
    schedule=watch.next_checks(board,now,bool(active))
    output[-1]['fields']=[schedule]
    if show_rank and board:
        pages=affordable.rank_pages(board,show_rules=show_rules)
        for i,ranking in enumerate(pages,1):
            suffix=f' · {i}/{len(pages)}' if len(pages)>1 else ''
            output.append(cards.card('Rebel · Forex watchlist'+suffix,ranking))
    await send_cards(message.reply,output)


@client.event
async def on_ready():
    global closure_task, chart_task, watch_task
    print(f"Trade Tracker Bot online as {client.user}")
    print(f"Watching for Master closures every {CHECK_INTERVAL}s")
    try:
        owner = await client.fetch_user(USER_DISCORD_ID)
        print(f"Configured owner verified: {owner.id} ({owner.name})")
    except discord.HTTPException as exc:
        print(f"[CONFIG] Cannot resolve TRADE_USER_ID={USER_DISCORD_ID}: HTTP {exc.status}")
    if closure_task is None or closure_task.done():
        closure_task = asyncio.create_task(periodic_closure_check())
    if watch_task is None or watch_task.done():
        watch_task = asyncio.create_task(periodic_fx_watch())


def review_candidate(report):
    """Select a single newly detected open ticket whose calculated stop passed the size check."""
    if report.get('pf_view',{}).get('research'):
        return None
    choices = []
    ranked = 'pf_view' in report
    if ranked and not pf_priority.current(report):
        return None
    ratings = ({name:info['performance'] for name,info in report['traders'].items()
                if info.get('performance',{}).get('qualifies')} if ranked
               else trader_reliability.for_report(report))
    tickets = {k.rsplit("_",1)[-1]:k for k in report["masters"]}
    for card in report.get("signals", []):
        if card.get("title") != "Trader signals":
            continue
        lines = card.get("description", "").splitlines()
        for i, line in enumerate(lines):
            cols = line.split()
            if len(cols) != 10 or cols[3] not in ("BUY","SELL") or cols[-1] != "O":
                continue
            if not cols[1].isdigit() or not re.fullmatch(r"#\d+", cols[2]):
                continue
            details = lines[i+1:i+4]
            if len(details) != 3 or "CHECK on MT5" not in details[2]:
                continue
            order = re.fullmatch(r"\s*Order (\d+) \| (?:NEWLY DETECTED|STATUS CHANGED)", details[0])
            if not order:
                continue
            ticket = order[1]
            key = tickets.get(ticket)
            if not key or report["masters"][key].get("status") != "OPEN":
                continue
            if ranked and not report['masters'][key].get('priority'):
                continue
            record = ratings.get(key.rsplit("_",1)[0])
            if not record or not trader_reliability.allowed(cols[0]):
                continue
            choices.append((-record['pf'], -record['closes'], key.rsplit('_',1)[0],
                            int(ticket), key, cols, details[2].strip()))
    if not choices:
        return None
    _, _, _, ticket, key, cols, risk = min(choices)
    score = ratings[key.rsplit("_",1)[0]]
    risk += (f"\nPF {score['pf']:.2f} · {score['closes']} closes · "
             f"PF including net open loss {score['adjusted']:.2f}")
    if ranked:
        risk += f"\nTrader SL ~${report['masters'][key]['sl_usd']:.2f} at 0.01 lot from original entry, before costs."
    return {"key": key, "ticket": str(ticket), "symbol":cols[0], "side":cols[3], "rank":cols[2],
            "name":key.rsplit("_",1)[0], "risk":risk}


def personal_closes(trades, closed):
    return {t["matched_key"]:closed[t["matched_key"]] for t in trades
            if t.get("matched_key") in closed}


def mention_text(keys, pick=None):
    if keys:
        names = ", ".join(f"{key.rsplit('_',1)[0]} (order {key.rsplit('_',1)[-1]})" for key in keys)
        return f"Your matched trader closed: {names}. Review your position in MT5."
    if pick:
        return f"One setup to review: {pick['symbol']} {pick['side']} from {pick['rank']} {pick['name']} (order {pick['ticket']})."
    return ""


def should_tag_user(report, my_trades=None, newly_closed=None):
    return bool(report.get('signals') or newly_closed or
                personal_closes(my_trades or [], newly_closed or {}))


async def report_charts(report, scanned):
    """Freeze the independent reference chart and any matching Bernd paper setup."""
    symbol = rebel_chart.focus_symbol(report, cards.new_order_keys(report))
    if not symbol:
        return None, None
    if symbol not in affordable.FX:
        return None, None
    # A Bernd setup carries separate sizing. Keep that in its own channel.
    setup = None if 'affordable' in report else bernd_chart.chart_for(rebel_chart.market(symbol)[1], scanned)
    try:
        chart = await asyncio.wait_for(asyncio.to_thread(rebel_chart.fetch_chart, symbol, scanned), timeout=5)
    except Exception as exc:
        print(f'[CHART] {symbol} feed unavailable ({type(exc).__name__})',flush=True)
        chart = None
    return chart, setup


def chart_files(embeds, delivery):
    """Link PNGs only to their corresponding cards, including when a report is split."""
    files = []
    chart_title = 'Top '
    for prefix, field, filename in ((chart_title, 'chart', 'levels.png'),
                                    ('Bernd ·', 'bernd', 'bernd.png')):
        snapshot = delivery.get(field)
        item = next((e for e in embeds if (e.title or '').startswith(prefix)), None)
        if not snapshot or item is None:
            continue
        try:
            png = (rebel_chart.render_chart(snapshot) if field == 'chart'
                   else base64.b64decode(snapshot['png'], validate=True))
            files.append(discord.File(io.BytesIO(png), filename=filename))
            item.set_image(url='attachment://' + filename)
        except Exception as exc:
            print(f'[CHART] Render unavailable ({type(exc).__name__})')
    return files


async def deliver_metrics(path):
    """A failed follow-up cannot replay the primary alert or block the next scan."""
    try:
        job = json.loads(path.read_bytes())
        now = datetime.now(timezone.utc)
        age = (now-datetime.fromisoformat(job['completed_at'])).total_seconds()
        if not 0 <= age <= report_timing.FRESH:
            path.unlink()
            return
        if job['channel_id'] != report_channel_id():
            raise ValueError("Report destination changed")
        if 'batches' not in job:
            job['batches'] = await asyncio.to_thread(riskmetrics_flow.followup_batches,job,now)
            report_store.atomic_json(path,job)
        channel = client.get_channel(job['channel_id']) or await client.fetch_channel(job['channel_id'])
        if not getattr(channel,'guild',None):
            raise RuntimeError("Server channel required")
        for index in range(job['next'],len(job['batches'])):
            embeds = [discord.Embed.from_dict(item) for item in job['batches'][index]]
            await channel.send(embeds=embeds, silent=True, allowed_mentions=discord.AllowedMentions.none())
            job['next'] = index+1
            report_store.atomic_json(path,job)
        path.unlink()
    except Exception as exc:
        print(f'[M15] Follow-up retained ({type(exc).__name__})',flush=True)


def reported_keys():
    try:
        return set(json.loads(CLOSED_REPORTED_FILE.read_text(encoding='utf-8')))
    except FileNotFoundError:
        return set()


async def periodic_fx_watch():
    await client.wait_until_ready()
    cooldown = {}
    loop = asyncio.get_running_loop()
    print(f"[FX-WATCH] Checking alerted open FX tickets every {watch.INTERVAL}s", flush=True)
    while not client.is_closed():
        started = loop.time()
        interval = CHECK_INTERVAL
        try:
            active = watch.load()
            if active:
                interval = watch.INTERVAL
                closed = await watch.poll(active, cooldown)
                if closed:
                    async with state_lock:
                        if not any(p.name.endswith('-fast.json') for p in report_store.pending()):
                            watch.enqueue(active, closed, reported_keys())
            else:
                watch.last_poll.clear()
        except Exception as exc:
            print(f"[FX-WATCH] Check failed ({type(exc).__name__}), will retry", flush=True)
        await asyncio.sleep(max(.1, interval - (loop.time()-started)))


async def check_closures_once():
    """Consume complete scans only. Never DM or read half-written scan state."""
    async with state_lock:
        metrics_dir = report_store.QUEUE / "riskmetrics"
        retries = set(metrics_dir.glob("*.json"))
        for path in report_store.pending():
            followup = None
            report = json.loads(path.read_text(encoding='utf-8'))
            if report.get('source')=='top10' and report.get('ranking') and 'affordable' not in report:
                report.update(signals=[], fx_keys=[])
                report.pop('delivery', None)
            if 'affordable' in report and (report.get('fx_keys') or report.get('watch_keys')):
                affordable.recheck(report, datetime.now(timezone.utc), latest=affordable.load_board())
            masters = report['masters']
            fast = report.get('fast_close', False)
            reported_closed = reported_keys()
            newly_closed = {key: value for key, value in report.get('closed', {}).items()
                            if key not in reported_closed and value.get('reported_signal', True)}
            my_trades = load_my_trades()
            if not fast:
                my_trades = match_all_trades(my_trades, masters)
            owned = personal_closes(my_trades, {k:v for k,v in report.get('closed', {}).items()
                                                if k not in reported_closed})
            if "affordable" in report:
                # Preserve all personally linked closures, even for a restricted market.
                newly_closed = {k:v for k,v in newly_closed.items()
                                if affordable.fx(v.get('symbol')) in affordable.FX and
                                report['traders'].get(k.rsplit('_',1)[0],{}).get('performance',{}).get('shortlist')}
            newly_closed.update(owned)
            focus_path = Path(MY_TRADES_FILE).with_name("review_ticket.json")
            focus = json.loads(focus_path.read_text()) if focus_path.exists() else {}
            still_open = masters.get(focus.get("key"), {}).get("status") == "OPEN"
            pick = None if fast or my_trades or still_open else review_candidate(report)
            if pick and (datetime.now(timezone.utc)-datetime.fromisoformat(report['completed_at'])).total_seconds() > 600:
                pick = None
            changed = False
            # A targeted close carries no snapshot of other masters or personal positions.
            for trade in ([] if fast else my_trades):
                key = trade.get('matched_key')
                trader_info = report.get('traders', {}).get(trade.get('matched_master'), {})
                for field in ('win_rate', 'gain', 'rank'):
                    if field in trader_info:
                        trade['matched_' + field] = trader_info[field]
                if key in report.get('closed', {}):
                    trade['master_closed'] = report['closed'][key]
                if key in masters and masters[key].get('status') != 'STALE':
                    trade.pop('master_closed', None)
                status = cards.position_status(trade, masters)
                if trade.get('last_report_status') != status:
                    changed = True
            # No repeat alerts for an unchanged position or an old signal.
            if report.get('signals') or report.get('watch_keys') or newly_closed or changed or report.get('delivery'):
                channel_id = report_channel_id()
                if not channel_id:
                    raise RuntimeError('TRADE_REPORT_CHANNEL_ID is not configured; report retained')
                channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
                if not getattr(channel, 'guild', None):
                    raise RuntimeError('Report destination must be a server channel, never a DM')
                # Freeze the report across retries so page offsets remain valid.
                delivery = report.get('delivery')
                if delivery is None:
                    scanned = datetime.fromisoformat(report['completed_at'])
                    stamp = scanned.astimezone(IST).strftime('%d %b %Y · %H:%M IST')
                    top10 = report.get('source') == 'top10'
                    data = cards.top10_cards(report, scanned) if top10 and not fast else []
                    chart = setup = None
                    if top10 and not fast and 'affordable' not in report and report.get('signals') and (
                            'pf_view' not in report or
                            (datetime.now(timezone.utc)-scanned).total_seconds()<report_timing.DELAY):
                        chart, setup = await report_charts(report, scanned)
                        if chart and chart.get('structure') and 'affordable' not in report:
                            try:
                                context = rebel_structure.context_text(report, cards.new_order_keys(report), chart, setup)
                                table = next(e for e in data if e['title'].startswith('Top '))
                                if context and len(table['description']) + len(context) < 4000:
                                    table['description'] += '\n\n' + context
                            except (KeyError, ValueError, TypeError, StopIteration) as exc:
                                print(f'[CHART] No structure summary ({type(exc).__name__})')
                        if setup:
                            data.append(cards.bernd_card(setup))
                    if not fast and (my_trades or not top10):
                        data += cards.position_cards(my_trades, masters, 'Scan completed: ' + stamp)
                    if fast or 'affordable' in report:
                        active = watch.load()
                        data += watch.result_cards(newly_closed, active, report.get('traders'))
                        if newly_closed or report.get('fx_keys') or report.get('watch_keys'):
                            # Never repeat a new ticket in the still-open section.
                            now = datetime.now(timezone.utc)
                            board = affordable.load_board()
                            new_keys = set(report.get('fx_keys', [])) | set(report.get('watch_keys', []))
                            remaining = {k:v for k,v in active.items()
                                         if k not in reported_closed and k not in newly_closed and k not in new_keys}
                            if remaining or (newly_closed and not new_keys):
                                data.extend(affordable.watched_cards(remaining,load_master_positions(),board,now,remaining=True))
                            watching = bool(remaining) or any(masters[k].get('status')=='OPEN' for k in new_keys)
                            if data:
                                data[-1].setdefault('fields',[]).append(watch.next_checks(board,now,watching))
                    else:
                        data += cards.closed_trade_cards(newly_closed, scanned)
                    if not top10:
                        data += report.get('signals', [])
                    if pick:
                        data.insert(0, cards.card("One setup to review",
                            mention_text([],pick) + "\n" + pick["risk"] +
                            "\nIf you take it, attach your positions screenshot with `order " + pick["ticket"] + "`."))
                    tag = should_tag_user(report, my_trades, newly_closed)
                    delivery = report['delivery'] = {'batches': cards.embed_batches(data), 'next': 0,
                                                     'closed_keys': list(newly_closed),
                                                     'tag_user': tag, 'personal_keys': list(owned), 'pick': pick}
                    delivery.update(chart=chart, bernd=setup)
                    report_store.atomic_json(path, report)
                batches = delivery['batches']
                # Re-check ownership on retry; legacy queued reports have no personal reason.
                keys = [k for k in delivery.get("personal_keys", []) if k in owned]
                selected = delivery.get("pick") if not my_trades else None
                if selected and (not trader_reliability.allowed(selected['symbol']) or
                                 (not pf_priority.current(report) if 'pf_view' in report else
                                  selected['name'] not in trader_reliability.for_report(report))):
                    selected = None
                reason = mention_text(keys, selected)
                has_signals = bool(report.get('signals'))
                has_closures = bool(delivery.get('closed_keys'))
                if not reason:
                    reason = ('New trader signals and confirmed closures.' if has_signals and has_closures else
                              'New trader signals.' if has_signals else
                              'Confirmed trader closures.' if has_closures else
                              'Watch only · No SL · Risk unknown.' if report.get('watch_keys') else '')
                tag = bool(reason)
                timed = 'pf_view' in report and report.get('source') == 'top10'
                detections = cards.new_order_keys(report) if timed and not fast else set()
                detections.update(report.get('watch_keys',[]))
                mentioned = False
                for index in range(delivery['next'], len(batches)):
                    # The sole mention goes with the final part of the complete report if tagging.
                    final = index == len(batches) - 1
                    content = (f'Report {index + 1}/{len(batches)}' if len(batches) > 1 else '')
                    batch = batches[index]
                    embeds = [discord.Embed.from_dict(item) for item in batch]
                    # Even a retried FX report with a cached chart must stay text-only.
                    files = [] if fast or 'affordable' in report else await asyncio.to_thread(chart_files, embeds, delivery)
                    if fast:
                        content = (content+' FX closure confirmed').strip()
                        notify = True
                    elif timed:
                        timing, notify = report_timing.dispatch(
                            report, detections, datetime.now(timezone.utc), bool(keys), has_closures)
                        content = (content+' '+timing).strip()
                        if any(masters[k].get('sl_source')=='FXCM' for k in report.get('fx_keys',[])):
                            content = '**REFERENCE ONLY · FXCM estimates included** · '+content
                        tag = bool(reason) and notify
                        if not keys:
                            reason = ('Confirmed trader closures.' if has_closures else
                                      'Watch only · No SL · Risk unknown.' if report.get('watch_keys') and not has_signals else
                                      'Newly observed activity.')
                    from signal_mentions import claim_mention
                    mention_now = final and tag and claim_mention(USER_DISCORD_ID, 'rebel:' + report['id'])
                    mentioned = mentioned or mention_now
                    if mention_now:
                        content = (content + f' <@{USER_DISCORD_ID}> ' + reason).strip()
                    allowed = discord.AllowedMentions(users=[discord.Object(id=USER_DISCORD_ID)] if mention_now else [],
                                                      roles=False, everyone=False, replied_user=False)
                    try:
                        await channel.send(content=content or None, embeds=embeds, allowed_mentions=allowed,
                                           **({'files': files} if files else {}),
                                           **({'silent': True} if timed and not notify else {}))
                    except discord.Forbidden:
                        if not files:
                            raise
                        # Restore the complete text when Discord blocks file attachments.
                        embeds = [discord.Embed.from_dict(item) for item in batch]
                        await channel.send(content=content or None, embeds=embeds, allowed_mentions=allowed,
                                           **({'silent': True} if timed and not notify else {}))
                    if timed and report.get('ranking') and index==0:
                        print(f"[TOP150] Sent {report['id']} · {batch[0]['title']} · "
                              f"{len(report['checked_traders'])} checked",flush=True)
                    delivery['next'] = index + 1
                    report_store.atomic_json(path, report)
                mention_status = "one mention" if mentioned else "no mention (unchanged or grouped cooldown)"
                print(f"[REPORT] Delivered {report['id']} to channel {channel_id}; {len(batches)} part(s), {mention_status}")
                if selected:
                    report_store.atomic_json(focus_path, {"key": selected["key"]})
                reported_closed.update(delivery.get('closed_keys', []))
                report_store.atomic_json(CLOSED_REPORTED_FILE, sorted(reported_closed))
                if fast or 'affordable' in report:
                    watch.delivered(report, reported_closed)
                if timed:
                    report_timing.delivered(report)
                if report.get('source')=='top10' and report.get('affordable') and report.get('fx_keys'):
                    followup = metrics_dir / path.name
                    if not followup.exists():
                        report_store.atomic_json(followup,riskmetrics_flow.job_for(report,channel_id))
            if not fast:
                for trade in my_trades:
                    trade['last_report_status'] = cards.position_status(trade, masters)
                save_my_trades(my_trades)
            path.unlink()
            if followup is not None:
                retries.discard(followup)
                await deliver_metrics(followup)
        for pending in sorted(retries):
            await deliver_metrics(pending)


async def periodic_closure_check():
    await client.wait_until_ready()
    while not client.is_closed():
        try:
            await check_closures_once()
            if client.is_ready():
                report_timing.heartbeat()
        except Exception as exc:
            print(f"Periodic check error: {exc}")
        await asyncio.sleep(CHECK_INTERVAL)


@client.event
async def on_message(message):
    if message.author.id not in AUTHORIZED_USER_IDS or message.author.bot:
        return
    async with state_lock:
        await handle_owner_message(message)


async def handle_owner_message(message):
    print(f"Received message from {message.author} (ID: {message.author.id}) with {len(message.attachments)} attachments")
    # Don't respond to ourselves
    if message.author == client.user:
        return

    content = re.sub(r"<@!?\d+>", "", message.content).strip()
    is_owner = (message.author.id in AUTHORIZED_USER_IDS and not message.author.bot)
    print(f"Message from {message.author.id}, is_owner={is_owner}, expected={USER_DISCORD_ID}")

    # ── COMMANDS (only from account owner) ────────────────────────────
    if is_owner:
        cmd = content.lower().split()[:1]
        if cmd in (['!rank'],['!ranking'],['!open']):
            try:
                board=affordable.load_board()
                reported_keys_cached=reported_keys()
                active={k:w for k,w in watch.load().items() if k not in reported_keys_cached}
                await reply_fx_view(message,active,board,datetime.now(timezone.utc),cmd!=['!open'],
                                    show_rules='rules' in content.lower().split()[1:])
            except (OSError, ValueError, KeyError):
                await reply_notice(message,'Rebel FX','Position or ranking data unavailable. Try again after the next scan.')
            return
        if cmd == ['!timing']:
            schedule=watch.next_checks(affordable.load_board(),datetime.now(timezone.utc),bool(watch.load()))
            await reply_notice(message, 'Rebel timing', '**Next checks · IST**\n'+schedule['value']+'\n'+report_timing.status(as_table=True))
            return
        if cmd == ['!risk']:
            result = affordable.manual_risk(content, bool(load_my_trades()))
            await reply_notice(message, '0.01 lot · Personal risk estimate', result)
            return
        if cmd == ['!research']:
            await reply_notice(message, 'Rebel · Observed stops', risk_research.summary())
            return
        if cmd == ['!room']:
            await reply_notice(message, 'FundingPips · $5,000 Standard', risk_research.room(content))
            return
        if cmd == ['!activity']:
            await reply_notice(message, 'FundingPips · Activity', risk_research.activity(content))
            return

        if is_status_question(content) and not message.attachments:
            await reply_gemini_status(message)
            return

        closed = parse_closed_positions(content)
        if closed:
            remaining, removed, unresolved = remove_closed_positions(load_my_trades(), closed)
            if removed:
                save_my_trades(remaining)
            description = f'Removed **{len(removed)} closed position(s)** from tracking. {len(remaining)} remain.'
            if unresolved:
                description += '\nSome entries were ambiguous. Use `!trades` or `!remove N`.'
            await reply_notice(message, 'Positions updated', description)
            return

        if content.lower().startswith("!link"):
            parts = content.split()
            trades = load_my_trades()
            if len(parts) != 3 or not all(v.isdigit() for v in parts[1:]) or not 1 <= int(parts[1]) <= len(trades):
                await reply_notice(message, "Link a position", "Use `!link POSITION_NUMBER REBEL_ORDER_NUMBER`. See `!trades` for position numbers.")
                return
            trade = trades[int(parts[1])-1]
            proposal = dict(trade, source_order=parts[2], source_rank=None, matched_key=None)
            masters = load_master_positions()
            if not find_matching_master(proposal, masters):
                await reply_notice(message, "Position not linked", "Check the Rebel order number, symbol and side.")
                return
            for field in ("master_closed", "last_report_status"):
                proposal.pop(field, None)
            proposal.pop("needs_link", None)
            trades[int(parts[1])-1] = proposal
            save_my_trades(match_all_trades(trades, masters))
            await send_cards(message.reply, cards.position_cards(trades, masters, "Linked to Rebel order " + parts[2]))
            return

        if content.lower() == "!trades":
            my_trades = load_my_trades()
            master_pos = load_master_positions()
            my_trades = match_all_trades(my_trades, master_pos)
            save_my_trades(my_trades)
            await send_cards(message.reply, cards.position_cards(my_trades, master_pos))
            return

        if content.lower() == "!clear":
            save_my_trades([])
            await reply_notice(message, "POSITIONS CLEARED", "Your tracked position list is now empty.")
            return

        if content.lower().startswith("!add"):
            parts = content.split()
            if len(parts) < 4:
                await reply_notice(message, "TRADE TRACKER",
                    "Usage: `!add SYMBOL DIRECTION PRICE`\n"
                    "Example: `!add NZDUSD BUY 0.5598`"
                )
                return

            sym = normalize_symbol(parts[1])
            dir_ = parts[2].upper()
            if dir_ not in ("BUY", "SELL"):
                await reply_notice(message, "Trade tracker", "Direction must be BUY or SELL.")
                return
            try:
                price = float(parts[3])
                if not math.isfinite(price) or price <= 0:
                    raise ValueError("Price must be positive")
            except ValueError:
                await reply_notice(message, "Trade tracker", "Invalid price.")
                return

            my_trades = load_my_trades()
            trade = {
                "symbol": sym, "direction": dir_, "entry": price,
                "added": datetime.now(IST).isoformat(),
                "matched_master": None, "matched_rank": None, "matched_key": None,
            }

            master_pos = load_master_positions()
            match = find_matching_master(trade, master_pos)
            if match:
                trade["matched_master"] = match["trader"]
                trade["matched_rank"] = match["rank"]
                trade["matched_key"] = match["key"]
                trade["matched_win_rate"] = match["win_rate"]
                trade["matched_gain"] = match["gain"]

            my_trades.append(trade)
            save_my_trades(my_trades)

            await send_cards(message.reply, cards.position_cards(
                my_trades, master_pos, f"Added **{sym} {dir_}** at **{price}**."))
            return

        if content.lower().startswith("!remove"):
            parts = content.split()
            if len(parts) < 2:
                await reply_notice(message, "TRADE TRACKER", "Usage: `!remove N` (e.g. `!remove 1`)")
                return
            try:
                idx = int(parts[1]) - 1
            except ValueError:
                await reply_notice(message, "Trade tracker", "Invalid number.")
                return

            my_trades = load_my_trades()
            if 0 <= idx < len(my_trades):
                removed = my_trades.pop(idx)
                save_my_trades(my_trades)
                await send_cards(message.reply, cards.position_cards(
                    my_trades, load_master_positions(),
                    f"Removed **{removed['symbol']} {removed['direction']}** from tracking."))
            else:
                await reply_notice(message, "Trade tracker", f"Invalid number. You have {len(my_trades)} trades.")
            return

        # Natural language stays owner-only and never executes an MT5 order.
        if content and not message.attachments and not content.startswith('!'):
            update = parse_pair_closures(content)
            if update is None and not gemini_tracker.enabled():
                if re.search(r'\b(closed|exited)\b', content, re.I):
                    await reply_notice(message, 'Trade tracker',
                        'Use `SYMBOL BUY/SELL ENTRY closed` or `!remove N`.')
                else:
                    await reply_notice(message, 'Azalyst Alpha X',
                        "I'm here. Gemini chat is not configured right now, but you can use `!trades` or `!status`.")
                return
            try:
                trades = load_my_trades()
                if update is None:
                    update = await asyncio.to_thread(gemini_tracker.interpret_update, content, trades)
                intent = update.get('intent')
                if intent == 'status':
                    # This interpretation itself is a successful live Gemini request.
                    await reply_notice(message, 'Bot status', 'The bot is online and Gemini just responded successfully.')
                elif intent == 'list':
                    masters = load_master_positions()
                    trades = match_all_trades(trades, masters)
                    save_my_trades(trades)
                    await send_cards(message.reply, cards.position_cards(trades, masters))
                elif intent == 'unclear':
                    await reply_notice(message, 'Trade update',
                        'Which saved position did you close? You can name the pair, or use `!trades` to see the list.')
                elif intent == 'closed':
                    remaining, removed, question = resolve_update(trades, update, content)
                    if removed:
                        save_my_trades(remaining)
                        symbols = ', '.join(dict.fromkeys(t['symbol'] for t in removed))
                        await reply_notice(message, 'Positions updated',
                            f'{len(removed)} marked closed: {symbols}. {len(remaining)} remain tracked.')
                    else:
                        await reply_notice(message, 'Trade update', question)
                else:
                    answer = update.get('reply')
                    if not isinstance(answer, str) or not answer.strip():
                        answer = "I'm here. Ask me a question, send a trade update, or use `!trades` to see your saved positions."
                    await reply_notice(message, 'Azalyst Alpha X', answer.strip()[:1500])
            except gemini_tracker.GeminiError as exc:
                await reply_notice(message, 'Trade tracker',
                    f'{exc} You can use `!remove N` or `!trades`.')
            return

        # ── SCREENSHOT PARSING ────────────────────────────────────────
        if message.attachments:
            for att in message.attachments:
                if (att.content_type and att.content_type.startswith('image/')) or Path(att.filename).suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp'):
                    if getattr(att, 'size', 0) > 10 * 1024 * 1024:
                        await reply_notice(message, 'Trade tracker', 'Image too large. Crop it to the positions table.')
                        return
                    image_bytes = await att.read()
                    parsed, raw_text = await asyncio.to_thread(read_positions_image, image_bytes)
                    print(f"[SCREENSHOT] Extracted {len(parsed or [])} positions")

                    if parsed is None:
                        await reply_notice(message, "TRADE TRACKER",
                            "Could not read the screenshot. Send a clearer crop or use `!add SYMBOL BUY/SELL PRICE`."
                        )
                        return

                    if not parsed:
                        await reply_notice(message, "TRADE TRACKER",
                            "No clear open positions found. Send the MT5 positions screen."
                        )
                        return

                    # Match with masters
                    master_pos = load_master_positions()
                    # Merge screenshot rows without discarding positions outside the crop.
                    existing = load_my_trades()
                    remaining = list(existing)
                    ticket_hint = re.search(r"\border\s*#?\s*(\d+)\b",content,re.I)
                    rank_hint = re.search(r"(?:\btrader\s*#?\s*|#)(\d{1,3})\b",content,re.I)
                    for trade in parsed:
                        if len(parsed) == 1 and (ticket_hint or rank_hint):
                            if ticket_hint:
                                trade["source_order"] = ticket_hint[1]
                            else:
                                trade["source_rank"] = rank_hint[1]
                        old = next((t for t in remaining if t['symbol'] == trade['symbol']
                                    and t['direction'] == trade['direction']
                                    and abs(float(t['entry']) - trade['entry']) < 0.0000001), None)
                        if old is not None:
                            remaining.remove(old)
                            if not old.get("matched_key") and ("source_order" in trade or "source_rank" in trade):
                                old.pop("source_order", None)
                                old.pop("source_rank", None)
                                old.pop("needs_link", None)
                                old.update({k:v for k,v in trade.items() if k.startswith("source_")})
                        else:
                            existing.append(trade)
                    existing = match_all_trades(existing, master_pos)
                    save_my_trades(existing)

                    await send_cards(message.reply, cards.position_cards(
                        existing, master_pos,
                        f"{len(parsed)} positions read. {len(existing)} tracked."
                        + (" For NO MATCH, use `!link POSITION_NUMBER REBEL_ORDER_NUMBER`." if any(not t.get("matched_key") for t in existing) else "")
                        + "".join(f"\n#{t['matched_rank']} {t['matched_master']} | Rebel order {t['matched_key'].rsplit('_',1)[-1]}"
                                  for t in existing if t.get("matched_key"))
                        + (f' {raw_text}' if raw_text in ('Unclear rows skipped.', 'Read using OCR; check the entries.') else '')))

# ── Entry Point ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Trade Tracker Bot starting...")
    print(f"  Tracking file: {POSITIONS_FILE}")
    print(f"  User trades:   {MY_TRADES_FILE}")
    print(f"  Check interval: {CHECK_INTERVAL}s")
    if USER_DISCORD_ID <= 0 or not report_channel_id():
        raise SystemExit("Configure TRADE_USER_ID and TRADE_REPORT_CHANNEL_ID before starting")
    if not BOT_TOKEN:
        raise SystemExit("Set TRADE_BOT_TOKEN before starting")
    client.run(BOT_TOKEN)
