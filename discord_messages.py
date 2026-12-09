"""Shared Discord cards. Formatting only; no trading or network side effects."""
from datetime import datetime, timezone, timedelta
import re
import textwrap

IST = timezone(timedelta(hours=5, minutes=30))
BLUE, GREEN, AMBER, RED, GREY = 0x3498DB, 0x2ECC71, 0xF1C40F, 0xE74C3C, 0x95A5A6

def clean(value, limit=150):
    text = str(value if value is not None else 'Not available')
    return text.replace('`', '').replace('@', '@\u200b').replace('\n', ' ').replace('\r', ' ').replace('\t', ' ')[:limit]

def price(value, symbol=''):
    try:
        number = float(str(value).replace(',', ''))
        return f'{number:.3f}' if 'JPY' in symbol else f'{number:.5f}'
    except (TypeError, ValueError):
        return clean(value, 30)

def card(title, description, color=BLUE, footer='Rebel Funding • Master activity'):
    return {'title': title, 'description': description, 'color': color,
            'footer': {'text': footer + ' • ' + datetime.now(IST).strftime('%d %b %Y · %H:%M IST')}}

def table_cards(title, headers, rows, note='', color=BLUE):
    """Repeat headers on each page; never split or truncate a data row."""
    result, page = [], []
    for row in rows:
        if page and len('\n'.join(headers + page + [row])) > 2900:
            result.append(card(title, note + '\n```text\n' + '\n'.join(headers + page) + '\n```', color))
            page = []
        page.append(row)
    if page or not result:
        result.append(card(title, note + '\n```text\n' + '\n'.join(headers + page) + '\n```', color))
    return result


def position_status(trade, masters):
    key = trade.get('matched_key')
    if masters is None:
        return 'NO FEED'
    if not key:
        return 'NO MATCH'
    if key in masters:
        return str(masters[key].get('status', 'OPEN')).upper()
    if trade.get('master_closed'):
        return 'CLOSED'
    return 'UNCONFIRMED'


def position_cards(trades, masters, note=None):
    if not trades:
        return [card('Your positions', 'No positions tracked. Send an MT5 screenshot.')]
    rows = []
    for index, trade in enumerate(trades, 1):
        symbol = clean(trade['symbol'], 8)
        rank = clean(trade.get('matched_rank') or '-', 5)
        rows.append(f"{index:02} {symbol:<8} {clean(trade['direction'], 4):<4} {price(trade['entry'], symbol):>9} #{rank:<5} {position_status(trade, masters)}")
    caption = (note + '\n' if note else '') + 'Master status shown; your saved entries are not live.'
    result = table_cards('Your positions', ['ID SYMBOL   SIDE     ENTRY TRADER STATUS', '─' * 56], rows, caption)
    return result


def order_time(value):
    """Never interpret a broker timestamp without an offset as local time."""
    if not value or str(value).strip() in ('N/A', '-', 'None'):
        return 'Not reported'
    try:
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return clean(value, 65) + ' (source time)'
    if stamp.tzinfo is None:
        return stamp.strftime('%Y-%m-%d %H:%M:%S') + ' (source TZ unknown)'
    return stamp.astimezone(IST).strftime('%Y-%m-%d %H:%M:%S IST')


