"""FundingPips 2-Step Standard research. No orders or terminal connections."""
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
from pathlib import Path
import re
import sqlite3

import pf_priority as pf

DB = Path(__file__).with_name('observed_stops.sqlite3')
DAILY = Decimal('20')


def _amount(text):
    if not re.fullmatch(r'[0-9]{1,9}(?:\.[0-9]{1,8})?',text):
        raise ValueError
    return Decimal(text)


def calculate(content, data, occupied=False):
    """Estimate one independently supplied plan. Exposure outside the tracker is unknown."""
    usage = ('Use `!risk SYMBOL BUY/SELL ENTRY SL [COST_USD]` for a 0.01 lot estimate. '
             'Include any spread or slippage allowance in total costs. Default $0.10. '
             'Use `!room` for the account limits and `!activity` for the inactivity window.')
    parts = content.upper().split()
    if len(parts) not in (5,6) or parts[2] not in ('BUY','SELL'):
        return usage
    symbol = parts[1].replace('/','')
    try:
        entry,sl = map(_amount,parts[3:5])
        fee = _amount(parts[5]) if len(parts)==6 else pf.FEE
    except ValueError:
        return usage
    if not entry or not sl or fee<pf.FEE:
        return 'Supply positive prices and at least $0.10 in estimated costs.'
    state,cost = pf.stop(dict(symbol=symbol,entry=entry,stop_loss=sl,direction=parts[2]),data,pf.LIMIT,fee)
    if state=='BE+':
        return 'The planned SL must be below a buy entry or above a sell entry.'
    if cost is None:
        return 'No verified FundingPips 0.01 lot conversion here. Check the platform contract.'
    result = [f'**{symbol} · estimated loss ${cost:.2f}** including ${fee:.2f} costs.',
              'Over the $10 personal limit.' if state=='WIDE' else 'Within the $10 personal limit.']
    if occupied:
        result.append('**Pause.** A position is already tracked. One position at a time.')
    if not symbol.startswith('USD') and not symbol.endswith('USD'):
        result.append('Cross conversion uses '+pf.snapshot_date(data)+'. Recheck the current USD value.')
    result.append('No broker sync. Confirm spread, fills, current exposure and remaining room. Gaps can exceed the estimate.')
    return '\n'.join(result)


def room(content):
    usage = ('Use `!room OPEN_BAL OPEN_EQUITY NOW_BAL NOW_EQUITY LOSS_USED TRADES [NEW_RISK]` '
             'with platform-day USD values. LOSS_USED is gross losses today, including fees. '
             'Use a private message for account figures.')
    parts = content.split()
    if len(parts) not in (7,8) or not parts[6].isascii() or not parts[6].isdigit():
        return usage
    try:
        ob,oe,bal,eq,used,n,*candidate = map(_amount,parts[1:])
    except ValueError:
        return usage
    if min(ob,oe,bal,eq)<=0:
        return usage
    floor = (max(ob,oe)*Decimal('.95')).quantize(Decimal('.01'),rounding=ROUND_CEILING)
    daily_room = eq-floor
    total_room = min(bal,eq)-4500
    remaining = max(Decimal(0), min(Decimal("5.00"), DAILY-used)) if n<2 else Decimal(0)
    risk = candidate[0] if candidate else remaining
    lines = [f'5% daily floor ${floor:.2f} · room ${daily_room:.2f}',
             f'10% static floor $4,500 · room ${total_room:.2f}',
             f'Personal limits · $5 per trade · $20 gross losses · 2 attempts · next cap ${remaining:.2f}']
    if min(daily_room,total_room)<=0:
        lines.append('**Stop.** At or below a firm floor. Verify the dashboard.')
    elif not risk or risk>remaining or risk>=min(daily_room,total_room):
        lines.append('**Pause.** No room for this amount under these limits.')
    elif eq!=bal:
        lines.append('**Pause.** Balance and equity differ. Check open exposure first.')
    else:
        lines.append(f'After ${risk:.2f} hypothetical loss · nearest floor ${min(daily_room,total_room)-risk:.2f} away.')
    lines.append('Manual snapshot. Check all positions, orders and earlier breaches on the dashboard.')
    return '\n'.join(lines)


