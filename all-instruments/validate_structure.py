"""Replay historical Discord alerts chronologically against reference prices. Offline only."""
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import combinations
import csv
import json
import gzip
import math

from validation_data import ROOT,CACHE,SPLIT,END,alerts,candles,stamp
from rebel_structure import NAMES, structure, aggregate, evaluate
from rebel_stop_risk import market

OUT = CACHE/'results'
HORIZON = 16
MARKETS=('XAUUSD','XAGUSD','Forex')


def write(name,rows):
    with (OUT/name).open('w',newline='',encoding='utf8') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def bernd_history():
    with gzip.open(CACHE/'bernd.gz') as f:
        history=sorted((stamp(t),signals) for t,signals in json.load(f))
    # Use the following scan start as a conservative availability time.
    return [t for t,_ in history[1:]],history[:-1]


def events():
    grouped=defaultdict(lambda: defaultdict(set))
    for t,s,side,ranks in alerts():
        grouped[s,t][side].update(r for r in ranks if r<=10)
    per_symbol=defaultdict(list)
    for (s,t),directions in sorted(grouped.items()):
        for side, ranks in directions.items():
            if not ranks:
                continue
            opposite = directions.get('SELL' if side=='BUY' else 'BUY',set())
            independent=ranks-opposite
            per_symbol[s].append((t,side,len(independent),min(independent or {99})))
    return per_symbol


def trade(bars, start, side, risk, cost):
    path=bars[start:start+HORIZON]
    if len(path)!=HORIZON or path[-1][0]-path[0][0] != (HORIZON-1)*900:
        return None
    entry=path[0][1]
    sign = 1 if side=='BUY' else -1
    for t,o,h,l,c in path:
        worst,best=sorted((sign*(h-entry)/risk,sign*(l-entry)/risk))
        if sign*(o-entry)/risk >= 2:
            gross=2.
            break
        if worst <= -1:
            gross=min(-1.,sign*(o-entry)/risk)
            break
        if best >= 2:
            gross=2.
            break
    else:
        gross=sign*(c-entry)/risk
    return t+900,gross-cost/risk


