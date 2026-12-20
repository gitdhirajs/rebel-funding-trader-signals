"""Read-only Yahoo Finance FX M15 reference cache for Rebel research.

A collector is independent of both alerts. Records are immutable on first receipt.
The tracker only reads local snapshots. No terminal, account or trading calls.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
import json
import math
import os
import time
from zoneinfo import ZoneInfo

import requests
from rebel_affordable import FX
from report_store import atomic_json
from riskmetrics_preview import calculate,Unavailable

UTC=timezone.utc
NY=ZoneInfo("America/New_York")
INTERVAL=900
ROOT=Path(os.environ.get('REBEL_M15_ROOT') or Path(__file__).with_name('m15_feed'))
SOURCE='Yahoo Finance'
URL='https://query1.finance.yahoo.com/v8/finance/chart/'
FORMAT='yf-fx-m15-v1'


def path_for(root,code):
    if code not in FX:
        raise Unavailable('outside FX scope')
    return root/'reference'/f'{code}.json'


def hours(start,end):
    """Also apply the New York weekly FX boundary and a major holiday hold."""
    for t in (start,end-1):
        local=datetime.fromtimestamp(t,NY)
        if local.weekday()==5 or (local.weekday()==6 and local.hour<17) or (local.weekday()==4 and local.hour>=17):
            return False
        if (local.month,local.day) in {(12,25),(1,1)}:
            return False
        if (local.month,local.day) in {(12,24),(12,31)} and local.hour>=12:
            return False
    return True


def valid(data,code):
    if (code not in FX or data.get('format')!=FORMAT or data.get('symbol')!=code
            or data.get('ticker')!=code+'=X' or data.get('source')!=SOURCE):
        raise Unavailable('M15 source or symbol mismatch')


def merge(code,series,received,prior=None):
    meta=series['meta']
    ticker=code+'=X'
    if (code not in FX or meta.get('symbol')!=ticker or meta.get('exchangeName')!='CCY'
            or meta.get('instrumentType')!='CURRENCY' or meta.get('currency')!=code[3:]
            or meta.get('dataGranularity')!='15m'):
        raise Unavailable('wrong instrument or interval')
    stamp=int(meta['regularMarketTime'])
    if not -3<=received-stamp<=300:
        raise Unavailable('delayed market timestamp')
    cutoff=int(received)//INTERVAL*INTERVAL
    if stamp<cutoff:
        raise Unavailable('awaiting source close')
    session=meta['currentTradingPeriod']['regular']
    start,end=int(session['start']),int(session['end'])
    if not start<=received<end or not 0<end-start<=26*3600:
        raise Unavailable('invalid source hours')
    ts=series['timestamp']
    q=series['indicators']['quote'][0]
    if not ts or any(len(q[k])!=len(ts) for k in ('open','high','low','close')):
        raise Unavailable('unequal OHLC lengths')
    bars={}
    periods=[]
    if prior is not None:
        valid(prior,code)
        bars={t:[t,c,a] for t,c,a in prior['bars']}
        periods=[p for p in prior['sessions'] if p[1]>=cutoff-86400*3]
    if not any([start,end]==p[:2] for p in periods):
        periods.append([start,end,received])
    last=None
    accepted=set()
    for i,t in enumerate(ts):
        if not isinstance(t,int):
            raise Unavailable('invalid timestamp')
        # Yahoo can append the current quote with an arbitrary intrabar timestamp.
        if t+INTERVAL>cutoff:
            continue
        if t%INTERVAL or (last is not None and t<=last):
            raise Unavailable('invalid bar order or clock')
        last=t
        v=[q[k][i] for k in ('open','high','low','close')]
        if any(x is None for x in v):
            continue
        o,h,l,c=map(float,v)
        if not all(math.isfinite(x) and x>0 for x in (o,h,l,c)) or not l<=min(o,c)<=max(o,c)<=h:
            continue
        accepted.add(t)
        bars.setdefault(t,[t,c,received])
    if cutoff-900 not in accepted or cutoff-1800 not in bars:
        raise Unavailable('missing completed candles')
    if len(bars)<502:
        raise Unavailable('insufficient M15 history')
    return dict(format=FORMAT,symbol=code,ticker=ticker,source=SOURCE,received=received,
                market_time=stamp,sessions=periods,bars=[bars[t] for t in sorted(bars)[-4096:]])


def asof(data,code,cutoff,when):
    valid(data,code)
    t=int(cutoff.timestamp())
    a=when.timestamp()
    if not hours(t-1800,t+900) or not any(
        known<=a and start<=t-1800 and t+900<=end for start,end,known in data['sessions']):
        raise Unavailable('session gap or schedule unavailable at cutoff')
    eligible=[]
    for start,close,available in data['bars']:
        if start+INTERVAL>t or available>a:
            continue
        if available<start+INTERVAL:
            raise Unavailable('invalid publication timestamp')
        eligible.append((datetime.fromtimestamp(start,UTC),close))
    if not eligible or eligible[-1][0].timestamp()!=t-900:
        raise Unavailable('M15 close stale or not received by cutoff')
    return calculate(eligible,cutoff)


def refresh(code):
    path=path_for(ROOT,code)
    now=time.time()
    target=int(now)//900*900
    try:
        old=json.loads(path.read_bytes()) if path.is_file() else None
        if old:
            valid(old,code)
            if old['bars'][-1][0]==target-900:
                return 'current'
        span='1mo' if not old or now-old['received']>3*86400 else '5d'
        # Some short responses substitute currency-only tickers, e.g. CHF=X.
        # Retry that case with the longer window. Both responses must pass the
        # same explicit base/quote, market clock, timeframe and OHLC checks.
        for window in (("5d","1mo") if span=="5d" else ("1mo",)):
            response=requests.get(URL+code+'=X',params={'interval':'15m','range':window},
                              headers={'User-Agent':'Mozilla/5.0'},timeout=(4,10))
            response.raise_for_status()
            payload=response.json()['chart']
            if payload.get('error') or len(payload['result'])!=1:
                raise Unavailable('provider response error')
            series=payload['result'][0]
            if window=="5d" and series["meta"].get("symbol")!=code+"=X":
                continue
            data=merge(code,series,time.time(),old)
            break
        atomic_json(path,data)
        return 'updated'
    except Unavailable as exc:
        return str(exc)
    except Exception as exc:
        return type(exc).__name__


def main():
    os.umask(0o077)
    now=time.time()
    if not hours(now,now+1):
        print('FX weekly or holiday hold')
        return
    codes=sorted(FX)
    with ThreadPoolExecutor(max_workers=3) as pool:
        status=dict(zip(codes,pool.map(refresh,codes)))
    failed={k:v for k,v in status.items() if v not in ('current','updated')}
    atomic_json(ROOT/'health.json',dict(at=time.time(),checked=len(codes),failed=failed))
    print('M15 reference',len(codes)-len(failed),'/',len(codes),'current',failed,flush=True)


if __name__=='__main__':
    main()
