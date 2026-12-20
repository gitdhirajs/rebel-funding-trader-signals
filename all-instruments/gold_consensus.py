"""Research-only, trend-following interpretations. One vote per method, one shared cutoff."""
import json
import math
import requests
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from statistics import mean

import gold_setup
import rebel_structure

FLOW_PATH = Path(__file__).with_name('gc_orderflow_5m.json')
SIDES = ('BUY','SELL')
NAMES = ('Patrick Nill','Rudra Jaisara','Fabio Valentini')
IST = timezone(timedelta(hours=5,minutes=30))


def vote(side, reason):
    return {'side':side, 'reason':reason}


def missing(reason):
    return vote('UNAVAILABLE', reason)


def patrick(fifteen, five, volume):
    """H4 directional structure, M15 impulse, compact balance and confirmed continuation."""
    if len(fifteen)<96:
        return missing('insufficient H4 history')
    h4 = rebel_structure.aggregate(fifteen,14400)[-96:]
    trend = gold_setup.trend(h4)
    if trend=='?':
        return missing('H4 swings unavailable')
    if trend not in SIDES:
        return vote('WAIT','mixed H4 trend')
    sign=1 if trend=='BUY' else -1
    bars=fifteen[-32:]
    for size in (3,4,5,6):
        base=bars[-size-1:-1]
        impulse=bars[-size-5:-size-1]
        width=rebel_structure.atr(bars[:-size-5])
        if width<=0 or bars[-1][0]-impulse[0][0]!=(size+4)*900:
            continue
        push=sign*(impulse[-1][4]-impulse[0][1])
        hi=max(b[2] for b in base)
        lo=min(b[3] for b in base)
        if push<1.5*width or hi-lo>1.5*width or hi<=lo:
            continue
        edge=hi if sign==1 else lo
        floor=lo if sign==1 else hi
        if sign*(floor-impulse[0][1])<.5*push:
            continue
        if sign*(bars[-1][4]-edge)<=.1*width:
            continue
        # Approximate the balance's highest-volume price bin from M5 typical prices.
        cluster=[b for b in five if base[0][0]<=b[0]<bars[-1][0]]
        if len(cluster)!=3*size or any(not volume.get(b[0]) for b in cluster):
            return missing('balance volume unavailable')
        bins=[0.0]*6
        for b in cluster:
            ix=min(5,max(0,int(6*(mean(b[2:5])-lo)/(hi-lo))))
            bins[ix]+=volume[b[0]]
        poc=lo+(bins.index(max(bins))+.5)*(hi-lo)/6
        if sign*(poc-impulse[0][1])>=.5*push:
            return vote(trend,f'H4 {trend} · M15 balance broken at {edge:.2f}')
    return vote('WAIT',f'H4 {trend} · no M15 continuation')


def rudra(check):
    if not check or '?' in check['bias']:
        return missing('trend data unavailable')
    aligned=[s for s in SIDES if check[s]['aligned']]
    if len(aligned)!=1:
        return vote('WAIT','mixed higher timeframes')
    side=aligned[0]
    if not check[side]['match'] or not check[side]['triggers']:
        return vote('WAIT',side+' trend · no retest')
    return vote(side,' + '.join(check[side]['triggers'])+' breakout and retest')


def real_flow(at, path=FLOW_PATH):
    """Rows: UTC epoch open, O/H/L/C, total contracts, buyer and seller initiated contracts, VWAP."""
    if not path.is_file():
        return None
    data=json.loads(path.read_bytes())
    if (data.get('dataset')!='GLBX.MDP3' or not re.fullmatch(r'GC[FGHJKMNQUVXZ]\d{1,4}',data.get('contract',''))
            or data.get('interval')!=300):
        return None
    return [b for b in data['bars'] if at-13*300<=b[0]<at]


def fabio(rows, at):
    """Trend, VWAP pullback and measured aggression. Candle color cannot substitute for delta."""
    if not rows or len(rows)!=13:
        return missing('GC order flow missing')
    for i,b in enumerate(rows):
        if len(b)!=9 or not all(isinstance(x,(int,float)) and math.isfinite(x) for x in b):
            return missing('invalid order-flow data')
        t,o,h,l,c,v,buy,sell,vwap=b
        if (t!=at-(13-i)*300 or not 0<l<=min(o,c,vwap)<=max(o,c,vwap)<=h
                or v<=0 or min(buy,sell)<0 or not .9*v<=buy+sell<=v*1.000001):
            return missing('incomplete M5 order flow')
    def vw(seq):
        return sum(x[5]*x[8] for x in seq)/sum(x[5] for x in seq)
    last=rows[-1]
    prior=vw(rows[:-1])
    current=vw(rows[1:])
    width=mean(b[2]-b[3] for b in rows[:-1])
    delta=(last[6]-last[7])/last[5]
    change=sum(b[6]-b[7] for b in rows[-3:])
    for side,sign,wick in [('BUY',1,3),('SELL',-1,2)]:
        if sign*(current-prior)<=0 or sign*(last[4]-current)<=0:
            continue
        if not any(abs(b[wick]-prior)<=.25*width for b in rows[-3:]):
            return vote('WAIT','no pullback to VWAP')
        if sign*delta>=.10 and sign*change>0 and sign*(last[4]-last[1])>0:
            return vote(side,f'VWAP hold · delta {delta:+.0%}')
        return vote('WAIT','no clear buying or selling')
    return vote('WAIT','no directional VWAP move')


