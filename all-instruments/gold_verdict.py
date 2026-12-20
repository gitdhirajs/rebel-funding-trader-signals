"""A research verdict on new XAU/USD observations. No buying, selling or sizing."""
from collections import defaultdict
from datetime import datetime, timezone, timedelta
import math
from gold_setup import VIDEO
import gold_consensus

IST = timezone(timedelta(hours=5, minutes=30))
MAX_AGE = 900
PREFIX = 'XAUUSD · '


def _gold(order):
    return str(order.get('symbol','')).replace('/','').strip().upper() == 'XAUUSD'


def _skip(reason):
    return dict(label='SKIP', reason=reason, expires=None)


def _stamp(order):
    try:
        t = datetime.fromisoformat(order['opened_at'].replace('Z','+00:00'))
        if t.tzinfo:
            return t.timestamp()
    except (AttributeError, KeyError, ValueError, TypeError, OverflowError):
        pass
    return None


def _passes(value, minimum):
    return isinstance(value,(float,int)) and math.isfinite(value) and value>=minimum


def verdict(report, keys, chart, now):
    """Return one unambiguous answer per gold report. Unknown checks fail closed."""
    groups = defaultdict(list)
    new = defaultdict(list)
    pending = False
    for key,order in report['masters'].items():
        name = key.rsplit('_',1)[0]
        if name not in report['checked_traders'] or not _gold(order):
            continue
        if order.get('status')=='OPEN':
            groups[name].append(order)
            if key in keys:
                new[name].append(order)
        elif key in keys and order.get('status')=='PENDING':
            pending = True
    if not new:
        return _skip('Pending gold orders only. No confirmed opening.') if pending else None
    try:
        scanned = datetime.fromisoformat(report['completed_at'])
        source = datetime.strptime(report['source_updated_at'],'%H:%M %d.%m.%Y')
        first = float(report['source_first_seen'])
        age = (now-scanned).total_seconds()
        if (not 0<=age or age+report.get('scan_seconds',0)>=600 or
                not 0<=now.timestamp()-first<1800 or
                source.strftime('%Y-%m')!=now.astimezone(timezone.utc).strftime('%Y-%m')):
            return _skip('Delayed scan or stale leaderboard. Wait for a new alert.')
    except (TypeError,KeyError,ValueError,OverflowError):
        return _skip('Scan time could not be verified.')
    if report.get('errors') or len(report['checked_traders'])!=report.get('selected_count'):
        return _skip('Incomplete scan. An opposing trade may be missing.')
    if chart and chart.get('symbol')=='XAUUSD' and chart.get('bars') and scanned.timestamp()-chart['bars'][-1][0]>2100:
        return _skip('Delayed M15 reference. Model votes are for display only.')
    reasons, passed, fresh = [], [], set()
    def priority(name):
        info=report['traders'][name]
        return (info.get('performance',{}).get('place') or 999,info['rank'])
    for name in sorted(new,key=priority):
        info=report['traders'][name]
        rank='#'+str(info['rank'])
        sides={(o.get('direction','').upper().split() or ['?'])[0] for o in groups[name]}
        if len(sides)!=1 or not sides<={'BUY','SELL'}:
            reasons.append(f'{rank} holds both buys and sells.' if sides=={'BUY','SELL'}
                           else f'{rank} direction is unknown.')
            continue
        side=next(iter(sides))
        stamps=[_stamp(o) for o in new[name]]
        if None in stamps or any(t>scanned.timestamp() for t in stamps):
            reasons.append(f'{rank} {side} time is unverified.')
            continue
        t=max(stamps)
        if not 0<=now.timestamp()-t<MAX_AGE:
            reasons.append(f'{rank} {side} is at least 15 minutes old.')
            continue
        fresh.add(side)
        failed=[]
        if len(groups[name])!=1:
            failed.append('multiple open tickets')
        order=new[name][0]
        risk=order.get('sl_usd')
        if order.get('sl_state')!='OK' or not _passes(risk,.01) or risk>10:
            failed.append('stop over $10' if order.get('sl_state')=='WIDE' else 'no verified protective stop within $10')
        stats=info.get('performance',{})
        adj,sr=stats.get('adjusted'),stats.get('sharpe')
        if not _passes(adj,1.5):
            failed.append('adjusted PF below 1.50 or missing')
        if not _passes(sr,0) or sr<=0:
            failed.append('daily Sharpe missing or not positive')
        check=None
        if chart and chart.get('symbol')=='XAUUSD' and chart.get('ticker')=='GC=F':
            check=chart.get('gold_checks',{}).get(str(int(t//300)*300))
        if not check:
            failed.append('entry chart unavailable')
        else:
            view=check[side]
            if not view['aligned']:
                failed.append('trend disagrees or is unclear ('+' / '.join(check['bias'])+')')
            if not view['triggers']:
                failed.append('no confirmed retest')
            elif not any(x.get('fib') for x in view['triggers'].values()):
                failed.append('retest missed 50% and 61.8%')
        if failed:
            reasons.append(f"{rank} {side} · "+' · '.join(failed[:3]))
            continue
        frame,detail=next((k,v) for k,v in view['triggers'].items() if v.get('fib'))
        expiry=min(t+MAX_AGE,scanned.timestamp()+600-report.get('scan_seconds',0),first+1800)
        until=datetime.fromtimestamp(expiry,IST).strftime('%H:%M:%S')
        sec=2661 if side=='BUY' else 1414
        text=(f"{rank} · adjusted PF {adj:.2f} · daily Sharpe {sr:.2f} · estimated stop ${risk:.2f} at 0.01 lot\n"
              f"D1 / H4 / H1 {' / '.join(check['bias'])} · {frame} retest near {detail['fib']:.1%}\n"
              f"GC=F proxy · Rudra Jaisara [example]({VIDEO}&t={sec}s) · expires {until} IST\n"
              "Paper review only. Check your own spot chart and costs. Do not copy the order.")
        passed.append(dict(label=side+' SETUP · REVIEW ONLY',reason=text,expires=expiry))
    if len(fresh)>1:
        return _skip('Fresh traders disagree on gold direction.')
    if passed:
        return passed[0]
    if pending:
        reasons.append('Pending orders do not count.')
    return _skip('\n'.join(reasons[:3]) or 'No eligible new gold order.')


def card(result):
    import discord_messages as cards
    headline=result.get('watch') or result['label']
    return cards.card(PREFIX+headline,result['reason'],
                      cards.GREY if headline=='SKIP' else cards.AMBER)


def at_dispatch(items, expiry, now):
    """Even on a persisted retry, never repeat a review after its deadline."""
    if expiry is None or now.timestamp()<expiry:
        return items
    return [card(_skip('This setup expired before delivery. Wait for a new alert.'))
            if e['title'].startswith(PREFIX) and ('REVIEW ONLY' in e['title'] or
                e['title'].startswith(PREFIX+'WATCH ')) else e for e in items]


RUDRA_PREFIX = 'XAU trend models · '


def comparison(report, keys, chart, scanned):
    """Compare the latest completed chart with holdings, independently of order risk."""
    from discord_messages import clean
    held = defaultdict(set)
    recent = set()
    pending = set()
    for key, order in report['masters'].items():
        name = key.rsplit('_', 1)[0]
        if name not in report['checked_traders'] or not _gold(order):
            continue
        if order.get('status') == 'PENDING':
            pending.add(name)
            continue
        if order.get('status') != 'OPEN':
            continue
        side = (str(order.get('direction','')).upper().split() or ['?'])[0]
        held[name].add(side)
        opened = _stamp(order)
        if key in keys and opened is not None and 0 <= scanned.timestamp()-opened < MAX_AGE:
            recent.add(name)

    def rank(name):
        return int(report['traders'][name]['rank'])

    def names(group, detailed=False):
        labels = []
        for name in sorted(group,key=rank):
            label = f'#{rank(name)}'
            if detailed:
                label += ' ' + clean(name,20)
            if name in recent and name not in excluded:
                label += ' (new)'
            labels.append(label)
        return ', '.join(labels) or 'none'

    groups = {side:{name for name,sides in held.items() if sides=={side}} for side in ('BUY','SELL')}
    excluded = set(held)-groups['BUY']-groups['SELL']
    model = (chart or {}).get('gold_model') or {}
    stamp = model.get('at')
    check = model.get('check')
    consensus = gold_consensus.summary(chart,scanned)
    lines = list(consensus['lines'])
    signal = 'UNAVAILABLE'
    if (chart and chart.get('ticker')=='GC=F' and chart.get('symbol')=='XAUUSD'
            and isinstance(stamp,(float,int)) and 0 <= scanned.timestamp()-stamp < 900
            and check and '?' not in check['bias']):
        bias = check['bias']
        aligned = [side for side in groups if check[side]['aligned']]
        directions = [side for side in aligned if check[side]['match']]
        signal = directions[0] if len(directions)==1 else 'WAIT'
        lines.append('Rudra D1 / H4 / H1 · '+' / '.join(bias))
        setups = []
        for side in groups:
            for frame,detail in check[side]['triggers'].items():
                fib = detail.get('fib')
                note = f'Fib {fib:.1%}' if fib else 'outside Fib zone'
                setups.append(f"{frame} {side} {detail['level']:.2f} ({note})")
        lines.append('Break + retest · '+(' · '.join(setups) or 'none on M5 or M15'))

        when = datetime.fromtimestamp(stamp, IST).strftime('%d %b %H:%M')
        source = f'GC=F through {when} IST · chart only'
    else:
        source = 'No verified current GC=F setup'
    lines.append('**Rebel open** · BUY '+names(groups['BUY'])+' · SELL '+names(groups['SELL']))
    if signal in groups:
        lines.append('**Same side as Rudra · '+signal+'** · '+names(groups[signal],True))
    else:
        lines.append('**Same side as Rudra** · no direction to compare')
    for title,v in zip(gold_consensus.NAMES[::2],consensus['votes'][::2]):
        if v['side'] in groups:
            lines.append('Same side as '+title.split()[0]+' · '+names(groups[v['side']]))
    if excluded or pending:
        notes = []
        if excluded:
            notes.append('both / unclear '+names(excluded))
        if pending:
            notes.append('pending '+', '.join(f'#{rank(n)}' for n in sorted(pending,key=rank)))
        lines.append('Excluded · '+' · '.join(notes))
    if report.get('errors'):
        lines.append('Incomplete top 10 · checked traders only')
    if recent-excluded:
        lines.append('(new) = newly detected and under 15 minutes old')
    lines.append(source+' · see the separate risk verdict')
    lines.append(gold_consensus.history_table())
    return dict(title=RUDRA_PREFIX+consensus['label'],description='\n'.join(lines),
                signal=signal,consensus=consensus['side'],
                ranks={k:sorted(rank(n) for n in group) for k,group in groups.items()},
                fresh=sorted(rank(n) for n in recent-excluded))


def comparison_card(report, keys, chart, scanned):
    import discord_messages as cards
    try:
        result = comparison(report,keys,chart,scanned)
    except (ValueError,KeyError,TypeError,AttributeError,IndexError,OverflowError):
        return cards.card(RUDRA_PREFIX+'UNAVAILABLE','Unable to verify chart or positions.',cards.GREY)
    color={'BUY':cards.GREEN,'SELL':cards.RED}.get(result['consensus'],cards.GREY)
    return cards.card(result['title'],result['description'],color)
