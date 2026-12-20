from datetime import datetime, timezone, timedelta
from statistics import stdev, mean
from unittest import TestCase
from unittest.mock import patch
import trader_rank
import pf_priority as pf
import discord_messages as cards
import gold_setup as gold
import rebel_chart
import rebel_structure


class RankTests(TestCase):
    def test_utc_dedup_and_complete_days(self):
        def order(i, day, pnl):
            return {'Order number':str(i),'Closed at':day,'P/L':pnl,'Symbol':'XAU/USD'}
        closed=[order(1,'2026-12-02T01:00:00+02:00',10),order(2,'2026-12-03',-5),
                order(3,'2026-12-04',100),order(4,'2026-11-30',99),order(5,'2026-12-05',11)]
        r=pf.performance(dict(closed=closed+closed,trader={'upl':-5}),'09:00 04.12.2026')
        self.assertEqual(r['closes'],3)
        self.assertEqual(r['win_rate'],2/3)
        self.assertEqual(r['pf'],22)
        self.assertEqual(r['adjusted'],11)
        self.assertEqual(r['active_days'],2)
        self.assertAlmostEqual(r['sharpe'],mean([10,0,-5])/stdev([10,0,-5]))

    def test_insufficient_and_zero_variance(self):
        cases=[{}, {1:('X','2026-12-01',1)},
               {1:('X','2026-12-01',1),2:('X','2026-12-02',1)}]
        for c in cases:
            self.assertIsNone(trader_rank.metrics(c,datetime(2026,12,3))['sharpe'])

    def test_percentile_ties_and_evidence(self):
        def row(rank,adj,n):
            return dict(name=str(rank),rank=rank,performance=dict(adjusted=adj,pf=adj,win_rate=.5,
                        sharpe=.5,closes=n,active_days=6,losses=2))
        traders={str(i):row(i,p,n) for i,p,n in [(1,1,50),(2,2,5),(3,2,20),(4,None,2)]}
        trader_rank.rank(traders)
        self.assertEqual([t['performance']['score'] for t in traders.values()],[30,30,60,None])
        self.assertEqual([t['performance']['place'] for t in traders.values()],[2,3,1,None])
        card=cards._leaderboard(dict(traders=traders,checked_traders=list(traders)))
        self.assertLess(card['description'].index('#3'),card['description'].index('#1'))
        self.assertIn('3~',card['description'])

class SetupTests(TestCase):
    def setUp(self):
        self.bars=[[300*i,100,101,99,100] for i in range(40)]
        self.bars[-2][1:]=[100,103,99.8,102]
        self.bars[-1][1:]=[102,103,100.9,101.8]
        self.now=datetime(2026,12,16,10,2,tzinfo=timezone.utc)
        self.order=dict(symbol='XAU/USD',status='OPEN',direction='BUY',opened_at=self.now.isoformat())
        self.report=dict(masters={'A_1':self.order},traders={'A':dict(rank=1)},checked_traders=['A'],
                         ranking=True,pf_view={})

    def test_symmetric_retest_and_invalid_break(self):
        self.assertEqual(gold.retest(self.bars,'BUY',300)['level'],101)
        mirror=[[t,200-o,200-l,200-h,200-c] for t,o,h,l,c in self.bars]
        self.assertEqual(gold.retest(mirror,'SELL',300)['level'],99)
        self.bars[-1][4]=100.95
        self.assertIsNone(gold.retest(self.bars,'BUY',300))
        self.assertIsNone(gold.retest(self.bars[:-1],'BUY',300))

    def test_quarters_skip_gaps(self):
        self.assertEqual(len(gold.quarters(self.bars[:6])),2)
        self.assertEqual(len(gold.quarters(self.bars[1:6])),1)

    def test_no_future_bars_or_opposite_trend(self):
        fifteen=[[i*900,100,101,99,100] for i in range(100)]
        five=[[t+78000,o,h,l,c] for t,o,h,l,c in self.bars]
        with patch.object(gold,'trend',side_effect=['BUY','mixed','BUY']*2+['BUY','SELL','BUY']):
            self.assertTrue(gold.evaluate(five,fifteen,90000)['BUY']['match'])
            self.assertFalse(gold.evaluate(five,fifteen,89999)['BUY']['match'])
            self.assertFalse(gold.evaluate(five,fifteen,90000)['BUY']['match'])

    def test_same_quarter_reuses_bias_but_rechecks_the_five_minute_trigger(self):
        fifteen=[[i*900,100,101,99,100] for i in range(101)]
        five=[[t+78300,o,h,l,c] for t,o,h,l,c in self.bars]
        cache={}
        with patch.object(gold,'trend',side_effect=['BUY','mixed','BUY','SELL','SELL','mixed']) as tr:
            self.assertFalse(gold.evaluate(five,fifteen,90000,cache)['BUY']['match'])
            self.assertTrue(gold.evaluate(five,fifteen,90300,cache)['BUY']['match'])
            self.assertEqual(tr.call_count,3)
            self.assertFalse(gold.evaluate(five,fifteen,90900,cache)['BUY']['aligned'])
            self.assertEqual(tr.call_count,6)

    def test_only_known_fresh_one_sided_entries(self):
        keys={'A_1'}
        when=str(int(self.now.timestamp())//300*300)
        check=dict(bias=['BUY','mixed','BUY'],BUY=dict(match=True,triggers={'M5':dict(level=101,midpoint=99.5,half=False)}))
        chart=dict(symbol='XAUUSD',gold_checks={when:check})
        def text():
            return gold.match_text(self.report,keys,self.now,chart)
        self.assertIn('#1 BUY',text())
        self.assertFalse(gold.candidates(self.report,keys,self.now+timedelta(seconds=901)))
        self.report['masters']['A_0']=dict(self.order,direction='SELL')
        self.assertFalse(text())
        chart['structure']={'BUY':dict(flags=[])}
        self.assertEqual(rebel_structure.direction_context(self.report,keys,chart,None)[0]['ranks'],[])
        self.report['masters']['A_0']['status']='PENDING'
        self.assertTrue(text())
        self.order['opened_at']='2026-12-16T10:00:00'
        self.assertFalse(text())
        self.order['status']='PENDING'
        self.assertFalse(text())

    def test_live_focus_and_proxy(self):
        self.report['masters']['A_2']=dict(self.order,symbol='EUR/USD')
        self.assertEqual(rebel_chart.focus_symbol(self.report,self.report['masters']),'XAUUSD')
        self.assertFalse(gold.match_text(self.report,{'A_1'},self.now,{'symbol':'EURUSD'}))
