"""Rebel leaderboard research. Quotes only. No order routing or order copying."""
from collections import Counter
from datetime import datetime,timezone,timedelta
from decimal import Decimal, ROUND_CEILING, InvalidOperation
from pathlib import Path
import json,math,hashlib
import trader_rank

TOP=150
MIN_FX_CLOSES=20
MIN_LOSSES=5
B_MIN_FX_CLOSES=10
B_MIN_LOSSES=3
C_MIN_CLOSES=5
C_MIN_DAYS=3
C_MIN_PF=2.0
C_MIN_GAIN=10
MIN_ACTIVE_DAYS=5
MAX_LOSS=Decimal('5.00')
FEE=Decimal('.10')
FX=frozenset(("EURUSD GBPUSD AUDUSD NZDUSD USDJPY USDCAD USDCHF EURGBP EURJPY EURAUD EURCAD "
              "EURCHF EURNZD GBPJPY GBPAUD GBPCAD GBPCHF GBPNZD AUDJPY AUDCAD AUDCHF AUDNZD "
              "NZDJPY NZDCAD NZDCHF CADJPY CADCHF CHFJPY").split())
QUOTES=Path.home()/".config"/"rebel-fx-quotes.json"
BOARD=Path(__file__).with_name('rebel50.json')
IST=timezone(timedelta(hours=5,minutes=30))
MAX_AGE=180

def fx(symbol):
    return str(symbol).upper().replace('/','').strip()

def prices(now,path=QUOTES,reference_path=None):
    """A fresh broker row wins per pair, even if it subsequently fails validation."""
    from rebel_fx_reference import read
    quotes=read(now,reference_path)
    try:
        data=json.loads(path.read_bytes())
        if data.get('model')=='fp_fx_001' and 0<=now-data['timestamp']<=MAX_AGE and isinstance(data['quotes'],dict):
            for symbol,q in data["quotes"].items():
                if symbol not in FX or not isinstance(q,dict):continue
                if isinstance(q.get('at'),(float,int)) and -3<=now-q['at']<=MAX_AGE:
                    quotes[symbol]=dict(q,source='MT5')
    except (KeyError,ValueError,OSError,AttributeError,TypeError):pass
    return quotes


def allowance(q,bid,ask):
    if ask<bid:raise ValueError
    if q.get('source')=='FXCM':
        if ask==bid:raise ValueError
        return max(amount(q['buffer']),(ask-bid)*Decimal("1.5"))
    if q.get('source','MT5')!='MT5':raise ValueError
    return ask-bid


def amount(raw):
    x=Decimal(str(raw).replace(',',''))
    if not x.is_finite() or not 0<x<10**8:raise ValueError
    return x

def estimate(p,quotes,now):
    """Conservative upper estimate at the original price and current executable side."""
    symbol=fx(p.get('symbol'))
    if symbol not in FX:return 'outside FX',None
    try:
        entry=amount(p['entry'])
        stop=amount(p['stop_loss'])
        side={'BUY':1,'SELL':-1}[p['direction'].upper().split()[0]]
    except (KeyError,ValueError,InvalidOperation,AttributeError,IndexError):return 'missing entry or stop',None
    distance=(entry-stop)*side
    if distance<=0:return 'stop already moved past entry',None
    try:
        q=quotes[symbol]
        ref=q.get('source')=='FXCM'
        if not -3<=now-q['at']<=(90 if ref else MAX_AGE) or q['minimum']!=.01:return 'unverified quote',None
        bid,ask,unit=map(amount,(q["bid"],q["ask"],q["price_usd"]))
        if ask<bid or not math.isfinite(q['stops']) or q['stops']<0:return 'unverified quote',None
        if symbol.startswith("USD"):unit=max(unit,Decimal(1000)/stop)
        if symbol.endswith("USD"):unit=max(unit,Decimal(1000))
        spread=allowance(q,bid,ask)
        price=ask if side==1 else bid
        gap=(price-stop)*side
        if p.get("status")=="OPEN":
            if gap-spread<=Decimal(str(q["stops"])):return "stop reached",None
            distance=max(distance,gap)
        elif p.get("status")=="PENDING":
            kind=' '.join(p["direction"].upper().split()[1:])
            if kind not in ('LIMIT','STOP') or (price-entry)*side*(1 if kind=='LIMIT' else -1)<=Decimal(str(q["stops"])):
                return 'entry no longer resting',None
        else:return 'inactive',None
        if p.get("take_profit") not in (None,"N/A","",0,"0","0.0000","0.00000"):
            target=amount(p["take_profit"])
            if side*(target-entry)<=0 or (p['status']=='OPEN' and side*(target-price)<=0):
                return "target invalid or reached",None
        loss=((distance+spread)*unit+FEE).quantize(Decimal('.01'),rounding=ROUND_CEILING)
        if ref and loss>=MAX_LOSS:return 'reference at or above $5',float(loss)
        return ('over $5' if loss>MAX_LOSS else 'eligible'),float(loss)
    except (TypeError,InvalidOperation,ValueError,KeyError,OverflowError):return 'unverified quote',None

def fx_mark(positions, quotes, now):
    """Estimated USD floating P/L for open FX only. Never substitute mixed-account UPL."""
    total=Decimal(0)
    seen=set()
    for p in positions:
        symbol=fx(p['Symbol'])
        if symbol not in FX or p['Status']=='PENDING':continue
        if p['Status']!='OPEN' or p['Order number'] in seen:raise ValueError
        seen.add(p['Order number'])
        q=quotes[symbol]
        if not -3<=now-q['at']<=(90 if q.get('source')=='FXCM' else MAX_AGE):raise ValueError
        bid,ask,unit=map(amount,(q['bid'],q['ask'],q['price_usd']))
        if ask<bid:raise ValueError
        side={'BUY':1,'SELL':-1}[p['Direction']]
        total+=side*((bid if side==1 else ask)-amount(p['Open price']))*amount(p['Volume'])*unit/1000
    return float(total)


