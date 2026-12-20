"""Read the public data used by the RF leaderboard and its trade tabs."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, nullcontext
import threading
import time
import hashlib
from collections import Counter
from datetime import datetime, timezone
import json
import math
import re
import requests

BASE_URL = 'https://rf-zone.rebelsfunding.com'
REQUEST_TIMEOUT = (5, 15)
_worker = threading.local()


def _bind_session(sessions):
    _worker.session = next(sessions)


def fetch_leaderboard():
    """Read the public JSON endpoint used by the redesigned leaderboard."""
    response = requests.get(BASE_URL + '/api/koncept-leaderboard',
                            headers={'Accept': 'application/json',
                                     'Cache-Control': 'no-cache'}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError('Leaderboard response is not an object')
    rows = data.get('leaderboard')
    if not isinstance(rows, list) or not rows:
        raise ValueError('Leaderboard has no traders; keeping previous positions')
    competition = data.get('competition')
    if not isinstance(competition, dict):
        raise ValueError('Leaderboard competition is missing')
    ident = str(competition.get('id', ''))
    if not ident.isdecimal() or int(ident) <= 0:
        raise ValueError('Leaderboard competition ID is invalid')
    try:
        updated = datetime.strptime(data['lastUpdate'], '%H:%M %d.%m.%Y')
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('Leaderboard update time is missing or invalid') from exc
    group = 'Competition-' + updated.strftime('%m/%y')
    if competition.get('tradeGroupName') != group or any(
            not isinstance(row, dict) or row.get('group') != group for row in rows):
        raise ValueError('Leaderboard competition and trader groups disagree')
    # Keep the shared scanner/ranking contract from the former embedded payload.
    return dict(data, competId=ident)


def parse_leaderboard(html):
    parts = []
    for match in re.finditer(r'self\.__next_f\.push\((\[.*?\])\)</script>', html, re.DOTALL):
        value = json.loads(match.group(1))
        if len(value) > 1 and isinstance(value[1], str):
            parts.append(value[1])
    payload = ''.join(parts)
    marker = '"traders":'
    offset = payload.find(marker)
    if offset < 0:
        raise ValueError('Leaderboard data is missing; refusing to report an empty scan')
    data, _ = json.JSONDecoder().raw_decode(payload[offset + len(marker):])
    if not isinstance(data.get('leaderboard'), list) or not data['leaderboard']:
        raise ValueError('Leaderboard has no traders')
    return data


def select_top_traders(data, limit=10):
    traders = []
    ids = set()
    for row in data['leaderboard']:
        ident, name = str(row['id']), row['name']
        if ident in ids or not ident or not isinstance(name, str) or not name.strip():
            raise ValueError('Invalid or duplicate leaderboard trader')
        # Same %Gain formula as the website's leaderboard component.
        gain = (float(row['profit']) + float(row['upl'])) / 80000 * 100
        if not math.isfinite(gain):
            raise ValueError('Invalid leaderboard gain')
        ids.add(ident)
        traders.append(dict(row, id=ident, gain_value=gain))
    ranked = sorted(traders, key=lambda t: t['gain_value'], reverse=True)[:limit]
    return [dict(row, rank=i, gain=f"{row['gain_value']:.2f}%")
            for i, row in enumerate(ranked, 1)]


def convert_trade(row, closed=False):
    required = ('orderId', 'symbol', 'type', 'openPrice')
    if not isinstance(row, dict) or any(row.get(k) is None for k in required):
        raise ValueError('Incomplete trade response; keeping previous positions')
    direction = str(row['type']).strip().upper()
    if not direction.startswith(('BUY', 'SELL')):
        raise ValueError('Unknown trade direction')
    return {'Order number': str(row['orderId']), 'Symbol': row['symbol'],
            'Direction': direction, 'Open price': row['openPrice'], 'Volume': row.get('volume'),
            'Entry time': row.get('openTime') if closed else row.get('date'),
            'Opened at': row.get('date') if not closed else None,
            'Filled at': row.get('fillTime') if not closed and direction in ('BUY','SELL') else None,
            'Closed at': row.get('closeTime') if closed else None,
            'Stop loss': row.get('stopLoss', 'N/A'), 'Take profit': row.get('takeProfit', 'N/A'),
            'Close price': row.get('closePrice', 'N/A'), 'P/L': row.get('clearProfit', 'N/A'),
            'Status': row.get('status', 'CLOSED') if closed else
                      ('OPEN' if direction in ('BUY', 'SELL') else 'PENDING')}


def read_trade_tab(client, route, trader, timeout=REQUEST_TIMEOUT):
    """Use only the permission supplied for this row of the public leaderboard."""
    grant = trader.get('viewGrant')
    if not isinstance(grant, str) or not grant.strip():
        raise ValueError('Missing public trade view grant')
    response = client.post(BASE_URL + '/api/' + route, json=str(trader['id']),
                           headers={'Accept': 'application/json', 'X-View-Grant': grant},
                           timeout=timeout, allow_redirects=False)
    if response.is_redirect:
        raise ValueError('Unexpected trade tab redirect')
    return response


def _public_row(trader):
    # Scan results can be archived. Never include the temporary permission.
    return {key: value for key, value in trader.items() if key != 'viewGrant'}


def fetch_trader(trader):
    # These are the same read-only POST requests made by the site's trade tabs.
    # Reuse TCP/TLS connections within a scan. Never share a session across threads.
    shared = getattr(_worker, 'session', None)
    with (nullcontext(shared) if shared is not None else requests.Session()) as session:
        session.cookies.clear()
        values = []
        for route, closed in (('history', False), ('closedTrades', True)):
            # Only retry connection failures on these read-only endpoints.
            for attempt in range(2):
                try:
                    response = read_trade_tab(session, route, trader)
                    break
                except (requests.ConnectionError, requests.Timeout):
                    if attempt:
                        raise
            response.raise_for_status()
            rows = response.json()
            if not isinstance(rows, list):
                raise ValueError(f'{route} returned an error instead of trade data')
            values.append([convert_trade(row, closed) for row in rows])
            if not closed:
                # Timestamp the validated current-position response, before history I/O.
                observed_at = datetime.now(timezone.utc).isoformat()
    return dict(trader=_public_row(trader), current=values[0], closed=values[1], observed_at=observed_at)


def _full_board(data, selected):
    """Pace both read-only trade tabs. Fetch the most active FX traders' open rows last."""
    from rebel_affordable import FX, fx
    names = Counter(t['name'] for t in data['leaderboard'])
    for t in selected:
        if names[t['name']] > 1:
            suffix = hashlib.sha256(t['id'].encode()).hexdigest()[:10]
            t['name'] = f"{t['name']} [{suffix}]"
    if len({t['name'] for t in selected}) != len(selected):
        raise ValueError('Conflicting trader identities')
    interval = .65 if len(selected)>1 else 0
    start = time.monotonic()
    next_slot = start
    histories, results, errors = {}, [], []

    def read_tab(t, closed):
        nonlocal next_slot
        route = 'closedTrades' if closed else 'history'
        for attempt in range(2):
            if max(next_slot, time.monotonic()) - start > 270:
                raise TimeoutError('scan time budget')
            time.sleep(max(0, next_slot - time.monotonic()))
            next_slot = time.monotonic() + interval
            session.cookies.clear()
            try:
                r = read_trade_tab(session, route, t)
            except (requests.Timeout, requests.ConnectionError):
                if attempt: raise
                continue
            if r.status_code == 429:
                delay = r.headers.get('Retry-After','60')
                next_slot = time.monotonic() + (max(1,int(delay)) if delay.isdecimal() else 60)
                if not attempt: continue
            if r.status_code in (500,502,503,504) and not attempt:
                continue
            r.raise_for_status()
            raw = r.json()
            if not isinstance(raw, list): raise ValueError('invalid trade tab')
            return [convert_trade(row, closed) for row in raw]

    with requests.Session() as session:
        for t in selected:
            try:
                histories[t['id']] = read_tab(t, True)
            except Exception as exc:
                errors.append(dict(name=t['name'], rank=t['rank'], error=type(exc).__name__))
        ready = [t for t in selected if t['id'] in histories]
        for t in sorted(ready, key=lambda t:sum(fx(r['Symbol']) in FX for r in histories[t['id']])):
            try:
                current = read_tab(t, False)
                results.append(dict(trader=_public_row(t), closed=histories[t['id']], current=current,
                                    observed_at=datetime.now(timezone.utc).isoformat()))
            except Exception as exc:
                errors.append(dict(name=t['name'], rank=t['rank'], error=type(exc).__name__))
    results.sort(key=lambda r:r['trader']['rank'])
    return dict(selected=list(map(_public_row, selected)), results=results, errors=errors, source_updated_at=data['lastUpdate'])


def fetch_top10(limit=10):
    data = fetch_leaderboard()
    selected = select_top_traders(data, limit)
    results, errors = [], []
    if limit >= 150:
        return _full_board(data, selected)
    # Saved positions and owner matches are keyed by displayed name.
    counts = Counter(t['name'] for t in data['leaderboard'])
    with ExitStack() as resources:
        sessions = iter([resources.enter_context(requests.Session()) for _ in range(4)])
        pool = resources.enter_context(ThreadPoolExecutor(max_workers=4,initializer=_bind_session,
                                                         initargs=(sessions,)))
        pending = {}
        for trader in selected:
            if counts[trader['name']] != 1:
                errors.append(dict(name=trader['name'],rank=trader['rank'],error='AmbiguousName'))
                continue
            pending[pool.submit(fetch_trader, trader)] = trader
        for future in as_completed(pending):
            trader = pending[future]
            try:
                results.append(future.result())
            except Exception as exc:
                errors.append({'name': trader['name'], 'rank': trader['rank'],
                               'error': type(exc).__name__})
    results.sort(key=lambda item: item['trader']['rank'])
    return {'selected': list(map(_public_row, selected)), 'results': results, 'errors': errors,
            'source_updated_at': data.get('lastUpdate')}