def perpetual_rows(at):
    """Closed Binance XAUUSDT perpetual candles only. Taker buys and total volume use base units."""
    if not isinstance(at,int) or at%300:
        raise ValueError('unaligned cutoff')
    response=requests.get('https://fapi.binance.com/fapi/v1/klines',
                          params=dict(symbol='XAUUSDT', interval='5m', limit=13,
                                      startTime=(at-3900)*1000, endTime=at*1000-1),
                          timeout=(2,3))
    response.raise_for_status()
    raw=response.json()
    if not isinstance(raw,list) or len(raw)!=13:
        raise ValueError('incomplete proxy series')
    rows=[]
    for i,r in enumerate(raw):
        ts=at-3900+i*300
        if (not isinstance(r,list) or len(r)<11 or r[0]!=ts*1000
                or r[6]!=(ts+300)*1000-1 or int(r[8])<=0):
            raise ValueError('missing or mismatched candle')
        op,hi,lo,cl,total=map(float,r[1:6])
        buy=float(r[9])
        if not 0<=buy<=total or total<=0:
            raise ValueError('invalid volume')
        rows.append([ts,op,hi,lo,cl,total,buy,total-buy,float(r[7])/total])
    return rows


def flow_vote(at):
    # Fail closed on unavailable flow. No direction derived from ordinary candle volume.
    try:
        actual=real_flow(at)
        if actual is not None:
            result=fabio(actual,at)
            if result['side']!='UNAVAILABLE':
                return dict(result,source='GC futures')
    except (OSError,TypeError,ValueError,KeyError,IndexError,OverflowError):
        pass
    try:
        result=fabio(perpetual_rows(at),at)
    except (requests.RequestException,TypeError,ValueError,KeyError,IndexError,OverflowError):
        result=missing('missing or mismatched M5 bars')
    return dict(result,source='XAUUSDT perpetuals proxy')


def build(five, fifteen, quote, check, at):
    raw=quote['indicators']['quote'][0].get('volume') or []
    volumes={t:v for t,v in zip(quote['timestamp'],raw)
             if isinstance(v,(int,float)) and math.isfinite(v) and v>0}
    return [patrick(fifteen,five,volumes),rudra(check),flow_vote(at)]


# Offline whitelist from Year replay/watch_filter.py. The FX baseline has no qualifying pair.
# Wins, trades, profit factor, daily Sharpe, net USD per ounce. The second row reapplies
# limits and estimated spread after selection. These are in-sample figures.
PAIR_HISTORY = {
    'Rudra + Fabio SELL': ((70, 130, 1.67207, 0.116949, 299.08), (42, 78, 1.60364, 0.092723, 169.11)),
    'Patrick + Fabio BUY': ((4, 7, 1.28667, 0.015162, 8.60), (3, 7, 1.22291, 0.012081, 6.83)),
    'Patrick + Fabio SELL': ((6, 13, 1.45002, 0.030216, 24.13), (5, 11, 1.33180, 0.022089, 17.27)),
}
HISTORY_PERIOD = '16 Dec 2025 - 15 Dec 2026'


def watch_key(symbol, pair, direction, third):
    if symbol!='XAUUSD' or direction not in SIDES or third!='WAIT':
        return None
    key=pair+' '+direction
    rows=PAIR_HISTORY.get(key)
    if not rows or len(rows)!=2:
        return None
    if not all(n>0 and pf>1 and sr>0 and net>0 for wins,n,pf,sr,net in rows):
        return None
    return key


def history_values(row):
    wins,n,pf,sr,net=row
    return (f'{wins}/{n}',f'{100*wins/n:.1f}%',f'{pf:.2f}',f'{sr:.4f}',f'{net:+.2f}')


def history_text(name):
    if not name:
        return 'No comparable replay. The study required the third model to WAIT.'
    lines=[f'**{name} · XAUUSD replay** · {HISTORY_PERIOD} · 10 min delay']
    for title,row in zip(('Baseline','Limits + spread'),PAIR_HISTORY[name]):
        sample,wr,pf,sr,net=history_values(row)
        lines.append(f'{title} · {sample} wins ({wr}) · PF {pf} · daily Sharpe {sr} · {net} USD/oz')
    if PAIR_HISTORY[name][1][1]<20:
        lines.append('Small sample · results varied between half-years.')
    lines.append('In-sample spot replay · SL $9.90 · TP $19.80 · 60 min max')
    return '\n'.join(lines)


