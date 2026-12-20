"""Offline tests of the overlap gate, short histories and observation alerts."""
from datetime import datetime, timezone, timedelta
from unittest import TestCase
from unittest.mock import patch
import rebel_affordable as fx
from test_rebel_affordable import example


def trade(day, **fields):
    row={'Entry time':f'2026-12-{day:02}T11:00:00Z','Closed at':f'2026-12-{day:02}T12:00:00Z',
         'Order number':str(day),'Symbol':'EUR/USD','Direction':'BUY','Volume':1000,
         'Open price':1.1,'Close price':1.11,'Stop loss':1.09,'Take profit':1.11,'P/L':10}
    return {**row,**fields}


class GradeC(TestCase):
    def setUp(self):
        self.history=[trade(i) for i in range(1,6)]
        self.history[-1].update({'Close price':1.09,'P/L':-10})
        self.stats=fx.fx_performance(dict(trader={'gain':'10.00%'},closed=self.history,current=[]),
                                     '17:00 16.12.2026',{},0)

    def test_short_history(self):
        s=self.stats
        self.assertEqual(fx.grade(s),'C')
        self.assertEqual((s['tp_wins'],s['fixed_pf'],s['groups']),(4,4,5))
        for k,v in dict(gain_pct=9.99,pf=1.99,adjusted=1.19,sharpe=.19,closes=4,losses=0,
                        fixed_pf=1.49,targets=4,sl_fraction=.8,tp_wins=0,wins=2,active_days=2,
                        overlaps=1,win_rate=1,unsafe_adds=None).items():
            with self.subTest(k=k):
                self.assertIsNone(fx.grade(dict(s,**{k:v})))
        self.history[0]['Entry time']=None
        self.assertIsNone(fx.exposure(self.history)['unsafe_adds'])

    def test_unsafe_basket_flags_ab_and_blocks_c(self):
        s=dict(self.stats,closes=25,losses=5)
        for direction,adverse in [('SELL',1.11),('BUY',1.09)]:
            first=trade(1,Direction=direction)
            add=trade(1,Direction=direction,**{'Open price':adverse,'Entry time':'2026-12-01T11:10:00Z'})
            for change in [{'Stop loss':None},{'Volume':2000}]:
                result=fx.exposure([first,dict(add,**change)])
                self.assertEqual(result['unsafe_adds'],1)
                self.assertEqual(fx.grade({**s,**result}),'A')
                self.assertIsNone(fx.grade(dict(self.stats,overlaps=1,unsafe_adds=1)))
                self.assertIn('Flagged adds 1',fx.stats_line(fx.trader_stats(dict(performance=result))))
            self.assertEqual(fx.exposure([first],[dict(add,Status='OPEN',Volume=2000)])['unsafe_adds'],1)
            nonoverlap=dict(add,Volume=2000,**{'Entry time':first['Closed at']})
            self.assertEqual(fx.exposure([first,nonoverlap])['overlaps'],0)
        self.assertEqual(fx.grade(dict(s,overlaps=1,sl_fraction=0,unsafe_adds=25)),'A')
        self.assertEqual(fx.grade(dict(s,overlaps=0,sl_fraction=0)),'A')

    def test_weighted_basket_and_expiry(self):
        one=trade(1,**{'Open price':1.00,'Closed at':'2026-12-01T11:30:00Z'})
        two=trade(1,**{'Open price':1.20,'Entry time':'2026-12-01T11:10:00Z'})
        three=trade(1,**{'Open price':1.15,'Entry time':'2026-12-01T11:20:00Z','Stop loss':None})
        self.assertEqual(fx.exposure([one,two,three])['unsafe_adds'],0)
        three['Entry time']='2026-12-01T11:30:00Z'
        self.assertEqual(fx.exposure([one,two,three])['unsafe_adds'],1)

    def test_automatic_entry_exit_and_all_150_in_rank_pages(self):
        now=datetime.now(timezone.utc)
        report,q=example(now)
        traders={f'Peer{i:03}':dict(rank=i,account_key=str(i),gain='10.00%',performance=self.stats.copy())
                 for i in range(1,151)}
        report.update(traders=traders,checked_traders=list(traders),masters={},selected_count=150)
        newcomer=traders['Peer150']
        newcomer['gain']='9.99%'
        first=fx.build(report,set(),q,previous={})
        self.assertNotIn('150',first['shortlist_since'])
        newcomer['gain']='10.00%'
        report['completed_at']=(now+timedelta(minutes=5)).isoformat()
        second=fx.build(report,set(),q,previous=first)
        self.assertEqual(second['eligible'],150)
        self.assertEqual(second['shortlist_since']['150'],report['completed_at'])
        self.assertEqual(second['shortlist_since']['1'],first['completed_at'])
        for rules in (True,False):
            pages=fx.rank_pages(second,show_rules=rules)
            self.assertGreater(len(pages),1)
            self.assertTrue(all(len(p.encode('utf-16-le'))<=7900 for p in pages))
            text=''.join(pages)
            self.assertTrue(all(text.count(name)==1 for name in traders))
        newcomer['performance']['tp_wins']=0
        third=fx.build(report,set(),q,previous=second)
        self.assertNotIn('150',third['shortlist_since'])
        self.assertIsNone(newcomer['performance']['shortlist'])

    def test_alert_and_rank(self):
        now=datetime.now(timezone.utc)
        report,q=example(now)
        trader=report['traders']['T1']
        trader.update(gain='10.0%',performance=self.stats)
        board=fx.build(report,set(),q,previous=report['affordable'])
        self.assertEqual(self.stats['shortlist'],40)
        self.assertEqual(report['fx_keys'],['T1_1'])
        board['shortlist_since'].pop('T1')
        report['traders']={'T1':trader}
        report['masters']={'T1_1':report['masters']['T1_1']}
        self.assertFalse(fx.build(report,set(),q,previous=board)['detected'])
        old=(now-timedelta(minutes=10)).isoformat()
        board.update(completed_at=old,shortlist_since={'T1':old})
        self.assertEqual(fx.build(report,set(),q,previous=board)['detected'],1)
        self.assertIn('Grade C is for observation only',str(fx.cards(report)))
        self.assertIn('OBSERVATION ONLY',fx.grade_label('C'))
        report['masters']['T1_1']['take_profit']=None
        with patch.object(fx,'prices',return_value=q):
            fx.recheck(report,now,latest=board)
        self.assertFalse(report['fx_keys'])
        for change in [dict(take_profit=0),dict(stop_loss=0,take_profit=1.11),
                       dict(stop_loss=1.09,take_profit=1.11)]:
            report['masters']['T1_1'].update(change)
            self.assertFalse(fx.build(report,set(),q,previous=board)['detected'])
