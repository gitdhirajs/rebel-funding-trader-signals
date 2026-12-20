"""Timestamped FXCM reference prices for Rebel research only. No broker access."""
from collections import Counter
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path
import json
import os
import time
import xml.etree.ElementTree as ET
import requests

from rebel_affordable import FX
from rebel_m15_live import hours
from report_store import atomic_json

URL='https://rates.fxcm.com/RatesXML'
CACHE=Path.home()/'.config'/'rebel-fx-reference.json'
SPECS=Path(__file__).with_name('rebel_fx_specs.json')
MODEL='fxcm-reference-v1'
MAX_AGE=90
UTC=timezone.utc


def parse_rates(body,date,now):
    """Resolve each UTC Last against the HTTP response date, including midnight."""
    issued=parsedate_to_datetime(date).astimezone(UTC)
    if not -3<=now-issued.timestamp()<=30:
        raise ValueError('stale provider response')
    if len(body)>500000 or b'<!' in body:
        raise ValueError('unexpected XML')
    root=ET.fromstring(body)
    if root.tag!='Rates':raise ValueError('unexpected root')
    values={}
    counts=Counter(item.get('Symbol') for item in root.findall('Rate'))
    for item in root.findall('Rate'):
        symbol=item.get('Symbol')
        if symbol not in FX or counts[symbol]!=1:continue
        try:
            bid,ask=[Decimal(item.findtext(k)) for k in ('Bid','Ask')]
            if not bid.is_finite() or not ask.is_finite() or not 0<bid<ask<bid*Decimal('1.005'):continue
            clock=datetime.strptime(item.findtext('Last'),'%H:%M:%S').time()
            at=datetime.combine(issued.date(),clock,UTC)
            if at-issued>timedelta(hours=12):at-=timedelta(days=1)
            tick=at.timestamp()
            if not -3<=now-tick<=MAX_AGE or tick>issued.timestamp()+3:continue
            if not hours(tick,now+1):continue
            values[symbol]=(bid,ask,tick)
        except (InvalidOperation,ValueError,TypeError):
            continue
    return values


def references(values,specs):
    """Model the USD cost of a loss in quote currency at the adverse conversion side."""
    out={}
    for code,(bid,ask,tick) in values.items():
        if code not in FX:continue
        try:
            spec=specs[code]
            ccy=code[-3:]
            if (spec['currency_profit']!=ccy or spec['trade_contract_size']!=100000 or
                spec['volume_min']!=.01 or spec['volume_step']!=.01 or
                spec['point']!=(.001 if ccy=='JPY' else .00001) or not 0<spec['p99_points']<10000):
                continue
            unit=Decimal('1000')
            if ccy!='USD':
                if ccy in ('JPY','CHF','CAD'):
                    rate,_,stamp=values['USD'+ccy]
                    unit/=rate
                else:
                    _,rate,stamp=values[ccy+'USD']
                    unit*=rate
                if abs(tick-stamp)>30:continue
                tick=min(tick,stamp)
            hist=Decimal(str(spec['point']))*spec['p99_points']
            spread=max(hist,(ask-bid)*Decimal('1.5'))
            out[code]=dict(source='FXCM',at=tick,bid=str(bid),ask=str(ask),price_usd=str(unit),
                           minimum=.01,stops=0,buffer=str(spread))
        except (KeyError,InvalidOperation,ValueError,TypeError,ZeroDivisionError):
            continue
    return out


def read(now,path=None):
    try:
        data=json.loads((path or CACHE).read_bytes())
        if (data['model']!=MODEL or not 0<=now-data['timestamp']<=MAX_AGE
                or not hours(now,now+1) or not isinstance(data['quotes'],dict)):
            return {}
        return {k:v for k,v in data['quotes'].items() if k in FX and isinstance(v,dict)
                and v.get('source')=='FXCM' and isinstance(v.get('at'),(float,int))
                and -3<=now-v['at']<=MAX_AGE}
    except (ValueError,KeyError,OSError,TypeError):
        return {}


def collect():
    os.umask(0o077)
    now=time.time()
    quotes={}
    if hours(now,now+1):
        response=requests.get(URL,timeout=(4,8),allow_redirects=False)
        response.raise_for_status()
        now=time.time()
        values=parse_rates(response.content,response.headers['Date'],now)
        quotes=references(values,json.loads(SPECS.read_bytes())['instruments'])
        if not quotes:raise ValueError("no fresh FX reference prices")
    atomic_json(CACHE,dict(model=MODEL,timestamp=now,quotes=quotes))
    print('FXCM reference',len(quotes),'of',len(FX),flush=True)


if __name__=='__main__':collect()
