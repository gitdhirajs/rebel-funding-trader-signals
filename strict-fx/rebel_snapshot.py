"""Private, atomic handoff of public leaderboard reads from the Windows collector."""
import gzip
import json
from pathlib import Path
from datetime import datetime
import time

ROOT = Path.home()/'.config'/'rebel-public-fx'


def enabled():
    return (ROOT/'enabled').is_file()


def enrollment():
    return json.loads((ROOT/'enrollment.json').read_bytes())


def read(kind, max_age, after=0):
    payload = json.loads(gzip.decompress((ROOT/(kind+'.json.gz')).read_bytes()))
    if payload['finished']<=after:
        return None
    if not -5 <= time.time()-payload['finished'] <= max_age:
        raise ValueError('Stale public data')
    return payload


def next_board(previous):
    data = read('board', 90,previous.get('collection_finished', 0))
    if data is None:
        return None
    if not 0 <= data['finished']-data['started'] <= 295:
        raise ValueError('Invalid collection interval')
    rows = data['results']
    ids = {t['id'] for t in data['selected']}
    standby=data.get('standby',[])
    if enabled() and not data.get('fx_pool'):
        raise ValueError('Scan is missing automatic screening data')
    if data.get('fx_pool'):
        from rebel_affordable import qualifying_close,fx,FX
        pool=data['fx_pool']
        fresh={r['trader']['id'] for r in rows}
        waiting={t['id'] for t in standby}
        if (pool.get('dynamic') is not True or pool['total']!=len(ids) or pool['missing']!=0
                or not 0<=pool['pending']<=pool['candidates']-len(ids) or pool['candidates']<1
                or not data['started']<=data['priced_at']<=data['finished']
                or not data['pricing'] or set(data['evidence'])!=ids
                or pool['fresh']!=len(rows) or len(waiting)!=pool['waiting'] or waiting & fresh
                or waiting | fresh != ids or not all(r.get('fx_member') for r in rows)
                or len({t['name'] for t in standby+[r['trader'] for r in rows]})!=len(ids)):
            raise ValueError('Invalid FX pool')
        by_id={t['id']:t for t in data['selected']}
        for trader in standby+[r['trader'] for r in rows]:
            key=trader['id']
            if (trader!=by_id[key] or not qualifying_close(trader,[data['evidence'][key]],
                    data['source_updated_at'],data['pricing'],data['priced_at'])):
                raise ValueError('Unproven FX qualification')
        for r in rows:
            if any(fx(t['Symbol']) not in FX for t in r['current']+r['closed']):
                raise ValueError('Non-Forex trade in public snapshot')
            if r.get('history_verified') and data['evidence'][r['trader']['id']] not in r['closed']:
                raise ValueError('History does not match qualification')
    elif standby:
        raise ValueError('Unexpected standby accounts')
    excluded=data.get('screened_out',0)
    if not (len(ids)==len(data['selected']) and (data.get('fx_pool') or len(ids)<=150) and
            0<=data.get('cached_below',0)<=excluded<=len(ids) and
            len(rows)+len(standby)+len(data['errors'])+excluded==len(ids) and
            (rows or excluded==len(ids)>0 or (data.get('fx_pool') and not ids)) and
            len({r['trader']['id'] for r in rows})==len(rows)):
        raise ValueError('Invalid coverage')
    for result in rows:
        stamp = datetime.fromisoformat(result['observed_at'])
        if (not stamp.tzinfo or not data['started']<=stamp.timestamp()<=data['finished']
                or result['trader']['id'] not in ids):
            raise ValueError('Invalid account observation')
    return data