def signal_report_cards(groups, seen_signal_ids=None, risk_snapshot=None):
    """Rank symbol/side groups by distinct traders in one continuous table."""
    symbols = {}
    for (symbol, direction, status), items in groups.items():
        symbol = str(symbol).upper().replace('/', '').strip()
        direction = str(direction).upper()
        side = 'BUY' if direction.startswith('BUY') else 'SELL' if direction.startswith('SELL') else direction
        bucket = symbols.setdefault((symbol, side), {})
        for trader, trade in items:
            identity = str(trader.get('id') or trader.get('name', '?'))
            entry = bucket.setdefault(identity, {'trader': trader, 'orders': []})
            entry['orders'].append((direction, status, trade))
    records, details = [], []
    names = {}
    for (symbol, side), traders in sorted(symbols.items(), key=lambda item: (-len(item[1]), item[0])):
        for entry in traders.values():
            trader = entry['trader']
            rank = '#' + clean(trader.get('rank', '?'), 5)
            names[rank] = clean(trader.get('name', '?'), 35)
            for direction, status, trade in entry['orders']:
                order = trade.get('Order number', '')
                key = f"{trader.get('name', '?')}_{order}"
                if seen_signal_ids is None or order in ('', None):
                    detection = 'DETECTION UNKNOWN'
                elif f'{key}_{status}' in seen_signal_ids:
                    detection = 'EXISTING'
                elif any(f'{key}_{state}' in seen_signal_ids for state in ('OPEN', 'PENDING')):
                    detection = 'STATUS CHANGED'
                else:
                    detection = 'NEWLY DETECTED'
                date_label = 'Placed' if str(status).upper() == 'PENDING' else 'Opened'
                details.append(f"  Order {clean(order or 'N/A', 30)} | {detection}\n"
                               f"  {date_label}: {order_time(trade.get('Opened at') or trade.get('Date'))}")
                if risk_snapshot is not None:
                    from rebel_stop_risk import stop_review
                    details[-1] += "\n  " + stop_review(trade, risk_snapshot)
                def level(key):
                    value = report_price(trade.get(key), protective=key != 'Open price')
                    return {'Not reported': 'N/A', 'Not set': '-'}.get(value, value)
                records.append([clean(symbol, 20), str(len(traders)), rank,
                    clean(direction, 12), clean(trader.get('win_rate', 'N/A'), 10),
                    clean(trader.get('gain', 'N/A'), 12), level('Open price'),
                    level('Stop loss'), level('Take profit'),
                    {'OPEN': 'O', 'PENDING': 'P'}.get(str(status).upper(), '?')])
    if not records:
        return []
    labels = ['SYMBOL', 'N', 'TRDR', 'SIDE', 'WIN%', 'GAIN%', 'ENTRY', 'SL', 'TP', 'ST']
    widths = [max(len(labels[i]), *(len(row[i]) for row in records)) for i in range(len(labels))]
    def render(row):
        return ' '.join(value.ljust(width) for value, width in zip(row, widths)).rstrip()
    headers = [render(labels), '─' * len(render(labels))]
    results = table_cards('Trader signals', headers,
        [render(row) + '\n' + detail for row, detail in zip(records, details)],
        'N = distinct traders on that symbol and side in this scan only; entry prices may differ.\n'
        'ENTRY = original master entry (pending: requested price), not the current market price.\n'
        'Earlier-scan orders are excluded. NEWLY DETECTED = first seen by this bot; may be an older order.\n'
        'ST: O = OPEN, P = PENDING. - = not set, N/A = not reported.\n'
        'Win % = closed-trade history; Gain % = leaderboard gain.' +
        ('\nOur SL uses the last 8 completed 15m candles. Reference levels may differ on GOAT. Check actual fill, SL, costs, margin and all open/pending risk at trigger. 1% combined floating loss breaches HERO.'
         if risk_snapshot is not None else ''), GREEN)
    # Keep trader names with the same table without widening every data row.
    for result in results:
        ranks_on_page = set(re.findall(r'^\S+\s+\d+\s+(#\S+)', result['description'], re.MULTILINE))
        legend = ', '.join(f'{rank} {name}' for rank, name in names.items() if rank in ranks_on_page)
        if legend:
            # Names remain in the same embed; bounded fields cover large pages.
            pieces, current = [], ''
            for rank, name in names.items():
                if rank not in ranks_on_page:
                    continue
                item = f'{rank} {name}'
                if current and len(current) + len(item) + 2 > 900:
                    pieces.append(current)
                    current = ''
                current += (', ' if current else '') + item
            if current:
                pieces.append(current)
            result['fields'] = [{'name': 'Trader names', 'value': piece, 'inline': False} for piece in pieces]
    return results


def signal_tables(item):
    """Compact delivery layout; the raw scanner report stays unchanged for ranking."""
    if item.get('title') != 'Trader signals':
        return [item]
    before, marker, rest = item.get('description', '').partition('```text\n')
    table, end, after = rest.partition('```')
    lines = table.splitlines()
    if not marker or not end or not lines or 'ENTRY' not in lines[0]:
        return [item]
    pattern = re.compile(r'^(\S+)\s+(\d+)\s+(#\S+)\s+(.+?)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+([OP?])$')
    records = []
    for line in lines[1:]:
        if not line.strip() or set(line.strip()) <= {'─', '-'}:
            continue
        match = pattern.fullmatch(line)
        if match:
            records.append((match.groups(), []))
        elif line.startswith('  ') and records:
            records[-1][1].append(line.strip())
        else:
            return [item]  # Unknown legacy format: never silently discard data.
    if not records:
        return [item]
    labels = ['SYMBOL', 'N', 'TRDR', 'SIDE', 'WIN%', 'GAIN%', 'STATUS']
    rows = [[r[0], r[1], r[2], r[3].split()[0], r[4], r[5],
             {'O': 'OPEN', 'P': 'PENDING'}.get(r[9], '?')] for r, _ in records]
    widths = [max(len(label), *(len(row[i]) for row in rows)) for i, label in enumerate(labels)]
    def render(row):
        return ' '.join(value.ljust(width) for value, width in zip(row, widths)).rstrip()
    def compact_price(value):
        return value.rstrip('0').rstrip('.') if re.fullmatch(r'-?\d+\.\d+', value) else value
    def wrap(line):
        return textwrap.fill(line, width=54, initial_indent='  ', subsequent_indent='  ',
                             break_long_words=False, break_on_hyphens=False)
    blocks = []
    for row, (record, details) in zip(rows, records):
        entry, sl, tp = map(compact_price, record[6:9])
        block = [render(row), wrap(f'Entry {entry} | SL {sl} | TP {tp}')]
        if ' ' in record[3]:
            block.append(wrap('Type ' + record[3]))
        block.extend(wrap(detail) for detail in details)
        blocks.append('\n'.join(block))
    header = render(labels)
    pages = table_cards('Trader signals', [header, '─' * len(header)], blocks, color=item.get('color', GREEN))
    results = []
    for page in pages:
        copy = dict(item)
        copy['description'] = page['description'].lstrip('\n')
        results.append(copy)
    return results


