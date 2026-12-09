"""Refresh competition history independently of Discord and the signal scanner."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
import time
import requests
from rebel_feed import BASE_URL, REQUEST_TIMEOUT, fetch_leaderboard, select_top_traders
from report_store import atomic_json
from trader_reliability import ROOT, SNAPSHOT, rating

def history(trader):
    response=requests.post(BASE_URL+'/api/closedTrades',json=trader['id'],timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    records=response.json()
    if not isinstance(records,list):
        raise ValueError('closed history unavailable')
    result={}
    for r in records:
        if str(r.get('status','')).upper() in ('CANCELLED','CANCELED','EXPIRED'):
            continue
        day=datetime.fromisoformat(r['closeTime'].replace('Z','+00:00')).date().isoformat()
        pnl=float(r['clearProfit'])
        if not math.isfinite(pnl) or not r.get('orderId') or not r.get('symbol'):
            raise ValueError('incomplete closed trade')
        result[str(r['orderId'])]=[r['symbol'],day,pnl]
    return result

def refresh():
    board=fetch_leaderboard()
    competition=str(int(board['competId']))
    src=board['lastUpdate']
    parsed=datetime.strptime(src,'%H:%M %d.%m.%Y')
    archive=ROOT/'reliability_history'/f'{competition}.json'
    state=json.loads(archive.read_text()) if archive.exists() else {}
    observed=time.time()
    if state.get('source')!=src:
        state.update(source=src, source_first_seen=observed)
    accounts=state.setdefault('accounts',{})
    selected=select_top_traders(board)
    counts=Counter(t['name'] for t in board['leaderboard'])
    ratings={}
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending=[(t,pool.submit(history,t)) for t in selected]
        for t, job in pending:
            try:
                latest=job.result()
                floating=float(t['upl'])
                if not math.isfinite(floating):
                    raise ValueError('unknown floating P/L')
                if t.get('group')!='Competition-'+parsed.strftime('%m/%y') or counts[t['name']]!=1:
                    continue
                account=accounts.setdefault(t['id'],{})
                account.update({ticket:value for ticket,value in latest.items()
                                if value[1][:7]==parsed.strftime('%Y-%m')})
                ratings[t['name']]=dict(rating(account,floating),account=t['id'])
            except (KeyError,TypeError,ValueError,requests.RequestException) as exc:
                print(f"History unavailable for {t['id']}: {type(exc).__name__}",flush=True)
    atomic_json(archive,state)
    atomic_json(SNAPSHOT,dict(competition=competition,source=src,source_first_seen=state['source_first_seen'],
                              published=time.time(),traders=ratings))
    print(f"Competition {competition}: rated {len(ratings)}, eligible {sum(r['qualifies'] for r in ratings.values())}",flush=True)

if __name__=='__main__':
    refresh()