def historical_fit(row,quotes,now):
    """Reported stop distance, priced at the current 0.01-lot spread. No fill inference."""
    try:
        symbol=fx(row['Symbol'])
        q=quotes[symbol]
        ref=q.get('source')=='FXCM'
        if symbol not in FX or q['minimum']!=.01 or not -3<=now-q['at']<=(90 if ref else MAX_AGE):
            return False
        entry,stop=amount(row['Open price']),amount(row['Stop loss'])
        distance=(entry-stop)*{'BUY':1,'SELL':-1}[row['Direction']]
        if distance<=0:return False
        unit=amount(q['price_usd'])
        if symbol.startswith('USD'):unit=max(unit,Decimal(1000)/stop)
        if symbol.endswith('USD'):unit=max(unit,Decimal(1000))
        spread=allowance(q,amount(q['bid']),amount(q['ask']))
        risk=((distance+spread)*unit+FEE).quantize(Decimal('.01'),rounding=ROUND_CEILING)
        return risk<MAX_LOSS if ref else risk<=MAX_LOSS
    except (KeyError,TypeError,ValueError,InvalidOperation,OverflowError):
        return False


def qualifying_close(trader,closed,source,quotes,now):
    """One completed FX ticket with a loss-side stop in the source competition."""
    try:
        gain=float(trader['profit'])+float(trader['upl'])
        if not math.isfinite(gain) or gain<=0:return None
        date=datetime.strptime(source,'%H:%M %d.%m.%Y').date()
    except (TypeError,KeyError,ValueError,OverflowError):
        return None
    for row in closed:
        if not row.get('Order number') or str(row.get('Status')).upper() not in ('WIN','LOSS','CLOSED'):
            continue
        end=_time(row.get('Closed at'))
        if (end and end.timestamp()<=now and end.date()<=date and
                (end.year,end.month)==(date.year,date.month) and historical_fit(row,quotes,now)):
            return row
    return None


def grade(stats):
    """Keep A/B eligibility intact. Only the shorter C history requires zero overlap."""
    if not ((stats.get('pf') or 0)>=1.50 and
            (stats.get('adjusted') or 0)>=1.20 and (stats.get('sharpe') or 0)>=.20 and
            stats.get('win_rate') is not None and stats['win_rate']<1):
        return None
    closes,losses=stats.get('closes') or 0,stats.get('losses') or 0
    days=stats.get('active_days') or 0
    if days>=MIN_ACTIVE_DAYS:
        if closes>=MIN_FX_CLOSES and losses>=MIN_LOSSES:return 'A'
        if closes>=B_MIN_FX_CLOSES and losses>=B_MIN_LOSSES:return 'B'
    if (days>=C_MIN_DAYS and closes>=C_MIN_CLOSES and losses>=1 and
            stats['pf']>=C_MIN_PF and (stats.get('gain_pct') or 0)>=C_MIN_GAIN and
            stats.get('unsafe_adds')==0 and stats.get('overlaps')==0 and stats.get('sl_fraction')==1 and
            stats.get('targets')==closes and (stats.get('tp_wins') or 0)>=1 and
            (stats.get('wins') or 0)>=3 and (stats.get('fixed_pf') or 0)>=1.5):
        return 'C'
    # W is a separate early observation list. Never displace an A/B/C qualifier.
    if (days>=2 and closes>=5 and losses>=1 and stats.get('sl_fraction')==1 and
            stats.get('targets')==closes and stats.get('unsafe_adds')==0 and
            (stats.get('fixed_pf') or 0)>=1.5 and (stats.get('within_budget') or 0)>=1):
        return 'W'
    return None


def passes(stats):
    return grade(stats) is not None


def grade_label(value):
    if value=='A':return '🟢 **GRADE A**'
    if value=='B':return '🟡 **GRADE B · OBSERVATION ONLY**'
    if value=='C':return '🔵 **GRADE C · OBSERVATION ONLY**'
    if value=='W':return '👁 **WATCH · OBSERVATION ONLY**'
    if value=='U':return '**U · UNGRADED · OBSERVATION ONLY**'
    return ''


