from datetime import datetime,timezone,timedelta
import unittest
from unittest.mock import patch
import rebel_affordable as a
import discord_messages as cards


def example(now):
    traders={}
    for i in range(1,51):
        name='T'+str(i) if i<=10 else 'HiddenTrader'+str(i)
        traders[name]=dict(rank=51-i, name=name, account_key=name, performance=dict(pf=3-i/100, adjusted=2,
            sharpe=(60-i)/100,win_rate=.8-i/100,closes=30,losses=6,active_days=7,sl_fraction=.8,qualifies=True))
    p=dict(entry=1.1,stop_loss=1.0952,take_profit=1.12,direction='BUY',status='OPEN',symbol='EUR/USD',
           opened_at=now.isoformat(),detected_utc={"OPEN":now.isoformat()},rank=50)
    quotes={'EURUSD':dict(at=now.timestamp(),minimum=.01,bid=1.0999,ask=1.1,price_usd=1000,stops=0)}
    report=dict(completed_at=now.isoformat(),source_updated_at='17:00 16.12.2026',
        traders=traders,masters={'T1_1':p,'T2_3':dict(p,symbol='XAU/USD'),'T1_2':dict(p,symbol='XAG/USD'),
                                'HiddenTrader41_1':p.copy()},source='top10',selected_count=50,checked_traders=list(traders))
    before=(now-timedelta(minutes=5)).isoformat()
    a.build(report,set(),quotes,previous=dict(completed_at=before,shortlist_since={n:before for n in traders}))
    return report,quotes

class Filter(unittest.TestCase):
    def setUp(self):
        self.now=datetime.now(timezone.utc)
        self.r,self.q=example(self.now)
        self.p=self.r['masters']['T1_1']
    def est(self,**kw):
        return a.estimate(dict(self.p,**kw),self.q,self.now.timestamp())
    def test_boundary(self):
        self.assertEqual(self.est(),('eligible',5.0))
        self.assertEqual(self.est(stop_loss=1.095199),('over $5',5.01))
        self.q['EURUSD'].update(ask=1.1001)
        self.assertEqual(self.est(),('over $5',5.20))
    def test_sell(self):
        self.assertEqual(self.est(direction='SELL',entry=1.0999,stop_loss=1.1047,take_profit=1.09),('eligible',5.0))
        self.assertEqual(self.est(direction='SELL',entry=1.0999,stop_loss=1.1,take_profit=1.09)[0],'stop reached')
    def test_missing_or_unverified(self):
        for v in (0,None,'N/A','nan',-1,1.1,1.2):
            self.assertIsNone(self.est(stop_loss=v)[1])
        for update in (dict(minimum=.1),dict(bid=1.11),dict(at=self.now.timestamp()-181),dict(price_usd=None)):
            _,self.q=example(self.now)
            self.q['EURUSD'].update(update)
            self.assertIsNone(self.est()[1])
        self.q={}
        self.assertEqual(self.est()[0],'unverified quote')
    def test_pending(self):
        self.assertEqual(self.est(direction='BUY LIMIT',status='PENDING',entry=1.099)[0],'eligible')
        self.assertEqual(self.est(direction='BUY LIMIT',status='PENDING',entry=1.101)[0],'entry no longer resting')
    def test_visibility_and_dedup(self):
        self.assertEqual(self.r['fx_keys'],['T1_1'])
        self.assertEqual(self.r['affordable']['ranked'],40)
        self.assertEqual(self.r['affordable']['eligible'],40)
        self.assertEqual(self.r['affordable']['rows'][0]['rank'],50)
        self.assertEqual(cards.new_order_keys(self.r),{'T1_1'})
        self.assertNotIn('HiddenTrader',str(cards.top10_cards(self.r,self.now)))
        self.assertFalse(a.build(self.r,{'T1_1_OPEN'},self.q,previous=self.r['affordable'])['detected'])
    def test_recheck(self):
        with patch.object(a,'prices',return_value={}):a.recheck(self.r,self.now,latest=self.r["affordable"])
        self.assertEqual(self.r['signals'],[])
        self.assertEqual(a.cards(self.r),[])
    def test_age(self):
        for value in (None,'bad',(self.now-timedelta(seconds=901)).isoformat()):
            self.p.update(opened_at=value)
            self.assertFalse(a.build(self.r,set(),self.q,previous=self.r['affordable'])['detected'])
    def test_eligibility_before_shortlist(self):
        self.r['traders']['T1']['performance']={}
        self.r['traders']['T2']['performance']['adjusted']=1.19
        board=a.build(self.r,set(),self.q,previous=self.r['affordable'])
        self.assertEqual(board['ranked'],38)
        self.assertEqual(board['eligible'],38)
        self.assertEqual(self.r['traders']['HiddenTrader12']['performance']['shortlist'],10)
    def test_no_history_stops_still_needs_a_valid_live_stop(self):
        stats=self.r['traders']['T1']['performance']
        stats['sl_fraction']=0
        seen=set()
        for stop in (None,0,1.101,1.09):
            self.p['stop_loss']=stop
            a.build(self.r,seen,self.q,previous=self.r['affordable'])
            self.assertEqual(stats['grade'],'A')
            self.assertEqual(self.r['fx_keys'],[])
            self.assertEqual(seen,{'T1_1_NO_SL'})
            self.assertFalse(self.r['signals'])
        self.p['stop_loss']=1.097
        a.build(self.r,seen,self.q,previous=self.r['affordable'])
        self.assertEqual(self.r['fx_keys'],['T1_1'])
        self.p['stop_loss']=None
        with patch.object(a,'prices',return_value=self.q):
            a.recheck(self.r,self.now,latest=self.r['affordable'])
        self.assertEqual(self.r['fx_keys'],[])
