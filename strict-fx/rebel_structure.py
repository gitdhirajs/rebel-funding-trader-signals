"""Point-in-time context for alerts and offline replay. No broker or order functions."""
from collections import defaultdict
from statistics import mean

import rebel_chart

NAMES = {
    'm15':'15m zone', 'recent':'Recent turn', 'repeat':'Repeated turn',
    'h1':'1h zone', 'h4':'4h zone', 'daily':'Daily zone', 'prior':'Prior day',
    'base':'Supply/demand', 'retest':'Break + retest', 'sweep':'Sweep',
    'agree':'2+ traders', 'leader':'Top 3', 'bernd':'Bernd'
}
INTERVALS = (3600,14400,86400)


def aggregate(bars, seconds):
    """Combine completed 15m bars on UTC boundaries. Skip partial boundary buckets."""
    groups = defaultdict(list)
    for b in bars:
        groups[b[0]//seconds*seconds].append(b)
    out = []
    for t, group in groups.items():
        if t < bars[0][0] or t+seconds > bars[-1][0]+900:
            continue
        if len(group) < {3600:4,14400:12,86400:48}[seconds]:
            continue
        out.append([t, group[0][1], max(r[2] for r in group), min(r[3] for r in group), group[-1][4]])
    return out


def atr(bars):
    return mean(max(b[2], a[4])-min(b[3], a[4]) for a,b in zip(bars[-15:-1],bars[-14:]))


def structure(frames):
    """Nearest surviving support and resistance from confirmed turns only."""
    detail = {}
    for tf, bars in frames.items():
        if len(bars) < 15:
            continue
        window = bars[-96:]
        width = atr(window)
        if width <= 0:
            continue
        lo, hi = rebel_chart.levels(window)
        detail[tf] = dict(support=lo, resistance=hi, atr=width)
    return detail


def supply_demand(bars, sign, width):
    """Compact base followed by a decisive departure. This is independent of Bernd's score."""
    for i in range(len(bars)-1, max(3,len(bars)-48)-1, -1):
        _, op, high, low, cl = bars[i]
        if sign*(cl-op) < max(0.7*(high-low), 0.8*width):
            continue
        base = []
        for b in reversed(bars[i-3:i]):
            if abs(b[4]-b[1]) > 0.5*(b[2]-b[3]) or b[2]-b[3] > width:
                break
            base.append(b)
        if not base:
            continue
        bottom, top = min(b[3] for b in base), max(b[2] for b in base)
        edge, far = (top,bottom) if sign == 1 else (bottom,top)
        if top-bottom > 1.5*width or sign*(cl-edge) < 0.45*width:
            continue
        if any(sign*(r[4]-far)<0 for r in bars[i+1:]):
            continue
        if sign*(bars[-1][4]-edge) <= 0.5*width:
            return [bottom, top]
    return None


def price_action(bars, sign, width):
    """Use the 20-bar range known before each possible break or sweep."""
    swept = retested = False
    for i in range(len(bars)-12, len(bars)):
        prev = bars[i-20:i]
        upper, lower = max(b[2] for b in prev), min(b[3] for b in prev)
        edge, other, wick = (upper,lower,3) if sign == 1 else (lower,upper,2)
        cl = bars[i][4]
        if i >= len(bars)-4 and sign*(bars[i][wick]-other) < -0.05*width and sign*(cl-other)>0:
            swept |= sign*(bars[-1][4]-other) > 0
        if sign*(cl-edge) <= 0.1*width or i == len(bars)-1:
            continue
        later = bars[i+1:]
        if min(sign*(b[4]-edge) for b in later) < 0:
            continue
        retested |= any(abs(b[wick]-edge) <= 0.2*width and sign*(b[4]-edge) > 0
                        for b in later[-4:])
    return swept, retested


def evaluate(frames, detail, side):
    """Evaluate a direction using only available candle closes. No implied entry or target."""
    bars = frames['m15'][-96:]
    sign = 1 if side == 'BUY' else -1
    current = bars[-1][4]
    key = 'support' if sign == 1 else 'resistance'
    flags = set()
    for tf, info in detail.items():
        zone = info[key]
        if not zone:
            continue
        distance = max(0, zone['low']-current, current-zone['high'])
        if distance <= info['atr']*0.5:
            flags.add(tf)
            if tf == 'm15':
                if zone['touches'] >= 2:
                    flags.add('repeat')
                if len(bars)-1-zone['last'] <= 32:
                    flags.add('recent')
    width = detail['m15']['atr']
    prev = frames['daily'][-1] if frames['daily'] else None
    if prev and abs(current-prev[3 if sign == 1 else 2]) <= 0.75*width:
        flags.add('prior')
    swept, retested = price_action(bars, sign, width)
    if swept:
        flags.add('sweep')
    if retested:
        flags.add('retest')
    base = supply_demand(bars, sign, width)
    if base:
        flags.add('base')
    return flags, base


def timeframes(bars):
    return {'m15':bars[-96:], **{tf:aggregate(bars, sec)[-96:]
                                 for tf,sec in zip(('h1','h4','daily'),INTERVALS)}}


def market_snapshot(bars):
    frames = timeframes(bars)
    detail = structure(frames)
    if 'm15' not in detail:
        return None
    previous = frames['daily'][-1] if frames['daily'] else None
    result = dict(levels=detail, prior=[previous[3],previous[2]] if previous else None)
    for side in ('BUY','SELL'):
        flags, base = evaluate(frames,detail,side)
        result[side] = dict(flags=sorted(flags), base=base)
    return result


def direction_context(report, new_keys, snapshot, setup):
    """Compare the displayed chart with distinct, one-sided new activity only."""
    data = snapshot.get('structure')
    if not data:
        return []
    symbol = snapshot['symbol']
    fresh = {'BUY': set(), 'SELL': set()}
    for key in new_keys:
        order = report['masters'].get(key, {})
        trader = key.rsplit('_', 1)[0]
        if trader not in report['checked_traders'] or order.get('status') != 'OPEN':
            continue
        if str(order.get('symbol','')).upper().replace('/','').strip() != symbol:
            continue
        direction = order.get('direction','').upper().split()
        if direction and direction[0] in fresh:
            fresh[direction[0]].add(int(report['traders'][trader]['rank']))
    both = fresh['BUY'] & fresh['SELL']
    if report.get('ranking'):
        # An older opposite leg also disqualifies a newly seen directional vote.
        for key, order in report['masters'].items():
            name = key.rsplit('_',1)[0]
            if (name not in report['checked_traders'] or order.get('status')!='OPEN'
                    or order.get('symbol','').upper().replace('/','').strip()!=symbol):
                continue
            side = (order.get('direction','').upper().split() or [''])[0]
            rank = int(report['traders'][name]['rank'])
            if any(rank in ranks for other,ranks in fresh.items() if other!=side):
                both.add(rank)
    result = []
    for side in fresh:
        if not fresh[side]:
            continue
        ranks = fresh[side] - both
        flags = set(data[side]['flags'])
        if len(ranks) >= 2:
            flags.add('agree')
        if 'pf_view' not in report and any(r <= 3 for r in ranks):
            flags.add('leader')
        if setup and setup.get('direction') == ('long' if side == 'BUY' else 'short'):
            flags.add('bernd')
        result.append(dict(side=side, flags=flags, ranks=sorted(ranks), both=sorted(both)))
    return result


def context_text(report, new_keys, chart, setup):
    """Research labels only. No filter met the transfer and holdout requirements."""
    directions = direction_context(report, new_keys, chart, setup)
    if not directions:
        return ''
    symbol = chart['symbol']
    decimals = 2 if symbol == 'XAUUSD' else 3 if symbol.endswith('JPY') or symbol == 'XAGUSD' else 5
    lines = [f"**{symbol} · New opens vs {chart['ticker']} · Research only**"]
    for info in directions:
        side, flags = info['side'], info['flags']
        base = chart['structure'][side]['base']
        tags = [NAMES[f] for f in NAMES if f in flags and f not in ('base','agree','leader')]
        if base:
            kind = 'Demand' if side == 'BUY' else 'Supply'
            tags.append(f'{kind} {base[0]:.{decimals}f}–{base[1]:.{decimals}f}')
        if 'leader' in flags:
            tags.append('Top 3')
        if 'agree' in flags:
            tags.append('Agreement')
        if symbol == 'XAUUSD':
            tags.append('Zone + sweep ' + ('present' if {'m15','sweep'} <= flags else 'absent'))
        ranks = ' '.join(f'#{n}' for n in info['ranks']) or 'no one-sided trader'
        lines.append(f"**{side}** {ranks} · " + (' · '.join(tags) or 'No matching conditions'))
    if directions[0]['both']:
        lines.append('Both sides excluded from votes · ' + ' '.join(f'#{n}' for n in directions[0]['both']))
    if setup and setup.get('zone'):
        z = setup['zone']
        limits = sorted([float(z['proximal']),float(z['distal'])])
        lines.append(f"Bernd {z.get('timeframe','')} {z.get('type','zone')} {limits[0]:.{decimals}f}–{limits[1]:.{decimals}f}")
    if symbol == 'XAGUSD':
        lines.append('Silver · no filter passed the sample minimum.')
    elif 'pf_view' not in report and symbol.endswith(tuple('USD AUD EUR CHF GBP NZD JPY CAD'.split())) and not symbol.startswith('XA'):
        lines.append('FX · top-three activity alone lost money in training.')
    return '\n'.join(lines)
