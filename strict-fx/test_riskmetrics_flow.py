"""Offline integration. Real feed parsing, scanner, JSON queue, tracker and embeds.
All external IO replaced before scanning, all state isolated in a temp directory.
"""
import asyncio
from contextlib import ExitStack, chdir
from datetime import datetime, timezone, timedelta
import importlib.util
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch, AsyncMock, Mock
import pandas as pd

import discord_messages as cards
import pf_priority
import rebel_affordable as limits
import rebel_feed
import report_store
import report_timing
import riskmetrics_flow as rm
import trade_tracker_bot as tracker

T=datetime(2026,5,12,14,tzinfo=timezone.utc)
MIN=timedelta(minutes=1)
HERE=Path(__file__).resolve().parent


def clock(when):
    class Frozen(datetime):
        @classmethod
        def now(cls,tz=None):
            return when.astimezone(tz) if tz else when.replace(tzinfo=None)
    return Frozen


class Flow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        self.use=stack.enter_context
        self.root=Path(self.use(TemporaryDirectory()))
        self.use(chdir(self.root))
        self.use(patch.dict(os.environ,REBEL_EMAIL='disabled',REBEL_PASSWORD='disabled',
                 DISCORD_WEBHOOK='disabled',REBEL_M15_ROOT=str(self.root/'feed')))
        self.use(patch('requests.sessions.Session.request',side_effect=AssertionError('network disabled')))
        self.use(patch('discord.http.HTTPClient.request',side_effect=AssertionError('Discord disabled')))
        self.session=self.use(patch.object(rebel_feed.requests.Session,'post'))
        self.session.side_effect=self.api
        self.use(patch.object(rebel_feed,'fetch_leaderboard',return_value=dict(
            leaderboard=[dict(id='77',name='Fixture',profit=500,upl=0,viewGrant='fixture')],lastUpdate='14:00 12.05.2026')))
        # Do not import or initialize terminal integrations.
        paper=Mock()
        paper.week_summary_if_due.return_value=None
        paper.record_close.return_value=None
        spec=importlib.util.spec_from_file_location('offline_scanner',HERE/'live_signals_scraper_top10.py')
        self.scan=importlib.util.module_from_spec(spec)
        with patch.dict('sys.modules',{'paper_trading':paper,'mt4_bridge':SimpleNamespace()}):
            spec.loader.exec_module(self.scan)
        self.scan.__file__=str(self.root/'scanner.py')
        self.scan.post_discord=self.scan.post_cards=Mock(side_effect=AssertionError('delivery disabled'))
        self.use(patch.object(pf_priority,'snapshot',return_value={}))
        self.use(patch.object(report_store,'QUEUE',self.root/'queue'))
        self.use(patch.object(report_timing,'ROOT',self.root))
        self.use(patch.object(limits,'BOARD',self.root/'board.json'))
        start=(T-10*MIN).isoformat()
        account=limits.account_key("77","14:00 12.05.2026")
        report_store.atomic_json(limits.BOARD,dict(completed_at=start,shortlist_since={account:start}))
        self.quotes={'EURUSD' :dict(at=T.timestamp(),minimum=.01,bid=1.0999,ask=1.1,price_usd=1000,stops=0)}
        self.use(patch.object(limits,'prices',return_value=self.quotes))
        self.use(patch.object(tracker,'MY_TRADES_FILE',self.root/'mine.json'))
        self.use(patch.object(tracker,'CLOSED_REPORTED_FILE',self.root/'closed.json'))
        self.use(patch.object(tracker,'state_lock',asyncio.Lock()))
        self.use(patch.object(tracker,'report_channel_id',return_value=123))
        self.channel=SimpleNamespace(guild=object(),send=AsyncMock())
        self.use(patch.object(tracker.client,'get_channel',return_value=self.channel))
        self.use(patch.object(tracker,'report_charts',AsyncMock(return_value=(None,None))))
        self.use(patch('signal_mentions.claim_mention',return_value=False))
        tracker.save_my_trades([])
        self.order=dict(orderId=42,volume=1000,symbol='EUR/USD',type='BUY',date=(T-3*MIN).isoformat(),
                        fillTime=(T-2*MIN).isoformat(),openPrice=1.1,stopLoss=1.097,takeProfit=1.11)
        self.current=[self.order]
        self.history=[dict(self.order,orderId=100+i,
                           openTime=T.replace(day=i%10+1,hour=8+i//10).isoformat(),
                           closeTime=T.replace(day=i%10+1,hour=8+i//10,minute=30).isoformat(),
                           clearProfit=50 if i%3 else -20) for i in range(30)]
        root=self.root/'feed'
        (root/'M15').mkdir(parents=True)
        self.path=root/'M15/EUR_USD.parquet'
        self.calendar=root/'sessions.json'
        self.calendar.write_text(json.dumps({'EUR/USD':[dict(known_at='2026-05-01T00:00:00Z',
                       open='2026-05-12T06:00:00Z',close='2026-05-12T21:00:00Z')]}))
        starts=pd.date_range(T-605*15*MIN,periods=608,freq='15min')
        self.df=pd.DataFrame(dict(time=starts,symbol='EUR/USD',available_at=starts+15*MIN,
                                close=[1.1+.001*math.sin(i*.31) for i in range(608)]))
        self.df.to_parquet(self.path,index=False)

    def api(self,url,**kwargs):
        response=Mock(is_redirect=False)
        response.json.return_value=self.current if url.endswith('/history') else self.history
        return response

    def run_once(self,seen):
        self.quotes['EURUSD']['at']=seen.timestamp()
        self.scan.datetime=clock(seen+timedelta(seconds=7))
        with patch.object(rebel_feed,'datetime',clock(seen)):
            self.scan.run_scraper()
        self.scan.post_discord.assert_not_called()
        return json.loads(report_store.pending()[-1].read_bytes())

    async def process(self,at):
        self.quotes['EURUSD']['at']=at.timestamp()
        with patch.object(tracker,'datetime',clock(at)):
            await tracker.check_closures_once()
        if self.channel.send.call_count:
            return self.channel.send.call_args.kwargs['embeds'][0].description
        return ''

    async def test_early_observation_then_promotion_keeps_one_watch(self):
        full=self.history
        self.history=full[:9]
        saved=self.run_once(T)
        self.assertEqual(saved['traders']['Fixture']['performance']['grade'],'W')
        self.assertEqual(saved['fx_keys'],['Fixture_42'])
        await self.process(T+MIN)
        primary=self.channel.send.call_args_list[0].kwargs['embeds'][0]
        self.assertIn('OBSERVATION ONLY',primary.title)
        self.assertIn('Early watch',primary.description)
        self.assertEqual(tracker.watch.load()['Fixture_42']['grade'],'W')
        self.assertIn('OBSERVATION ONLY',self.channel.send.call_args_list[1].kwargs['embeds'][0].description)
        self.history=full
        promoted=self.run_once(T+2*MIN)
        self.assertEqual(promoted['traders']['Fixture']['performance']['grade'],'A')
        self.assertFalse(promoted['fx_keys'])
        self.assertEqual(promoted['affordable']['shortlist_since'],saved['affordable']['shortlist_since'])
        await self.process(T+3*MIN)
        self.assertEqual(self.channel.send.await_count,2)

    async def test_no_stop_once_then_normal_after_safe_stop(self):
        self.order['stopLoss']=None
        first=self.run_once(T)
        self.assertEqual(first['watch_keys'],['Fixture_42'])
        self.assertFalse(first['signals'])
        self.assertFalse(first['fx_keys'])
        text=await self.process(T+MIN)
        self.assertIn('UNKNOWN',text)
        self.assertIn('WATCH ONLY',text)
        self.assertIsNone(tracker.watch.load()['Fixture_42']['risk'])
        self.assertEqual(self.channel.send.await_count,1)
        self.assertFalse(self.run_once(T+2*MIN)['watch_keys'])
        await self.process(T+3*MIN)
        self.order['stopLoss']=1.09
        over=self.run_once(T+4*MIN)
        self.assertFalse(over['fx_keys'] or over['watch_keys'])
        await self.process(T+5*MIN)
        self.assertEqual(self.channel.send.await_count,1)
        self.order['stopLoss']=1.097
        updated=self.run_once(T+6*MIN)
        self.assertEqual(updated['fx_keys'],['Fixture_42'])
        self.assertFalse(updated['watch_keys'])
        await self.process(T+7*MIN)
        self.assertIn('SL added',self.channel.send.call_args_list[1].kwargs['embeds'][0].title)
        self.assertEqual(tracker.watch.load()['Fixture_42']['risk'],3.20)
        self.assertFalse(self.run_once(T+8*MIN)['fx_keys'])

    async def test_no_stop_b_closed_before_upgrade(self):
        self.history=self.history[:10]
        self.order['stopLoss']='0.0000'
        first=self.run_once(T)
        self.assertEqual(first['watch_keys'],['Fixture_42'])
        text=await self.process(T+MIN)
        self.assertIn('Grade B is for observation only',text)
        self.current=[]
        self.history.append(dict(self.order,openTime=self.order['date'],closeTime=(T+2*MIN).isoformat(),
                                 closePrice=1.099,clearProfit=-1))
        saved=self.run_once(T+3*MIN)
        self.assertTrue(saved['closed']['Fixture_42']['reported_signal'])
        text=await self.process(T+4*MIN)
        self.assertIn('Watch only',text)
        self.assertIn('LOSS',text)
        self.assertFalse(tracker.watch.load())
        self.run_once(T+5*MIN)
        await self.process(T+6*MIN)
        self.assertEqual(self.channel.send.await_count,2)

    async def test_no_stop_rejects_pending_stale_and_invalid_rows(self):
        self.order['stopLoss']=None
        self.current=[dict(self.order,orderId=50+i,**change) for i,change in enumerate([
            dict(type='BUY LIMIT'),dict(date=(T-16*MIN).isoformat()),dict(symbol='XAU/USD'),
            dict(stopLoss=-1),dict(stopLoss='broken'),dict(openPrice=0)])]
        saved=self.run_once(T)
        self.assertFalse(saved['watch_keys'] or saved['fx_keys'])
        await self.process(T+MIN)
        self.channel.send.assert_not_awaited()

    async def test_no_stop_stale_retry_and_late_stop(self):
        self.order['stopLoss']=None
        self.assertEqual(self.run_once(T)['watch_keys'],['Fixture_42'])
        await self.process(T+13*MIN)
        self.channel.send.assert_not_awaited()
        self.order['stopLoss']=1.097
        later=self.run_once(T+14*MIN)
        self.assertFalse(later['watch_keys'] or later['fx_keys'])

    async def test_ordinary_route_and_retry(self):
        seen=T+MIN
        self.current.extend([dict(self.order,orderId=43,symbol='USTEC.v'),
             dict(self.order,orderId=44,stopLoss=None),dict(self.order,orderId=45,stopLoss=1.091),
             dict(self.order,orderId=46,date=(T-timedelta(hours=16)).isoformat())])
        saved=self.run_once(seen)
        self.assertEqual(saved['fx_keys'],['Fixture_42'])
        self.assertEqual(saved['masters']['Fixture_42']['first_seen_at'],seen.isoformat())
        self.assertNotEqual(saved['completed_at'],seen.isoformat())
        self.assertNotIn("riskmetrics",saved)
        self.channel.send.side_effect=[None,RuntimeError("follow-up failure"),None]
        original=rm.freeze
        def after_delivery(job):
            self.assertEqual(self.channel.send.await_count,1)
            original(job)
        with patch.object(rm,"freeze",side_effect=after_delivery) as compute:
            text=await self.process(T+2*MIN)
            compute.assert_called_once()
        self.assertEqual(report_store.pending(),[])
        normal,follow=[c.kwargs for c in self.channel.send.call_args_list]
        self.assertEqual(set(tracker.watch.load()),{'Fixture_42','Fixture_44'})
        main=normal['embeds'][0].description
        self.assertRegex(main,r'EURUSD BUY +A\b')
        self.assertIn("GRADE A",follow['embeds'][0].description)
        gain=saved['traders']['Fixture']['gain']
        self.assertEqual(saved['affordable']['rows'][0]['gain'],gain)
        self.assertIn(gain,limits.rank_text(saved['affordable']))
        for body in (main,follow['embeds'][0].description):
            self.assertIn(f'At alert  Gain {gain}  Win ',body)
        self.assertIn("$3.20",main)
        self.assertEqual(len(normal['embeds']),2)
        self.assertIn('WATCH ONLY',normal['embeds'][1].title)
        self.assertIn('Ticket 44',normal['embeds'][1].description)
        self.assertNotIn('Ticket 44',follow['embeds'][0].description)
        self.assertNotIn('Score',main)
        self.assertNotIn("RiskMetrics",main)
        self.assertIn("RiskMetrics M15",follow['embeds'][0].title)
        self.assertTrue(follow["silent"])
        self.assertFalse(follow['allowed_mentions'].to_dict()['parse'])
        self.assertNotIn("files",follow)
        self.path.unlink()
        with patch.object(rm,'freeze',side_effect=AssertionError("must not recalculate")) as recompute:
            retry=await self.process(T+3*MIN)
            recompute.assert_not_called()
        self.assertEqual(text,retry)
        self.assertEqual(self.channel.send.call_count,3)
        self.assertFalse(list((report_store.QUEUE/'riskmetrics').glob('*.json')))
        self.assertRegex(text,r'\*\*EURUSD BUY\*\* .*GRADE A.*\nOPEN · Ticket 42')
        self.assertRegex(text,r'Pre +13:45→14:00')
        for x in ('14:01:00','Fill 13:','Review 14:02:00 UTC','14:00→14:15',
                  '1.09870–1.09940','14:02:00','typical','0.019%'):
            self.assertIn(x,text)
        self.assertNotIn('USTEC',text)
        self.assertNotIn('unavailable',text)
        print('NORMAL SAMPLE\n'+main+'\nMETRICS SAMPLE\n'+text)
        again=self.run_once(T+4*MIN)
        self.assertEqual(again['masters']['Fixture_42']['first_seen_at'],seen.isoformat())
        self.assertFalse(again['fx_keys'])

    async def test_separate_refresh_across_boundary(self):
        self.order.pop('fillTime')
        seen=T-MIN
        self.run_once(seen)
        text=await self.process(T+MIN)
        self.assertRegex(text,r'Seen\* +13:45→14:00')
        self.assertRegex(text,r'Now +14:00→14:15')
        self.assertIn('unverified',text)
        self.assertNotRegex(text,r'Pre +\d\d:')

    async def test_missing_live_feed(self):
        self.path.unlink()
        self.run_once(T+MIN)
        text=await self.process(T+2*MIN)
        self.assertIn('unavailable · no timestamped M15 feed for EURUSD',text)
        self.assertIn('$3.20',self.channel.send.call_args_list[0].kwargs['embeds'][0].description)
        self.assertNotIn('1.09870',text)

    async def test_late_history_not_admitted_at_detection(self):
        self.df.loc[604,'available_at']=T+2*MIN
        self.df.to_parquet(self.path,index=False)
        self.run_once(T+MIN)
        text=await self.process(T+3*MIN)
        self.assertIn('Seen unavailable · history incomplete at observation time',text)
        self.assertNotRegex(text,r'Seen +\d\d:')
        self.assertRegex(text,r'Now +14:00→14:15 +1.09870')

    async def test_pending_activation_and_temporarily_unconfirmed(self):
        self.order.update(type='BUY LIMIT',openPrice=1.099)
        first=self.run_once(T)
        pending=rm.job_for(first,123)
        rm.freeze(pending)
        self.assertNotIn('before',pending['riskmetrics']['Fixture_42'])
        self.order.update(type='BUY',openPrice=1.1,fillTime=(T+MIN).isoformat())
        activated=self.run_once(T+MIN)
        pos=activated['masters']['Fixture_42']
        self.assertEqual(pos['detected_utc'],{'PENDING':T.isoformat(),'OPEN':(T+MIN).isoformat()})
        self.assertEqual(pos['first_seen_at'],(T+MIN).isoformat())
        self.current=[]
        self.run_once(T+2*MIN)
        self.current=[self.order]
        later=self.run_once(T+3*MIN)
        self.assertEqual(later['masters']['Fixture_42']['first_seen_at'],pos['first_seen_at'])
        self.assertFalse(later['fx_keys'])

    async def test_recheck_removes_over_budget(self):
        self.run_once(T+MIN)
        self.quotes['EURUSD']['ask']=1.103
        await self.process(T+2*MIN)
        self.channel.send.assert_not_awaited()

    async def test_guardrails(self):
        for change,reason in [('wrong','instrument'),('late calendar','no verified session'),
                              ('stale','stale'),('gap','gap'),('no publication','availability'),
                              ('naive','timezone'),('corrupt','unreadable history')]:
            with self.subTest(change=change):
                df=self.df.copy()
                if change=='wrong':df['symbol']='XAU/USD'
                if change=='late calendar':
                    self.calendar.write_text(self.calendar.read_text().replace('2026-05-01','2026-05-13'))
                else:
                    self.calendar.write_text(self.calendar.read_text().replace('2026-05-13','2026-05-01'))
                if change=='stale':df=df.iloc[:604]
                if change=='gap':df=df.drop(603)
                if change=='no publication':df=df.drop(columns='available_at')
                if change=='naive':df['time']=df.time.dt.tz_localize(None)
                df.to_parquet(self.path,index=False)
                if change=='corrupt':self.path.write_bytes(b'bad')
                result=rm.snapshot(rm.AlertFeed(),'EUR/USD',T+MIN)
                self.assertIn(reason,result['error'])

    def test_old_ledger_and_page_length(self):
        old=dict(status='OPEN')
        rm.record_detection(old,{'Status':'OPEN'},T.isoformat(),new_ticket=False)
        self.assertIsNone(old['first_seen_at'])
        report=self.run_once(T+MIN)
        for i in range(50,80):
            key=f"Fixture_{i}"
            report['masters'][key]=report['masters']['Fixture_42'].copy()
            report['fx_keys'].append(key)
        metrics=rm.followup_batches(rm.job_for(report,123),T+16*MIN)
        data=cards.top10_cards(report,T)
        def tickets(items):
            import re
            return sorted(int(n) for card in items for n in re.findall(r'Ticket (\d+)',card['description']))
        self.assertEqual(tickets(data),[42,*range(50,80)])
        for card in data:self.assertLessEqual(len(card['description']),4096)
        self.assertGreater(len(metrics),1)
        combined=[item for batch in metrics for item in batch]
        self.assertEqual(tickets(combined),[42,*range(50,80)])
        for item in combined:self.assertLessEqual(len(item['description']),4096)


    async def test_two_simultaneous_symbols_do_not_share_a_range(self):
        self.current.append(dict(self.order,orderId=61,symbol="USD/JPY",openPrice=150.,
                                 stopLoss=149.7,takeProfit=151.))
        self.quotes["USDJPY"]=dict(at=T.timestamp(),minimum=.01,bid=149.99,ask=150.,price_usd=6.7,stops=0)
        schedule=json.loads(self.calendar.read_bytes())
        schedule['USD/JPY']=schedule['EUR/USD']
        self.calendar.write_text(json.dumps(schedule))
        df=self.df.copy()
        df['symbol']='USD/JPY'
        df['close']=150.+(df.close-1.1)*100
        df.to_parquet(self.path.with_name('USD_JPY.parquet'),index=False)
        saved=self.run_once(T+MIN)
        self.assertEqual(len(saved["fx_keys"]),2)
        text=await self.process(T+2*MIN)
        for sym,prefix in [('EURUSD','1.09'),('USDJPY','149.')]:
            section=text.split('**'+sym+' BUY**')[1].split('\n\n')[0]
            bands=[x.split()[2] for x in section.splitlines() if '14:00→14:15' in x]
            self.assertTrue(bands and all(b.startswith(prefix) for b in bands))

    async def test_no_computation_on_unsent_primary(self):
        self.run_once(T+MIN)
        self.channel.send.side_effect=RuntimeError("primary failed")
        with patch.object(rm,'snapshot') as compute:
            with self.assertRaises(RuntimeError):
                await self.process(T+2*MIN)
            compute.assert_not_called()
        self.assertEqual(len(report_store.pending()),1)
        self.assertFalse(list((report_store.QUEUE/'riskmetrics').glob('*.json')))
        self.channel.send.side_effect=None
        await self.process(T+3*MIN)
        self.assertEqual(self.channel.send.await_count,3)
        self.assertEqual(report_store.pending(),[])

    async def test_unknown_fill_and_missing_feed_still_have_original_risk(self):
        self.order.pop('fillTime')
        self.path.unlink()
        self.run_once(T+MIN)
        text=await self.process(T+2*MIN)
        self.assertIn('unverified',text)
        self.assertNotRegex(text,r'Pre +\d\d:')
        self.assertIn('unavailable',text)
        self.assertIn('$3.20',self.channel.send.call_args_list[0].kwargs['embeds'][0].description)
        print('NO FEED SAMPLE\n'+text)

    async def test_old_order_suppressed_before_dispatch(self):
        self.run_once(T+MIN)
        await self.process(T+13*MIN)
        self.channel.send.assert_not_awaited()


    async def test_first_qualification_blocks_existing_pending_and_open(self):
        limits.BOARD.unlink()
        self.current.append(dict(self.order,orderId=88,type='BUY LIMIT',openPrice=1.099))
        first=self.run_once(T)
        self.assertFalse(first['fx_keys'])
        self.assertEqual(list(first['affordable']['shortlist_since'].values()),[first['completed_at']])
        await self.process(T+MIN)
        self.channel.send.assert_not_awaited()
        newtime=(T+MIN).isoformat()
        # Even if RF replaces the pending placement date with the activation date.
        self.current[1].update(type='BUY',openPrice=1.1,date=newtime,fillTime=newtime)
        self.current.append(dict(self.order,orderId=89,date=newtime,fillTime=newtime))
        later=self.run_once(T+2*MIN)
        self.assertEqual(later['fx_keys'],['Fixture_89'])
        self.assertEqual(later['affordable']['shortlist_since'],first['affordable']['shortlist_since'])
        await self.process(T+3*MIN)
        self.assertEqual(self.channel.send.await_count,2)
        primary=self.channel.send.call_args_list[0].kwargs['embeds'][0].description
        self.assertIn('Ticket 89',primary)
        self.assertEqual(len(self.channel.send.call_args_list[0].kwargs['embeds']),1)
        self.assertNotIn('Shortlisted',primary)
        self.assertNotRegex(primary,r'Ticket (88|42)\b')

    async def test_grade_b_then_promotion_without_replaying_orders(self):
        limits.BOARD.unlink()
        full=self.history
        self.history=full[:10]
        first=self.run_once(T)
        self.assertEqual(first['affordable']['rows'][0]['grade'],'B')
        self.assertFalse(first['fx_keys'])
        await self.process(T+MIN)
        self.channel.send.assert_not_awaited()
        newtime=(T+MIN).isoformat()
        self.current.extend([dict(self.order,orderId=71,date=newtime,fillTime=newtime),
                             dict(self.order,orderId=72,date=newtime,fillTime=newtime,stopLoss=1.091)])
        next_scan=self.run_once(T+2*MIN)
        self.assertEqual(next_scan['fx_keys'],['Fixture_71'])
        await self.process(T+3*MIN)
        self.assertEqual(self.channel.send.await_count,2)
        self.assertIn('Grade B is for observation only',self.channel.send.call_args_list[0].kwargs['embeds'][0].description)
        self.assertIn('GRADE B · OBSERVATION ONLY',self.channel.send.call_args_list[1].kwargs['embeds'][0].description)
        self.history=full[:20]
        promoted=self.run_once(T+4*MIN)
        self.assertEqual(promoted['affordable']['rows'][0]['grade'],'A')
        self.assertEqual(promoted['affordable']['shortlist_since'],first['affordable']['shortlist_since'])
        self.assertFalse(promoted['fx_keys'])
        await self.process(T+5*MIN)
        self.assertEqual(self.channel.send.await_count,2)

    async def test_requalification_invalidates_delayed_primary(self):
        self.history=self.history[:limits.B_MIN_FX_CLOSES]
        # A missing historical target rules out early watch when B loses its tenth close.
        self.history[0]['takeProfit']=None
        queued=self.run_once(T)
        self.assertTrue(queued['fx_keys'])
        row=self.history.pop()
        dropped=self.run_once(T+MIN)
        self.assertFalse(dropped['affordable']['shortlist_since'])
        self.history.append(row)
        self.current.append(dict(self.order,orderId=43,date=(T+MIN).isoformat()))
        back=self.run_once(T+2*MIN)
        self.assertFalse(back['fx_keys'])
        self.assertEqual(list(back['affordable']['shortlist_since'].values()),[back['completed_at']])
        await self.process(T+3*MIN)
        self.channel.send.assert_not_awaited()
        self.current.append(dict(self.order,orderId=44,date=(T+3*MIN).isoformat(),fillTime=(T+3*MIN).isoformat()))
        latest=self.run_once(T+4*MIN)
        self.assertEqual(latest['fx_keys'],['Fixture_44'])

    async def test_qualification_unknown_cold_start(self):
        limits.BOARD.write_text('{corrupt')
        report=self.run_once(T)
        self.assertEqual(report['fx_keys'],[])
        self.assertEqual(report['affordable']['eligible'],1)
