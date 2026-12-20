"""No network or trading terminal. Exercise the production reference cache contract."""
from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json,math,os

import rebel_m15_live as feed
import riskmetrics_flow as rm
from riskmetrics_preview import Unavailable

T=datetime(2026,12,16,18,0,tzinfo=timezone.utc)
SEC=int(T.timestamp())
def series():
    starts=list(range(SEC-600*900,SEC+901,900))
    vals=[1.1+math.sin(i/7)*.001 for i in range(len(starts))]
    q={k:vals.copy() for k in ('open','high','low','close')}
    return dict(meta=dict(symbol="EURUSD=X",currency="USD",exchangeName="CCY",instrumentType="CURRENCY",
           dataGranularity="15m",regularMarketTime=SEC+10,currentTradingPeriod=dict(
           regular=dict(start=SEC-18*3600,end=SEC+6*3600-60))),
           timestamp=starts,indicators=dict(quote=[q]))


class Reference(TestCase):
    def test_partial_and_future(self):
        x=series()
        for key in x['indicators']['quote'][0]:
            x['indicators']['quote'][0][key][-2:]=[123,321]
        data=feed.merge("EURUSD",x,SEC+20)
        self.assertEqual(data['bars'][-1][0],SEC-900)
        b=feed.asof(data,'EURUSD',T,T+timedelta(seconds=20))
        self.assertLess(b.high,1.2)
        with self.assertRaises(Unavailable):feed.asof(data,'EURUSD',T,T+timedelta(seconds=19))
        with self.assertRaises(Unavailable):feed.asof(data,'EURJPY',T,T+timedelta(seconds=21))

    def test_bad_clock_and_identity(self):
        for field,value in [('symbol','XAUUSD=X'),('currency','JPY'),('exchangeName','other'),
                            ('dataGranularity','1h'),('regularMarketTime',SEC-1),('regularMarketTime',SEC+70)]:
            x=series()
            x['meta'][field]=value
            with self.subTest(field=field),self.assertRaises(Unavailable):
                feed.merge('EURUSD',x,SEC+20)
        with self.assertRaises(Unavailable):feed.path_for(Path('.'),'USTEC')

    def test_missing_and_corrupt(self):
        for key,value in [('close',None),('high',.1),('open',float('nan'))]:
            x=series()
            x['indicators']['quote'][0][key][-3]=value
            with self.assertRaises(Unavailable):feed.merge("EURUSD",x,SEC+20)

    def test_next_period_and_first_receipt(self):
        data=feed.merge('EURUSD',series(),SEC+20)
        x=series()
        for col in x['indicators']['quote'][0].values():col[-3]=1.02
        x['meta']['regularMarketTime']+=900
        later=feed.merge('EURUSD',x,SEC+920,data)
        self.assertEqual(later['bars'][-2],data['bars'][-1])
        self.assertEqual(feed.asof(later,'EURUSD',T,T+timedelta(minutes=1)),
                         feed.asof(data,'EURUSD',T,T+timedelta(minutes=1)))
        with self.assertRaises(Unavailable):
            feed.asof(later,'EURUSD',T+timedelta(minutes=15),T+timedelta(minutes=15,seconds=1))

    def test_forecast_gap(self):
        data=feed.merge('EURUSD',series(),SEC+20)
        data['sessions'][0][1]=SEC+899
        with self.assertRaises(Unavailable):
            feed.asof(data,'EURUSD',T,T+timedelta(minutes=1))
        self.assertFalse(feed.hours(SEC+3*86400,SEC+3*86400+900))
        self.assertFalse(feed.hours(SEC+9*86400,SEC+9*86400+900))

    def test_live_provider_to_followup(self):
        with TemporaryDirectory() as temp,patch.dict(os.environ,REBEL_M15_ROOT=temp):
            path=feed.path_for(Path(temp),'EURUSD')
            path.parent.mkdir()
            path.write_text(json.dumps(feed.merge('EURUSD',series(),SEC+20)))
            opening=(T-timedelta(minutes=2)).isoformat()
            position=dict(symbol='EUR/USD',direction='SELL',status='OPEN',first_seen_at=(T+timedelta(seconds=10)).isoformat(),
                          opened_at=opening)
            job=dict(masters={'A_1':position},fx_keys=['A_1'],ranks={'A_1':1},
                     completed_at=(T+timedelta(seconds=15)).isoformat())
            out=rm.followup_batches(job,T+timedelta(seconds=40))
            text=out[0][0]['description']
            self.assertIn('Seen unavailable',text)
            self.assertRegex(text,r'Now +18:00→18:15')
            self.assertIn('Yahoo Finance FX reference',text)
            self.assertIn('EURUSD SELL',text)

    def test_alias_requires_fresh_exact_symbol_response(self):
        from unittest.mock import Mock
        with TemporaryDirectory() as tmp, patch.object(feed,'ROOT',Path(tmp)), patch.object(
                feed.time,'time',return_value=SEC+20),patch.object(feed.requests,'get') as get:
            before=feed.merge('EURUSD',series(),SEC+12)
            before['bars'].pop()
            file=feed.path_for(Path(tmp),'EURUSD')
            file.parent.mkdir()
            file.write_text(json.dumps(before))
            wrong=series()
            wrong['meta']['symbol']='USD=X'
            def response(row):
                r=Mock()
                r.json.return_value=dict(chart=dict(result=[row]))
                return r
            get.side_effect=[response(wrong),response(wrong),response(wrong),response(series())]
            self.assertIn('wrong instrument',feed.refresh('EURUSD'))
            self.assertEqual(json.loads(file.read_bytes()),before)
            self.assertEqual(feed.refresh('EURUSD'),'updated')
            self.assertEqual([c.kwargs["params"]["range"] for c in get.call_args_list],['5d','1mo']*2)
            self.assertEqual(json.loads(file.read_bytes())['ticker'],'EURUSD=X')
