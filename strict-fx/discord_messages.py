"""Shared Discord cards. Formatting only; no trading or network side effects."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from unicodedata import east_asian_width
import re
import textwrap
import pf_priority as pf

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


def _group_level(orders, field):
    """Keep all significant digits and never imply that different levels are shared."""
    levels = set()
    for order in orders:
        raw = str(order.get(field, '')).replace(',', '').strip()
        if not re.fullmatch(r'-?(?:\d+(?:\.\d*)?|\.\d+)', raw):
            levels.add('N/A')
            continue
        number = Decimal(raw)
        levels.add('-' if field in ('stop_loss', 'take_profit') and number == 0 else number)

    def compact(value):
        text = format(value, 'f') if isinstance(value, Decimal) else value
        return text.rstrip('0').rstrip('.') if '.' in text else text

    if len(levels) == 1:
        return compact(next(iter(levels)))
    return 'MIX'


def _latest(orders, field, scanned):
    """Return elapsed seconds and the latest ticket's entry, independent of detection."""
    latest, entries = None, []
    for order in orders:
        value = str(order.get(field) or '')
        if not re.match(r'^\d{4}-\d\d-\d\d[T ]\d\d:\d\d', value):
            return None, 'N/A'
        try:
            event = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return None, 'N/A'
        if event.tzinfo is None:
            event = event.replace(tzinfo=timezone.utc)
        if latest is None or event > latest:
            latest, entries = event, [order]
        elif event == latest:
            entries.append(order)
    if latest is None or latest > scanned:
        return None, 'N/A'
    return (scanned - latest).total_seconds(), _group_level(entries, 'entry')


