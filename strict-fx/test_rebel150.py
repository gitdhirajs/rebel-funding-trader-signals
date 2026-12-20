"""Rebel full-board eligibility and unseen signals, with no network calls."""
from datetime import datetime,timezone
from unittest import TestCase
from unittest.mock import patch,Mock
import rebel_feed as feed
import rebel_affordable as a

class Screen(TestCase):
    def setUp(self):
        self.now=datetime(2026,12,16,19,tzinfo=timezone.utc)
        self.source="19:00 16.12.2026"
        self.row=dict(symbol="EUR/USD",openPrice=1.1,volume=1000,type="BUY",stopLoss=1.097,
                      date=self.now.isoformat(),orderId=3)
        self.history=[feed.convert_trade(dict(self.row,orderId=400+i,clearProfit=-10 if i%3==0 else 25,
                openTime=f"2026-12-{i%10+1:02}T{i//10:02}:01:00Z",
                closeTime=f"2026-12-{i%10+1:02}T{i//10:02}:50:00Z",
                stopLoss=None if i<6 else 1.097),True) for i in range(30)]
        self.q={'EURUSD':dict(at=self.now.timestamp(),minimum=.01,bid=1.0999,ask=1.1,stops=0,price_usd=1000)}
    def score(self,history=None,positions=None):
        return a.fx_performance(dict(trader=dict(upl=500000),closed=self.history if history is None else history,
             current=positions or []),self.source,self.q,self.now.timestamp())
    def test_fx_evidence(self):
        s=self.score()
        self.assertTrue(s['qualifies'])
        self.assertEqual(s['sl_fraction'],.8)
        self.assertEqual(s['groups'],30)
        metal=dict(self.history[0],Symbol="XAU/USD",**{'Order number':'99','P/L':99999})
        self.assertEqual(s,self.score(self.history+[self.history[-1],metal]))
        self.assertTrue(self.score(self.history[:-1]+[metal])['qualifies'])
        self.history[-1]['Stop loss']=0
        self.assertTrue(self.score()['qualifies'])
        for row in self.history:row['Stop loss']=None
        self.assertEqual(self.score()['sl_fraction'],0)
        self.assertEqual(a.grade(self.score()),'A')
    def test_thresholds(self):
        s=dict(closes=20,losses=5,active_days=5,sharpe=.2,pf=1.5,adjusted=1.2,sl_fraction=.8,win_rate=.4)
        self.assertEqual(a.grade(s),'A')
        self.assertEqual(a.grade(dict(s, closes=19, active_days=7)),'B')
        self.assertEqual(a.grade(dict(s, losses=4)),'B')
        self.assertFalse(a.passes(dict(s, closes=30, active_days=4)))
        s.update(closes=10,losses=3)
        self.assertEqual(a.grade(s),'B')
        self.assertFalse(a.passes(dict(s, closes=9, losses=5)))
        self.assertFalse(a.passes(dict(s, closes=30, losses=2)))
        for fraction in (None,0,.79,.8,1):
            self.assertEqual(a.grade(dict(s,sl_fraction=fraction)),'B')
        del s['sl_fraction']
        self.assertEqual(a.grade(s),'B')
        for k in set(s)-{'win_rate'}:
            self.assertFalse(a.passes(dict(s,**{k:s[k]-.00001})))
        for key in s:
            self.assertFalse(a.passes(dict(s,**{key:None})))
    def test_mixed_floating_exposure(self):
        active=[feed.convert_trade(dict(self.row,symbol='XAU/USD',orderId=1)),
                feed.convert_trade(dict(self.row,volume=5000000))]
        s=self.score(positions=active)
        self.assertAlmostEqual(s['fx_float'],-500)
        self.assertFalse(s['qualifies'])
        self.assertAlmostEqual(s['adjusted'],500/600)
        self.q.clear()
        self.assertFalse(self.score(positions=active)['qualifies'])
        self.assertTrue(self.score(positions=active[:1])['qualifies'])
    def test_rank_150_becomes_eligible(self):
        name="New"
        p=dict(symbol='EURUSD',status='OPEN',entry=1.1,direction='BUY',stop_loss=1.097,opened_at=self.now.isoformat())
        traders={name:dict(rank=150,account_key='id-150',performance=self.score(self.history[:5]))}
        report=dict(traders=traders,checked_traders=[name],selected_count=150,completed_at=self.now.isoformat(),
                    source_updated_at=self.source,masters={'New_33':p})
        seen=set()
        self.assertFalse(a.build(report,seen,self.q)['detected'])
        traders[name]['performance']=self.score()
        p['detected_utc']={'OPEN':self.now.isoformat()}
        first=a.build(report,seen,self.q,previous=report['affordable'])
        self.assertRegex(a.rank_text(first),r'A +20 +5 +5 Research')
        self.assertRegex(a.rank_text(first),r'B +10 +5 +3 Observation only')
        self.assertIn('complete active UTC days',a.rank_text(first))
        self.assertNotIn('≥80%',a.rank_text(first))
        self.assertIn('Every new alert requires a valid stop',a.rank_text(first))
        self.assertEqual(first['detected'],0)
        self.assertFalse(seen)
        later=self.now.replace(second=30).isoformat()
        report['completed_at']=later
        report['masters']['New_34']=dict(p,opened_at=later,detected_utc={'OPEN':later})
        board=a.build(report,seen,self.q,previous=first)
        self.assertEqual(report['fx_keys'],['New_34'])
        self.assertIn('Top 150',str(a.cards(report)))
        self.assertFalse(a.build(report,seen,self.q,previous=board)['detected'])
    def test_public_board_collisions(self):
        traders=[dict(id=str(i),viewGrant=f'grant-{i}',profit=200-i,upl=0,name='Same' if i<=2 else str(i)) for i in range(1,152)]
        with patch.object(feed,'fetch_leaderboard',return_value=dict(leaderboard=traders,lastUpdate=self.source)),patch.object(feed.time,'sleep'),patch.object(feed.requests.Session,'post') as post:
            post.return_value=Mock(status_code=200,is_redirect=False)
            post.return_value.json.return_value=[]
            result=feed.fetch_top10(limit=a.TOP)
            self.assertEqual(len(result['results']),150)
            self.assertEqual(len({r['trader']['name'] for r in result['results']}),150)
            self.assertEqual(post.call_count,300)
            for call in post.call_args_list:
                self.assertEqual(call.kwargs['headers']['X-View-Grant'], 'grant-'+call.kwargs['json'])
            self.assertNotIn('viewGrant',repr(result))
            self.assertNotIn('grant-',repr(result))
            self.assertFalse(result['errors'])


    def test_time_and_identity_boundaries(self):
        since='2026-12-16T19:00:00+00:00'
        new='2026-12-17T00:30:01+05:30'
        end='2026-12-16T19:05:00Z'
        p=dict(status='OPEN',detected_utc={'OPEN':end},opened_at=new)
        self.assertTrue(a._after_admission(p,since,end))
        for invalid in [None,'invalid','2026-12-16T19:01:00',since,'2026-12-16T19:07:00Z']:
            self.assertFalse(a._after_admission(dict(p,opened_at=invalid),since,end))
        for old in [None,since,'2026-12-16T18:59:59Z']:
            self.assertFalse(a._after_admission(dict(p,detected_utc={'PENDING':old,'OPEN':end}),since,end))
        self.assertFalse(a._after_admission(p,None,end))
        self.assertNotEqual(a.account_key('1',self.source),a.account_key('2',self.source))
        self.assertNotEqual(a.account_key('1',self.source),a.account_key('1','12:00 15.01.2027'))

    def test_persist_across_restart_and_reset_on_shortlist_exit(self):
        import json
        report=dict(completed_at='2026-12-16T19:00:00Z',traders={'A':dict(account_key='acct')})
        cutoff=a._admissions(report,['A'],{})
        prior=json.loads(json.dumps(dict(completed_at=report['completed_at'],shortlist_since=cutoff)))
        report['completed_at']='2026-12-16T19:05:00Z'
        self.assertEqual(a._admissions(report,['A'],prior),cutoff)
        dropped=a._admissions(report,[],prior)
        self.assertFalse(dropped)
        self.assertNotEqual(a._admissions(report,['A'],dict(prior,shortlist_since=dropped)),cutoff)
        report['traders']['A']['account_key']='other'
        self.assertEqual(a._admissions(report,['A'],prior),{'other':'2026-12-16T19:05:00+00:00'})