def exposure(rows,current=()):
    """Replay open intervals, comparing adds against the still-open weighted entry."""
    from pf_priority import _price
    prior={}
    groups=doubles=overlaps=unsafe=targets=tp_wins=wins=0
    gains=losses=Decimal(0)
    try:
        def instant(v):
            dt=datetime.fromisoformat(v.replace('Z','+00:00'))
            if dt.tzinfo is None:raise ValueError
            return dt.timestamp()
        events=[(instant(r['Entry time']),instant(r['Closed at']),r) for r in rows]
        for r in current:
            if fx(r['Symbol']) in FX and r['Status']=='OPEN':
                events.append((instant(r.get('Filled at') or r['Entry time']),math.inf,r))
        for start,end,r in sorted(events,key=lambda x:x[0]):
            if start>end:raise ValueError
            side={'BUY':1,'SELL':-1}[r['Direction']]
            k=fx(r['Symbol']),side
            price,size=amount(r['Open price']),amount(r['Volume'])
            held=[lot for lot in prior.get(k,[]) if lot[0]>start]
            if held:
                overlaps+=1
                # Compare prices before rounding to pips. Do not include exited tickets.
                underwater=side*sum((price-p)*v for _,p,v in held)<0
                doubled=size>=2*held[-1][2]
                if underwater and doubled:doubles+=1
                if underwater and (doubled or not _price(r.get('Stop loss'))):unsafe+=1
            elif end!=math.inf:
                groups+=1
            held.append((end,price,size))
            prior[k]=held
            if end==math.inf:continue
            pnl=Decimal(str(r['P/L']).replace(',','').replace('$',''))*1000/size
            if pnl>0:
                wins+=1
                gains+=pnl
            else:losses-=pnl
            tp=_price(r.get('Take profit'))
            if tp and side*(tp-price)>0:
                targets+=1
                exit_price=_price(r.get('Close price'))
                if pnl>0 and exit_price and side*(exit_price-tp)>=0:tp_wins+=1
        return dict(groups=groups,adverse_doubles=doubles,overlaps=overlaps,unsafe_adds=unsafe,
                    targets=targets,tp_wins=tp_wins,wins=wins,fixed_pf=float(gains/losses) if losses else None)
    except (KeyError,TypeError,ValueError,AttributeError,InvalidOperation,OverflowError):
        return dict(groups=None,adverse_doubles=None,unsafe_adds=None)


def gain_pct(value):
    try:
        n=float(str(value).strip().rstrip('%'))
        return n if math.isfinite(n) else None
    except (TypeError,ValueError):
        return None


def fx_performance(result, source, quotes, now):
    import pf_priority
    import trader_rank
    try:
        date=datetime.strptime(source,'%H:%M %d.%m.%Y').date().isoformat()
        closed={}
        for r in result['closed']:
            if fx(r['Symbol']) not in FX or str(r.get('Status')).upper() in ('CANCELLED','CANCELED','EXPIRED'):
                continue
            day=trader_rank.utc_day(r['Closed at'])
            if day[:7]!=date[:7] or day>date:continue
            key=r['Order number']
            if not key or closed.get(key,r)!=r:return {}
            closed[key]=r
        if any(x['Order number'] in closed for x in result['current']):return {}
        try:
            floating=fx_mark(result['current'],quotes,now)
        except (KeyError,ValueError,TypeError,InvalidOperation,OverflowError):
            floating=None
        perf=pf_priority.performance(dict(trader=dict(upl=floating or 0),closed=list(closed.values())),source)
        if not perf or perf['closes']!=len(closed):return {}
        if floating is None:perf['adjusted']=None
        count=sum(bool(pf_priority._price(r.get('Stop loss'))) for r in closed.values())
        perf.update(sl_fraction=count/len(closed) if closed else None,fx_float=floating,
                    within_budget=sum(historical_fit(r,quotes,now) for r in closed.values()),
                    gain_pct=gain_pct(result.get('trader',{}).get('gain')),
                    **exposure(closed.values(),result['current']))
        perf['qualifies']=passes(perf)
        return perf
    except (KeyError,TypeError,ValueError,AttributeError,OverflowError):
        return {}


def leaders(traders, *, broad=False):
    eligible={}
    observations={}
    early={}
    ungraded={}
    for name,t in traders.items():
        s=t['performance']
        s['gain_pct']=gain_pct(t.get('gain'))
        tier=s.get('grade') if broad and t.get('deferred') else grade(s)
        if broad:
            # The collector supplies the dated FX pool, including low-sample traders.
            tier=(tier or 'U') if t.get('fx_member') else None
        s.update(place=None,score=None,shortlist=None,grade=tier,qualifies=tier is not None)
        if tier=='U':ungraded[name]=t
        elif tier=='W':early[name]=t
        elif tier=='C':observations[name]=t
        elif s['qualifies']:eligible[name]=t
    trader_rank.rank(eligible,metric='pf')
    # Every qualifying trader joins. C ranks separately so it cannot move A/B scores.
    trader_rank.rank(observations,metric='pf')
    for t in observations.values():
        t['performance']['place']+=len(eligible)
    trader_rank.rank(early,metric='pf')
    for t in early.values():
        t['performance']['place']+=len(eligible)+len(observations)
    for i,t in enumerate(sorted(ungraded.values(),key=lambda t:t['rank']),1):
        t['performance']['place']=len(eligible)+len(observations)+len(early)+i
    rows=[]
    for name,t in sorted(traders.items(),key=lambda item:(item[1]['performance']['place'] or len(traders)+1,item[1]['rank'])):
        s=t['performance']
        s['shortlist']=s['place']
        rows.append(dict(name=name,rank=t['rank'],gain=t.get('gain'),eligible=s['qualifies'],
          account_key=t.get('account_key'),deferred=t.get('deferred',False),
          history_verified=t.get('history_verified',True),**{k:s.get(k) for k in
          ('place','shortlist','grade','score','pf','adjusted','win_rate','sharpe','closes','active_days','losses',
           'sl_fraction','groups','adverse_doubles','overlaps','unsafe_adds','gain_pct',
           'targets','tp_wins','wins','fixed_pf','within_budget','evidence')}))
    return rows

def load_board():
    """Last atomically published scan. No proven membership means a new cutoff."""
    try:
        board=json.loads(BOARD.read_bytes())
        return board if isinstance(board,dict) else {}
    except (OSError,ValueError):
        return {}


def _time(value):
    if not isinstance(value,str):return None
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        if dt.tzinfo is not None:return dt.astimezone(timezone.utc)
    except (ValueError,OverflowError):
        pass
    return None