def activity(content):
    parts = content.lower().split()
    created = len(parts)==3 and parts[2]=='created'
    usage = ('Use `!activity YYYY-MM-DD` with the last fully closed trade date, or add '
             '`created` for a new account without trades. Use platform dates.')
    if len(parts)!=2 and not created:
        return usage
    try:
        first = date.fromisoformat(parts[1]) + timedelta(days=0 if created else 1)
        end = first+timedelta(days=29)
    except (ValueError, OverflowError):
        return usage
    return (f'30-day window · {first} through {end} inclusive. Check the dashboard by '
            f'{first+timedelta(days=23)}. A fully completed trade resets the clock. '
            'Holding an open trade does not. Neither evaluation phase has a pass deadline.')


def observe(report, snapshot, data, path=DB):
    """Freeze first observed public stops. Never treat a lost feed as a closed trade."""
    if not snapshot.get('source_updated_at'):
        return
    month = snapshot['source_updated_at'][-7:]
    with closing(sqlite3.connect(path,timeout=2)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS observations (
            id TEXT PRIMARY KEY, seen TEXT, symbol TEXT, raw_pf REAL, adjusted REAL,
            first_state TEXT, initial_risk REAL, starred INTEGER,
            lost_protection INTEGER DEFAULT 0, closed TEXT, net REAL)''')
        unresolved = {r[0] for r in db.execute('SELECT id FROM observations WHERE closed IS NULL')}
        for record in snapshot['results']:
            who = record['trader']
            name = who['name']
            if not who.get('id'):
                continue
            def identity(ticket):
                return sha256(f"{month}/{who['id']}/{ticket}".encode()).hexdigest()
            perf = report['traders'][name]['performance']
            for trade in record['current']:
                if trade.get('Status')!='OPEN':
                    continue
                ticket = trade['Order number']
                pos = report['masters'][name+'_'+ticket]
                idx = identity(ticket)
                if 'affordable' in report and idx not in unresolved and name+'_'+ticket not in report['fx_keys']:
                    continue
                unresolved.add(idx)
                db.execute('''INSERT OR IGNORE INTO observations
                    (id,seen,symbol,raw_pf,adjusted,first_state,initial_risk,starred)
                    VALUES (?,?,?,?,?,?,?,?)''', (idx,report['completed_at'],
                    pos['symbol'].upper().replace('/',''),perf.get('pf'),perf.get('adjusted'),
                    pos['sl_state'],pos['sl_usd'],int(pos['priority'])))
                if pos['sl_state'] in ('NONE','WIDE'):
                    db.execute("UPDATE observations SET lost_protection=1 WHERE id=? AND first_state='OK' AND closed IS NULL",(idx,))
            for trade in record['closed']:
                idx = identity(trade['Order number'])
                if idx not in unresolved:
                    continue
                if not trade.get('Closed at') or str(trade.get('Status','')).upper() in ('CANCELLED','CANCELED','EXPIRED'):
                    continue
                sym = trade['Symbol'].upper().replace('/','')
                entry = pf._price(trade.get('Open price'))
                exit_price = pf._price(trade.get('Close price'))
                point = pf._price(data['contracts'].get(sym+'.x',{}).get('point_usd'))
                net = None
                if entry and exit_price and point:
                    if sym.startswith('USD'):
                        point = Decimal(100000)/exit_price
                    side = 1 if trade['Direction'].upper().startswith('BUY') else -1
                    net = float((exit_price-entry)*point*pf.LOT*side-pf.FEE)
                db.execute('UPDATE observations SET closed=?,net=? WHERE id=? AND symbol=? AND closed IS NULL',
                           (trade['Closed at'],net,idx,sym))


def summary(path=DB):
    if not path.exists():
        return 'Waiting for the first completed scan.'
    try:
        with closing(sqlite3.connect(path,timeout=2)) as db:
            rows = db.execute('''SELECT starred,count(*),count(closed),count(net),
                sum(CASE WHEN net < -10 THEN 1 ELSE 0 END),sum(lost_protection)
                FROM observations GROUP BY starred ORDER BY starred DESC''').fetchall()
    except sqlite3.Error:
        return 'Research log unavailable. Try again after the next scan.'
    lines = ['**First observed orders · 0.01 lot research**']
    for star,n,done,priced,large,changed in rows:
        label = 'Starred' if star else 'Other'
        lines.append(f'{label} · {n} observed · {n-done} unresolved · {large}/{priced} priced closes lost over $10 · {changed} stops removed or widened past cap')
    lines.append('Public entry and exit prices with $0.10 fee. Orders can overlap. These are not your trading results.')
    return '\n'.join(lines)