def embed_batches(embeds):
    embeds = [rendered for item in embeds for rendered in signal_tables(item)]
    batches, batch, size = [], [], 0
    for item in embeds:
        length = len(item.get('title', '')) + len(item.get('description', '')) + len(item.get('footer', {}).get('text', '')) + sum(len(f['name']) + len(f['value']) for f in item.get('fields', []))
        if batch and (size + length > 5800 or len(batch) == 10):
            batches.append(batch)
            batch, size = [], 0
        batch.append(item)
        size += length
    if batch:
        batches.append(batch)
    return batches


def closed_trade_cards(closed):
    if not closed:
        return []
    rows = []
    for key, trade in closed.items():
        symbol = clean(trade.get('symbol') or trade.get('Symbol', 'N/A'), 10)
        side = clean(trade.get('direction') or trade.get('Direction', 'N/A'), 5)
        rank = clean(trade.get('rank', '?'), 5)
        entry = clean(trade.get('entry') or trade.get('Open price', 'N/A'), 18)
        close = clean(trade.get('Close price', 'N/A'), 18)
        rows.append(f"{symbol:<10} {side:<5} #{rank:<5} CLOSED\n"
                    f"Entry {entry} | Close {close}\n"
                    f"Order {clean(trade.get('order') or key.rsplit('_', 1)[-1], 30)} · "
                    f"{clean(trade.get('trader') or key.rsplit('_', 1)[0], 35)}")
    return table_cards('Closed trades', ['SYMBOL     SIDE  TRADER STATUS'], rows,
                       'Previously reported trades; closure confirmed in master history.', RED)


def tracker_closure_card(trade):
    result = card('YOUR TRADE · MASTER CLOSURE ALERT',
                  f"**{clean(trade['symbol'])} · {clean(trade['direction'])}**\n"
                  'Your matched master position is absent from two consecutive feed checks.\n'
                  '**Review this position in MT5. Your own trade has not been closed by this tracker.**', RED,
                  'Rebel Funding • Your MT5 tracker')
    result['fields'] = [
        {'name': 'Your entry', 'value': price(trade['entry'], trade['symbol']), 'inline': True},
        {'name': 'Matched master', 'value': clean(trade.get('matched_master')), 'inline': True},
    ]
    return result

def signal_cards(symbol, direction, status, items):
    pending = status != 'OPEN'
    unique = {}
    for trader, trade in items:
        unique.setdefault(trader['name'], (trader, trade))
    title = f"{clean(symbol, 25)} · {clean(direction, 20)}"
    description = '**Status: PENDING — waiting to execute**' if pending else '**Status: OPEN on the master account**'
    order_label = 'order' if len(items) == 1 else 'orders'
    master_label = 'master' if len(unique) == 1 else 'masters'
    description += f'\n{len(items)} {order_label} from {len(unique)} {master_label} in this report.'
    description += '\n**Live market price:** check MT5 before entering.'
    
    results = []
    for start in range(0, len(items), 15):
        result = card(title, description, AMBER if pending else GREEN,
                      'Rebel Funding • Scan detected')
        
        lines = ['Rank  Master           Entry       SL          TP          Win%', 
                 '─────────────────────────────────────────────────────────────────']
        
        for trader, trade in items[start:start + 15]:
            entry = report_price(trade.get('Open price'))
            sl = report_price(trade.get('Stop loss'), protective=True)
            tp = report_price(trade.get('Take profit'), protective=True)
            if sl == 'Not reported': sl = 'N/A'
            if sl == 'Not set': sl = 'None'
            if tp == 'Not reported': tp = 'N/A'
            if tp == 'Not set': tp = 'None'
            
            rank = str(trader.get('rank', '?'))[:4]
            name = str(trader.get('name', '?'))[:15]
            win_rate = str(trader.get('win_rate', '?')).replace(' ', '')[:6]
            
            lines.append(f"#{rank:<4} {name:<16} {entry:<11} {sl:<11} {tp:<11} {win_rate}")
            
        table = '\n'.join(lines)
        result['description'] += f"\n```text\n{table}\n```"
        results.append(result)
        
    return results