def account_key(account,source):
    # Do not infer identity from a display name or public rank.
    if account is None or not str(account).strip():return None
    month=datetime.strptime(source,"%H:%M %d.%m.%Y").strftime("%Y-%m")
    return hashlib.sha256(f"{month}/{account}".encode()).hexdigest()


def _admissions(report,shortlist,previous):
    # Only uninterrupted qualification survives. This also covers failed reads,
    # competition rollover, a lost board, and the first scan after upgrading.
    completed=_time(report['completed_at'])
    prior=_time(previous.get('completed_at'))
    saved=previous.get('shortlist_since')
    if not isinstance(saved,dict):saved={}
    admissions={}
    for name in shortlist:
        trader=report['traders'][name]
        account=trader.get('account_key')
        if not account or completed is None:continue
        start=_time(saved.get(account))
        if not (start and prior and start<=prior<=completed):
            start=completed
        admissions[account]=start.isoformat()
    return admissions


def _after_admission(position,since,completed):
    cutoff=_time(since)
    opened=_time(position.get('opened_at'))
    end=_time(completed)
    if not cutoff or not opened or not end or not cutoff<opened<=end:return False
    # A pending order cannot become new just because activation changed its date.
    times=position.get('detected_utc')
    if not isinstance(times,dict) or position.get('status') not in times:return False
    for value in times.values():
        seen=_time(value)
        if seen is None or not cutoff<seen<=end:return False
    return True


def c_ticket_ok(report,key):
    """Do not alert on missing targets or stacked open/pending C tickets."""
    from pf_priority import _price
    name=key.rsplit('_',1)[0]
    if report.get('fx_pool'):
        # Grade is descriptive. Apply the same pair constraint to everyone.
        p=report['masters'][key]
        return not any(other!=key and other.rsplit('_',1)[0]==name and
                       item.get('status') in ('OPEN','PENDING') and fx(item.get('symbol'))==fx(p['symbol'])
                       for other,item in report['masters'].items())
    if report['traders'][name]['performance'].get('grade') not in ('C','W'):return True
    p=report['masters'][key]
    if not _price(p.get('take_profit')):return False
    return not any(other!=key and other.rsplit('_',1)[0]==name and
                   item.get('status') in ('OPEN','PENDING') and fx(item.get('symbol'))==fx(p['symbol'])
                   for other,item in report['masters'].items())


def no_stop_watch(report,key):
    """Only a clearly missing stop qualifies. Invalid prices are not watch events."""
    if report.get('fx_pool'):return False
    p=report['masters'][key]
    tier=report['traders'][key.rsplit('_',1)[0]]['performance'].get('grade')
    if (tier not in ('A','B') or p.get('status')!='OPEN' or fx(p.get('symbol')) not in FX
            or p.get('direction') not in ('BUY','SELL')):return False
    try:
        amount(p['entry'])
        stop=p.get('stop_loss')
        return stop in (None,'','N/A') or Decimal(str(stop))==0
    except (KeyError,TypeError,ValueError,InvalidOperation):
        return False


