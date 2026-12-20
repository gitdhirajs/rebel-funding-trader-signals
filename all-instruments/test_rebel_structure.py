import unittest
from rebel_structure import aggregate, price_action, market_snapshot, direction_context, context_text, supply_demand


class ContextTests(unittest.TestCase):
    def test_previous_session_and_cutoff(self):
        bars=[[i*900, 100, 102, 98, 100] for i in range(96*18+5)]
        bars[-1][2]=300
        snap=market_snapshot(bars)
        self.assertEqual(snap['prior'],[98,102])
        self.assertEqual(aggregate(bars,3600)[-1][2],102)
        self.assertEqual(aggregate(bars,14400)[-1][2],102)
        self.assertIn('daily',snap['levels'])

    def test_sweeps_are_directional(self):
        bars=[[i*900, 100, 102, 98, 100] for i in range(40)]
        bars[-1][3]=97
        self.assertEqual(price_action(bars,1,4),(True,False))
        self.assertEqual(price_action(bars,-1,4),(False,False))
        bars[-1][4]=97
        self.assertFalse(price_action(bars,1,4)[0])

    def test_prior_break_retest_and_base_invalidation(self):
        bars=[[i*900, 100, 102, 98, 100] for i in range(40)]
        bars[-3][1:]=[100,100.5,99.5,100]
        bars[-2][1:]=[100,105,99.8,104.8]
        bars[-1][1:]=[104,104.5,102.1,103.5]
        self.assertTrue(price_action(bars,1,4)[1])
        self.assertFalse(price_action(bars,-1,4)[1])
        self.assertIsNone(supply_demand(bars[:-1],1,4))
        self.assertTrue(supply_demand(bars,1,4))
        bars[-1][1:]=[104,105,95,96]
        self.assertIsNone(supply_demand(bars,1,4))
        self.assertFalse(price_action(bars,1,4)[1])

    def test_same_side_duplicates_hedges_and_pending(self):
        traders={n:dict(rank=i) for i,n in enumerate('ABCDE',1)}
        buy=dict(symbol='XAU/USD',direction='BUY',status='OPEN')
        orders={'A_1':buy,'A_2':buy,'B_1':buy,'B_2':dict(buy,direction='SELL'),
                'C_3':dict(buy,status='PENDING'),'D_1':buy,'E_2':dict(buy,status='STALE')}
        data=dict(traders=traders,masters=orders,checked_traders=list(traders))
        snap=dict(symbol='XAUUSD',ticker='GC=F',structure={
            'BUY':dict(flags=['sweep','m15'],base=None),'SELL':dict(flags=[],base=None)})
        setup=dict(direction='long',zone=dict(type='demand',proximal=3700,distal=3690,timeframe='1d'))
        up,down=direction_context(data,orders,snap,setup)
        self.assertEqual(up['flags'],{'sweep','m15','leader','agree','bernd'})
        self.assertEqual(up['ranks'],[1,4])
        self.assertEqual(down['ranks'],[])
        self.assertEqual(up['both'],[2])
        txt=context_text(data,orders,snap,setup)
        self.assertIn('Zone + sweep present',txt)
        self.assertIn('Bernd 1d demand 3690.00–3700.00',txt)

    def test_replay_uses_worse_resolution_and_skips_gaps(self):
        from validate_structure import trade, select
        bars=[[i*900,100,103,98,101] for i in range(16)]
        self.assertEqual(trade(bars,0,'BUY',1,.2),(900,-1.2))
        bars[-1][0]+=900
        self.assertIsNone(trade(bars,0,'BUY',1,.2))
        rows=[dict(entry=i,exit=i+2,symbol='X',flags={'base'}) for i in range(4)]
        self.assertEqual(select(rows,{'base'}),[rows[0],rows[2]])
