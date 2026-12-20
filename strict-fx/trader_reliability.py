"""Competition-specific paper review ratings. The tracker only reads the published snapshot."""
import json
import math
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SNAPSHOT = ROOT / 'trader_reliability.json'

def allowed(symbol):
    s = ''.join(c for c in symbol.upper() if c.isalnum())
    return not any(token in s for token in ('BTC','XBT','BITCOIN','XAG','SILVER'))

def rating(closed, floating, *, all_symbols=False):
    gains = losses = wins = loss_count = 0
    days = set()
    for symbol, day, pnl in closed.values():
        if not all_symbols and not allowed(symbol):
            continue
        days.add(day)
        if pnl > 0:
            wins += 1
            gains += pnl
        elif pnl < 0:
            loss_count += 1
            losses -= pnl
    n = len(closed) if all_symbols else sum(allowed(value[0]) for value in closed.values())
    pf = gains / losses if losses else None
    adjusted = gains / (losses + max(0,-floating)) if losses else None
    # Ten neutral closes (five gains and five losses) temper extreme small-sample PF.
    prior = 5*(gains+losses)/n if n else 0
    score = (gains+prior)/(losses+max(0,-floating)+prior) if prior else 0
    return dict(closes=n, days=len(days), pf=pf, adjusted=adjusted,
                score=score,
                win_rate=wins/n if n else 0, floating=floating,
                qualifies=bool(n>=10 and len(days)>=3 and loss_count>=2 and adjusted>=1.2))

def for_report(report, path=None):
    try:
        data = json.loads((path or SNAPSHOT).read_text(encoding='utf-8'))
        now = datetime.now(timezone.utc)
        source_format = '%H:%M %d.%m.%Y'
        source = datetime.strptime(data['source'], source_format)
        scan = datetime.strptime(report['source_updated_at'], source_format)
        # Never import a future rating, or carry an old competition across a month boundary.
        if not (0 <= (now.timestamp()-data['published']) <= 900 and
                0 <= (scan-source).total_seconds() <= 900 and
                now.timestamp()-data['source_first_seen'] <= 1800 and
                scan.strftime('%Y-%m')==source.strftime('%Y-%m')==now.strftime('%Y-%m')):
            return {}
        ratings=data['traders']
        if not isinstance(ratings,dict):
            return {}
        return {name:r for name,r in ratings.items() if isinstance(r,dict) and r.get('qualifies') is True
                and all(isinstance(r.get(k),(int,float)) and math.isfinite(r[k])
                        for k in ('pf','adjusted','score','win_rate','closes','floating'))}
    except (OSError, TypeError, KeyError, ValueError, OverflowError, AttributeError):
        return {}