def build(report,seen,quotes,*,previous=None,active=None):
    stamp=datetime.fromisoformat(report['completed_at']).timestamp()
    rows=leaders(report["traders"],broad=bool(report.get('fx_pool')))
    shortlist={t['name']:t['shortlist'] for t in rows if t['shortlist']}
    admissions=_admissions(report,shortlist,previous or {})
    filtered=Counter()
    new=[]
    watches=[]
    for key,p in report["masters"].items():
        name=key.rsplit('_',1)[0]
        if name not in report['checked_traders'] or p['status'] not in ('OPEN','PENDING'):continue
        if name not in shortlist:
            filtered["outside shortlist"]+=1
            continue
        account=report['traders'][name].get('account_key')
        since=admissions.get(account)
        if not _after_admission(p,since,report['completed_at']):
            filtered['before qualification or unverified time']+=1
            continue
        if not c_ticket_ok(report,key):
            filtered['duplicate pair' if report.get('fx_pool') else 'C/W needs target and single ticket per pair']+=1
            continue
        state,cost=estimate(p,quotes,stamp)
        p.update(sl_state='OK' if state=='eligible' else state,sl_usd=cost,priority=False)
        watch_only=state=='missing entry or stop' and no_stop_watch(report,key)
        if state!='eligible' and not watch_only:
            filtered[state]+=1
            continue
        ident=key+('_NO_SL' if watch_only else '_'+p['status'])
        if ident in seen:
            filtered['previously seen']+=1
            continue
        try:
            when=datetime.fromisoformat(p['opened_at'].replace('Z','+00:00'))
            if when.tzinfo is None or not 0<=stamp-when.timestamp()<=900:raise ValueError
        except (ValueError,KeyError,TypeError,AttributeError):
            filtered["old or undated"]+=1
            continue
        if watch_only:
            p.update(sl_usd=None,sl_source='WATCH',sl_state='No SL')
            watches.append((shortlist[name],key))
        else:
            p['sl_source']=quotes[fx(p['symbol'])].get('source','MT5')
            p['after_watch']=key+'_NO_SL' in seen
            new.append((shortlist[name],cost,key))
    # Reserve pairs with a previously alerted open or resting order, including other
    # traders. Allow the same ticket to fill or receive its first valid stop.
    occupied={}
    for k,w in (active or {}).items():
        if k not in report.get('closed',{}):
            occupied.setdefault(fx(w.get('symbol')),set()).add(k)
    for k,p in report['masters'].items():
        if p.get('status') in ('OPEN','PENDING') and any(k+suffix in seen for suffix in ('_OPEN','_PENDING','_NO_SL')):
            # An invalidated queued alert from a prior admission is not an active
            # exposure. Delivered positions remain reserved independently above.
            account=report['traders'].get(k.rsplit('_',1)[0],{}).get('account_key')
            if active is not None and account in admissions and not _after_admission(p,admissions[account],report['completed_at']):
                continue
            occupied.setdefault(fx(p.get('symbol')),set()).add(k)
    keys=[]
    for _,_,k in sorted(new):
        pair=fx(report['masters'][k]['symbol'])
        if occupied.get(pair,set())-{k}:
            filtered['pair already alerted']+=1
            continue
        occupied[pair]={k}
        keys.append(k)
    watch_keys=[k for _,k in sorted(watches)]
    seen.update(k+'_NO_SL' for k in watch_keys)
    seen.update(k+'_'+report["masters"][k]["status"] for k in keys)
    available=sum(1 for symbol,q in quotes.items() if symbol in FX and isinstance(q,dict) and
                  isinstance(q.get("at"),(float,int)) and -3<=stamp-q["at"]<=MAX_AGE)
    refs=sum(1 for k,q in quotes.items() if k in FX and isinstance(q,dict) and q.get('source')=='FXCM'
             and isinstance(q.get('at'),(float,int)) and -3<=stamp-q['at']<=90)
    board=dict(shortlist_since=admissions,reference_quotes=refs,broker_quotes=available-refs,completed_at=report['completed_at'],source=report["source_updated_at"],
         checked=len(rows),selected=report["selected_count"],ranked=sum(bool(t["place"]) for t in rows),
         rows=rows,filtered=dict(filtered),qualified=sum(t['eligible'] for t in rows),eligible=len(shortlist),quotes=available,detected=len(keys),
         unavailable=[dict(rank=e['rank'],name=e['name']) for e in report.get('errors',[])])
    board['watch_only']=len(watch_keys)
    if report.get('fx_pool'):
        board.update(fx_pool=report['fx_pool'],ungraded=sum(t['grade']=='U' for t in rows),
                     checked=report['fx_pool']['fresh'],ranked=sum(t['score'] is not None for t in rows))
    board['screened_out']=report.get('screened_out',0)
    board['cached_below']=report.get('cached_below',0)
    board['checked']+=board['screened_out']
    board['observations']=sum(t['grade']=='W' for t in rows)
    board['observation_alerts']=sum(report['traders'][k.rsplit('_',1)[0]]['performance']['grade']=='W' for k in keys)
    report.update(affordable=board,fx_keys=keys,watch_keys=watch_keys,ranking=True,signals=[{'event':k} for k in keys],
            pf_view=dict(research=True,budget=5.0,asof=report['completed_at']))
    return board

def recheck(report, now, *, latest):
    """Fail closed on delayed sends and newly widened spreads, including retries."""
    stamp=now.timestamp()
    quotes=prices(stamp)
    keys=[]
    revised=False
    watches=[]
    old_watches=report.get('watch_keys',[])
    for key in report['fx_keys']+old_watches:
        pos=report['masters'][key]
        account=report['traders'].get(key.rsplit('_',1)[0],{}).get('account_key')
        original=report['affordable'].get('shortlist_since')
        live=latest.get('shortlist_since')
        if not account or not isinstance(original,dict) or not isinstance(live,dict):continue
        since=original.get(account)
        if live.get(account)!=since or not _after_admission(pos,since,report['completed_at']):continue
        if key in old_watches:
            age=stamp-_time(pos['opened_at']).timestamp()
            if (0<=age<=900 and no_stop_watch(report,key) and
                    latest.get('completed_at')==report['completed_at']):
                watches.append(key)
            continue
        if not c_ticket_ok(report,key):continue
        if ((report.get('fx_pool') or report['traders'][key.rsplit('_',1)[0]]['performance'].get('grade')=='W') and
                latest.get('completed_at')!=report['completed_at']):continue
        state,cost=estimate(pos,quotes,stamp)
        age=stamp-datetime.fromisoformat(pos['opened_at'].replace('Z','+00:00')).timestamp()
        if state=='eligible' and 0<=age<=900:
            source=quotes[fx(pos['symbol'])].get('source','MT5')
            prev=pos.get('sl_source','MT5')
            # Prefer the newly verified broker cost over any earlier reference.
            value=cost if source!=prev else max(pos['sl_usd'],cost)
            revised |= prev!=source or pos['sl_usd']!=value
            pos.update(sl_source=source,sl_usd=value)
            keys.append(key)
    revised |= watches!=old_watches
    delivery=report.get('delivery',{})
    if delivery.get('next'):
        # Never repeat a sent batch after prices or sources change.
        if keys!=report['fx_keys'] or revised:
            delivery['next']=len(delivery['batches'])
            report.update(fx_keys=[],watch_keys=[],signals=[])
        return
    if keys!=report['fx_keys'] or revised:
        report.pop('delivery',None)
        report.update(fx_keys=keys,watch_keys=watches,signals=[dict(event=k) for k in keys])

def table(headers, rows, right=()):
    """One Discord code block with aligned, unbroken values and a shared header."""
    from unicodedata import east_asian_width, combining
    def width(s):
        return sum(2 if east_asian_width(c) in ('F','W') else 0 if combining(c) else 1 for c in s)
    data=[[str(x).replace(chr(96),'').replace('\n',' ').replace('\r',' ').strip() for x in r]
          for r in (headers,*rows)]
    widths=[max(width(v) for v in col) for col in zip(*data)]
    def pad(i,v):
        space=' '*(widths[i]-width(v))
        return space+v if i in right else v+space
    lines=[' '.join(pad(i,v) for i,v in enumerate(r)).rstrip() for r in data]
    return '```text\n'+'\n'.join(lines)+'\n```'


