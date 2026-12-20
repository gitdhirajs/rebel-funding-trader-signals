import gzip
import json
from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import rebel_affordable as fx
import rebel_snapshot as snap
import publish_public_fx as collector
from test_rebel_affordable import example


class Early(TestCase):
    def setUp(self):
        self.now=datetime.now(timezone.utc)
        self.report,self.q=example(self.now)
        self.stats=dict(pf=1.5,adjusted=1.2,win_rate=.6,sharpe=.2,active_days=2,
                        closes=5,losses=2,targets=5,sl_fraction=1,fixed_pf=1.5,
                        within_budget=1,unsafe_adds=0,overlaps=1)
        self.report['traders']['T1']['performance']=self.stats
        self.p=self.report['masters']['T1_1']
        self.report['masters']={'T1_1':self.p}
        self.prior=self.report['affordable']

    def test_grade_and_gates(self):
        self.assertEqual(fx.grade(self.stats),'W')
        for key in ('pf','adjusted','sharpe','active_days','closes','losses','targets',
                    'sl_fraction','fixed_pf','within_budget','unsafe_adds'):
            with self.subTest(key=key):
                self.assertIsNone(fx.grade(dict(self.stats,**{key:1 if key=='unsafe_adds' else 0})))
        self.assertEqual(fx.grade(dict(self.stats,closes=10,losses=3,active_days=5)),'B')
        self.assertEqual(fx.grade(dict(self.stats,overlaps=0,active_days=3,gain_pct=10,pf=2,
                                       wins=3,tp_wins=1)),'C')

    def test_fit_at_boundary(self):
        x={'Symbol':'EUR/USD','Open price':1.1,'Stop loss':1.0952,'Direction':'BUY'}
        self.assertTrue(fx.historical_fit(x,self.q,self.now.timestamp()))
        for change in [{'Stop loss':1.09519},{'Stop loss':1.1},{'Symbol':'XAUUSD'}]:
            self.assertFalse(fx.historical_fit({**x,**change},self.q,self.now.timestamp()))
        self.assertFalse(fx.historical_fit(x,{},self.now.timestamp()))

    def build(self,**kw):
        return fx.build(self.report,set(),self.q,previous=self.prior,**kw)

    def test_observation(self):
        board=self.build()
        self.assertEqual(board['observations'],1)
        self.assertEqual(board['observation_alerts'],1)
        self.assertIn('OBSERVATION ONLY',str(fx.cards(self.report)))
        self.assertIn('Early watch',fx.rank_text(board))
        self.assertEqual(self.stats['shortlist'],board['eligible'])
        with patch.object(fx,'prices',return_value=self.q):
            fx.recheck(self.report,self.now,latest=dict(board,completed_at='later'))
        self.assertFalse(self.report['fx_keys'])
        for k in ['stop_loss','take_profit','symbol','opened_at']:
            with patch.dict(self.p,{k:None}):
                self.assertFalse(self.build()['detected'])
                self.assertFalse(self.report['watch_keys'])
        self.assertFalse(self.build(active={'Old_7':dict(symbol='EURUSD')})['detected'])
        self.report['masters']['T1_2']=self.p.copy()
        self.assertFalse(self.build()['detected'])

    def test_competing_pairs_and_promotion(self):
        self.report['masters']['T2_2']=self.p.copy()
        board=self.build()
        self.assertEqual(self.report['fx_keys'],['T2_2'])
        self.assertEqual(board['filtered']['pair already alerted'],1)
        self.stats.update(closes=10,active_days=5,losses=3)
        second=fx.build(self.report,{'T2_2_OPEN'},self.q,previous=board)
        self.assertEqual(self.stats['grade'],'B')
        self.assertEqual(board['shortlist_since'],second['shortlist_since'])
        self.assertFalse(self.report['fx_keys'])

    def test_snapshot_freshness(self):
        at=self.now.timestamp()
        data=dict(started=at-190,finished=at,selected=[dict(id='1')],errors=[],
                  results=[dict(trader=dict(id='1'),observed_at=self.now.isoformat())])
        with TemporaryDirectory() as d,patch.object(snap,'ROOT',Path(d)):
            (Path(d)/'board.json.gz').write_bytes(gzip.compress(json.dumps(data).encode()))
            self.assertEqual(snap.next_board({}),data)
            self.assertIsNone(snap.next_board(dict(collection_finished=at)))
            with patch.object(snap.time,'time',return_value=at+91),self.assertRaises(ValueError):
                snap.next_board({})

    def test_pool_any_grade_with_hard_limits(self):
        self.report['fx_pool']=dict(total=37,fresh=1,missing=0,waiting=36)
        self.report['traders']['T1'].update(fx_member=True,performance=dict(closes=1))
        self.p['take_profit']=None
        board=self.build()
        self.assertEqual((board['eligible'],board['detected'],board['ungraded']),(1,1,1))
        self.assertIn('Ungraded',str(fx.cards(self.report)))
        self.assertIn('SR',str(fx.cards(self.report)))
        self.assertIn('37 enrolled',fx.rank_text(board))
        with patch.object(fx,'prices',return_value=self.q):
            fx.recheck(self.report,self.now,latest=board)
            self.assertEqual(self.report['fx_keys'],['T1_1'])
            fx.recheck(self.report,self.now+timedelta(seconds=901),latest=board)
            self.assertFalse(self.report['fx_keys'])
        for change in [dict(symbol='XAU/USD'),dict(symbol='BTCUSD'),dict(stop_loss=None),
                       dict(stop_loss=1.095199),dict(stop_loss=1.11),dict(take_profit=1.08)]:
            with self.subTest(change=change),patch.dict(self.p,change):
                self.assertFalse(self.build()['detected'])
                self.assertFalse(self.report['watch_keys'])
        self.assertFalse(self.build(active={'T2_3':dict(symbol='EURUSD')})['detected'])
        self.report['traders']['T1']['performance']=self.stats
        self.stats.update(active_days=6,closes=20,losses=7)
        self.assertTrue(self.build()['detected'])
        self.assertEqual(self.stats['grade'],'A')
        self.p.update(stop_loss=None)
        self.assertFalse(self.build()['detected'])
        self.assertFalse(self.report['watch_keys'])

    def test_dynamic_selection_rotation_rollover_and_proof(self):
        import time
        start=time.time()
        source='14:00 18.12.2026'
        rows=[dict(id=str(i),profit=100+i,upl=0,viewGrant='fake',name=str(i)) for i in range(100)]
        data=dict(lastUpdate=source,leaderboard=rows)
        def close(i):
            return dict(orderId=i+1,openPrice=1.1,symbol='EUR/USD',type='BUY',stopLoss=1.0952,
                        closeTime='2026-12-15T10:00:00Z',status='WIN')
        members={t['id']:dict(at=start-60,profit=t['profit'],
                 closed=[collector.rebel_feed.convert_trade(close(i),True)]) for i,t in enumerate(rows[:37])}
        def response(session,route,t):
            if route=='history':return [dict(orderId=200,symbol='XAUUSD',type='BUY',openPrice=1)]
            return [close(int(t['id']))] if t['id']=='99' else []
        with TemporaryDirectory() as d,patch.object(collector,'CACHE',Path(d)/'pool.json'), \
             patch.object(collector.rebel_feed,'fetch_leaderboard',return_value=data), \
             patch.object(collector,'pricing',return_value=self.q), \
             patch.object(collector,'request',side_effect=lambda f,*a:f(*a)), \
             patch.object(collector,'tab',side_effect=response) as read,patch.object(snap,'ROOT',Path(d)):
            collector.CACHE.write_text(json.dumps(dict(month='2026-12',members=members)))
            (Path(d)/'enabled').touch()
            (Path(d)/'enrollment.json').write_text('{}')  # old registry cannot limit new membership
            def validate(out):
                out.update(started=start-1,finished=time.time())
                (Path(d)/'board.json.gz').write_bytes(gzip.compress(json.dumps(out).encode()))
                self.assertEqual(snap.next_board({}),out)
            def scan():
                read.reset_mock()
                out=collector.collect(time.time())
                self.assertLessEqual(read.call_count,17)
                validate(out)
                return out
            seen=set()
            for i in range(3):
                out=scan()
                self.assertEqual(len(out['results']),13)
                self.assertEqual(len(out['standby']),25)
                self.assertEqual(out['fx_pool']['total'],38)
                self.assertNotIn('viewGrant',json.dumps(out))
                self.assertTrue(all(not r['current'] for r in out['results']))
                seen.update(r['trader']['id'] for r in out['results'])
            self.assertEqual(seen,set(members)|{'99'})
            out['evidence']['99']['Stop loss']=1.09
            with self.assertRaises(ValueError):validate(out)
            rows[99]['upl']=-rows[99]['profit']
            self.assertEqual(scan()['fx_pool']['total'],37)
            rows[99]['upl']=0
            self.assertEqual(scan()['fx_pool']['total'],38)
            data['lastUpdate']='14:00 18.01.2027'
            new=scan()
            self.assertEqual(new['fx_pool']['total'],0)
            self.assertGreater(new['fx_pool']['pending'],0)
            self.assertEqual(json.loads(collector.CACHE.read_bytes())['month'],'2027-01')

    def test_rule_excludes_non_fx_invalid_closes_and_nonpositive_gain(self):
        row={'Order number':'42','Symbol':'EURUSD','Status':'WIN','Closed at':'2026-12-16T12:00:00Z',
             'Stop loss':1.0952,'Open price':1.1,'Direction':'BUY'}
        def match(t,r):
            return fx.qualifying_close(t,[r],'14:00 18.12.2026',self.q,self.now.timestamp())
        t=dict(profit=-1,upl=2)
        self.assertEqual(match(t,row),row)
        for upl in (1,-1,float('nan')):
            self.assertIsNone(match(dict(t,upl=upl),row))
        for k,v in [('Status','CANCELLED'),('Closed at','2026-11-20T12:00:00Z'),
                    ('Symbol','XAUUSD'),('Stop loss',1.095199),('Stop loss',None),
                    ('Stop loss',1.11),('Closed at',None),('Order number','')]:
            self.assertIsNone(match(t,dict(row,**{k:v})))

    def test_removal_and_readmission_never_alerts_old_order(self):
        self.report['fx_pool']=dict(dynamic=True,total=1,fresh=1,pending=0,missing=0)
        self.report['traders']['T1'].update(fx_member=True,performance={})
        self.assertTrue(self.build()['detected'])
        self.report['traders']['T1']['fx_member']=False
        removed=self.build()
        self.assertFalse(removed['detected'])
        self.assertNotIn('T1',removed['shortlist_since'])
        self.report['traders']['T1']['fx_member']=True
        self.prior=removed
        self.assertFalse(self.build()['detected'])

    def test_cooldown_persistent_and_shared(self):
        import time
        from unittest.mock import Mock
        from email.utils import formatdate
        now=time.time()
        self.assertGreater(collector.delay(formatdate(now+2500,usegmt=True),now,0),2498)
        self.assertEqual(collector.delay('',now,2),3600)
        with TemporaryDirectory() as d,patch.object(collector,'QUOTA',Path(d)/'quota.json'):
            r=collector.rebel_feed.requests.Response()
            r.status_code=429
            r.headers['Retry-After']='1800'
            call=Mock(side_effect=collector.rebel_feed.requests.HTTPError(response=r))
            with self.assertRaises(collector.rebel_feed.requests.HTTPError):collector.request(call)
            self.assertGreaterEqual(collector.quota()['until'],now+1800)
            with self.assertRaises(collector.Paused):collector.request(call,watch=True)
            self.assertEqual(call.call_count,1)
            collector.save(collector.QUOTA,dict(reads=[now]*24))
            with self.assertRaises(collector.Paused):collector.request(call)
            self.assertEqual(call.call_count,1)
