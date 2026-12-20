"""Read public FX research data on Windows. Only the existing Oracle tracker delivers reports."""
import os
import gzip
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import subprocess
import threading
import time
from collections import Counter
from datetime import datetime,timezone
from hashlib import sha256
import rebel_feed
from rebel_affordable import FX,fx,qualifying_close


SSH=['ssh.exe','-T','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=10',
     '-i',os.getenv('ORACLE_SSH_KEY',''),os.getenv('ORACLE_SSH_HOST','')]
WATCH_QUERY="""cd /home/ubuntu/rebel-funding && python3 -B -c 'import json,pathlib
f=pathlib.Path("report_queue/watch/active.json")
print(json.dumps(sorted({x["account"] for x in json.loads(f.read_bytes()).values()}) if f.exists() else []))'"""


def remote(cmd,content=b''):
    if not SSH[-1] or not SSH[-2]:
        raise RuntimeError("Configure ORACLE_SSH_HOST and ORACLE_SSH_KEY")
    return subprocess.run(SSH+[cmd],input=content,capture_output=True,check=True,timeout=35,
                          creationflags=subprocess.CREATE_NO_WINDOW).stdout


def publish(name,data):
    assert name in ('board','closures','health')
    raw=json.dumps(data,allow_nan=False,separators=(',',':')).encode()
    if b'viewGrant' in raw:
        raise ValueError('Unexpected grant')
    remote('umask 077; mkdir -p ~/.config/rebel-public-fx && cd ~/.config/rebel-public-fx && '
           f'cat > {name}.tmp && gzip -t {name}.tmp && mv -f {name}.tmp {name}.json.gz',
           gzip.compress(raw,compresslevel=4))


CONFIG=Path.home()/'.config'
CACHE=CONFIG/'rebel-fx-pool.json'
QUOTA=CONFIG/'rebel-fx-quota.json'
lock=threading.Lock()
BATCH=13
HISTORIES=4


def save(path,data):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,allow_nan=False),encoding='utf-8')
    tmp.replace(path)


class Paused(Exception):
    pass


def quota():
    if not QUOTA.exists():return {}
    return json.loads(QUOTA.read_bytes())


def delay(header,now,failures):
    from email.utils import parsedate_to_datetime
    try:
        wait=int(header) if header.isdecimal() else parsedate_to_datetime(header).timestamp()-now
    except (ValueError,OverflowError,AttributeError,TypeError):
        wait=0
    return max(wait,min(3600,900*2**min(2,failures)))


def request(call,*args,watch=False):
    """All public reads share a rolling budget, including history and closure checks."""
    with lock:
        q=quota()
        now=time.time()
        reads=[at for at in q.get('reads',[]) if at>now-300]
        if now<q.get('until',0) or len(reads)>=24:
            raise Paused()
        # Reserve enough slots for normal scans during repeated closure checks.
        watches=[at for at in q.get('watches',[]) if at>now-300]
        if watch and len(watches)>=6:raise Paused()
        if reads:time.sleep(max(0,reads[-1]+2-now))
        at=time.time()
        q.update(reads=reads+[at],watches=watches+([at] if watch else []))
        save(QUOTA,q)
        try:
            result=call(*args)
        except (rebel_feed.requests.RequestException,ValueError) as exc:
            response=getattr(exc,'response',None)
            code=getattr(response,'status_code',None)
            header=getattr(response,'headers',{}).get('Retry-After','')
            strikes=q.get('strikes',0)
            seconds=delay(header,time.time(),strikes) if header or code in (401,403,429) else 300
            q.update(until=time.time()+seconds,strikes=strikes+1,status=code or 'unavailable')
            save(QUOTA,q)
            logging.warning('Public reads paused for %.0fs (HTTP %s)',seconds,code)
            raise
        return result


def tab(session,route,trader):
    session.cookies.clear()
    res=rebel_feed.read_trade_tab(session,route,trader)
    res.raise_for_status()
    rows=res.json()
    if not isinstance(rows,list):raise ValueError('Invalid public tab')
    return rows


def roster(data):
    names=Counter(t['name'] for t in data['leaderboard'])
    selected=[]
    for t in rebel_feed.select_top_traders(data,len(data['leaderboard'])):
        if t['gain_value']<=0 or not str(t.get('viewGrant') or '').strip():continue
        if names[t['name']]>1:
            t['name']+=' ['+sha256(t['id'].encode()).hexdigest()[:10]+']'
        selected.append(t)
    if len({t['name'] for t in selected})!=len(selected):raise ValueError('Ambiguous name')
    return selected


def pricing():
    # Read the same MT5/reference quotes used by the tracker, over the existing SSH channel.
    raw=remote("""cd /home/ubuntu/rebel-funding && ~/bot_env/bin/python3 -B -c 'import json,time,rebel_affordable as fx
now=time.time()
print(json.dumps(fx.prices(now),allow_nan=False))'""")
    quotes=json.loads(raw)
    if not isinstance(quotes,dict) or not quotes:raise ValueError('No fresh FX quotes')
    return quotes