def history_table():
    lines=[f'**XAUUSD replay · {HISTORY_PERIOD}** · 10 min delay · third vote WAIT',
           'Limits + estimated spread · wins/trades · win rate · PF · daily Sharpe · USD/oz']
    for name,(_,limited) in PAIR_HISTORY.items():
        lines.append(name+' · '+' · '.join(history_values(limited)))
    return '\n'.join(lines)


def summary(chart, when):
    model=(chart or {}).get('gold_model') or {}
    stamp=model.get('at')
    votes=model.get('votes')
    if (not chart or chart.get('symbol')!='XAUUSD' or chart.get('ticker')!='GC=F'
            or not isinstance(stamp,(int,float)) or stamp%300 or not 0<=when.timestamp()-stamp<900
            or not isinstance(votes,list) or len(votes)!=3):
        votes=[missing('chart missing or stale') for _ in NAMES]
    votes=[v if isinstance(v,dict) and v.get('side') in (*SIDES,'WAIT','UNAVAILABLE')
           and isinstance(v.get('reason'),str) else missing('invalid model result') for v in votes]
    values=[v['side'] for v in votes]
    count=max(values.count(s) for s in SIDES)
    side=values[0] if count==3 else None
    label=(side+' · 3/3') if side else (f"BUY {values.count('BUY')}/3 · SELL {values.count('SELL')}/3"
                                        if count else 'NO AGREEMENT · 0/3')
    watch=pair=history_key=None
    if count==2:
        direction=next(s for s in SIDES if values.count(s)==2)
        names=[name.split()[0] for name in NAMES]
        agreed=' + '.join(name for name,s in zip(names,values) if s==direction)
        third=next(i for i,s in enumerate(values) if s!=direction)
        status=values[third]
        history_key=watch_key(chart.get('symbol'),agreed,direction,status)
        note=' disagrees' if status in SIDES else ''
        pair=f'{agreed} · {names[third]} {status}{note}'
        if history_key:
            watch=f'WATCH {direction} 2/3'
        label=f'{direction} 2/3 · {pair}'
    lines=[f"**{name}** · {v['side']} · {v['reason']}"+(' · '+v['source'] if v.get('source') else '')
           for name,v in zip(NAMES,votes)]
    return dict(side=side,label=label,lines=lines,at=stamp,votes=votes,watch=watch,pair=pair,history_key=history_key)


def apply(result, chart, when):
    """The chart vote can veto a setup. It can never promote a failed safety check."""
    if not result:
        return None
    view=summary(chart,when)
    side=view['side']
    source=view['votes'][2].get('source')
    header='Trend models · '+view['label']+(' · '+source if source else '')
    # WATCH is a display annotation. The underlying risk verdict always remains SKIP.
    if view['watch']:
        expiry=min(view['at']+900,result.get('expires') or view['at']+900)
        if expiry<=when.timestamp():
            return dict(label='SKIP',reason='The observation expired.',expires=None)
        until=datetime.fromtimestamp(expiry,IST).strftime('%H:%M:%S')
        reason=header+f'\nNo paper review. Needs 3/3 and all risk checks. Watch expires {until} IST.'
        if result['label']=='SKIP':
            reason+='\n'+result['reason']
        reason+='\n'+history_text(view['history_key'])
        return dict(label='SKIP',watch=view['watch'],pair=view['pair'],reason=reason,expires=expiry,
                    history_key=view['history_key'])
    if view['pair']:
        block=('The third vote must be WAIT.' if not any(v['side']=='WAIT' for v in view['votes'])
               else 'This pair or direction failed the one-year profit screen.')
        reason=header+'\n'+block
        if result['label']=='SKIP':
            reason+='\n'+result['reason']
        return dict(label='SKIP',reason=reason,expires=None)
    reason=header+'\n'+result['reason']
    if side and result['label']==side+' SETUP · REVIEW ONLY':
        expiry=min(result['expires'],view['at']+900)
        if expiry>when.timestamp():
            until=datetime.fromtimestamp(expiry,IST).strftime('%H:%M:%S')
            reason=re.sub(r'expires \d\d:\d\d:\d\d IST','expires '+until+' IST',reason)
            return dict(label=side+' SETUP · 3/3 · REVIEW ONLY',reason=reason,expires=expiry)
    if result['label']!='SKIP':
        reason=header+'\nThe Rebel setup lacks three matching trend votes.'
    return dict(label='SKIP',reason=reason,expires=None)