def _age(seconds):
    if seconds is None:
        return 'N/A'
    minutes = int(seconds // 60)
    if seconds <= 3600:
        return f'{minutes}m' if minutes else '<1m'
    if minutes < 1440:
        return f'{minutes // 60}h'
    return f'{minutes // 1440}d'


def _width(text):
    return sum(2 if east_asian_width(c) in ('W', 'F') else 1 for c in text)


def _ranked_cards(title, labels, traders, legend, scanned, color=BLUE):
    """Keep each trader together and label continuation pages if a trader fills a page."""
    full_rows = [row for rows in traders for row in rows if len(row) == len(labels)]
    widths = [max(map(_width, col)) for col in zip(labels, *full_rows)]
    widths[0] = max(3, widths[0])
    # Keep paired levels together if unusually long symbols or prices would wrap TP.
    wrap_levels = labels[-2:] == ['SL', 'TP'] and sum(widths) + len(labels) - 1 > 54
    if wrap_levels:
        widths = widths[:-2]

    def render(row):
        parts = []
        for i, (value, width) in enumerate(zip(row, widths)):
            pad = ' ' * max(0, width - _width(value))
            parts.append(value + pad if i < 3 else pad + value)
        line = ' '.join(parts).rstrip()
        if wrap_levels and row is not labels and len(row) == len(labels):
            line += f'\n    SL {row[-2]}  TP {row[-1]}'
        return line

    header = render(labels)
    blocks = []
    for rows in traders:
        block = []
        size = 0
        for row in rows:
            line = render(row)
            if block and size + len(line) > 2600:
                blocks.append('\n'.join(block))
                block, size = [], 0
            if block:
                line = ' ' * widths[0] + line[widths[0]:]
            block.append(line)
            size += len(line) + 1
        blocks.append('\n'.join(block))
    pages = table_cards(title, [header, '─' * len(header)], blocks, color=color)
    stamp = scanned.astimezone(IST).strftime('%d %b %Y · %H:%M IST')
    for page in pages:
        page['description'] = page['description'].strip()
        if legend:
            page['description'] += '\n' + ' · '.join(legend)
        page['footer']['text'] = stamp + ' • Approx. ages (UTC assumed)'
    return pages


def _overview(by_symbol, leaders, symbols):
    """Count ranks, never tickets. Each rank belongs to exactly one column per symbol."""
    rows = []
    for symbol, sides in sorted(by_symbol.items(), key=lambda item: (-len(item[1]), item[0])):
        cells = [symbols[symbol]]
        for category in ({'BUY'}, {'SELL'}, {'BUY', 'SELL'}):
            cells.append(' '.join(f'#{rank}' for rank, held in sides.items() if held == category) or '-')
        rows.append(cells)
    labels = ['SYM', 'BUY ONLY', 'SELL ONLY', 'BOTH']
    widths = [max(map(len, col)) for col in zip(labels, *rows)]
    def render(row):
        return ' '.join(value.ljust(width) for value, width in zip(row, widths)).rstrip()
    if sum(widths) + 3 <= 54:
        lines = [render(labels), *(render(row) for row in rows)]
    else:
        lines = [f'{row[0]} {label} {value}' for row in rows
                 for label, value in zip(labels[1:], row[1:]) if value != '-']
    if not rows:
        lines = ['No confirmed open positions']
    parts = table_cards('Consensus · open positions', [], lines)
    parts[-1]['description'] += '\n**Top 3**\n' + '\n'.join(leaders)
    return parts


def new_order_keys(report):
    if "affordable" in report:
        return set(report["fx_keys"])
    # Ticket IDs in the scanner's event cards identify which groups triggered this scan.
    ranks = {str(info['rank']).lstrip('#'): name for name, info in report['traders'].items()
             if 'rank' in info}
    keys = set()
    for item in report.get('signals', []):
        for rank, ticket in re.findall(
                r'^\S+ +\d+ +#(\d+) +[^\n]+\n  Order (\S+) \| (?:NEWLY DETECTED|STATUS CHANGED)',
                item.get('description', ''), re.MULTILINE):
            if rank in ranks:
                keys.add(f'{ranks[rank]}_{ticket}')
    return keys


def _leaderboard(report):
    """Score rank and public ID are deliberately separate."""
    rows = []
    def number(v, spec='.2f'):
        return format(v, spec) if v is not None else '-'
    for name in report['checked_traders']:
        info = report['traders'][name]
        s = info.get('performance', {})
        place = s.get('place')
        label = str(place or '-') + ('~' if s.get('evidence',1)<1 else '')
        row = [label, '#'+str(info['rank']), clean(name,16), pf.ratio(info,'pf'), pf.ratio(info),
               number(s.get('win_rate'),'.1%'), number(s.get('sharpe')),
               number(s.get('closes'),'d'), number(s.get('score'),'.1f')]
        rows.append((place or 99, info['rank'], row))
    headers = ['R','#RF','TRADER','PF','aPF','WIN','SR','N','SCORE']
    table = [headers]+[row for _,_,row in sorted(rows)]
    widths = [max(map(_width, col)) for col in zip(*table)]
    body = '\n'.join(' '.join(v.ljust(w) if i==2 else v.rjust(w)
                      for i,(v,w) in enumerate(zip(row,widths))) for row in table)
    return card('Trader ranking · month to date', '```text\n'+body+'\n```\n'
        '40% aPF · 20% wins · 40% daily SR (closed P/L, full UTC days) · N closes\n'
        '~ reduced score for <10 closes, <5 completed active days or <2 losses · #RF public rank')


def _pf_tables(report, scanned, groups, symbols, uncertain, new_tickets, legend):
    """Order each consensus cell independently, and keep each trader together below."""
    traders = report['traders']
    total = report['selected_count']
    by_symbol, idle, rows = {}, {}, []
    active = 0
    def group_key(pair):
        (status, symbol, side), orders = pair
        return (status != 'OPEN', not any(p.get('priority') for p in orders.values()), symbol, side)

    for name in report['checked_traders']:
        info = traders[name]
        label = '#' + str(info['rank'])
        positions = groups.get(name)
        if not positions:
            state = 'UNCONFIRMED' if name in uncertain else 'NO OPEN'
            idle.setdefault(state, []).append((pf.sort_key(info), label))
            continue
        block, held = [], {}
        for ((status, symbol, side), orders) in sorted(positions.items(), key=group_key):
            priority = any(p.get('priority') for p in orders.values())
            if status == 'OPEN':
                held.setdefault(symbol, set()).add(side)
                by_symbol.setdefault(symbol, {})[name] = (held[symbol], priority)
            states = {p.get('sl_state','?') for p in orders.values()}
            flag = next(iter(states)) if len(states)==1 else 'MIX'
            if flag=='MIX' and 'WIDE' in states:
                flag='!MIX'
            if flag in ('OK', 'WIDE'):
                flag = ('!' if flag=='WIDE' else '') + f"${max(p['sl_usd'] for p in orders.values()):.2f}"
            if priority:
                flag = '*' + flag
            seconds, entry = _latest(orders.values(), 'opened_at', scanned)
            marker = ('🔵' if status=='PENDING' else '' if seconds is None else
                      '🟢' if seconds<=900 else '🟡' if seconds<=3600 else '⚪')
            count = len(new_tickets.intersection(orders))
            block.append([label, pf.ratio(info), symbols[symbol], side, str(len(orders)),
                          f'+{count}' if count else '-', marker+_age(seconds), entry, flag,
                          _group_level(orders.values(),'stop_loss'), _group_level(orders.values(),'take_profit')])
        active += bool(held)
        starred = any(row[8].startswith('*') for row in block)
        rows.append(((not held, pf.sort_key(info, starred)), block))

    overview, history = [], []
    def ordered(item):
        name, (_, priority) = item
        return pf.sort_key(traders[name], priority)
    def symbol_key(item):
        symbol, entries = item
        return min(map(ordered, entries.items())), symbol
    labels = ['SYM', 'BUY ONLY', 'SELL ONLY', 'BOTH']
    for symbol, entries in sorted(by_symbol.items(), key=symbol_key):
        cells = [[], [], []]
        for name, (sides, priority) in sorted(entries.items(), key=ordered):
            info = traders[name]
            idx = 0 if sides=={'BUY'} else 1 if sides=={'SELL'} else 2
            cells[idx].append(f"#{info['rank']}{'*' if priority else ''} {pf.ratio(info)}")
            if priority:
                counts = info['performance'].get('history',{}).get(symbol,{})
                if counts:
                    line = (f"#{info['rank']} {symbols[symbol]} · {counts.get('OK',0)} in · "
                            f"{counts.get('WIDE',0)} wide · {counts.get('NONE',0)} missing")
                    other = counts.get('BE+',0)+counts.get('?',0)
                    if other:
                        line += f" · {other} other"
                    history.append((pf.sort_key(info), line))
        for i in range(max(map(len,cells))):
            overview.append([symbols[symbol] if not i else ''] +
                            [c[i] if i<len(c) else '' if i else '-' for c in cells])
    widths = [max(map(_width, col)) for col in zip(labels,*overview)]
    def render(row):
        return '  '.join(c.ljust(w) for c,w in zip(row,widths)).rstrip()
    title = f'Top {total} traders · {active} with open positions'
    budget = report['pf_view']['budget']
    cap = f'${budget:.2f}' if budget else 'unavailable'
    intro = ('**Research only · open positions**\n' +
             (f'#RF · aPF in score order  |  SL ≤ {cap} at 0.01 lot\n' if report.get('ranking')
              else f'#Trader · adjusted PF ↓  |  SL ≤ {cap} at 0.01 lot\n'))
    summary = table_cards(title, [render(labels)] if overview else [],
                          [render(r) for r in overview] or ['No confirmed open positions'], intro)
    summary[0]['description'] += ('\naPF = gains / (closed losses + net floating loss) · - unavailable'
        '\n`*` 1 open on symbol · in budget · ≥80% of 5+ final stops in budget · aPF ≥1.20'
        '\n10+ closes · 3+ days · 2+ losses · BTC and XAG excluded from stars.')
    if not any(star for entries in by_symbol.values() for _, star in entries.values()):
        summary[0]['description'] += '\n**No open group meets all research filters.**'
    changed = []
    for name in report['checked_traders']:
        info = traders[name]
        stats = info.get('performance', {})
        raw, adj = stats.get('pf'), stats.get('adjusted')
        if name in groups and raw and adj is not None and adj < raw * .75:
            changed.append((raw-adj, f"#{info['rank']} {pf.ratio(info,'pf')} → {pf.ratio(info)}"))
    if changed:
        summary[0]['description'] += '\nClosed PF → aPF · ' + ' · '.join(
            text for _,text in sorted(changed,reverse=True)[:3])
    if history:
        summary[0]['description'] += '\n**Final SL on closed orders · leading setups**\n' + '\n'.join(
            line for _,line in sorted(history)[:3])
    ordered_blocks = [b for _,b in sorted(rows,key=lambda row:row[0])]
    for block in ordered_blocks:
        for r in block[1:]:
            r[1] = ''
    flags = (f"SL$ per ticket · highest estimate incl. $0.10 fee · FundingPips FX refs {report['pf_view'].get('asof','date unknown')}"
             '\n! over cap · NONE missing · BE+ at/beyond entry · ? unpriced · MIX varies'
             '\nFundingPips · no inbound copying · `!risk` for your plan · `!research` for observations.')
    pages = _ranked_cards(title, ['#','aPF','SYM','SIDE','N','SEEN','AGE','LAST','SL$','SL','TP'],
                          ordered_blocks, legend+[flags], scanned)
    if report.get('errors'):
        idle['NO DATA'] = [(int(e['rank']), '#'+str(e['rank'])) for e in report['errors']]
    if idle:
        tail = '\n'.join('**'+state+'** ' + ' '.join(k for _,k in sorted(items))
                         for state,items in idle.items())
        if len(pages[-1]['description'])+len(tail)<4000:
            pages[-1]['description'] += '\n'+tail
        else:
            pages.append(card('Other traders',tail))
    if len(summary)==1 and len(summary[0]['description'])+len(pages[0]['description'])<3950:
        pages[0]['description'] = summary[0]['description']+'\n'+pages[0]['description']
        return pages
    return summary + pages


def top10_cards(report, scanned):
    """Render current positions by leaderboard rank, independent of the new-signal vote."""
    if "affordable" in report:
        from rebel_affordable import cards
        return cards(report)
    checked = set(report['checked_traders'])
    ranks = {str(info['rank']).lstrip('#'): name for name, info in report['traders'].items()
             if name in checked}
    new_tickets = new_order_keys(report)
    groups = {}
    pending = {}
    uncertain = set()
    for key, position in report['masters'].items():
        name = key.rsplit('_', 1)[0]
        if name not in checked:
            continue
        status = position.get('status')
        if status not in ('OPEN', 'PENDING'):
            uncertain.add(name)
            continue
        symbol = clean(position.get('symbol'), 20).upper().replace('/', '').strip()
        direction = clean(position.get('direction'), 20).upper().split()
        side = direction[0] if direction else '?'
        # A filled limit can retain its original direction label in saved positions.
        if status == 'PENDING':
            kind = ' '.join(direction[1:])
            suffix = {'LIMIT': '/L', 'STOP': '/S', 'STOP LIMIT': '/SL'}.get(kind, '/P')
            pending[suffix] = kind.lower() if suffix != '/P' else 'order'
            side += suffix
        bucket = groups.setdefault(name, {}).setdefault((status, symbol, side), {})
        bucket[key] = position

    names = {symbol for positions in groups.values() for _, symbol, _ in positions}
    aliases = {'XAUUSD': 'XAU', 'XAGUSD': 'XAG', 'USTEC.V': 'USTEC'}
    symbols = {s: aliases[s] if s in aliases and aliases[s] not in names else s for s in names}
    if 'pf_view' in report:
        legend = ['🟢 ≤15m', '🟡 15–60m', '⚪ >60m']
        if pending:
            legend.append('🔵 pending ' + ', '.join(f'{k} {v}' for k,v in sorted(pending.items())))
        legend.append('N total · SEEN detected or activated this scan · AGE since latest order · LAST latest entry')
        pages = _pf_tables(report, scanned, groups, symbols, uncertain, new_tickets, legend)
        if report.get('ranking'):
            pages.insert(0, _leaderboard(report))
        return pages
    traders, leaders, by_symbol = [], [], {}
    active = 0
    for rank in range(1, 11):
        rows = []
        traders.append(rows)
        label = f'#{rank}'
        name = ranks.get(str(rank))
        positions = groups.get(name, {})
        if not positions:
            state = 'NO DATA' if name is None else 'UNCONFIRMED' if name in uncertain else 'NO OPEN'
            rows.append([label, state])
            if rank <= 3:
                leaders.append(f'**{label}** {state.capitalize()}')
            continue
        active += any(status == 'OPEN' for status, _, _ in positions)
        held, waiting = {}, set()
        for (status, symbol, side), orders in sorted(positions.items()):
            count = len(new_tickets.intersection(orders))
            seconds, entry = _latest(orders.values(), 'opened_at', scanned)
            if status == 'PENDING':
                waiting.add(symbols[symbol])
                marker = '🔵'
                if len(pending) == 1:
                    side = side.split('/')[0]
            else:
                held.setdefault(symbols[symbol], set()).add(side)
                by_symbol.setdefault(symbol, {}).setdefault(rank, set()).add(side)
                marker = ('' if seconds is None else '🟢' if seconds <= 900 else
                          '🟡' if seconds <= 3600 else '⚪')
            rows.append([label, symbols[symbol], side, str(len(orders)), f'+{count}' if count else '-',
                         marker + _age(seconds), entry, _group_level(orders.values(), 'stop_loss'),
                         _group_level(orders.values(), 'take_profit')])
        if rank <= 3:
            actions = [f"{sym} {next(iter(sides)).lower() if len(sides) == 1 else 'both'}"
                       for sym, sides in held.items()]
            actions.extend(f'{sym} pending' for sym in sorted(waiting))
            if len(actions) > 4:
                actions = actions[:3] + [f'+{len(actions)-3} more']
            leaders.append(f'**{label}** ' + ' · '.join(actions))

    labels = ['#', 'SYM', 'SIDE', 'N', 'NEW', 'AGE', 'LAST', 'SL', 'TP']
    legend = ['🟢 ≤15m', '🟡 15–60m', '⚪ >60m']
    if len(pending) == 1:
        legend.append('🔵 pending ' + next(iter(pending.values())))
    elif pending:
        legend.append('🔵 pending ' + ', '.join(f'{k} {v}' for k, v in sorted(pending.items())))
    legend[-1] += '\nN = total · NEW = detected or activated this scan · LAST = latest entry'
    title = f'Top 10 traders · {active} with open positions'
    pages = _ranked_cards(title, labels, traders, legend, scanned)
    overview = _overview(by_symbol, leaders, symbols)
    intro = f"**{overview[0]['title']}**{overview[0]['description']}\n"
    if len(overview) == 1 and len(intro) + len(pages[0]['description']) <= 4000:
        pages[0]['description'] = intro + pages[0]['description']
        return pages
    return overview + pages


def bernd_card(setup):
    return card(f"Bernd · {clean(setup['ticker'], 20)} · Paper setup",
                f"Separate strategy snapshot from {setup['asof']}. Prices are as of that scan.",
                GREY, 'Azalyst • Bernd')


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


def closed_trade_cards(closed, scanned):
    if not closed:
        return []
    groups = {}
    for key, trade in closed.items():
        name = trade.get('trader') or key.rsplit('_', 1)[0]
        rank = clean(trade.get('rank', '?'), 5).lstrip('#')
        symbol = clean(trade.get('symbol') or trade.get('Symbol', 'N/A'), 20).upper().replace('/', '').strip()
        side = clean(trade.get('Direction') or trade.get('direction') or '?', 20).upper().strip()
        trader = groups.setdefault((rank, name), {})
        trader.setdefault((symbol, side), []).append(trade)

    def rank_order(pair):
        rank, name = pair
        return (int(rank) if rank.isdecimal() else 99999, name)

    traders = []
    for rank, name in sorted(groups, key=rank_order):
        rows = []
        for (symbol, side), trades in sorted(groups[rank, name].items()):
            age = _age(_latest(trades, 'Closed at', scanned)[0])
            rows.append(['#' + rank, symbol, side, str(len(trades)),
                         age + ' ago' if age != 'N/A' else age])
        traders.append(rows)
    return _ranked_cards('Closed trades', ['#', 'SYMBOL', 'SIDE', 'COUNT', 'LAST CLOSED'],
                         traders, [], scanned, RED)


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


def preview_top10_cards(report, *, seen_by_event, review_at, archive, refresh=False):
    """Offline renderer only. Explicit per-ticket first detections, never last poll time.

    Accept a frozen, already-filtered report. Do not rebuild eligibility, request
    quotes, change the report, send anything, or turn blocked tickets into alerts.
    """
    import rebel_affordable as limits
    from riskmetrics_preview import context, instant

    if 'affordable' not in report:
        return []
    scanned, review = instant(report.get("completed_at")), instant(review_at)
    notes, filtered = [], []
    for key in report.get("fx_keys", []):
        pos = report["masters"][key]
        symbol = limits.fx(pos.get("symbol"))
        name = key.rsplit("_",1)[0]
        rank = report["traders"][name]["performance"].get("shortlist")
        status = pos.get("status")
        seen = instant(seen_by_event.get((key,status)))
        opened = instant(pos.get("opened_at"))
        cost = pos.get("sl_usd")
        if not (symbol in limits.FX and rank and status in ("OPEN","PENDING")
                and pos.get("sl_state")=="OK" and isinstance(cost,(float,int))
                and 0<cost<=float(limits.MAX_LOSS)):
            continue
        try:
            stop, entry = float(pos["stop_loss"]),float(pos["entry"])
            side = {"BUY":1, "SELL":-1}[pos["direction"].upper().split()[0]]
            if not (0 < stop < 1e8 and 0 < entry < 1e8 and (entry-stop)*side > 0):
                continue
        except (KeyError,ValueError,TypeError,IndexError):
            continue
        if not (seen and scanned and seen<=scanned):
            seen = None
        lines = context(pos,seen,review,archive,refresh=refresh)
        entered = instant(pos.get("entry_at")) if status=="OPEN" else None
        if not (opened and seen and review and scanned and opened<=seen<=scanned<=review
                and (entered is None or (entered<=seen and (review-entered).total_seconds()<=900))
                and (review-opened).total_seconds()<=900
                and (review-scanned).total_seconds()+report.get('scan_seconds',0)<600):
            lines.insert(0,"SKIP · old or unverified timing. Historical context only.")
        else:
            filtered.append(key)
        lines.append("Experimental M15 · prior 500 σ · 20/80 split · no entry signal or trade odds.")
        notes.append({"title":f"RiskMetrics · {symbol} · #{rank} trader {clean(pos['direction'],16)}",
                         "description":"\n".join(lines), "color":GREY,
                         "footer":{"text":"Offline research only · original eligibility unchanged"}})
    if not filtered:
        return notes
    original = top10_cards(dict(report,fx_keys=filtered), scanned)
    for item in original:
        item["footer"] = {"text": "Offline preview · original research snapshot only"}
    return original + notes
