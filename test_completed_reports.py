import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord_messages as cards
import report_store
import trade_tracker_bot as bot


class CompletedReportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = 1000.
        self.patches = [patch.dict(os.environ, {'SIGNAL_MENTION_DB': str(self.root / 'mentions.sqlite')}),
                        patch('signal_mentions.time.time', side_effect=lambda: self.now),
                        patch.object(bot, 'MY_TRADES_FILE', self.root / 'trades.json'),
                        patch.object(report_store, 'QUEUE', self.root / 'queue'),
                        patch.object(bot, 'CLOSED_REPORTED_FILE', self.root / 'closed.json'),
                        patch.object(bot, 'report_channel_id', return_value=123)]
        self.channel = SimpleNamespace(guild=object(), send=AsyncMock())
        self.patches += [patch.object(bot.client, 'get_channel', return_value=self.channel),
                         patch.object(bot.client, 'fetch_user', AsyncMock())]
        for item in self.patches:
            item.start()
        bot.state_lock = asyncio.Lock()
        self.trade = dict(symbol='USDJPY', direction='SELL', entry=158.192,
                          matched_key='Master_1', matched_rank=23, matched_master='Master')
        bot.save_my_trades([self.trade])

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def enqueue(self, ident='1', **values):
        report = dict(id=ident, completed_at='2026-10-09T05:00:00+00:00',
                      masters={}, signals=[], closed={})
        report.update(values)
        report_store.enqueue(report)

    async def test_closure_and_signals_share_one_channel_message(self):
        self.enqueue(closed={'Master_1': {'Status': 'WIN', 'Close price': '158'}},
                     traders={'Master': {'gain': '150%', 'win_rate': '80%'}},
                     signals=cards.signal_report_cards({('EURUSD', 'BUY', 'OPEN'): [
                         ({'name': 'Chetan', 'rank': 19, 'gain': '200%', 'win_rate': '100%'},
                          {'Open price': '1.1227', 'Stop loss': '1.1210', 'Take profit': '1.1302'})]}))
        await bot.check_closures_once()
        self.channel.send.assert_awaited_once()
        kwargs = self.channel.send.call_args.kwargs
        self.assertEqual(kwargs['embeds'][0].title, 'Your positions')
        text = str([e.to_dict() for e in kwargs['embeds']])
        for value in ('CLOSED', 'EURUSD', '200%', '100%'):
            self.assertIn(value, text)
        self.assertEqual(kwargs['content'].count('<@'), 1)
        self.assertEqual(kwargs['allowed_mentions'].to_dict()['users'], [bot.USER_DISCORD_ID])
        bot.client.fetch_user.assert_not_called()
        self.assertEqual(report_store.pending(), [])
        self.enqueue('2')
        await bot.check_closures_once()
        self.channel.send.assert_awaited_once()

    async def test_absence_is_not_confirmed_closure(self):
        self.enqueue()
        await bot.check_closures_once()
        embed = self.channel.send.call_args.kwargs['embeds'][0]
        self.assertIn('UNCONFIRMED', embed.description.split('```')[1])
        self.assertNotIn('master_closed', bot.load_my_trades()[0])

    async def test_previously_reported_signal_closes_without_personal_match_once(self):
        bot.save_my_trades([])
        closed = {'Example_42': dict(symbol='CHFJPY', direction='SELL', rank=14,
                                    entry='190.4140', trader='Example', order='42',
                                    **{'Close price': '190.1', 'Status': 'WIN'})}
        self.enqueue(closed=closed)
        await bot.check_closures_once()
        self.channel.send.assert_awaited_once()
        embeds = self.channel.send.call_args.kwargs['embeds']
        closure = next(e for e in embeds if e.title == 'Closed trades')
        self.assertIn('CHFJPY', closure.description)
        self.assertIn('190.4140', closure.description)
        self.assertIn('CLOSED', closure.description)
        self.enqueue('2', closed=closed)
        await bot.check_closures_once()
        self.channel.send.assert_awaited_once()

    async def test_failed_closure_delivery_is_not_marked_reported(self):
        bot.save_my_trades([])
        self.enqueue(closed={'A_42': {'Symbol': 'CHFJPY', 'Direction': 'SELL'}})
        self.channel.send.side_effect = RuntimeError('Unavailable')
        with self.assertRaises(RuntimeError):
            await bot.check_closures_once()
        self.assertFalse(bot.CLOSED_REPORTED_FILE.exists())
        self.channel.send.side_effect = None
        await bot.check_closures_once()
        self.assertEqual(json.loads(bot.CLOSED_REPORTED_FILE.read_text()), ['A_42'])

    async def test_multiple_closures_one_ping_and_no_dm(self):
        bot.save_my_trades([self.trade, dict(self.trade, matched_key='Other_2')])
        self.enqueue(closed={k: {'Status': 'WIN'} for k in ('Master_1', 'Other_2')})
        await bot.check_closures_once()
        self.channel.send.assert_awaited_once()
        bot.client.fetch_user.assert_not_called()

    async def test_split_report_retries_only_unsent_parts_and_pings_last(self):
        self.enqueue(signals=[cards.card('DETAILS', str(i) + 'x' * 2800) for i in range(4)])
        self.channel.send.side_effect = [None, RuntimeError('channel unavailable')]
        with self.assertRaises(RuntimeError):
            await bot.check_closures_once()
        saved = json.loads(report_store.pending()[0].read_text(encoding='utf-8'))
        self.assertEqual(saved['delivery']['next'], 1)
        self.assertNotIn('<@', self.channel.send.call_args_list[0].kwargs['content'] or '')
        self.channel.send.side_effect = None
        await bot.check_closures_once()
        succeeded = [self.channel.send.call_args_list[0], *self.channel.send.call_args_list[2:]]
        self.assertEqual(sum((call.kwargs['content'] or '').count('<@') for call in succeeded), 1)
        for call in succeeded:
            self.assertLessEqual(sum(len(e) for e in call.kwargs['embeds']), 6000)
            self.assertLessEqual(len(call.kwargs['embeds']), 10)
        self.assertEqual(report_store.pending(), [])

    async def test_missing_channel_retains_report_without_dm_fallback(self):
        self.enqueue()
        with patch.object(bot, 'report_channel_id', return_value=None):
            with self.assertRaises(RuntimeError):
                await bot.check_closures_once()
        self.assertEqual(len(report_store.pending()), 1)
        self.channel.send.assert_not_called()
        bot.client.fetch_user.assert_not_called()

    def test_status_and_gain_preserve_known_values(self):
        for masters, expected in ((None, 'NO FEED'), ({}, 'UNCONFIRMED'),
                                  ({'Master_1': {'status': 'OPEN'}}, 'OPEN'),
                                  ({'Master_1': {'status': 'STALE'}}, 'STALE')):
            self.assertEqual(cards.position_status(self.trade, masters), expected)
        self.assertEqual(cards.position_status(dict(self.trade, matched_key=None), {}), 'NO MATCH')
        self.assertEqual(cards.position_status(dict(self.trade, master_closed={'Status': 'WIN'}), {}), 'CLOSED')

    def test_pending_order_cannot_be_matched_as_open(self):
        match = bot.find_matching_master(self.trade, {'A_1': dict(symbol='USDJPY', direction='SELL', status='PENDING')})
        self.assertIsNone(match)

    async def test_single_trader_low_winrate_tags(self):
        bot.save_my_trades([])
        signals = cards.signal_report_cards({('EURUSD', 'BUY', 'OPEN'): [
            ({'name': 'TraderA', 'rank': 5, 'gain': '50%', 'win_rate': '55.0%'},
             {'Open price': '1.0920', 'Stop loss': '1.0900', 'Take profit': '1.0950'})]})
        self.enqueue('low_win', signals=signals)
        await bot.check_closures_once()
        self.channel.send.assert_awaited_once()
        kwargs = self.channel.send.call_args.kwargs
        self.assertEqual((kwargs.get('content') or '').count('<@'), 1)
        self.assertEqual(kwargs['allowed_mentions'].to_dict()['users'], [bot.USER_DISCORD_ID])

    async def test_single_trader_without_risk_check_tags(self):
        bot.save_my_trades([])
        signals = cards.signal_report_cards({('EURUSD', 'BUY', 'OPEN'): [
            ({'name': 'TraderA', 'rank': 5, 'gain': '50%', 'win_rate': '75.0%'},
             {'Open price': '1.0920', 'Stop loss': '1.0900', 'Take profit': '1.0950'})]})
        self.enqueue('high_win', signals=signals)
        await bot.check_closures_once()
        self.channel.send.assert_awaited_once()
        kwargs = self.channel.send.call_args.kwargs
        self.assertEqual((kwargs.get('content') or '').count('<@'), 1)
        self.assertEqual(kwargs['allowed_mentions'].to_dict()['users'], [bot.USER_DISCORD_ID])

    async def test_multiple_traders_same_signal_without_risk_check_ping_once(self):
        bot.save_my_trades([])
        signals = cards.signal_report_cards({('XAGUSD', 'SELL', 'OPEN'): [
            ({'name': 'Godwin', 'rank': 2, 'gain': '49%', 'win_rate': '20.0%'},
             {'Open price': '59.15', 'Stop loss': '58.20', 'Take profit': '-'}),
            ({'name': 'Dre', 'rank': 8, 'gain': '32%', 'win_rate': '0.0%'},
             {'Open price': '59.08', 'Stop loss': '59.33', 'Take profit': '54.68'})]})
        self.enqueue('multi_trader', signals=signals)
        await bot.check_closures_once()
        self.channel.send.assert_awaited_once()
        kwargs = self.channel.send.call_args.kwargs
        self.assertEqual((kwargs.get('content') or '').count('<@'), 1)
        self.assertEqual(kwargs['allowed_mentions'].to_dict()['users'], [bot.USER_DISCORD_ID])


    async def test_new_closures_tag_with_or_without_personal_match(self):
        self.enqueue('a',notify_owner=True,closed={'Other_9':{'win_rate':'99%'}})
        await bot.check_closures_once()
        self.assertEqual(self.channel.send.call_args.kwargs['allowed_mentions'].to_dict()['users'],[bot.USER_DISCORD_ID])
        self.now += 61
        self.enqueue('b',notify_owner=True,closed={'Master_1':{'Status':'WIN'},'Other_10':{}})
        await bot.check_closures_once()
        msg=self.channel.send.call_args.kwargs
        self.assertIn('Master (order 1)',msg['content'])
        self.assertEqual(msg['allowed_mentions'].to_dict()['users'],[bot.USER_DISCORD_ID])
        self.now += 61
        self.enqueue('c',notify_owner=True,closed={'Master_1':{'Status':'WIN'},'Other_11':{}})
        await bot.check_closures_once()
        self.assertEqual(self.channel.send.call_args.kwargs['allowed_mentions'].to_dict()['users'],[bot.USER_DISCORD_ID])
        self.now += 61
        bot.save_my_trades([])
        self.enqueue('d',notify_owner=True,closed={'Other_12':{'win_rate':'98%'}})
        await bot.check_closures_once()
        self.assertEqual(self.channel.send.call_args.kwargs['allowed_mentions'].to_dict()['users'],[bot.USER_DISCORD_ID])

    async def test_same_time_reports_deliver_all_but_ping_once(self):
        bot.save_my_trades([])
        self.enqueue('a', signals=[cards.card('Trader signals', 'BUY')])
        self.enqueue('b', closed={'B_2': {'Status': 'WIN'}})
        await bot.check_closures_once()
        self.assertEqual(self.channel.send.await_count, 2)
        self.assertEqual(sum((x.kwargs['content'] or '').count('<@') for x in self.channel.send.call_args_list), 1)
        self.now += 61
        self.enqueue('c', signals=[cards.card('Trader signals', 'SELL')])
        await bot.check_closures_once()
        self.assertIn(f'<@{bot.USER_DISCORD_ID}>', self.channel.send.call_args.kwargs['content'])

    def test_ambiguous_screenshot_does_not_follow_wrong_ticket(self):
        masters={key:dict(symbol='USD/JPY',direction='SELL',entry=158.192,rank=rank,status='OPEN') for key,rank in [('A_9',2),('B_7',7)]}
        trade=dict(symbol='USDJPY',direction='SELL',entry=158.192)
        t=bot.match_all_trades([dict(trade)],masters)[0]
        self.assertTrue(t['needs_link'])
        self.assertFalse(bot.match_all_trades([t],{'A_9':masters['A_9']})[0].get('matched_key'))
        self.assertEqual(bot.find_matching_master(dict(trade,source_rank='7'),masters)['key'],'B_7')
        self.assertEqual(bot.find_matching_master(dict(trade,source_order='9'),masters)['key'],'A_9')

    async def test_one_review_and_hold(self):
        ratings=patch.object(bot.trader_reliability,'for_report',return_value={
            'A':dict(pf=2.0,adjusted=1.5,score=1.3,win_rate=.6,closes=20)})
        ratings.start()
        self.addCleanup(ratings.stop)
        bot.save_my_trades([])
        gs={('EURUSD','BUY','OPEN'):[({'name':'A','rank':4},{'Symbol':'EURUSD','Direction':'BUY','Status':'OPEN','Order number':str(i),'Open price':1.1}) for i in [89,90]]}
        ctx=({'contracts':{'EURUSD.x':{'min_lot':.01,'step':.01,'point_usd':100000}},'balance':5000},{'EURUSD':[(0,1.101,1.099,1.1)]*9})
        sig=cards.signal_report_cards(gs,set(),risk_snapshot=ctx)
        masters={f'A_{i}':{'status':'OPEN'} for i in [89,90]}
        for i in [1,2]:
            self.enqueue(str(i),completed_at=bot.datetime.now(bot.timezone.utc).isoformat(),signals=sig,masters=masters,notify_owner=True)
            await bot.check_closures_once()
            msg=self.channel.send.call_args.kwargs
            self.assertEqual(msg['allowed_mentions'].to_dict()['users'],[bot.USER_DISCORD_ID] if i==1 else [])
            if i==1:self.assertIn('order 89',msg['content'])

if __name__ == '__main__':
    unittest.main()
