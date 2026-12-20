from datetime import datetime, timezone, timedelta
import unittest
import gold_verdict as gv
import discord_messages as cards


class VerdictTests(unittest.TestCase):
    def setUp(self):
        self.t=datetime(2026,12,16,10,3,tzinfo=timezone.utc)
        self.info=dict(name='A',rank=1,performance=dict(adjusted=1.5,sharpe=.02,place=1))
        self.p=dict(symbol='XAU/USD',status='OPEN',direction='BUY',opened_at=self.t.isoformat(),
                    sl_state='OK',sl_usd=10.0)
        self.r=dict(traders={'A':self.info},masters={'A_1':self.p},checked_traders=['A'],
                    source_updated_at='10:00 16.12.2026',source_first_seen=self.t.timestamp(),
                    selected_count=1, completed_at=self.t.isoformat())
        self.trigger=dict(fib=.5)
        self.view=dict(aligned=True,triggers={'M5':self.trigger},match=True)
        self.chart=dict(symbol='XAUUSD',ticker='GC=F',gold_checks={
            str(int(self.t.timestamp())//300*300):dict(bias=['BUY','BUY','mixed'],BUY=self.view,SELL=self.view)})
    def answer(self):
        return gv.verdict(self.r,self.r['masters'],self.chart,self.t)
    def test_pass_both_directions_and_expiry(self):
        for side in ['BUY','SELL']:
            self.p['direction']=side
            self.trigger['fib']=.618
            result=self.answer()
            self.assertEqual(result['label'],side+' SETUP · REVIEW ONLY')
            self.assertIn('61.8%',result['reason'])
            items=[gv.card(result)]
            self.assertEqual(gv.at_dispatch(items,result['expires'],self.t),items)
            self.assertEqual(gv.at_dispatch(items,result['expires'],self.t+timedelta(seconds=600))[0]['title'],'XAUUSD · SKIP')
    def test_bad_data_and_no_retest(self):
        for obj,k,v in [(self.info['performance'],'adjusted',1.499),(self.info['performance'],'sharpe',0),
                        (self.info['performance'],'sharpe',float('nan')),(self.p,'sl_usd',10.01),
                        (self.p,'sl_state','BE+'),(self.trigger,'fib',None),(self.view,'aligned',False),
                        (self.view,'triggers',{}),(self.chart,'gold_checks',{}),(self.chart,'ticker','SI=F'),
                        (self.r,'selected_count',2),(self.p,'opened_at','2026-12-16T10:00:00'),
                        (self.p,'opened_at',(self.t-timedelta(minutes=15)).isoformat()),
                        (self.r,'source_first_seen',self.t.timestamp()-1800)]:
            with self.subTest(field=k):
                old=obj[k]
                obj[k]=v
                self.assertEqual(self.answer()['label'],'SKIP')
                obj[k]=old
    def test_opposition_and_multiple_tickets(self):
        self.r['masters']['A_2']=dict(self.p,direction='SELL')
        self.assertIn('both',gv.verdict(self.r,{'A_1'},self.chart,self.t)['reason'])
        self.r['masters']['A_2']['direction']='BUY'
        self.assertIn('multiple',self.answer()['reason'])
        self.r['masters']['B_2']=self.r['masters'].pop('A_2')
        self.r['masters']['B_2']['direction']='SELL'
        self.r['traders']['B']=dict(self.info,name='B',rank=2)
        self.r.update(checked_traders=['A','B'],selected_count=2)
        self.assertIn('disagree',self.answer()['reason'])
    def test_no_gold_or_only_pending(self):
        self.p['status']='PENDING'
        self.assertIn('Pending',self.answer()['reason'])
        self.p['symbol']='EURUSD'
        self.assertIsNone(self.answer())
    def test_prepared_chart_excludes_later_older_and_stale_data(self):
        from unittest.mock import patch
        import trade_tracker_bot as bot
        good={'bars':[[int(self.t.timestamp())-1800]]}
        with patch.object(bot,'gold_cache',(self.t,good)):
            self.assertIs(bot.cached_gold(self.t+timedelta(seconds=5)),good)
            self.assertIsNone(bot.cached_gold(self.t-timedelta(seconds=1)))
            self.assertIsNone(bot.cached_gold(self.t+timedelta(minutes=2)))
        with patch.object(bot,'gold_cache',(self.t,{'bars':[[int(self.t.timestamp())-2101]]})):
            self.assertIsNone(bot.cached_gold(self.t))

    def test_model_comparison_keeps_direction_separate_from_risk(self):
        self.chart['gold_model']=dict(at=self.t.timestamp()-600,check=dict(
            bias=['BUY','mixed','BUY'],BUY=self.view,SELL=dict(aligned=False,match=False,triggers={})))
        self.trigger.update(level=3456,fib=None)
        self.r['masters']['A_2']=self.p.copy()
        self.r['traders'].update(B=dict(name='B',rank=2),C=dict(name='C',rank=3),D=dict(name='D',rank=4))
        self.r['checked_traders']+=['B','C','D']
        self.r.update(selected_count=4)
        self.r['masters'].update(B_1=self.p.copy(),B_2=dict(self.p,direction='SELL'),
                                 C_1=dict(self.p,status='PENDING'),D_1=dict(self.p,direction='SELL'))
        self.assertEqual(self.answer()['label'],'SKIP')
        def panel():
            return gv.comparison(self.r,{'A_1','B_1'},self.chart,self.t)
        buy=panel()
        self.assertEqual(buy['signal'],'BUY')
        self.assertIn('**Same side as Rudra · BUY** · #1 A (new)',buy['description'])
        self.assertIn('BUY #1 (new) · SELL #4',buy['description'])
        self.assertIn('both / unclear #2 · pending #3',buy['description'])
        self.assertEqual(buy['description'].count('#1 A'),1)
        state=self.chart['gold_model']['check']
        state.update(SELL=state['BUY'],BUY=state['SELL'],bias=['SELL','SELL','mixed'])
        self.assertIn('**Same side as Rudra · SELL** · #4 D',panel()['description'])
        state['SELL'].update(match=False,triggers={})
        self.assertEqual(panel()['signal'],'WAIT')
        self.assertIn('no direction to compare',panel()['description'])
        self.chart['gold_model']['at']=self.t.timestamp()-901
        self.assertEqual(panel()['signal'],'UNAVAILABLE')
        self.chart['gold_model']['at']=self.t.timestamp()+1
        self.assertEqual(panel()['signal'],'UNAVAILABLE')

    def test_detect_from_actual_signal_card(self):
        self.r['signals']=cards.signal_report_cards({('XAUUSD','BUY','OPEN'):[
            (self.info,{'Order number':'1','Open price':3700})]},set())
        keys=cards.new_order_keys(self.r)
        self.assertEqual(keys,{'A_1'})
        self.assertIn('BUY SETUP',gv.verdict(self.r,keys,self.chart,self.t)['label'])