def _metric(value, fmt, *, percent_points=False):
    """The leaderboard already reports percentage points. FX win rate is a fraction."""
    try:
        if percent_points and isinstance(value,str):
            value=value.strip().removesuffix('%')
        n=float(value)
        if not math.isfinite(n) or abs(n)>=1e9:
            return '—'
        return format(n,fmt)+('%' if percent_points else '')
    except (ValueError,TypeError,OverflowError):
        return '—'


def trader_stats(trader):
    """Snapshot from the qualifying scan. Never infer gain from an individual ticket."""
    perf=trader.get('performance') or {}
    stats=dict(gain=trader.get('gain'),win_rate=perf.get('win_rate'),pf=perf.get('pf'))
    if trader.get('fx_member'):
        stats.update(sharpe=perf.get('sharpe'),closes=perf.get('closes'),history_verified=trader.get('history_verified',True))
    if perf.get('unsafe_adds'):stats['unsafe_adds']=perf['unsafe_adds']
    return stats


def stats_line(stats, label='At alert'):
    stats=stats or {}
    gain=_metric(stats.get('gain'),'.2f',percent_points=True)
    win=_metric(stats.get('win_rate'),'.1%')
    pf=_metric(stats.get('pf'),'.2f')
    warning=f"  Flagged adds {stats['unsafe_adds']}" if stats.get('unsafe_adds') else ''
    extra=(f"  SR {_metric(stats.get('sharpe'),'.2f')}  N {stats.get('closes') or 0}"
           if 'sharpe' in stats else '')
    if stats.get('history_verified') is False:return f'{label}  Gain {gain}  FX history awaiting refresh'
    return f'{label}  Gain {gain}  Win {win}  PF {pf}'+extra+warning


def rank_text(board, *, compact=False):
    rows=[]
    for t in board['rows']:
        if not t['shortlist']:continue
        tier=t.get('grade') or grade(t) or '-'
        rows.append([t['shortlist'],tier+('*' if t.get('deferred') else ''),t['rank'],_short_name(t['name']),
                     _metric(t.get('gain'),'.2f',percent_points=True),
                     _metric(t.get('win_rate'),'.1%'),_metric(t.get('pf'),'.2f'),
                     _metric(t.get('sharpe'),'.2f'),t.get('closes') if t.get('closes') is not None else '—',_metric(t.get('score'),'.1f')])
    when=datetime.fromisoformat(board['completed_at']).astimezone(IST)
    parts=[f"{when:%d %b %H:%M IST} · {board['checked']}/{board['selected']} checked · {board['ranked']} scored",
           table(['#','Gr','RF','Trader','Gain','Win','PF','SR','N','Score'],rows,(0,2,4,5,6,7,8,9)) if rows else 'No traders qualified.']
    if board.get('fx_pool'):
        pool=board['fx_pool']
        parts[0]=f"{when:%d %b %H:%M IST} · {pool['total']} enrolled · {pool['fresh']} fresh reads · {pool['missing']} unavailable"
        if pool.get('dynamic'):
            parts[0]=f"{when:%d %b %H:%M IST} · {pool['total']} eligible · {pool['fresh']} fresh reads · {pool['pending']} awaiting screening"
        if board.get('archived'):
            parts[0]=f"**Historical example · {when:%d %b %H:%M IST} · Awaiting automatic screening**"
        parts.append('W = early watch · U = ungraded observation · * = waiting for next read · — = unavailable')
        if board.get('absent'):
            parts.append('Unavailable · '+', '.join(_short_name(n).strip() for n in board['absent']))
        if not compact:
            parts.append('Automatic selection · Positive account gain and at least one closed FX ticket this month with a stop inside the $5 budget. No grade minimum.')
            parts.append('FX only · Grades describe FX history. U includes small samples or lower scores. '
                         'All new observations require a valid SL, fresh quote, 0.01 lot, ≤ $5 estimated risk, age ≤15 min and no duplicate pair. No orders placed.')
            parts.append('A/B/C/W retain the original performance thresholds. Gain includes other markets. Win, PF and daily SR use FX only. N = closed FX trades. RF = public rank.')
        return '\n'.join(parts)
    if board.get('screened_out'):
        parts.append(f"{board['checked']-board['screened_out']} full reads · {board['screened_out']} below 5 FX closes ({board['cached_below']} cached counts)")
    if board.get('observations'):
        parts.append(f"W · {board['observations']} on early watch · Observation only · Automatic promotion to A/B/C")
    if not compact:
        parts.append(table(['Grade','FX closes','Days','Losses','Use'],[
            ['A',MIN_FX_CLOSES,MIN_ACTIVE_DAYS,MIN_LOSSES,'Research'],
            ['B',B_MIN_FX_CLOSES,MIN_ACTIVE_DAYS,B_MIN_LOSSES,'Observation only'],
            ['C',C_MIN_CLOSES,C_MIN_DAYS,1,'Observation only'],
            ['W',5,2,1,'Early watch only']],(1,2,3)))
        parts.append(table(['PF','Adj PF','Daily SR','New SL','Max age','Risk'],[
            ['≥1.50','≥1.20','≥0.20','Required','15 min','$5']],(0,1,2,3,4,5)))
        parts.append('Every new alert requires a valid stop. A/B openings without SL get a separate watch-only notice with unknown risk. Flagged adds increased a losing position without a reported SL or at ≥2× the prior size.\n'
                     'C only · Gain ≥10% · PF ≥2 · PF at 0.01 lot ≥1.5 · 3 wins including 1 at or beyond TP. '
                     'All closes require SL and TP. No same-side overlap per pair. New C/W alerts require TP and one ticket per pair.\n'
                     'W · All FX closes show SL and favourable TP. Fixed PF ≥1.5, no flagged adds, at least one historical stop within budget. Ranked separately after C. One priced alert per active pair.')
        parts.append(table(['Quotes','MT5','Reference','Lot','Eligible'],[
            [f"{board['quotes']}/28",board.get('broker_quotes',board['quotes']),board.get('reference_quotes',0),'0.01',board['ranked']]],(0,1,2,3,4)))
        parts.append('Gain = Rebel account including open P/L. Win and PF = closed FX trades this month.\n'
                     'RF = public rank · N = FX closes · Days = complete active UTC days.\n'
                     'Score weights · PF 40% · Win 20% · SR 40%. C ranked separately after A/B. Only new orders after shortlisting. Stops at entry unverified.')
    return '\n'.join(parts)