def collect(started):
    data=request(rebel_feed.fetch_leaderboard)
    source=data['lastUpdate']
    month=datetime.strptime(source,'%H:%M %d.%m.%Y').strftime('%Y-%m')
    cache=json.loads(CACHE.read_bytes()) if CACHE.exists() else {}
    if cache.get('month')!=month:cache=dict(month=month,members={})
    members=cache['members']
    candidates=roster(data)
    if not candidates:raise ValueError('Public viewing permissions unavailable')
    quotes=pricing()
    priced_at=time.time()
    def prior(t):
        return members.get(t['id'],{})
    def evidence(t):
        return qualifying_close(t,prior(t).get('closed',[]),source,quotes,priced_at)
    def priority(t):
        return (prior(t).get('batch',0),not float(t['upl']),prior(t).get('profit')==t['profit'],t['rank'])
    def stale(t):
        old=prior(t)
        return old.get('profit')!=t['profit'] or not 0<=started-old.get('at',0)<3600

    # Protect discovery slots from constant turnover among already-eligible traders.
    qualified=[t for t in candidates if evidence(t)]
    known={t['id'] for t in qualified}
    discovery=[t for t in candidates if t['id'] not in known and stale(t)]
    discovery.sort(key=lambda t:(prior(t).get('at',0),t['rank']))
    refresh=[t for t in sorted(qualified,key=priority)[:BATCH] if stale(t)]
    refresh.sort(key=lambda t:(not float(t['upl']),prior(t)['at']))
    plan=discovery[:2]+refresh+discovery[2:]
    # During a cold start spend spare position slots on screening. Always leave
    # room to fetch positions for newly qualified traders in the same batch.
    capacity=HISTORIES+max(0,BATCH-len(qualified))//2
    updates=set()
    results=[]
    with rebel_feed.requests.Session() as session:
        for t in plan[:capacity]:
            if time.time()-started>=125:break
            raw=request(tab,session,'closedTrades',t)
            closed=[rebel_feed.convert_trade(row,True) for row in raw if fx(row['symbol']) in FX]
            members.setdefault(t['id'],{}).update(closed=closed,profit=t['profit'],at=time.time())
            updates.add(t['id'])
        if updates:save(CACHE,cache)
        proof={t['id']:row for t in candidates if (row:=evidence(t))}
        selected=[t for t in candidates if t['id'] in proof]
        limit=min(BATCH,BATCH+HISTORIES-len(updates))
        for t in sorted(selected,key=priority)[:limit]:
            if time.time()-started>=245:break
            raw=request(tab,session,'history',t)
            current=[rebel_feed.convert_trade(row) for row in raw if fx(row['symbol']) in FX]
            prev=prior(t)
            valid=t['id'] in updates or not stale(t)
            results.append(dict(trader=rebel_feed._public_row(t),current=current,fx_member=True,
                                observed_at=datetime.now(timezone.utc).isoformat(),
                                closed=prev['closed'] if valid else [],history_verified=valid,
                                history_refreshed=t['id'] in updates))
            prev['batch']=started
    if selected and not results:raise ValueError('No fresh trade tabs')
    save(CACHE,cache)
    fresh={r['trader']['id'] for r in results}
    standby=[rebel_feed._public_row(t) for t in selected if t['id'] not in fresh]
    pending=sum(t['id'] not in proof and t['id'] not in updates and stale(t) for t in candidates)
    pool=dict(dynamic=True,total=len(selected),fresh=len(results),missing=0,
              histories=len(updates),waiting=len(standby),pending=pending,candidates=len(candidates))
    logging.info('Positive %d, eligible %d, pending screening %d, positions %d, histories %d',
                 len(candidates),len(selected),pending,len(results),len(updates))
    return dict(selected=[rebel_feed._public_row(t) for t in selected],results=results,standby=standby,
                evidence=proof,pricing=quotes,priced_at=priced_at,
                errors=[],fx_pool=pool,source_updated_at=source)


def full():
    started=time.time()
    board=collect(started)
    finished=time.time()
    if not 0<=finished-started<=295:raise ValueError('Invalid scan time')
    board.update(started=started,finished=finished)
    publish('board',board)
    with lock:
        q=quota()
        if time.time()>=q.get('until',0):
            q.update(strikes=0,until=0,status='ok')
            save(QUOTA,q)
    logging.info('Published %d fresh accounts in %.1fs',len(board['results']),finished-started)


def closures():
    accounts=json.loads(remote(WATCH_QUERY))
    if not accounts:return
    public=request(rebel_feed.fetch_leaderboard,watch=True)
    rows={}
    with rebel_feed.requests.Session() as client:
        offset=quota().get('watch_offset',0)%len(accounts)
        for account in (accounts[offset:]+accounts[:offset])[:2]:
            matches=[r for r in public['leaderboard'] if str(r['id'])==account and r.get('viewGrant')]
            if len(matches)!=1:continue
            rows[account]=request(tab,client,'closedTrades',matches[0],watch=True)
        with lock:
            q=quota()
            q['watch_offset']=offset+min(2,len(accounts))
            save(QUOTA,q)
    publish('closures',dict(finished=time.time(),rows=rows))
    logging.info('Published history for %d/%d watched accounts',len(rows),len(accounts))


def loop(job,period):
    last_pause=None
    while True:
        due=time.time()+period
        try:
            q=quota()
            until=q.get('until',0)
            if time.time()<until:
                if job==full and last_pause!=until:
                    publish('health',dict(finished=time.time(),until=until,status=q.get('status')))
                    last_pause=until
                due=until+(5 if job==closures else 0)
            else:
                job()
        except Paused:
            logging.info('%s deferred by shared budget',job.__name__)
        except Exception as exc:
            code=getattr(getattr(exc,'response',None),'status_code',None)
            logging.warning('%s failed (%s, HTTP %s)',job.__name__,type(exc).__name__,code)
            if code or isinstance(exc,rebel_feed.requests.RequestException):due=time.time()+1
        time.sleep(max(1,due-time.time()))


if __name__=='__main__':
    log=Path.home()/'.config'/'rebel-public-fx.log'
    log.parent.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(message)s',
                        handlers=[RotatingFileHandler(log,maxBytes=500000,backupCount=2)])
    logging.info('Starting public collector')
    threading.Thread(target=loop,args=(closures,155),daemon=True).start()
    loop(full,302)