def report_price(value, protective=False):
    if value is None or str(value).strip().lower() in ('', '-', 'n/a', 'none', 'nan'):
        return 'Not reported'
    try:
        if protective and float(str(value).replace(',', '')) == 0:
            return 'Not set'
    except (TypeError, ValueError):
        pass
    return clean(value, 30)

def master_close_card(name, saved, closed, order):
    confirmed = bool(closed)
    title = 'MASTER POSITION CLOSED' if confirmed else 'MASTER POSITION UPDATE · UNCONFIRMED'
    description = f"**{clean(saved.get('symbol', '?'))} · {clean(saved.get('direction', '?'))}**\n"
    description += 'Closure found in the master’s trade history.' if confirmed else 'Position disappeared from the master feed. Closure and outcome could not be confirmed.'
    description += '\nThis is master activity. Your tracker sends a separate alert when it affects a matched trade.'
    result = card(title, description, RED if confirmed else AMBER)
    result['fields'] = [
        {'name': 'Master', 'value': clean(name), 'inline': True},
        {'name': 'Order', 'value': clean(order, 40), 'inline': True},
    ]
    if confirmed:
        result['fields'].extend([
            {'name': 'Master result', 'value': clean(closed.get('Status', 'Not available'), 60), 'inline': True},
            {'name': 'Master close price', 'value': clean(closed.get('Close price', 'Not available'), 40), 'inline': True},
            {'name': 'Master P/L', 'value': clean(closed.get('P/L', 'Not available'), 40), 'inline': True},
        ])
    return result

def activity_cards(text):
    text = str(text)
    paper = '[PAPER' in text or 'PAPER' in text.upper() or 'paper' in text
    if paper:
        title, footer, color = 'SIMULATED ACCOUNT UPDATE', 'Rebel Funding • Paper simulation only • Not your MT5 balance', GREY
    elif 'ERROR' in text:
        title, footer, color = 'MT4 EXECUTION ERROR', 'Rebel Funding • MT4 bridge', RED
    elif 'AUTO-' in text:
        title, footer, color = 'MT4 EXECUTION UPDATE', 'Rebel Funding • MT4 bridge', BLUE
    else:
        title, footer, color = 'SCANNER UPDATE', 'Rebel Funding • Scanner', BLUE
    text = re.sub(r'<@!?\d+>', '', text).replace('```', '').strip()
    text = re.sub(r'[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]', '', text).strip()
    return [card(title, f'```text\n{text[start:start + 2800]}\n```', color, footer) for start in range(0, len(text), 2800)]

def scan_status_card(ledger):
    result = card('SCAN COMPLETE · PAPER ACCOUNTS',
                  'No new master positions detected in this scan.\nBalances below belong to the paper simulation.', GREY,
                  'Rebel Funding • Simulated results only • Not your MT5 balance')
    result['fields'] = []
    for name, tier in ledger.get('tiers', {}).items():
        status = 'Failed' if tier.get('failed') else 'Passed' if tier.get('passed') else 'In progress'
        result['fields'].append({'name': clean(name, 70), 'value':
            f"```text\nBalance   {tier.get('balance', 0):,.2f}\nTotal P/L {tier.get('total_pl', 0):+,.2f}\nValid days {len(tier.get('valid_days', []))}\n```{status}", 'inline': True})
    log = ledger.get('trade_log', [])
    if log:
        wins = sum(float(t.get('pl', 0)) > 0 for t in log)
        total = sum(float(t.get('pl', 0)) for t in log)
        result['fields'].append({'name': 'PAPER TRACK RECORD', 'value':
            f"```text\nClosed trades  {len(log)}\nWin rate       {wins / len(log):.1%}\nRealised P/L   {total:+,.2f}\n```", 'inline': False})
    return result

def payload(embeds, content=None, user_id=None):
    result = {'embeds': embeds, 'allowed_mentions': {'parse': []}}
    if content:
        result['content'] = content
    if user_id is not None:
        result['allowed_mentions']['users'] = [str(user_id)]
    return result