def rank_pages(board, *, show_rules=False):
    """Keep complete rows and repeat headers. Only the final page needs the rules."""
    if not board.get('fx_pool'):
        import rebel_snapshot
        if rebel_snapshot.enabled() and (rebel_snapshot.ROOT/'enrollment.json').exists():
            board=rebel_snapshot.enrollment()
    rows=[r for r in board['rows'] if r['shortlist']]
    def render(batch,last):
        text=rank_text(dict(board,rows=batch),compact=not (last and show_rules))
        if last and not show_rules and not board.get('archived'):
            text+=f"\n{board['quotes']}/28 quotes · RF = public rank · N = FX closes · `!rank rules`"
        if len(text.encode('utf-16-le'))//2<=3950 or len(batch)<=1:
            return [text]
        mid=len(batch)//2
        return render(batch[:mid],False)+render(batch[mid:],last)
    return render(rows,True)


def _short_name(name):
    from discord_messages import clean
    from unicodedata import east_asian_width
    text=' '.join(clean(name).split())
    width=0
    for i,ch in enumerate(text):
        width+=2 if east_asian_width(ch) in ('F','W') else 1
        if width>12:
            return _short_name(text[:i])
    return text+' '*(12-width)


def _position_row(key,p,tier,cost,source,asof,stats):
    from discord_messages import clean
    from report_timing import elapsed
    name,ticket=key.rsplit('_',1)
    opened=_time(p.get('opened_at'))
    when=opened.astimezone(IST).strftime('%H:%M:%S') if opened else '—'
    age=elapsed((asof-opened).total_seconds()).replace(' ','') if asof and opened and asof>=opened else '—'
    if opened and asof and (asof-opened).days>0:
        delta=asof-opened
        age=f'{delta.days}d{delta.seconds//3600}h'
    def value(field):
        raw=p.get(field)
        try:
            if not Decimal(str(raw)):return '—'
        except InvalidOperation:
            return '—'
        return clean(raw,16)
    risk='UNKNOWN' if source=='WATCH' else f"${cost:.2f}" if isinstance(cost,(float,int)) else '—'
    return ([fx(p['symbol']),clean(p['direction'],12).upper(),tier or '—',_short_name(name),when,age,stats],
            [clean(ticket,24),value('entry'),value('stop_loss'),value('take_profit'),risk,source or '—'])


def _position_pages(title,rows,note):
    from discord_messages import card, AMBER
    pending='Pending' in title
    def render(items):
        # Every record is self-contained. The ticket, never a row index, identifies it.
        values=[[*state[:3],*prices[1:5]] for state,prices in items]
        grid=table(['Pair','Side','Grade','Entry','SL','TP','Risk'],values,(3,4,5,6)).splitlines()[1:-1]
        body=[grid[0]]
        for row,(state,prices) in zip(grid[1:],items):
            name,when,age,stats=state[3:]
            ticket,source=prices[0],prices[-1]
            if len(body)>1:body.append('')
            body.extend([row,f"  {name.strip()} · Ticket {ticket}",
                         '  '+stats_line(stats),
                         f"  {'Placed' if pending else 'Opened'} {when} IST · Age {age} · {source}"])
        lines=['```text\n'+'\n'.join(body)+'\n```']
        if any(price[-1]=='FXCM' for _,price in items):
            lines.append('**REFERENCE ONLY · FXCM** · Verify FXCM rows in MT5.')
        if any(price[-1]=='WATCH' for _,price in items):
            lines.append('**WATCH ONLY · Risk unknown at notice.** No $5 risk check passed.')
        if any(state[2]=='B' for state,_ in items):
            lines.append('Grade B is for observation only.')
        if any(state[2]=='C' for state,_ in items):
            lines.append('Grade C is for observation only.')
        if any(state[2]=='W' for state,_ in items):
            lines.append('W · Early watch · Observation only. Limited FX history.')
        if any(state[2]=='U' for state,_ in items):
            lines.append('U · Ungraded · Observation only. Performance thresholds not established.')
        lines.append(note)
        return '\n'.join(lines)
    pages=[]
    page=[]
    for item in rows:
        if page and (len(page)>=10 or len(render(page+[item]))>3500):
            pages.append(page)
            page=[]
        page.append(item)
    if page:pages.append(page)
    buys=sum(state[1].startswith('BUY') for state,_ in rows)
    counts=f" · {len(rows)}" if len(rows)==1 else f" · {buys} buy · {len(rows)-buys} sell"
    return [card(title+counts+(f" · {i}/{len(pages)}" if len(pages)>1 else ''),
                 render(items),AMBER if pending else 0x6CDAF8, 'Rebel FX')
            for i,items in enumerate(pages,1)]


