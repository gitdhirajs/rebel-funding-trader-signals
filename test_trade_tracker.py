import copy
import importlib
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

bot = importlib.import_module(os.environ.get('TRACKER_MODULE', 'trade_tracker_bot'))

def trade():
    return dict(symbol='NZDUSD', direction='BUY', entry=0.5598,
                matched_master='Master_A', matched_rank=2, matched_key='Master_A_123')

class TrackerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        gemini_patch = patch.object(bot.gemini_tracker, 'enabled', return_value=False)
        gemini_patch.start()
        self.addCleanup(gemini_patch.stop)
        closed_patch = patch.object(bot, 'CLOSED_REPORTED_FILE', Path(self.tmp.name) / 'closed.json')
        closed_patch.start()
        self.addCleanup(closed_patch.stop)
        self.old_files = bot.MY_TRADES_FILE, bot.POSITIONS_FILE
        bot.MY_TRADES_FILE = Path(self.tmp.name) / 'mine.json'
        bot.POSITIONS_FILE = Path(self.tmp.name) / 'masters.json'
        queue_patch = patch.object(bot.report_store, 'QUEUE', Path(self.tmp.name) / 'queue')
        queue_patch.start()
        self.addCleanup(queue_patch.stop)
        bot.missing_counts.clear()
        bot.state_lock = __import__('asyncio').Lock()
        bot.POSITIONS_FILE.write_text('{}')

    def tearDown(self):
        bot.MY_TRADES_FILE, bot.POSITIONS_FILE = self.old_files
        self.tmp.cleanup()

    def test_desktop_prices_skip_dates_tickets_and_volume(self):
        rows = bot.parse_mt5_text('''audjpy.x 42897942 2026.10.08 15:48:58 sell 0.01 109.857 110.041
nzdusd.x 42925888 2026.10.08 16:54:28 buy 0.10 0.55980 0.55952
usdead.x 42857417 2026.10.08 13:26:14 scl 001 142644 142425
usdipy.x 42823683 2026.10.08 10:52:53 sell oni 158192 158.265
xauusd.x 123 2026.10.08 10:52:53 buy 0.02 3900.50 3901.20''')
        self.assertEqual([t['entry'] for t in rows], [109.857, .5598, 1.42644, 158.192, 3900.5])
        self.assertEqual([t['symbol'] for t in rows], ['AUDJPY', 'NZDUSD', 'USDCAD', 'USDJPY', 'XAUUSD'])

    def test_reject_ambiguous_price_and_keep_duplicate_positions(self):
        self.assertEqual(bot.parse_mt5_text('NZDUSD buy 0.01 ticket'), [])
        self.assertEqual(bot.parse_mt5_text('NZDUSD buy 0.01 2026'), [])
        self.assertEqual(len(bot.parse_mt5_text('NZDUSD buy 0.01 0.5598\nNZDUSD buy 0.01 0.5598')), 2)

    def test_mobile_ocr_from_reported_screenshot(self):
        rows = bot.parse_mt5_text('''Positions poe
NZDUSD.x buy 0.01 -0.0/7
0.56105 — 0.56098
USDJPY.x buy 0.01 0.42
158,215 — 158,282''')
        self.assertEqual([(t['symbol'], t['direction'], t['entry']) for t in rows],
                         [('NZDUSD', 'BUY', .56105), ('USDJPY', 'BUY', 158.215)])

    def test_mobile_price_separators_and_blank_lines(self):
        for separator in ('→', '->', '—', '–', '-', '−', '>'):
            with self.subTest(separator=separator):
                rows = bot.parse_mt5_text(
                    f'EURUSD.x sell 0.01 1.23\n\n1.09125 {separator} 1.09000')
                self.assertEqual([(t['direction'], t['entry']) for t in rows],
                                 [('SELL', 1.09125)])

    def test_mobile_does_not_use_profit_or_next_positions_entry(self):
        for invalid in ('', 'unreadable', '0.56105', '0.56105 → unreadable'):
            with self.subTest(invalid=invalid):
                rows = bot.parse_mt5_text(
                    f'Positions\nNZDUSD.x buy 0.01 0.42\n{invalid}\n'
                    'USDJPY.x buy 0.01 42.00\n158.215 → 158.282')
                self.assertEqual([(t['symbol'], t['entry']) for t in rows],
                                 [('USDJPY', 158.215)])
        self.assertEqual(bot.parse_mt5_text('Positions\nNZDUSD.x buy 0.01 0.42'), [])

    def test_mobile_duplicate_positions_are_preserved(self):
        text = 'NZDUSD.x buy 0.01 0.42\n0.56105 → 0.56098\n'
        self.assertEqual([t['entry'] for t in bot.parse_mt5_text(text * 2)], [.56105, .56105])

    def test_match_is_sticky_and_rank_is_safe(self):
        original = trade()
        masters = {'other_9': dict(symbol='NZDUSD', direction='BUY', rank='?'),
                   'new_name_7': dict(symbol='NZDUSD', direction='BUY', rank=1)}
        self.assertEqual(bot.match_all_trades([original], masters)[0]['matched_key'], 'Master_A_123')
        match = bot.find_matching_master(dict(symbol='NZDUSD', direction='BUY', entry=.5598), masters)
        self.assertEqual(match['trader'], 'new_name')

    def test_corrupt_master_snapshot_is_not_empty_snapshot(self):
        bot.POSITIONS_FILE.write_text('{')
        self.assertIsNone(bot.load_master_positions())
        self.assertIn('DATA UNAVAILABLE', bot.format_trades_table([trade()], None))

    @unittest.skipUnless(Path('test_img2.png').exists(), 'Saved MT5 screenshot unavailable')
    def test_real_screenshot(self):
        parsed, raw = bot.parse_mt5_screenshot(Path('test_img2.png').read_bytes())
        self.assertIsNotNone(parsed, raw)
        self.assertEqual([(t['symbol'], t['direction'], t['entry']) for t in parsed], [
            ('AUDJPY', 'SELL', 109.857), ('NZDUSD', 'BUY', .5598),
            ('USDCAD', 'SELL', 1.42644), ('USDCAD', 'SELL', 1.42433),
            ('USDJPY', 'SELL', 158.192)])

    @unittest.skipUnless(bot.OCR_AVAILABLE, 'OCR dependencies unavailable')
    def test_real_mobile_screenshot(self):
        fixture = Path(__file__).with_name('mobile_positions_regression.png')
        parsed, raw = bot.parse_mt5_screenshot(fixture.read_bytes())
        self.assertIsNotNone(parsed, raw)
        self.assertEqual([(t['symbol'], t['direction'], t['entry']) for t in parsed],
                         [('NZDUSD', 'BUY', .56105), ('USDJPY', 'BUY', 158.215)], raw)

    async def test_invalid_snapshot_never_sends_alert(self):
        bot.save_my_trades([trade()])
        bot.POSITIONS_FILE.write_text('{')
        with patch.object(bot.client, 'fetch_user', AsyncMock()) as fetch:
            await bot.check_closures_once()
            await bot.check_closures_once()
            fetch.assert_not_called()

    async def test_screenshot_handler_merges_and_preserves_match(self):
        old = trade()
        old['closure_alerted'] = 'already sent'
        bot.save_my_trades([old, dict(old, symbol='EURUSD', entry=1.1)])
        parsed = [dict(trade(), matched_key=None, matched_master=None),
                  dict(trade(), symbol='USDJPY', entry=158.192, matched_key=None)]
        attachment = SimpleNamespace(content_type=None, filename='mt5.png', read=AsyncMock(return_value=b'image'))
        message = SimpleNamespace(author=SimpleNamespace(id=bot.USER_DISCORD_ID, bot=False),
                                  content='', attachments=[attachment], reply=AsyncMock())
        with patch.object(bot, 'parse_mt5_screenshot', return_value=(parsed, 'raw')):
            await bot.on_message(message)
            await bot.on_message(message)
        saved = bot.load_my_trades()
        self.assertEqual(len(saved), 3)
        self.assertEqual(saved[0]['matched_key'], 'Master_A_123')
        self.assertEqual(saved[0]['closure_alerted'], 'already sent')
        self.assertTrue(any('2 positions read' in e.description for c in message.reply.call_args_list for e in c.kwargs.get('embeds', [])))

    async def test_non_owner_cannot_inject_close_message(self):
        message = SimpleNamespace(author=SimpleNamespace(id=1, bot=False), content='POSITION CLOSED', reply=AsyncMock())
        await bot.on_message(message)
        message.reply.assert_not_called()

    async def test_owner_closed_rows_remove_only_exact_positions_and_replay_is_safe(self):
        closed_rows = [('AUDJPY', 'SELL', 109.857), ('NZDUSD', 'BUY', .5598),
                       ('USDCAD', 'SELL', 1.42644), ('USDCAD', 'SELL', 1.42433),
                       ('USDJPY', 'SELL', 158.192)]
        kept_rows = [('NZDUSD', 'BUY', .56105), ('USDJPY', 'BUY', 158.215)]
        bot.save_my_trades([dict(symbol=s, direction=d, entry=e) for s, d, e in closed_rows + kept_rows])
        message = SimpleNamespace(author=SimpleNamespace(id=bot.USER_DISCORD_ID, bot=False),
            content='''01 AUDJPY SELL 109.857 #45 CLOSED - closed
02 NZDUSD BUY 0.55980 #14 UNCONFIRMED- closed
03 USDCAD SELL 1.42644 #- NO MATCH - closed
04 USDCAD SELL 1.42433 #- NO MATCH - closed
05 USDJPY SELL 158.192 #38 CLOSED - closed''', attachments=[], reply=AsyncMock())
        await bot.on_message(message)
        self.assertIn('**5 closed position(s)**', message.reply.call_args.kwargs['embeds'][0].description)
        await bot.on_message(message)
        self.assertEqual([(t['symbol'], t['direction'], t['entry']) for t in bot.load_my_trades()], kept_rows)

    def test_closed_message_formats_and_false_positives(self):
        for text in ('NZDUSD BUY 0.5598 closed', 'closed NZDUSD BUY 0.5598',
                     'I closed NZD/USD.x buy 0,5598', '02 NZDUSD BUY 0.5598 — closed'):
            with self.subTest(text=text):
                self.assertEqual(bot.parse_closed_positions(text),
                                 [dict(symbol='NZDUSD', direction='BUY', entry=.5598)])
        for text in ('02 NZDUSD BUY 0.5598 #14 CLOSED', 'NZDUSD BUY 0.5598 not closed',
                     'Have I closed NZDUSD BUY 0.5598?', 'NZDUSD closed', 'closed 2',
                     'if closed NZDUSD BUY 0.5598', 'NZDUSD BUY 0.5598 closed?',
                     'NZDUSD BUY 0.5598 #14 OPEN'):
            self.assertEqual(bot.parse_closed_positions(text), [], text)

    def test_closure_ambiguity_and_repeated_rows(self):
        request = bot.parse_closed_positions('NZDUSD BUY 0.5598 closed')
        remaining, removed, unresolved = bot.remove_closed_positions([trade(), trade()], request)
        self.assertEqual((len(remaining), len(removed), len(unresolved)), (2, 0, 1))
        remaining, removed, unresolved = bot.remove_closed_positions([trade()], request * 2)
        self.assertEqual((len(remaining), len(removed), len(unresolved)), (0, 1, 0))

    async def test_other_users_and_bots_cannot_remove_positions(self):
        for author in (SimpleNamespace(id=1, bot=False), SimpleNamespace(id=bot.USER_DISCORD_ID, bot=True)):
            bot.save_my_trades([trade()])
            message = SimpleNamespace(author=author, content='NZDUSD BUY 0.5598 closed',
                                      attachments=[], reply=AsyncMock())
            await bot.on_message(message)
            self.assertEqual(len(bot.load_my_trades()), 1)
            message.reply.assert_not_called()

    async def test_mentioned_command_and_invalid_price(self):
        message = SimpleNamespace(author=SimpleNamespace(id=bot.USER_DISCORD_ID, bot=False),
                                  content='<@123> !add NZDUSD BUY nan', attachments=[], reply=AsyncMock())
        await bot.on_message(message)
        self.assertIn('Invalid price', message.reply.call_args.kwargs['embeds'][0].description)
        self.assertEqual(bot.load_my_trades(), [])

    async def test_large_table_uses_attachment(self):
        message = SimpleNamespace(reply=AsyncMock())
        await bot.send_cards(message.reply, [bot.cards.card('REPORT', 'x' * 2100)])
        self.assertIn('embeds', message.reply.call_args.kwargs)

if __name__ == '__main__':
    unittest.main(verbosity=2)
