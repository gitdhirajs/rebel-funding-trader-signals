"""A conservative, testable interpretation of Rudra Jaisara's April chart examples."""
from collections import defaultdict
from datetime import datetime
import rebel_structure as rs

VIDEO = 'https://www.youtube.com/watch?v=EoDgP3mnc8w'


def quarters(bars):
    """Only three consecutive 5m bars may form a 15m bar."""
    result = []
    for a,b,c in zip(bars,bars[1:],bars[2:]):
        if a[0] % 900 == 0 and c[0] == a[0]+600 and b[0] == a[0]+300:
            result.append([a[0], a[1], max(a[2],b[2],c[2]), min(a[3],b[3],c[3]), c[4]])
    return result


def trend(bars):
    """Last two confirmed pivot highs/lows. A later close through the last swing overrides."""
    if len(bars)<9:
        return '?'
    swings = []
    for field,sign in [(2,1),(3,-1)]:
        prices = [b[field]*sign for b in bars]
        turns = [p*sign for i,p in enumerate(prices) if 2<=i<len(prices)-2
                 and p>max(prices[i-2:i]) and p>=max(prices[i+1:i+3])]
        if len(turns)<2:
            return '?'
        swings.append(turns[-2:])
    (h0,h1),(l0,l1) = swings
    last = bars[-1][4]
    if last>h1:
        return 'BUY'
    if last<l1:
        return 'SELL'
    return 'BUY' if h1>h0 and l1>l0 else 'SELL' if h1<h0 and l1<l0 else 'mixed'


def retest(bars, side, seconds):
    """Return broken level and midpoint of the pre-break range to breakout extreme."""
    if len(bars)<32:
        return None
    sign = 1 if side=='BUY' else -1
    hi,lo = (2,3) if sign==1 else (3,2)
    for i in range(len(bars)-2,len(bars)-13,-1):
        prev = bars[i-20:i]
        width = rs.atr(prev)
        edge = sign*max(sign*b[hi] for b in prev)
        if width<=0 or sign*(bars[i][4]-edge)<=.1*width:
            continue
        later = bars[i+1:]
        if bars[-1][0]-bars[i][0] != seconds*len(later):
            continue
        if any(sign*(b[4]-edge)<0 for b in later):
            continue
        for j in range(len(bars)-1,max(i,len(bars)-5),-1):
            bar = bars[j]
            if abs(bar[lo]-edge)<=.2*width and sign*(bar[4]-edge)>0:
                start = sign*min(sign*b[lo] for b in prev)
                end = sign*max(sign*b[hi] for b in bars[i:j])
                fib = next((r for r in (.5,.618) if abs(bar[lo]-(end+r*(start-end)))<=.2*width), None)
                return dict(level=edge, midpoint=(start+end)/2, at=bar[0]+seconds,
                            half=fib==.5, fib=fib)
    return None


def evaluate(five, fifteen, cutoff, bias_cache=None):
    """Evaluate as of the entry. Do not use bars closing after it or a stale last candle."""
    lower = [b for b in five if b[0]+300<=cutoff][-96:]
    bars = [b for b in fifteen if b[0]+900<=cutoff]
    if len(bars)<96 or cutoff-bars[-1][0]>=1800:
        return None
    # One fetch has up to four entry windows. Reuse only identical completed M15 histories.
    key = bars[-1][0]
    if bias_cache is not None and key in bias_cache:
        bias = bias_cache[key]
    else:
        frames = rs.timeframes(bars)
        bias = [trend(frames[k]) for k in ('daily','h4','h1')]
        if bias_cache is not None:
            bias_cache[key] = bias
    result = dict(bias=bias)
    for side, other in [('BUY','SELL'), ('SELL','BUY')]:
        triggers = {}
        for label, series, seconds in [('M5',lower,300),('M15',bars[-96:],900)]:
            if series and cutoff-series[-1][0]<2*seconds:
                detail = retest(series,side,seconds)
                if detail:
                    triggers[label] = detail
        aligned = bias.count(side)>=2 and other not in bias and '?' not in bias
        result[side] = dict(aligned=aligned, triggers=triggers, match=aligned and bool(triggers))
    return result


def candidates(report, keys, scanned):
    """Latest fresh new order per one-sided trader, considering older opposing positions."""
    held = defaultdict(set)
    entries = {}
    for key, order in report['masters'].items():
        name = key.rsplit('_',1)[0]
        if (name not in report['checked_traders'] or order.get('status')!='OPEN'
                or order.get('symbol','').upper().replace('/','').strip()!='XAUUSD'):
            continue
        side = (order.get('direction','').upper().split() or ['?'])[0]
        held[name].add(side)
        if key not in keys or side not in ('BUY','SELL'):
            continue
        try:
            t = datetime.fromisoformat(order['opened_at'].replace('Z','+00:00'))
            if t.tzinfo and 0 <= (scanned-t).total_seconds() <= 900:
                entries[name] = max(entries.get(name, (0,'')), (int(t.timestamp()),side))
        except (TypeError,KeyError,AttributeError,ValueError):
            continue
    return {name:item for name,item in entries.items() if len(held[name])==1}


def match_text(report, keys, scanned, chart):
    lines = []
    if not chart or chart.get('symbol')!='XAUUSD':
        return ''
    for name,(t,side) in candidates(report,keys,scanned).items():
        check = chart.get('gold_checks',{}).get(str(t//300*300))
        if not check or not check[side]['match']:
            continue
        rank = report['traders'][name]['rank']
        frame, details = next(iter(check[side]['triggers'].items()))
        bias = '/'.join(check['bias'])
        seconds = 2661 if side=='BUY' else 1414
        pattern = 'resistance turned support' if side=='BUY' else 'support turned resistance'
        lines.append(f"**#{rank} {side}** · D1/H4/H1 {bias} · {frame} {pattern}"
                     f" · retest {details['level']:.2f} · 50% {details['midpoint']:.2f}"
                     f" ({'near' if details['half'] else 'away'}) · [chart example]({VIDEO}&t={seconds}s)")
    if not lines:
        return ''
    return ('**Rudra Jaisara · setup comparison at entry · GC=F proxy only**\n'+'\n'.join(lines))
