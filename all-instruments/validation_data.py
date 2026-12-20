"""Offline archive reader. Avoid using final competition ranks or future close records."""
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import json
import gzip
import math
import re
from rebel_stop_risk import market

ROOT = Path(__file__).resolve().parent.parent / 'Rebel stop backtest'
CACHE = ROOT / 'validation_20261216'
END = int(datetime(2026,12,15,16,45,tzinfo=timezone.utc).timestamp())
SPLIT = int(datetime(2026,12,1,tzinfo=timezone.utc).timestamp())
CCY = set('USD CAD AUD GBP CHF NZD EUR JPY'.split())


def valid(symbol):
    return symbol in ('XAUUSD','XAGUSD') or (symbol[:3] in CCY and symbol[3:] in CCY)


def stamp(time):
    return int(datetime.fromisoformat(time.replace('Z','+00:00')).timestamp())


def reports():
    with gzip.open(CACHE / 'events.gz') as f:
        for ts, title, body in json.load(f):
            if title == 'Trader signals' and ts >= '2026-11-13T15:45':
                yield stamp(ts), body
    for message in json.loads((ROOT/'messages.json').read_bytes()):
        ts = message['timestamp']
        if not '2026-08-24' <= ts < '2026-11-13T15:45':
            continue
        for e in message['embeds']:
            if e.get('title') == 'Trader signals':
                yield stamp(ts), e['description']
        if '[OPEN]' in message['content'] and 'SCANNER' in message['content']:
            yield stamp(ts), message['content']


def alerts():
    groups = defaultdict(set)
    seen = set()
    for t, body in sorted(reports()):
        if t >= END:
            break
        match = re.search(r'([\w./]+) (BUY|SELL) \[OPEN\]', body)
        if match:
            s, side = match.groups()
            symbol = s.replace('/','').upper()
            if valid(symbol):
                for rank in re.findall(r'Rank #(\d+)',body):
                    groups[t,symbol,side].add(int(rank))
            continue
        lines = body.splitlines()
        for i,line in enumerate(lines):
            m = re.match(r'^([\w./]+)\s+\d+\s+#(\d+)\s+(BUY|SELL)\s+\S+\s+\S+\s+(?:OPEN|\S+\s+\S+\s+\S+\s+O)\s*$',line)
            if not m:
                continue
            s, rank, side = m.groups()
            s = s.upper().replace('/','')
            if not valid(s):
                continue
            ticket = re.search(r'^  Order (\d+) \| (.+)', '\n'.join(lines[i+1:i+3]), re.M)
            if ticket:
                if ticket[2].strip() == 'EXISTING' or ticket[1] in seen:
                    continue
                seen.add(ticket[1])
            groups[t,s,side].add(int(rank))
    for (t,s,side),ranks in sorted(groups.items()):
        if ranks:
            yield t,s,side,ranks


def candles(s):
    by_time = {}
    for file in (ROOT/'prices'/(market(s)[1]+'_15m.json'), CACHE/(s+'.json')):
        if not file.exists():
            continue
        source = json.loads(file.read_bytes())
        q = source['indicators']['quote'][0]
        for t,*row in zip(source['timestamp'],q['open'],q['high'],q['low'],q['close']):
            if t%900 or t+900>END or any(x is None or not math.isfinite(x) or x<=0 for x in row):
                continue
            op,hi,lo,cl=row
            if lo<=min(op,cl)<=max(op,cl)<=hi:
                by_time.setdefault(t,[t,*row])
    return [by_time[t] for t in sorted(by_time)]