def replay(delay_bars=1):
    available, history=bernd_history()
    contracts=json.loads((ROOT/'input.json').read_bytes())['contracts']
    results=[]
    skipped=Counter()
    groups=events()
    for symbol,actions in groups.items():
        bars=candles(symbol)
        if not bars:
            continue
        spec=contracts[symbol+'.x']
        cost=(spec['ask']-spec['bid'])*1.25 + 0.10/(spec['point_usd']*.01)
        times=[r[0] for r in bars]
        frames={k:(sec,aggregate(bars,sec)) for k,sec in [('h1',3600),('h4',14400),('daily',86400)]}
        cutoffs={k:[r[0]+sec for r in rows] for k,(sec,rows) in frames.items()}
        cached={}
        for t,side,n,best in actions:
            # The most recent completed candle at alert time is withheld for feed delay.
            idx=bisect_right(times,t-t%900-900*(delay_bars+1))
            start=bisect_right(times,t)
            if idx<96 or start>=len(times) or times[start]-t>900 or t-times[idx-1]>=900*(delay_bars+2):
                skipped['missing quote or warmup']+=1
                continue
            if idx not in cached:
                data={'m15':bars[idx-96:idx]}
                for k,(sec,rows) in frames.items():
                    end=bisect_right(cutoffs[k],times[idx-1]+900)
                    data[k]=rows[max(0,end-96):end]
                cached[idx]=data,structure(data)
            data,detail=cached[idx]
            if 'm15' not in detail or 'daily' not in detail:
                skipped['insufficient daily history']+=1
                continue
            flags,_=evaluate(data,detail,side)
            if n>=2: flags.add('agree')
            if best<=3: flags.add('leader')
            latest=bisect_right(available,t)-1
            bernd_known=latest>=0 and t-history[latest][0]<=6*3600
            if bernd_known and [market(symbol)[1],'long' if side=='BUY' else 'short'] in history[latest][1]:
                flags.add('bernd')
            risk=1.5*detail['m15']['atr']
            base=trade(bars,start,side,risk,cost)
            delayed=trade(bars,start+1,side,risk,cost)
            if not base or not delayed:
                skipped['incomplete forward window']+=1
                continue
            if t<SPLIT and times[start]+(HORIZON+1)*900>=SPLIT:
                skipped['split embargo']+=1
                continue
            results.append(dict(market=symbol if symbol.startswith('XA') else 'Forex',symbol=symbol,
                    alert=t,entry=times[start],side=side,features=' '.join(sorted(flags)),rank=best,
                    traders=n,bernd_known=int(bernd_known),exit=base[0],net=base[1],cost=cost/risk,
                    delay_exit=delayed[0],delay_net=delayed[1],day=t//86400,period='test' if t>=SPLIT else 'train'))
    results.sort(key=lambda r:r['alert'])
    print('Coverage',len(results),skipped,flush=True)
    if delay_bars==1:
        (OUT/'coverage.json').write_text(json.dumps(dict(included=len(results),excluded=skipped),indent=2))
        write('alert_events.csv',results)
    return results


def rule_grid():
    yield ()
    for length in (1,2,3):
        for combo in combinations(NAMES,length):
            if 'm15' in combo and ('recent' in combo or 'repeat' in combo):
                continue
            yield combo


def select(rows,rule,delay=False):
    occupied={}
    kept=[]
    for r in rows:
        if not rule.issubset(r['flags']) or r['entry']+900*delay < occupied.get(r['symbol'],0):
            continue
        occupied[r['symbol']]=r['delay_exit'] if delay else r['exit']
        kept.append(r)
    return kept


def score(rows,field='net'):
    if not rows:
        return dict(n=0,days=0,win_pct=None,mean_r=None,total_r=0.,pf=None,dd_r=None,stress_r=None,lower=None)
    values=[r[field] for r in rows]
    avg=sum(values)/len(values)
    day=defaultdict(float)
    for r in rows:
        day[r['day']]+=r[field]-avg
    se=math.sqrt(sum(v*v for v in day.values())*len(day)/max(1,len(day)-1))/len(rows)
    gain=sum(max(v,0) for v in values)
    loss=sum(max(-v,0) for v in values)
    peak=equity=dd=0
    for r in sorted(rows,key=lambda x:x['exit']):
        equity+=r[field];peak=max(peak,equity);dd=max(dd,peak-equity)
    return dict(n=len(rows),days=len(day),win_pct=round(100*sum(v>0 for v in values)/len(values),2),
                mean_r=round(avg,5),total_r=round(sum(values),4),pf=round(gain/loss,3) if loss else None,
                dd_r=round(dd,3),stress_r=round(avg-sum(r['cost'] for r in rows)/len(rows),5),
                lower=round(avg-1.96*se,5))


def interval(rows):
    import numpy as np
    if len(set(r['day'] for r in rows))<2:
        return [None,None]
    d=defaultdict(list)
    for r in rows: d[r['day']].append(r['net'])
    totals=np.array([sum(v) for v in d.values()])
    counts=np.array([len(v) for v in d.values()])
    indices=np.random.default_rng(20261216).integers(len(d),size=(5000,len(d)))
    draws=totals[indices].sum(axis=1)/counts[indices].sum(axis=1)
    return np.quantile(draws,[.025,.975]).round(4).tolist()


def test_rules(rows):
    for row in rows:row['flags']=set(row['features'].split())
    trials=[]
    summary={}
    selected=[]
    for group in MARKETS:
        data=[r for r in rows if r['market']==group]
        train=[r for r in data if r['period']=='train']
        test=[r for r in data if r['period']=='test']
        candidates=[]
        for rule in rule_grid():
            a=score(select(train,set(rule)))
            candidates.append((rule,a))
        # Freeze a single finalist per market before evaluating December.
        eligible=[(rule,a) for rule,a in candidates if rule and a['n']>=20 and a['days']>=10]
        # No qualifying rule means the unfiltered baseline only. Never lower the sample gate.
        winner,fit=max(eligible,key=lambda pair:(pair[1]['lower'],-len(pair[0]),pair[1]['n']),
                       default=candidates[0])
        for rule,a in candidates:
            trials.append(dict(market=group,rule='+'.join(rule) or 'All',selected=rule==winner,**a))
        chosen=select(test,set(winner))
        hold=score(chosen)
        hold['interval']=interval(chosen)
        hold['delay_r']=score(select(test,set(winner),True),'delay_net')['mean_r']
        base=score(select(test,set()))
        ok=bool(eligible and fit['lower']>0 and hold['n']>=20 and hold['days']>=8 and
                hold['interval'][0]>0 and hold['stress_r']>0 and (hold['delay_r'] or 0)>0
                and hold['mean_r']>base['mean_r'])
        summary[group]=dict(rule=list(winner),eligible=len(eligible),fit=fit,test=hold,baseline=base,
                            status='paper candidate' if ok else 'unconfirmed')
        print(group,summary[group],flush=True)
        for r in chosen:
            selected.append({k:v for k,v in r.items() if k!='flags'})
    write('training_grid.csv',trials)
    write('holdout_trades.csv',selected)
    (OUT/'validation.json').write_text(json.dumps(summary,indent=2))
    return summary


def timing_checks(summary):
    checks=[]
    for lag in (0,1,2):
        events_lag=replay(lag)
        for row in events_lag:
            row['flags']=set(row['features'].split())
        for group in MARKETS:
            rows=[r for r in events_lag if r['period']=='test' and r['market']==group]
            rule=set(summary[group]['rule'])
            checks.append(dict(market=group,lag_minutes=lag*15,**score(select(rows,rule))))
    write('quote_delay.csv',checks)


if __name__=='__main__':
    OUT.mkdir(parents=True,exist_ok=True)
    timing_checks(test_rules(replay()))
