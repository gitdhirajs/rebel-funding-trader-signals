import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import requests
import fx_closure_watch as watch
import report_store
import report_timing
import trade_tracker_bot as bot


class WatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.use = stack.enter_context
        root = Path(self.use(TemporaryDirectory()))
        self.use(patch.object(report_store, "QUEUE", root/"queue"))
        self.use(patch.object(report_timing, "ROOT", root))
        self.use(patch.object(bot, "CLOSED_REPORTED_FILE", root/"closed.json"))
        self.use(patch.object(bot, "MY_TRADES_FILE", root/"trades.json"))
        self.use(patch.object(bot, "state_lock", asyncio.Lock()))
        self.use(patch.object(bot, "report_channel_id", return_value=123))
        self.channel = SimpleNamespace(guild=object(),send=AsyncMock())
        self.use(patch.object(bot.client, "get_channel",return_value=self.channel))
        self.use(patch("signal_mentions.claim_mention",return_value=False))
        self.use(patch("requests.sessions.Session.request",side_effect=AssertionError("no network")))
        self.board = dict(leaderboard=[dict(id=18,viewGrant="other"),dict(id=17,viewGrant="own")])
        self.read_board = self.use(patch.object(watch.rebel_feed,"fetch_leaderboard",return_value=self.board))
        self.source = "10:00 17.12.2026"
        self.trade = dict(symbol="GBP/JPY",direction="BUY",status="OPEN",opened_at="2025-01-02T02:02:11Z")
        self.trader = dict(public_id="17",account_key=watch.fx.account_key("17",self.source),gain="12.34%",
                           performance=dict(grade="B",shortlist=3,win_rate=11/15,pf=2.7867))
        self.report = dict(fx_keys=["T_1","T_2"],masters={"T_1":self.trade,"T_2":self.trade},
                           traders={"T":self.trader},source_updated_at=self.source)
        self.row = dict(orderId=1,symbol="GBP/JPY",type="BUY",openPrice=205.98,closePrice=205.85,
                        status="LOSS",clearProfit=-22,closeTime="2025-01-02T02:04:18Z")
        self.now = datetime(2025,1,2,2,5,tzinfo=timezone.utc)
        watch.delivered(self.report,set())

    def test_trader_snapshot_survives_close_and_grade_change(self):
        active=watch.load()
        self.trader.update(gain='-2.00%',performance=dict(grade='A',win_rate=.5,pf=1.55))
        closed=watch.match(active,[self.row],self.now)
        for traders in (None,self.report['traders']):
            card,=watch.result_cards(closed,active,traders)
            self.assertIn('At alert  Gain 12.34%  Win 73.3%  PF 2.79',card['description'])
            self.assertNotIn('-2.00%',card['description'])
            self.assertIn('LOSS',card['description'])
        del active['T_1']['stats']
        self.assertIn('At scan  Gain -2.00%  Win 50.0%  PF 1.55',
                      watch.result_cards(closed,active,self.report['traders'])[0]['description'])
        self.trader['public_id']='18'
        self.assertIn('Gain —  Win —  PF —',watch.result_cards(closed,active,self.report['traders'])[0]['description'])

    def test_display_metrics_preserve_zero_and_missing_values(self):
        self.assertIn('Gain 0.00%  Win 0.0%  PF 0.00',watch.fx.stats_line(dict(gain='0%',win_rate=0,pf=0)))
        self.assertIn('Gain —  Win —  PF —',watch.fx.stats_line(dict(gain='N/A',pf='nan')))

    def test_only_valid_delivered_open(self):
        self.assertEqual(set(watch.load()),{"T_1","T_2"})
        watch.delivered(self.report,{"T_1","T_2"})
        self.trade["status"]="PENDING"
        watch.delivered(self.report,set())
        self.assertFalse(watch.load())
        self.trade["status"]="OPEN"
        self.trader["public_id"]="18"
        watch.delivered(self.report,set())
        self.assertFalse(watch.load())

    async def test_open_and_rank_commands_hide_closed_and_unconfirmed(self):
        from test_rebel_affordable import example
        now=datetime.now(timezone.utc)
        r,_=example(now)
        self.use(patch.object(bot.affordable,"load_board",return_value=r["affordable"]))
        self.use(patch.object(bot,"AUTHORIZED_USER_IDS",{123}))
        positions={k:dict(p,checked_at=now.isoformat(),entry="205.9380",stop_loss="205.8100",take_profit="206.9400")
                   for k,p in self.report['masters'].items()}
        self.use(patch.object(bot,"load_master_positions",return_value=positions))
        report_store.atomic_json(bot.CLOSED_REPORTED_FILE,["T_2"])
        message=SimpleNamespace(author=SimpleNamespace(id=123,bot=False),attachments=[],reply=AsyncMock())
        for cmd,count in [('!open',1),('!rank',2),('!ranking',2),('!open text',1),('!rank text',2),('!rank rules',2)]:
            message.content=cmd
            await bot.handle_owner_message(message)
            self.assertNotIn('file',message.reply.call_args.kwargs)
            self.assertNotIn('files',message.reply.call_args.kwargs)
            embeds=message.reply.call_args.kwargs['embeds']
            self.assertEqual(len(embeds),count)
            if count==2:
                self.assertIn('FX closes',embeds[-1].description)
                self.assertEqual('Daily SR' in embeds[-1].description,cmd=='!rank rules')
            self.assertEqual('Open positions · 1',embeds[0].title)
            self.assertIn('Next checks',embeds[0].fields[0].name)
            self.assertIn('Full search',embeds[0].fields[0].value)
            text=embeds[0].description
            self.assertRegex(text,r'GBPJPY BUY +B\b')
            self.assertIn('Ticket 1',text)
            self.assertIn('Gain 12.34%  Win 73.3%  PF 2.79',text)
            self.assertNotIn('Ticket 2',text)
            self.assertIn('205.8100',text)
            self.assertNotIn('$0.00',text)
        positions['T_1']['status']='UNCONFIRMED'
        await bot.handle_owner_message(message)
        text=message.reply.call_args.kwargs['embeds'][0].description
        self.assertNotIn('GBPJPY',text)
        self.assertIn('unconfirmed',text)
        stale=bot.affordable.watched_cards(watch.load(),positions,dict(completed_at='2024-01-01T00:00:00Z'),now)
        self.assertIn('No recent scan',stale[0]['description'])

    def test_next_search_estimate_and_delayed_checks(self):
        from datetime import timedelta
        board={'completed_at':self.now.isoformat()}
        report_store.atomic_json(report_timing.ROOT/'top10_scan_status.json',dict(board,scan_seconds=200))
        with patch.object(watch,'last_poll',dict(finished=self.now,due=self.now+timedelta(seconds=30))):
            text=watch.next_checks(board,self.now,True)['value']
            for stamp in ('07:35:00','07:35:30','07:36:40','07:40:00'):
                self.assertIn(stamp,text)
            watch.last_poll['failed']=True
            self.assertIn('incomplete',watch.next_checks(board,self.now,True)['value'])
            self.assertIn('awaiting results',watch.next_checks(board,self.now+timedelta(minutes=6),True)['value'])
            self.assertIn('Idle',watch.next_checks(board,self.now,False)['value'])
            self.assertIn('unavailable',watch.next_checks(board,self.now+timedelta(minutes=11),False)['value'])

    def test_new_alert_table_and_pending_are_separate(self):
        from test_rebel_affordable import example
        r,_=example(datetime.now(timezone.utc))
        r['masters']['T1_9']=dict(r['masters']['T1_1'],status='PENDING',direction='SELL LIMIT')
        r['traders']['T1']['gain']='-0.27%'
        r['fx_keys'].append('T1_9')
        opened,pending=bot.affordable.cards(r)
        self.assertIn('New open positions',opened['title'])
        self.assertRegex(opened['description'],r'EURUSD BUY +A\b')
        self.assertIn('$5.00',opened['description'])
        self.assertNotIn('Ticket 9',opened['description'])
        self.assertIn('Pending orders',pending['title'])
        self.assertIn('SELL LIMIT A',pending['description'])
        for card in (opened,pending):
            self.assertIn('Gain -0.27%  Win 79.0%  PF 2.99',card['description'])
            for table in card['description'].split('```')[1::2]:
                self.assertLessEqual(max(map(len,table.splitlines())),52)

    def test_mixed_sides_keep_each_tickets_original_grade_after_promotion(self):
        active=watch.load()
        active['T_2'].update(grade='A',side='SELL')
        t=self.now.isoformat()
        board=dict(completed_at=t,rows=[dict(name='T',grade='A')])
        positions={k:dict(self.trade,direction=w['side'],checked_at=t) for k,w in active.items()}
        card,=bot.affordable.watched_cards(active,positions,board,self.now)
        self.assertIn('1 buy · 1 sell',card['title'])
        self.assertRegex(card['description'],r'GBPJPY BUY +B\b.*\n +T · Ticket 1')
        self.assertRegex(card['description'],r'GBPJPY SELL +A\b.*\n +T · Ticket 2')
        self.assertNotIn('Score',card['description'])

    def test_same_pair_and_trader_keep_distinct_price_rows(self):
        t=self.now.isoformat()
        active=watch.load()
        positions={key:dict(self.trade,entry='205.9380',stop_loss='205.8100',
                            take_profit=tp,checked_at=t)
                   for key,tp in [('T_1','206.9400'),('T_2','206.6900')]}
        card=bot.affordable.watched_cards(active,positions,dict(completed_at=t),self.now)[0]
        table,=card['description'].split('```')[1::2]
        self.assertEqual(table.count('GBPJPY BUY'),2)
        self.assertEqual(table.count('Ticket'),2)
        first,second=table.split('\n\n')
        self.assertIn('206.9400',first)
        self.assertIn('Ticket 1',first)
        self.assertIn('206.6900',second)
        self.assertIn('Ticket 2',second)

    async def test_open_and_rank_use_copyable_tables_for_multiple_tickets(self):
        from test_rebel_affordable import example
        now=datetime.now(timezone.utc)
        r,_=example(now)
        positions={k:dict(p,checked_at=now.isoformat(),entry='205.9380',stop_loss='205.8100',
                          take_profit='206.9400') for k,p in self.report['masters'].items()}
        self.use(patch.object(bot,'load_master_positions',return_value=positions))
        msg=SimpleNamespace(reply=AsyncMock())
        for show_rank in (False,True):
            await bot.reply_fx_view(msg,watch.load(),r['affordable'],now,show_rank)
            reply=msg.reply.call_args.kwargs
            self.assertNotIn('file',reply)
            self.assertNotIn('files',reply)
            self.assertEqual(len(reply['embeds']),1+int(show_rank))
            for embed in reply['embeds']:
                self.assertFalse(embed.image.url)
                self.assertIn('```text',embed.description)
            positions_card=reply['embeds'][0]
            self.assertEqual(positions_card.description.count('```text'),1)
            self.assertIn('Pair   Side Grade',positions_card.description)
            self.assertRegex(positions_card.description,r'GBPJPY BUY +B\b')
            self.assertIn('T · Ticket 1',positions_card.description)
            self.assertIn('Ticket 2',positions_card.description)
            self.assertIn('Closures',positions_card.fields[0].value)

    async def test_new_then_still_open_then_schedule_without_rankings(self):
        from test_rebel_affordable import example
        now=datetime.now(timezone.utc)
        report,quotes=example(now)
        self.use(patch.object(bot.affordable,"load_board",return_value=report['affordable']))
        self.use(patch.object(bot.affordable,"prices",return_value=quotes))
        charts=self.use(patch.object(bot,"report_charts",AsyncMock(return_value=(None,None))))
        files=self.use(patch.object(bot,"chart_files",return_value=[]))
        self.use(patch.object(bot,"deliver_metrics",AsyncMock()))
        positions={k:dict(v,checked_at=now.isoformat()) for k,v in self.report["masters"].items()}
        self.use(patch.object(bot,"load_master_positions",return_value=positions))
        report_store.enqueue(dict(report,id="current",closed={}))
        await bot.check_closures_once()
        new,old=self.channel.send.call_args.kwargs["embeds"]
        charts.assert_not_awaited()
        files.assert_not_called()
        self.assertNotIn("files",self.channel.send.call_args.kwargs)
        self.assertIn("New open positions",new.title)
        self.assertRegex(new.description,r'EURUSD BUY +A\b')
        self.assertIn("Still open",old.title)
        self.assertRegex(old.description,r'GBPJPY BUY +B\b')
        self.assertNotIn("EURUSD",old.description)
        self.assertIn("Age",old.description)
        self.assertIn("Next checks",old.fields[0].name)
        for embed in (new,old):
            self.assertNotRegex(embed.description,'Eligible traders|Score|Alert history|Shortlisted')

    def test_missing_or_inconsistent_history_stays_unconfirmed(self):
        for change in [dict(closeTime=None),dict(orderId=3),dict(type="SELL"),dict(symbol="EUR/USD"),
                       dict(closeTime="2025-01-02T02:02:10Z"),dict(closeTime="2025-01-02T02:06:10Z"),
                       dict(status="CANCELLED"),dict(closeTime="2025-01-02T02:03:10")]:
            self.assertFalse(watch.match(watch.load(),[dict(self.row,**change)],self.now))
        self.assertFalse(watch.match(watch.load(),[],self.now))

    def test_outcome_uses_net_and_handles_missing(self):
        for v,expected in [(1,"PROFIT"),(-.01,"LOSS"),(0,"FLAT"),(None,"UNKNOWN"),("NaN","UNKNOWN")]:
            self.assertEqual(watch.outcome({"P/L":v}),expected)
        self.assertEqual(watch.outcome({"Status":"WIN"}),"PROFIT")

    async def test_grant_by_id_and_absent_account_retains_watch(self):
        active = watch.load()
        with patch.object(requests, "post") as post:
            post.return_value.is_redirect = False
            post.return_value.json.return_value = [self.row]
            self.assertEqual(set(await watch.poll(active,{})), {"T_1"})
            self.assertEqual(post.call_args.kwargs["headers"]["X-View-Grant"], "own")
            self.board["leaderboard"].pop()
            self.assertFalse(await watch.poll(active,{}))
            post.assert_called_once()
            self.assertTrue(watch.last_poll["failed"])
            self.assertEqual(watch.load(),active)

    async def test_poll_grouped_and_deduplicated(self):
        before=[dict(matched_key="T_1",symbol="GBPJPY",direction="BUY",entry=205.98)]
        bot.save_my_trades(before)
        active=watch.load()
        with patch.object(watch,"history",return_value=[self.row,dict(self.row,orderId=2,clearProfit=5)]) as fetch:
            closed=await watch.poll(active,{})
            fetch.assert_called_once_with("17",self.board)
        watch.enqueue(active,closed,set())
        await bot.check_closures_once()
        self.channel.send.assert_awaited_once()
        text=self.channel.send.call_args.kwargs['embeds'][0].description
        self.assertRegex(text,r'GBPJPY BUY +B\b')
        self.assertEqual(text.count('Gain 12.34%  Win 73.3%  PF 2.79'),2)
        self.assertIn('Still open · 0',self.channel.send.call_args.kwargs['embeds'][1].title)
        for value in ["GBPJPY","BUY","PROFIT","LOSS","07:34:18"]:
            self.assertIn(value,text)
        self.assertEqual(bot.load_my_trades(),before)
        self.assertFalse(watch.load())
        self.assertEqual(bot.reported_keys(),set(active))
        watch.enqueue(active,closed,bot.reported_keys())
        self.assertEqual(report_store.pending(),[])
        bot.save_my_trades([])
        report_store.enqueue(dict(id="next",source="top10",affordable={},pf_view={"research":True},
                             traders=self.report['traders'],masters={},signals=[],closed=closed,
                             completed_at=self.now.isoformat()))
        await bot.check_closures_once()
        self.channel.send.assert_awaited_once()

    async def test_retry_and_full_scan_race(self):
        active=watch.load()
        closed=watch.match(active,[self.row],self.now)
        watch.enqueue(active,closed,set())
        self.channel.send.side_effect=RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            await bot.check_closures_once()
        self.assertEqual(watch.load(),active)
        self.assertFalse(bot.reported_keys())
        self.channel.send.side_effect=None
        await bot.check_closures_once()
        self.assertEqual(set(watch.load()),{"T_2"})
        self.assertEqual(bot.reported_keys(),{"T_1"})

    async def test_rate_limit_retains_watches(self):
        active=watch.load()
        cooldown={}
        error=requests.HTTPError(response=SimpleNamespace(status_code=429,headers={"Retry-After":"60"}))
        with patch.object(watch,"history",side_effect=error) as fetch:
            self.assertFalse(await watch.poll(active,cooldown))
            self.assertFalse(await watch.poll(active,cooldown))
            fetch.assert_called_once()
        self.assertEqual(active,watch.load())
