from copy import deepcopy
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import math
import pandas as pd
import numpy as np

import discord_messages as cards
import riskmetrics_preview as rm
from test_rebel_affordable import example

T=datetime(2026,5,12,14,0,tzinfo=timezone.utc)
M=timedelta(minutes=1)
Q=rm.STEP


class Offline(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        (self.root/'M15').mkdir()
        (self.root/'symbol_map.csv').write_text('symbol,broker_name\nUSTEC.v,USTEC\nXAU/USD,XAUUSD\nEUR/USD,EURUSD\n')
        self.feed=rm.Feed('Asia/Kolkata',((T-4*Q,T+3*Q),),True)
        self.feeds={s:self.feed for s in ['USTEC.v','XAU/USD','EUR/USD']}
        self.data=pd.DataFrame(dict(symbol='USTEC.v',time=pd.date_range(T-605*Q,periods=609,freq='15min')
                      .tz_convert('Asia/Kolkata').tz_localize(None),
                      close=[20000+30*math.sin(i*.231)+i*.05 for i in range(609)]))
        self.save()

    def save(self,filename='USTEC_v'):
        self.data.to_parquet(self.root/'M15'/(filename+'.parquet'),index=False)
        self.archive=rm.Archive(self.root,self.feeds)

    def test_reference_independent_ewma_and_prior_window(self):
        b=self.archive.snapshot('USTEC',T+M)
        prices=self.data.close.to_numpy()[:605]
        r=np.diff(np.log(prices))
        sig=np.sqrt(pd.Series(r*r).ewm(alpha=.06,adjust=False).mean().to_numpy())
        self.assertAlmostEqual(b.sigma,sig[-1],13)
        self.assertAlmostEqual(b.close,prices[-1])
        for p,expected in zip((b.p20,b.p80),np.percentile(sig[-501:-1],[20,80])):
            self.assertAlmostEqual(p,expected,13)
        self.assertAlmostEqual(b.low,prices[-1]*np.exp(-1.64485362695*sig[-1]),8)
        self.assertAlmostEqual(b.high,prices[-1]*np.exp(1.64485362695*sig[-1]),8)
        self.assertEqual(b.end,T+Q)

    def test_partial_future_and_next_close_never_required(self):
        original=self.archive.snapshot('USTEC.v',T+14*M)
        self.data.loc[605:,'close']=1e10
        self.data.loc[605:,'symbol']='XAU/USD'
        self.save()
        self.assertEqual(self.archive.snapshot('USTEC',T),original)
        self.data=self.data.iloc[:605]
        self.save()
        self.assertEqual(self.archive.snapshot('USTEC',T+M),original)

    def test_retro_strict_boundary_and_timezone(self):
        self.assertEqual(self.archive.snapshot('USTEC','2026-05-12T19:30:00+05:30'),self.archive.snapshot('USTEC',T))
        self.assertEqual(self.archive.snapshot('USTEC',T,before=True).cutoff,T-Q)
        self.assertEqual(self.archive.snapshot('USTEC',T+M,before=True).cutoff,T)
        with self.assertRaisesRegex(rm.Unavailable,'timestamp'):
            self.archive.snapshot('USTEC',T.replace(tzinfo=None))

    def test_wrong_symbol_never_gold(self):
        self.data['symbol']='XAU/USD'
        self.data['close']=3500.
        self.save('XAU_USD')
        self.assertEqual(self.archive.snapshot('XAUUSD',T).close,3500)
        self.assertGreater(self.archive.snapshot('USTEC',T).low,19000)
        self.save()
        with self.assertRaisesRegex(rm.Unavailable,'instrument'):
            self.archive.snapshot('USTEC',T)
        with self.assertRaisesRegex(rm.Unavailable,'mapping'):
            self.archive.snapshot('NAS100',T)

    def test_invalid_feed_and_bounds(self):
        for feeds,reason in [({},'unverified'),({'USTEC.v':rm.Feed(None,(),True)},'timezone'),
                             ({'USTEC.v':rm.Feed('UTC',())},'availability'),
                             ({'USTEC.v':rm.Feed('Asia/Kolkata',((T-12*Q,T),),True)},'forecast')]:
            with self.assertRaisesRegex(rm.Unavailable,reason):
                rm.Archive(self.root,feeds).snapshot('USTEC',T)
        (self.root/'M15/USTEC_v.parquet').unlink()
        with self.assertRaisesRegex(rm.Unavailable,'missing'):
            self.archive.snapshot('USTEC',T)

    def test_history_quality(self):
        original=self.data
        for df,reason in [(original.drop(604),'stale'),(original.drop(603),'gap'),
                          (original.iloc[104:],'501'),(original.assign(close=-1),'invalid'),
                          (original.assign(close=np.nan),'invalid'),
                          (original.iloc[[0]+list(range(len(original)))],'duplicate')]:
            self.data=df
            self.save()
            with self.subTest(reason=reason),self.assertRaisesRegex(rm.Unavailable,reason):
                self.archive.snapshot('USTEC',T)

    def test_seed_and_older_break(self):
        rows=[(T-(504-i)*Q,100. if i<2 else 110.) for i in range(504) if i!=1]
        b=rm.calculate(rows,T)
        self.assertEqual(b.sigma,0)
        self.assertEqual(b.regime,'typical')
        prices=[100.,110.]+[110.]*500
        rows=[(T-(502-i)*Q,p) for i,p in enumerate(prices)]
        self.assertAlmostEqual(rm.calculate(rows,T).sigma,math.log(1.1)*.94**250,14)

    def test_entry_direction_and_review_do_not_move_seen(self):
        pos=dict(symbol='USTEC.v',direction='BUY',entry=999,entry_at=T-2*M,status='OPEN')
        view=rm.context(pos,T+M,T+Q+M,self.archive,refresh=True)
        self.assertEqual(len(view),4)
        self.assertIn('retrospective',view[1])
        self.assertIn('SEEN (elapsed)',view[2])
        self.assertIn('Refreshed',view[3])
        pos.update(entry=50000,direction='SELL')
        self.assertEqual(view,rm.context(pos,T+M,T+Q+M,self.archive,refresh=True))
        pos['entry_at']=None
        self.assertEqual(len(rm.context(pos,T+M,T+2*M,self.archive)),2)
        pos.update(opened_at=T-M,status='PENDING')
        self.assertNotIn('Pre-entry',str(rm.context(pos,T+M,T+2*M,self.archive)))

    def test_real_format_local_preview_only(self):
        self.data['symbol']='EUR/USD'
        self.data['close']/=18000
        self.save('EUR_USD')
        report,_=example(T+M)
        before=deepcopy(report)
        kwargs=dict(seen_by_event={('T1_1','OPEN'):T+M},review_at=T+2*M,archive=self.archive)
        with patch('requests.sessions.Session.request',side_effect=AssertionError('offline only')):
            preview=cards.preview_top10_cards(report,**kwargs)
        self.assertEqual(report,before)
        self.assertNotIn('RiskMetrics',str(cards.top10_cards(report,T)))
        self.assertIn('RiskMetrics · EURUSD',preview[-1]['title'])
        self.assertIn('90% model range',preview[-1]['description'])
        self.assertNotIn('XAU',str(preview))
        self.assertTrue(cards.embed_batches(preview))
        kwargs['review_at']=T+timedelta(hours=16)
        self.assertIn('SKIP',str(cards.preview_top10_cards(report,**kwargs)))
        kwargs['seen_by_event']={}
        self.assertNotIn('model range',str(cards.preview_top10_cards(report,**kwargs)))
        for p in [dict(stop_loss=None),dict(sl_usd=None),dict(sl_usd=5.01),dict(symbol='USTEC.v')]:
            bad=deepcopy(report)
            bad['masters']['T1_1'].update(p)
            self.assertEqual(cards.preview_top10_cards(bad,**kwargs),[])
        self.assertEqual(cards.preview_top10_cards(dict(report,fx_keys=[]),**kwargs),[])

    def test_saved_archive_fails_closed(self):
        if not (rm.ROOT/'M15/USTEC_v.parquet').is_file():self.skipTest('no saved USTEC')
        with self.assertRaisesRegex(rm.Unavailable,'unverified'):
            rm.Archive().snapshot('USTEC',T)

    def test_late_publication_does_not_backfill(self):
        self.data['available_at']=self.data.time.dt.tz_localize('Asia/Kolkata').dt.tz_convert('UTC')+Q
        self.data.loc[604,'available_at']=T+3*M
        self.save()
        with self.assertRaisesRegex(rm.Unavailable,'incomplete'):
            self.archive.snapshot('USTEC',T+M)
        self.assertEqual(self.archive.snapshot('USTEC',T+4*M).cutoff,T)
        pre=self.archive.snapshot('USTEC',T+4*M,before=True)
        self.assertEqual(pre.cutoff,T)
        with self.assertRaisesRegex(rm.Unavailable,'incomplete'):
            self.archive.snapshot('USTEC',T+3*M,before=True)

    def test_unverified_open_time_is_not_a_fill(self):
        p=dict(symbol='USTEC',status='OPEN',opened_at=T-M)
        self.assertNotIn('Pre-entry',str(rm.context(p,T,T+M,self.archive)))
        p.update(entry_at=T+M)
        self.assertNotIn('range',str(rm.context(p,T,T+M,self.archive)))

    def test_saved_prices_native_clock(self):
        from preview_riskmetrics import diagnostic
        if not (rm.ROOT/'M15/USTEC_v.parquet').is_file():self.skipTest('no saved USTEC')
        for symbol in ['USTEC','EURUSD']:
            archive=rm.Archive()
            cut=datetime(2026,6,8,18)
            b=diagnostic(archive,symbol,cut)
            _,path=archive.resolve(symbol)
            data=archive.load(path)
            past=data[data.time<cut]
            r=np.log(past.close).diff()[past.time.diff()==Q]
            sig=(r*r).ewm(alpha=.06,adjust=False).mean().pow(.5)
            self.assertAlmostEqual(b.sigma,sig.iloc[-1],13)
            self.assertEqual(b.close,past.close.iloc[-1])
            self.assertAlmostEqual(b.p80,sig.iloc[-501:-1].quantile(.8),13)
