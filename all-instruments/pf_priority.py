"""Freeze same-scan closed profit factor and reported-stop estimates for Discord."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_DOWN
import math
import trader_rank

import rebel_stop_risk as risk
import trader_reliability as reliability

LOT = Decimal('.01')
LIMIT = Decimal('10.00')
FEE = Decimal('.10')


def snapshot():
    """FundingPips SIM1 volume and contract specs. Quote-currency USD equivalents
    from the 15 December 2026 20:30 platform candle, for cross estimates only.
    No customer credentials, terminal access or account state required.
    """
    rates = dict(USD=1, GBP=1.28566, EUR=1.07764, AUD=.64426, NZD=.53675,
                 JPY=1/161.726, CHF=1/.8669, CAD=1/1.44103)
    symbols = ('EURUSD GBPUSD USDJPY USDCHF USDCAD AUDUSD NZDUSD AUDCAD AUDCHF AUDJPY '
               'AUDNZD CADCHF CADJPY CHFJPY EURAUD EURCAD EURCHF EURGBP EURJPY EURNZD '
               'GBPAUD GBPCAD GBPCHF GBPJPY GBPNZD NZDCAD NZDCHF NZDJPY XAUUSD XAGUSD')
    contracts = {}
    for symbol in symbols.split():
        size = {'XAUUSD':100, 'XAGUSD':5000}.get(symbol,100000)
        contracts[symbol+'.x'] = dict(point_usd=size*rates[symbol[-3:]], min_lot=.01, step=.01)
    return dict(balance=5000,contracts=contracts,asof=1797366600,model='FundingPips')


def performance(result, source, data=None):
    """Use each closed ticket once. An unpriced loss must not inflate the ratio."""
    closed = {}
    history = defaultdict(Counter)
    cap = budget(data or {})
    try:
        source_date = datetime.strptime(source, '%H:%M %d.%m.%Y').date()
        month = source_date.strftime('%Y-%m')
        for trade in result['closed']:
            if str(trade.get('Status')).upper() in ('CANCELLED', 'CANCELED', 'EXPIRED'):
                continue
            day = trader_rank.utc_day(trade['Closed at'])
            if day[:7] != month or day > source_date.isoformat():
                continue
            order = trade['Order number']
            value = float(str(trade['P/L']).replace(',', '').replace('$', ''))
            item = (trade['Symbol'], day, value)
            if not order or not math.isfinite(value) or closed.get(order, item) != item:
                return {}
            if order not in closed and cap:
                symbol = trade['Symbol'].upper().replace('/', '').strip()
                position = dict(symbol=symbol, entry=trade.get('Open price'),
                                stop_loss=trade.get('Stop loss'), direction=trade.get('Direction'))
                state, _ = stop(position, data, cap)
                history[symbol][state] += 1
            closed[order] = item
        floating = float(result['trader']['upl'])
        if not math.isfinite(floating):
            return {}
        rating = reliability.rating(closed, floating, all_symbols=True)
        return dict(history=dict(history), **trader_rank.metrics(closed, source_date),
                    win_rate=rating['win_rate'] if closed else None,
                    **{k: rating[k] for k in ('pf', 'adjusted', 'closes', 'days', 'qualifies')})
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        return {}


def _price(value):
    try:
        n = Decimal(str(value).replace(',', ''))
        if n.is_finite() and 0 < n < Decimal('1e15'):
            return n
    except InvalidOperation:
        pass
    return None


def stop(position, data, cap, fee=FEE):
    """Original entry to reported SL at 0.01 lot plus the modeled round-trip fee."""
    entry = _price(position.get('entry'))
    sl = _price(position.get('stop_loss'))
    if not sl:
        return 'NONE', None
    side = str(position.get('direction', '')).upper().split()
    if not entry or not side or side[0] not in ('BUY', 'SELL'):
        return '?', None
    distance = entry-sl if side[0]=='BUY' else sl-entry
    if distance <= 0:
        return 'BE+', None
    symbol = position['symbol'].upper().replace('/', '').strip()
    broker, _ = risk.market(symbol)
    spec = data.get('contracts', {}).get(broker+'.x') or {}
    point, minimum, step = [_price(spec.get(k)) for k in ('point_usd','min_lot','step')]
    if not (cap and point and minimum and step) or minimum > LOT or (LOT-minimum) % step:
        return '?', None
    if data.get('model')=='FundingPips' and symbol.startswith('USD'):
        point = Decimal(100000)/sl
    cost = (distance * LOT * point + fee).quantize(LOT, rounding=ROUND_CEILING)
    return ('OK' if cost <= cap else 'WIDE'), float(cost)


def budget(data):
    balance = _price(data.get('balance'))
    return min(LIMIT, balance * Decimal('.0025')).quantize(
        Decimal('.01'), rounding=ROUND_DOWN) if balance else None


def history_ok(perf, symbol):
    counts = perf.get('history', {}).get(symbol, {})
    n = sum(counts.values())
    return n >= 5 and 5 * counts.get('OK', 0) >= 4 * n


def snapshot_date(data):
    try:
        return datetime.fromtimestamp(float(data['asof']), timezone.utc).strftime('%d %b %Y')
    except (TypeError, KeyError, ValueError, OSError, OverflowError):
        return 'date unknown'


def annotate(report, data):
    """A star belongs to a trader and symbol, never to every trade by that trader."""
    cap = budget(data)
    report['pf_view'] = {'budget': float(cap) if cap else None, 'research': True,
                         'asof': snapshot_date(data)}
    groups = defaultdict(list)
    for key, pos in report['masters'].items():
        name = key.rsplit('_',1)[0]
        if name not in report['checked_traders'] or pos.get('status') not in ('OPEN','PENDING'):
            continue
        pos['sl_state'], pos['sl_usd'] = stop(pos, data, cap)
        pos['priority'] = False
        if pos['status']=='OPEN':
            groups[name, pos['symbol'].upper().replace('/', '').strip()].append(pos)
    for (name, symbol), positions in groups.items():
        perf = report['traders'][name]['performance']
        if (len(positions)==1 and positions[0]['sl_state']=='OK' and perf.get('qualifies')
                and reliability.allowed(symbol) and history_ok(perf, symbol)):
            positions[0]['priority'] = True


def sort_key(info, priority=False):
    stats = info.get('performance', {})
    pf = stats.get('adjusted')
    return (stats.get('place') or 999, not priority, pf is None, -(pf or 0), -stats.get('closes',0), info.get('name',''))


def ratio(info, field='adjusted'):
    pf = info.get('performance',{}).get(field)
    return '-' if pf is None else f'{pf:.2f}' if pf < 1000 else f'{pf:.2g}'


def current(report):
    """Do not promote a delayed report to a manual ticket suggestion."""
    try:
        now = datetime.now(timezone.utc)
        return (0 <= (now-datetime.fromisoformat(report['completed_at'])).total_seconds() <= 600
                and 0 <= now.timestamp()-report['source_first_seen'] <= 1800
                and datetime.strptime(report['source_updated_at'],'%H:%M %d.%m.%Y').strftime('%Y-%m')
                == now.strftime('%Y-%m'))
    except (KeyError, TypeError, ValueError):
        return False
