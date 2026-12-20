from datetime import datetime, timezone
import unittest
from unittest.mock import patch

import discord_messages as cards
import pf_priority as pf
import rebel_chart
import rebel_feed
import trade_tracker_bot as bot


class ProfitFactorTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.data = dict(balance=5000, contracts={'XAUUSD.x':dict(point_usd=100,min_lot=.01,step=.01)})
        self.buy = dict(symbol='XAU/USD', status='OPEN', direction='BUY', entry='3700',
                        stop_loss='3695', take_profit='3710', opened_at=self.now.isoformat())
        traders = {name:dict(rank=i, name=name, performance=dict(pf=value,adjusted=value,
                        qualifies=True,closes=20,history={'XAUUSD':{'OK':4,'WIDE':1}})) for i,name,value in
                        [(1,'Big',99),(50,'Best',5),(8,'Next',3)]}
        self.report = dict(checked_traders=list(traders),traders=traders, selected_count=50,
            completed_at=self.now.isoformat(),source_first_seen=self.now.timestamp(),
            source_updated_at=self.now.strftime('%H:%M %d.%m.%Y'),
            masters={'Big_1':dict(self.buy,stop_loss=3620),'Best_2':self.buy.copy(),'Next_3':self.buy.copy()})

    def test_scope_excludes_ambiguous_names(self):
        board=[dict(name=f'T{i}',profit=100-i,id=i,upl=0) for i in range(60)]
        board[57]['name']='T5'
        with patch.object(rebel_feed,'fetch_leaderboard',return_value=dict(leaderboard=board)), \
             patch.object(rebel_feed,'fetch_trader',side_effect=lambda trader:dict(trader=trader)):
            result=rebel_feed.fetch_top10(limit=50)
        self.assertEqual(len(result['selected']),50)
        self.assertEqual(len(result['results']),49)
        self.assertEqual(result['errors'][0]['rank'],6)

    def test_profit_factor_and_final_stops(self):
        orders=[{'Order number':str(i),'Symbol':'XAU/USD','P/L':v,'Closed at':f'2026-12-{i+1:02d}',
                 'Open price':3700,'Stop loss':3695 if i else 3600,'Direction':'BUY'}
                for i,v in enumerate([10]*8+[-20,-5])]
        data=dict(closed=orders+[orders[0],{'Status':'CANCELLED'}],trader=dict(upl=-1))
        def score():
            return pf.performance(data,'12:00 15.12.2026',self.data)
        self.assertEqual(score()['pf'],3.2)
        self.assertEqual(score()['history']['XAUUSD'],{'WIDE':1,'OK':9})
        self.assertTrue(score()['qualifies'])
        data['trader']['upl']=-200
        self.assertFalse(score()['qualifies'])
        data['closed']=orders[:8]
        self.assertIsNone(score()['pf'])
        self.assertFalse(score()['qualifies'])
        orders[0]['P/L']='?'
        self.assertFalse(score())

    def test_risk_for_both_sides_and_unknowns(self):
        for side,stop,status in [('SELL',3709.90,'OK'),('SELL',3709.901,'WIDE'),
                                ('BUY',0,'NONE'),('BUY',3701,'BE+'),('SELL',3690,'BE+')]:
            self.assertEqual(pf.stop(dict(self.buy,direction=side,stop_loss=stop),
                                     self.data,pf.budget(self.data))[0],status)
        self.assertEqual(pf.stop(self.buy,{},None),('?',None))

    def test_both_tables_research_only_ignore_rank_and_winrate(self):
        r=self.report
        pf.annotate(r,self.data)
        r['signals']=[dict(title='Trader signals',description='\n'.join(
            f'XAUUSD 1 #{rank} BUY 95% 20% 3700 3695 3710 O\n  Order {order} | NEWLY DETECTED\n  Opened\n  CHECK on MT5'
            for rank,order in [(1,1),(8,3),(50,2)]))]
        self.assertIsNone(bot.review_candidate(r))
        text=cards.top10_cards(r,self.now)[0]['description']
        for table in text.split('```text')[1:]:
            self.assertLess(table.index('#50'),table.index('#8'))
            self.assertLess(table.index('#8'),table.index('#1 '))
        self.assertIn('!$80.10',text)
        self.assertIn('*$5.10',text)
        r['masters']['Big_1']['symbol']='EURUSD'
        self.assertEqual(rebel_chart.focus_symbol(r,r['masters']),'XAUUSD')
        r['source_first_seen']-=2000
        self.assertIsNone(bot.review_candidate(r))

    def test_group_with_bad_sibling_or_hedge_never_promoted(self):
        for change in [dict(stop_loss=3695),dict(stop_loss=None),dict(stop_loss=3610),dict(direction='SELL',stop_loss=3703)]:
            self.report['masters']['Best_4']=dict(self.buy,**change)
            pf.annotate(self.report,self.data)
            self.assertFalse(self.report['masters']['Best_2']['priority'])
        self.report['masters']['Best_4']['status']='PENDING'
        pf.annotate(self.report,self.data)
        self.assertTrue(self.report['masters']['Best_2']['priority'])
        self.assertFalse(self.report['masters']['Best_4']['priority'])

    def test_adjusted_order_and_stop_history(self):
        r=self.report
        r['traders']['Best']['performance'].update(pf=760, adjusted=2)
        r['traders']['Next']['performance'].update(pf=4, adjusted=4)
        pf.annotate(r,self.data)
        text=cards.top10_cards(r,self.now)[0]['description']
        self.assertIn('760.00 → 2.00',text)
        for table in text.split('```text')[1:]:
            self.assertLess(table.index('#8'),table.index('#50'))
        r['traders']['Next']['performance']['history']['XAUUSD']={'OK':3,'NONE':2}
        pf.annotate(r,self.data)
        self.assertFalse(r['masters']['Next_3']['priority'])

    def test_large_report_and_unchecked(self):
        r=self.report
        r.update(errors=[dict(rank=49)],traders={},masters={})
        for i in range(1,49):
            name=f'N{i}'
            r['traders'][name]=dict(name=name,rank=i,performance={})
            for j in range(5):
                r['masters'][name+'_'+str(j)]=dict(self.buy,symbol='SYM'+str(j))
        r['checked_traders']=list(r['traders'])
        pf.annotate(r,{})
        data=cards.top10_cards(r,self.now)
        self.assertTrue(all(len(p['description'])<4096 for p in data))
        text=''.join(p['description'] for p in data)
        self.assertIn('NO DATA** #49',text)
        self.assertEqual(text.count('3695'),240)
