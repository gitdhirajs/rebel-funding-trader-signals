import asyncio
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
import gemini_tracker as gemini
import trade_tracker_bot as bot
import discord_messages as cards


def position(symbol='USDJPY', entry=158.2):
    return dict(symbol=symbol, direction='BUY', entry=entry)


def selector(symbol, **kwargs):
    return dict(symbol=symbol, direction='', entry=0, count=0, all_for_symbol=False, **kwargs)


def closed(*symbols, count=0, all_positions=False):
    return dict(intent='closed', selectors=[selector(s) for s in symbols],
                total_count=count, all_positions=all_positions)


class GeminiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patches = [patch.object(bot, 'MY_TRADES_FILE', Path(self.tmp.name) / 'trades.json'),
                        patch.object(bot, 'POSITIONS_FILE', Path(self.tmp.name) / 'masters.json'),
                        patch.object(gemini, 'enabled', return_value=True)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        bot.POSITIONS_FILE.write_text('{}')
        bot.state_lock = asyncio.Lock()
        self.trades = [position(), position(entry=158.3), position('AUDJPY', 109.1),
                       position('AUDJPY', 109.2), position('EURUSD', 1.1)]
        bot.save_my_trades(self.trades)
        self.message = SimpleNamespace(author=SimpleNamespace(id=bot.USER_DISCORD_ID, bot=False),
                                       content='', attachments=[], reply=AsyncMock())

    def test_four_closures_and_duplicate_message(self):
        update = closed('USDJPY', 'AUDJPY', count=4)
        remaining, removed, question = bot.resolve_update(self.trades, update, 'I closed 4 trades on USDJPY AUDJPY')
        self.assertEqual(len(removed), 4)
        self.assertEqual(remaining, [position('EURUSD', 1.1)])
        self.assertFalse(question)
        self.assertEqual(bot.resolve_update(remaining, update, 'I closed 4 trades on USDJPY AUDJPY')[1], [])

    def test_count_mismatch_changes_nothing(self):
        self.assertEqual(bot.resolve_update(self.trades, closed('USDJPY', 'AUDJPY', count=3),
                                            'I closed 3 USDJPY AUDJPY')[1], [])

    def test_duplicate_symbol_requires_count_or_all(self):
        self.assertEqual(bot.resolve_update(self.trades, closed('USDJPY'), 'closed USDJPY')[1], [])
        update = closed('USDJPY')
        update['selectors'][0]['all_for_symbol'] = True
        self.assertEqual(len(bot.resolve_update(self.trades, update, 'closed all USDJPY')[1]), 2)
        self.assertEqual(bot.resolve_update(self.trades, update, 'closed USDJPY')[1], [])

    def test_model_cannot_invent_identifiers_or_counts(self):
        for update in (closed('EURUSD'), closed('USDJPY', count=2), closed(all_positions=True)):
            self.assertEqual(bot.resolve_update(self.trades, update, 'closed USDJPY')[1], [])
        update = closed('USDJPY')
        update['selectors'][0]['entry'] = 158.2
        self.assertEqual(bot.resolve_update(self.trades, update, 'closed USDJPY')[1], [])

    async def test_natural_language_updates_with_one_short_reply(self):
        self.message.content = 'out of those open I closed 4 trades on usdjpy audjpy'
        with patch.object(gemini, 'interpret_update', return_value=closed('USDJPY', 'AUDJPY', count=4)):
            await bot.on_message(self.message)
        self.assertEqual(bot.load_my_trades(), [position('EURUSD', 1.1)])
        self.message.reply.assert_awaited_once()
        text = self.message.reply.call_args.kwargs['embeds'][0].description
        self.assertLess(len(text), 120)
        self.assertIn('4 marked closed', text)

    async def test_unclear_or_nonclosure_does_not_mutate(self):
        for intent in ('unclear', 'other'):
            self.message.content = 'did the master close USDJPY?'
            with patch.object(gemini, 'interpret_update', return_value={'intent': intent}):
                await bot.on_message(self.message)
            self.assertEqual(bot.load_my_trades(), self.trades)

    async def test_api_failure_is_nonmutating_and_safe(self):
        self.message.content = 'I have now closed USDJPY'
        with patch.object(gemini, 'interpret_update', side_effect=gemini.GeminiError('Gemini unavailable.')):
            await bot.on_message(self.message)
        self.assertEqual(bot.load_my_trades(), self.trades)
        self.assertIn('!remove', self.message.reply.call_args.kwargs['embeds'][0].description)

    async def test_screenshot_wording_closes_unique_pairs_without_count_or_api(self):
        bot.save_my_trades([position('CHFJPY', 190.307), position('GBPUSD', 1.32151),
                            position('EURUSD', 1.11988)])
        self.message.content = 'CHFJPY - I have closed\nGBPUSD - I have closed'
        with patch.object(gemini, 'interpret_update') as interpret:
            await bot.on_message(self.message)
        interpret.assert_not_called()
        self.assertEqual(bot.load_my_trades(), [position('EURUSD', 1.11988)])
        self.assertIn('2 marked closed: CHFJPY, GBPUSD',
                      self.message.reply.call_args.kwargs['embeds'][0].description)
        await bot.on_message(self.message)
        self.assertEqual(bot.load_my_trades(), [position('EURUSD', 1.11988)])
        self.assertIn('No saved CHFJPY', self.message.reply.call_args.kwargs['embeds'][0].description)

    def test_pair_parser_requires_complete_owner_statements(self):
        for content in ('CHFJPY - I have closed', 'I closed CHF/JPY.x',
                        'GBPUSD: I have exited.', 'I have closed GBPUSD!'):
            self.assertEqual(bot.parse_pair_closures(content)['total_count'], 0)
        for content in ('CHFJPY CLOSED', 'CHFJPY - master has closed',
                        'CHFJPY - I have not closed', 'CHFJPY - I have closed?',
                        'CHFJPY - I have closed half', 'If I closed CHFJPY',
                        'CHFJPY - I have closed\nGBPUSD still open'):
            self.assertIsNone(bot.parse_pair_closures(content), content)

    async def test_other_authorized_account_can_update_shared_positions(self):
        self.message.author.id = 1463803215324647552
        self.message.content = 'I closed EURUSD'
        await bot.on_message(self.message)
        self.assertEqual(len(bot.load_my_trades()), 4)
        self.message.reply.assert_awaited_once()

    async def test_status_question_checks_live_api_without_changing_trades(self):
        for content in ('is it gemini api running', '<@123> is it running', '!status'):
            self.message.content = content
            with patch.object(gemini, 'check_connection') as check, \
                    patch.object(gemini, 'interpret_update') as interpret:
                await bot.on_message(self.message)
            check.assert_called_once()
            interpret.assert_not_called()
            self.assertIn('Gemini just responded successfully',
                          self.message.reply.call_args.kwargs['embeds'][0].description)
            self.assertEqual(bot.load_my_trades(), self.trades)

    async def test_status_failure_and_missing_key_are_reported_truthfully(self):
        self.message.content = '!status'
        with patch.object(gemini, 'check_connection', side_effect=gemini.GeminiError('Gemini unavailable (HTTP 503).')):
            await bot.on_message(self.message)
        self.assertIn('check failed', self.message.reply.call_args.kwargs['embeds'][0].description)
        with patch.object(gemini, 'enabled', return_value=False), \
                patch.object(gemini, 'check_connection') as check:
            await bot.on_message(self.message)
        check.assert_not_called()
        self.assertIn('key is missing', self.message.reply.call_args.kwargs['embeds'][0].description)
        self.assertEqual(bot.load_my_trades(), self.trades)

    async def test_model_status_intent_is_answered(self):
        self.message.content = 'can you hear me'
        with patch.object(gemini, 'interpret_update', return_value={'intent': 'status'}):
            await bot.on_message(self.message)
        self.assertIn('Gemini just responded', self.message.reply.call_args.kwargs['embeds'][0].description)
        self.assertEqual(bot.load_my_trades(), self.trades)

    async def test_greetings_and_questions_get_gemini_replies_for_both_accounts(self):
        for account in (bot.USER_DISCORD_ID, 1463803215324647552):
            for content, answer in (('Hi', 'Hi! How can I help?'),
                                    ('what can you do?', 'I can show your saved trades and record your updates.')):
                self.message.author.id = account
                self.message.content = content
                self.message.reply.reset_mock()
                # Even contradictory selectors in a chat response cannot mutate state.
                update = dict(closed('EURUSD'), intent='other', reply=answer)
                with patch.object(gemini, 'interpret_update', return_value=update) as interpret:
                    await bot.on_message(self.message)
                interpret.assert_called_once_with(content, self.trades)
                self.message.reply.assert_awaited_once()
                self.assertEqual(self.message.reply.call_args.kwargs['embeds'][0].description, answer)
                self.assertEqual(bot.load_my_trades(), self.trades)

    async def test_chat_reply_fallback_and_length_limit(self):
        self.message.content = 'Hi'
        for answer in (None, '', '  ', 42, 'a' * 4000):
            with patch.object(gemini, 'interpret_update', return_value={'intent': 'other', 'reply': answer}):
                await bot.on_message(self.message)
            reply = self.message.reply.call_args.kwargs['embeds'][0].description
            self.assertTrue(reply.strip())
            self.assertLessEqual(len(reply), 1500)
            self.assertEqual(bot.load_my_trades(), self.trades)

    async def test_greeting_when_gemini_disabled_is_not_silent(self):
        self.message.content = 'Hi'
        with patch.object(gemini, 'enabled', return_value=False):
            await bot.on_message(self.message)
        self.assertIn('not configured', self.message.reply.call_args.kwargs['embeds'][0].description)
        self.assertEqual(bot.load_my_trades(), self.trades)

    async def test_unauthorized_accounts_and_bots_cannot_use_chat(self):
        self.message.content = 'Hi'
        with patch.object(gemini, 'interpret_update') as interpret:
            for author in (SimpleNamespace(id=1, bot=False),
                           SimpleNamespace(id=1463803215324647552, bot=True)):
                self.message.author = author
                await bot.on_message(self.message)
        interpret.assert_not_called()
        self.message.reply.assert_not_awaited()

    def test_connection_check_rejects_unexpected_response(self):
        with patch.object(gemini, 'generate', return_value={'ok': False}):
            with self.assertRaises(gemini.GeminiError):
                gemini.check_connection()

    def png(self):
        stream = io.BytesIO()
        Image.new('RGB', (10, 10)).save(stream, format='PNG')
        return stream.getvalue()

    def test_screenshot_structured_rows_and_reject_history(self):
        with patch.object(gemini, 'read_screenshot', return_value=dict(view='positions', positions=[position()], unclear_rows=0)):
            rows, _ = bot.read_positions_image(self.png())
        self.assertEqual(rows[0]['entry'], 158.2)
        for view in ('history', 'other'):
            with patch.object(gemini, 'read_screenshot', return_value=dict(view=view, positions=[position()])):
                self.assertEqual(bot.read_positions_image(self.png())[0], [])

    def test_screenshot_rejects_invalid_entries(self):
        for invalid in (float('nan'), -1, True, '158.2'):
            with patch.object(gemini, 'read_screenshot', return_value=dict(view='positions', positions=[position(entry=invalid)])):
                self.assertIsNone(bot.read_positions_image(self.png())[0])

    def test_screenshot_api_fallback(self):
        with patch.object(gemini, 'read_screenshot', side_effect=gemini.GeminiError('Unavailable.')), \
                patch.object(bot, 'parse_mt5_screenshot', return_value=([position()], 'raw')):
            self.assertIn('OCR', bot.read_positions_image(self.png())[1])

    def test_transport_uses_secret_header_and_rejects_truncation(self):
        response = Mock(status_code=200)
        response.json.return_value = {'candidates': [{'finishReason': 'STOP',
                                    'content': {'parts': [{'text': '{"intent":"other"}'}]}}]}
        with patch.object(gemini, 'setting', side_effect=lambda n, d='': 'test-key' if n == 'GEMINI_API_KEY' else d), \
                patch.object(gemini.requests, 'post', return_value=response) as post:
            self.assertEqual(gemini.generate('test', gemini.CLOSURE_SCHEMA), {'intent': 'other'})
            self.assertNotIn('test-key', post.call_args.args[0])
            self.assertEqual(post.call_args.kwargs['headers']['x-goog-api-key'], 'test-key')
            response.json.return_value['candidates'][0]['finishReason'] = 'MAX_TOKENS'
            with self.assertRaises(gemini.GeminiError):
                gemini.generate('test', gemini.CLOSURE_SCHEMA)

    def test_six_buy_traders_rank_above_many_orders_and_sell_side(self):
        order = {'Open price': '1.1183', 'Stop loss': '1.1166', 'Take profit': '1.1274'}
        groups = {('USDJPY', 'BUY', 'OPEN'): [({'name': 'A', 'rank': 10}, order)] * 10,
                  ('EURUSD', 'BUY', 'OPEN'): [({'name': str(i), 'rank': i}, order) for i in range(6)],
                  ('EURUSD', 'SELL', 'OPEN'): [({'name': 'B', 'rank': 7}, order)]}
        data = cards.signal_report_cards(groups)
        rendered = '\n'.join(x['description'] for x in data)
        tables = [item['description'].split('```text\n')[1].split('```')[0].splitlines()
                  for item in data]
        rows = [line.split() for table in tables for line in table[2:]]
        self.assertEqual(rows[0][:2], ['EURUSD', '6'])
        self.assertEqual(sum(row[:2] == ['USDJPY', '1'] for row in rows), 10)
        self.assertEqual(sum(row[:2] == ['EURUSD', '1'] for row in rows), 1)
        self.assertIn('TP', rendered)
        self.assertEqual(rendered.count('1.1274'), 17)
        for item in data:
            self.assertEqual(item['description'].count('```text'), 1)
            self.assertNotIn('**EURUSD', item['description'])


if __name__ == '__main__':
    unittest.main()