def cards(report):
    board=report["affordable"]
    groups={}
    for key in report['fx_keys']+report.get('watch_keys',[]):
        p=report['masters'][key]
        trader=report['traders'][key.rsplit('_',1)[0]]
        stats=trader['performance']
        tier=stats.get('grade') or grade(stats)
        source=p.get('sl_source','MT5')
        watch_only=key in report.get('watch_keys',[])
        row=_position_row(key,p,tier,None if watch_only else p['sl_usd'],'WATCH' if watch_only else source,
                          _time(board['completed_at']),trader_stats(trader))
        category='WATCH' if watch_only else 'UPDATED' if p.get('after_watch') else p['status']
        if tier in ('W','U'):category='W_'+p['status']
        groups.setdefault(category,[]).append(row)
    output=[]
    for status,label in [('OPEN','New open positions'),('UPDATED','SL added · Previously watched'),
                         ('PENDING','Pending orders'),('W_OPEN','OBSERVATION ONLY · Open positions'),
                         ('W_PENDING','OBSERVATION ONLY · Pending orders'),('WATCH','WATCH ONLY · No SL · Risk unknown')]:
        if status not in groups:continue
        note='Est. risk at 0.01 lot includes spread + $0.10. Slippage can exceed $5. Research only.'
        if status=='WATCH':note='Open at scan. No stop reported. Observation only.'
        prefix='Forex · ' if report.get('fx_pool') else 'Top 150 · '
        output.extend(_position_pages(prefix+label,groups[status],note))
    return output


def watched_rows(active,positions,board,now):
    """Only show watched positions confirmed in the latest fresh scan."""
    completed=_time(board.get('completed_at'))
    if (active and positions is None) or not completed or not 0<=(now-completed).total_seconds()<=600:
        return None
    rows=[]
    for key,w in sorted(active.items(),key=lambda item:item[1]['opened'],reverse=True):
        p=positions.get(key,{})
        checked=_time(p.get('checked_at'))
        if (not checked or not 0<=(completed-checked).total_seconds()<=180 or
            p.get('status')!='OPEN' or fx(p.get('symbol'))!=w['symbol'] or
            p.get('direction')!=w['side'] or _time(p.get('opened_at'))!=_time(w['opened'])):
            continue
        source=w.get('source')
        rows.append(_position_row(key,p,w['grade'],w.get('risk'),source,completed,w.get('stats')))
    return rows


def watched_cards(active,positions,board,now,*,remaining=False):
    from discord_messages import card, GREY, AMBER
    title='Still open' if remaining else 'Open positions'
    if not active:
        return [card(title+' · 0','No alerted positions under watch.',GREY)]
    rows=watched_rows(active,positions,board,now)
    if rows is None:
        return [card('Open status unconfirmed','No recent scan available. Check Rebel for current status.',AMBER)]
    if not rows:
        return [card('Open status unconfirmed',f'{len(active)} watched ticket(s) unconfirmed on this scan.',AMBER)]
    completed=_time(board['completed_at'])
    note=f"Seen open at {completed.astimezone(IST):%H:%M:%S} IST · Risk at alert, 0.01 lot."
    if len(rows)<len(active):
        note+=f"\n{len(active)-len(rows)} watched ticket(s) unconfirmed on this scan."
    return _position_pages(title,rows,note)


def manual_risk(content,occupied=False):
    """One independently supplied plan. Measure its original stop, not a copy signal."""
    usage="Use `!risk EURUSD BUY 1.1000 1.0970` for a 0.01-lot estimate on the 28 FX pairs."
    parts=content.upper().split()
    if len(parts) not in (5,6) or parts[2] not in ('BUY','SELL'):return usage
    symbol=fx(parts[1])
    if symbol not in FX:return "Rebel research is restricted to 28 FX pairs."
    now=datetime.now(timezone.utc).timestamp()
    q=prices(now).get(symbol)
    if not q or not -3<=now-q["at"]<=MAX_AGE:return "No fresh MT5 or FXCM quote. Estimate unavailable."
    try:
        entry,stop=map(amount,parts[3:5])
        distance=(entry-stop)*(1 if parts[2]=="BUY" else -1)
        if distance<=0:return "SL must be below a buy or above a sell."
        unit=amount(q['price_usd'])
        if symbol.startswith('USD'):unit=max(unit,Decimal(1000)/stop)
        if symbol.endswith('USD'):unit=max(unit,Decimal(1000))
        bid,ask=map(amount,(q['bid'],q['ask']))
        spread=allowance(q,bid,ask)
        if spread<0 or q['minimum']!=.01:return "Invalid instrument quote."
        costs=max(FEE+unit*spread,amount(parts[5]) if len(parts)==6 else FEE)
        estimate_usd=(distance*unit+costs).quantize(Decimal('.01'),rounding=ROUND_CEILING)
    except (InvalidOperation,KeyError,ValueError,TypeError):return usage
    ref=q.get('source')=='FXCM'
    mode='REFERENCE ONLY · FXCM · buffered spread · verify on MT5' if ref else 'MT5 quote'
    tag='Over' if estimate_usd>MAX_LOSS else ('At the limit, excluded by' if ref and estimate_usd==MAX_LOSS else 'Within')
    return (f'{mode} · {symbol} · 0.01 lot · estimated loss ${estimate_usd:.2f} incl. costs. {tag} the $5 cap.'
            + (' A position is already tracked.' if occupied else '')+' Gaps can increase losses.')
