"""Descriptive peer comparison, independent of execution and research stars."""
from collections import Counter
from datetime import datetime, timezone
from statistics import mean, stdev

WEIGHTS = {'adjusted': 40, 'win_rate': 20, 'sharpe': 40}


def utc_day(value):
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo:
        stamp = stamp.astimezone(timezone.utc)
    return stamp.date().isoformat()


def metrics(closed, source_date):
    """Closed P/L on fixed initial capital, zero benchmark, no annualization."""
    daily = Counter()
    gold = []
    for symbol, day, pnl in closed.values():
        daily[int(day[-2:])] += pnl
        if symbol.upper().replace('/', '').strip() == 'XAUUSD':
            gold.append(pnl)
    returns = [daily[i] / 80000 for i in range(1, source_date.day)]
    active = sum(i < source_date.day for i in daily)
    sigma = stdev(returns) if active >= 2 else 0
    losses = sum(p < 0 for _, _, p in closed.values())
    return dict(sharpe=mean(returns) / sigma if sigma else None,
                active_days=active, losses=losses, gold_n=len(gold),
                gold_wins=sum(v > 0 for v in gold), gold_net=sum(gold))


def rank(traders, *, metric="adjusted"):
    """Use tie-aware percentiles on a common complete-case cohort."""
    weights = {metric: 40, "win_rate": 20, "sharpe": 40}
    peers = []
    for trader in traders.values():
        stats = trader.get('performance', {})
        stats.update(score=None, place=None)
        if all(stats.get(k) is not None for k in weights):
            peers.append(trader)
    for trader in peers:
        stats = trader['performance']
        score = 0
        for key, weight in weights.items():
            values = [other['performance'][key] for other in peers]
            below = sum(v < stats[key] for v in values)
            ties = values.count(stats[key])
            percentile = (below + (ties-1)/2)/(len(values)-1) if len(values)>1 else .5
            score += weight * percentile
        # An unusually short history should not outrank an established one by PF alone.
        evidence = min(1., stats['closes']/10, stats['active_days']/5, stats['losses']/2)
        stats.update(score=round(score * evidence, 2), evidence=evidence)
    peers.sort(key=lambda t: (-t['performance']['score'], t['rank']))
    for i, trader in enumerate(peers, 1):
        trader['performance']['place'] = i
