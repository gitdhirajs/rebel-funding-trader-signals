import asyncio
import unittest
import importlib
import os
import copy
from unittest.mock import AsyncMock, patch
import discord_messages as cards
bot = importlib.import_module(os.environ.get('TRACKER_MODULE', 'trade_tracker_bot'))

def trade(index=0):
    return {'symbol': 'NZDUSD', 'direction': 'BUY', 'entry': .5598,
            'matched_key': f'master_{index}', 'matched_master': 'Example Master', 'matched_rank': 2}

def validate(test, card):
    test.assertLessEqual(len(card['title']), 256)
    test.assertLessEqual(len(card['description']), 4096)
    test.assertLessEqual(len(card.get('fields', [])), 25)
    for field in card.get('fields', []):
        test.assertLessEqual(len(field['name']), 256)
        test.assertLessEqual(len(field['value']), 1024)
    test.assertLessEqual(len(bot.discord.Embed.from_dict(card)), 6000)

class CardTests(unittest.IsolatedAsyncioTestCase):
    def test_delivered_table_preserves_stop_risk_and_paginated_orders(self):
        review = 'Own SL reference 3891.25 (GC=F); GOAT fill + 15.24880 if swing matches. SKIP | 0.01 lot ~$15.25 before costs / $12.49 budget.'
        rows = [({'name': 'Trader A', 'rank': 8, 'win_rate': '31.8%', 'gain': '48.25%'},
                 {'Order number': str(i), 'Open price': '3873.1400', 'Stop loss': '3889.6400',
                  'Take profit': '0', 'Opened at': '2026-11-16T04:02:59'}) for i in range(30)]
        with patch('rebel_stop_risk.stop_review', return_value=review):
            raw = cards.signal_report_cards({('XAUUSD', 'SELL', 'OPEN'): rows},
                                            seen_signal_ids=set(), risk_snapshot={})
        original = copy.deepcopy(raw)
        batches = cards.embed_batches(raw)
        rendered = [item for batch in batches for item in batch]
        self.assertEqual(raw, original)
        self.assertEqual(cards.embed_batches(rendered), batches)
        self.assertGreater(len(rendered), 1)
        text = '\n'.join(item['description'] for item in rendered)
        self.assertEqual(' '.join(text.split()).count(review), len(rows))
        for i in range(len(rows)):
            self.assertEqual(text.count(f'Order {i} | NEWLY DETECTED'), 1)
        for item in rendered:
            validate(self, item)
            self.assertEqual(item['description'].count('```text'), 1)
            self.assertIn('SYMBOL', item['description'])
            self.assertTrue(item['description'].startswith('```text\n'))
            self.assertNotIn('last 8 completed 15m candles', item['description'])
            self.assertLessEqual(max(map(len, item['description'].splitlines())), 54)
            self.assertIn('#8 Trader A', str(item['fields']))
        for batch in batches:
            self.assertLessEqual(sum(len(bot.discord.Embed.from_dict(item)) for item in batch), 6000)

    def test_compact_table_preserves_pending_type_and_price_precision(self):
        raw = cards.signal_report_cards({('EURUSD', 'BUY LIMIT', 'PENDING'): [
            ({'name': 'A', 'rank': 1}, {'Order number': '42', 'Open price': '1.0012300',
                                     'Stop loss': '0.9990100', 'Take profit': '1.0200000'})]})
        rendered = cards.embed_batches(raw)[0][0]['description']
        for value in ('BUY', 'PENDING', 'Type BUY LIMIT', 'Entry 1.00123', 'SL 0.99901',
                      'TP 1.02', 'Order 42', 'Placed: Not reported'):
            self.assertIn(value, rendered)

    def test_old_entries_and_new_detections_are_distinguished(self):
        trader = {'name': 'Alexander E.', 'rank': 2, 'win_rate': '100%'}
        rows = [(trader, {'Order number': str(i), 'Open price': '3912.0700',
                         'Opened at': '2026-11-03T07:29:43.263'}) for i in (1, 2, 3)]
        result = cards.signal_report_cards({('XAUUSD', 'BUY', 'OPEN'): rows},
            seen_signal_ids={'Alexander E._1_OPEN', 'Alexander E._3_PENDING'})
        description = result[0]['description']
        for text in ('Order 1 | EXISTING', 'Order 2 | NEWLY DETECTED',
                     'Order 3 | STATUS CHANGED', '2026-11-03 07:29:43 (source TZ unknown)',
                     'not the current market price', 'may be an older order'):
            self.assertIn(text, description)
        # Delivered signals are shown in a single unified table matching Image 2
        rendered = [item for batch in cards.embed_batches(result) for item in batch]
        self.assertEqual(len(rendered), 1)
        self.assertIn('SYMBOL', rendered[0]['description'])
        self.assertIn('100%', rendered[0]['description'])
        self.assertIn('Order 1 | EXISTING', rendered[0]['description'])
        self.assertIn('Order 2 | NEWLY DETECTED', rendered[0]['description'])
        self.assertIn('Order 3 | STATUS CHANGED', rendered[0]['description'])
        for item in rendered:
            validate(self, item)
        for item in result:
            validate(self, item)

    def test_timestamp_fallback_and_explicit_offset(self):
        self.assertEqual(cards.order_time(None), 'Not reported')
        self.assertIn('source time', cards.order_time('bad date'))
        self.assertEqual(cards.order_time('2026-11-03T07:29:43Z'), '2026-11-03 12:59:43 IST')
        result = cards.signal_report_cards({('XAUUSD', 'BUY LIMIT', 'PENDING'): [
            ({'name': 'A', 'rank': 1}, {'Order number': '1', 'Open price': '3912'})]})
        self.assertIn('Placed: Not reported', result[0]['description'])
        self.assertIn('DETECTION UNKNOWN', result[0]['description'])

    def test_group_by_distinct_traders_with_all_details_together(self):
        a = {'name': 'Trader A', 'rank': 43, 'win_rate': '80%', 'gain': '24.5%'}
        b = {'name': 'Trader B', 'rank': 45, 'win_rate': '72%', 'gain': '21.3%'}
        order = {'Open price': '1.12270', 'Stop loss': '1.12100', 'Take profit': '1.13020'}
        result = cards.signal_report_cards({
            ('USDJPY', 'SELL', 'OPEN'): [(a, order)] * 4,
            ('EUR/USD', 'BUY', 'OPEN'): [(a, order)] * 2,
            ('EURUSD', 'SELL', 'OPEN'): [(b, order)],
        })
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['title'], 'Trader signals')
        self.assertLess(result[0]['description'].index('EURUSD'), result[0]['description'].index('USDJPY'))
        table = str(result[0])
        for value in ('Trader A', 'Trader B', '80%', '72%', '24.5%', '21.3%', '1.12270', '1.12100', '1.13020'):
            self.assertIn(value, table)
        self.assertEqual(table.count('#43 Trader A'), 1)
        self.assertEqual(result[0]['description'].count('```text'), 1)
        self.assertIn('SYMBOL', result[0]['description'])
        self.assertNotIn('**EURUSD', result[0]['description'])
        self.assertEqual(table.count('1.12270'), 7)
        for item in result:
            validate(self, item)
        self.assertEqual(len(cards.position_cards([trade()], {})), 1)

    def test_large_group_repeats_headers_without_losing_orders(self):
        data = cards.signal_report_cards({('EURUSD', 'BUY', 'OPEN'): [
            ({'name': 'Trader A', 'rank': 1}, {'Open price': f'1.{i:05}'}) for i in range(100)]})
        for item in data:
            validate(self, item)
            self.assertEqual(item['description'].count('```text'), 1)
            self.assertIn('SYMBOL', item['description'])
        self.assertEqual(sum(item['description'].count('1.') for item in data), 100)

    def test_master_closure_requires_confirmation(self):
        unknown = cards.master_close_card('Master', {'symbol': 'NZDUSD', 'direction': 'BUY'}, None, '1')
        self.assertIn('UNCONFIRMED', unknown['title'])
        self.assertNotIn('POSITION CLOSED', unknown['title'])
        known = cards.master_close_card('Master', {}, {'Status': 'WIN', 'P/L': '10'}, '1')
        self.assertEqual(known['title'], 'MASTER POSITION CLOSED')

    def test_signals_keep_each_order_and_label_pending(self):
        rows = [({'name': 'Trader', 'rank': 1}, {'Order number': i, 'Open price': p}) for i, p in [(1, .55), (2, .56)]]
        result = cards.signal_report_cards({('NZDUSD', 'BUY LIMIT', 'PENDING'): rows})
        self.assertEqual(len(result), 1)
        self.assertIn('NZDUSD', result[0]['description'])
        self.assertIn('PENDING', result[0]['description'])
        self.assertIn('0.55', result[0]['description'])
        self.assertIn('0.56', result[0]['description'])

    async def test_many_positions_obey_discord_limits(self):
        positions = [trade(i) for i in range(200)]
        data = cards.position_cards(positions, {})
        send = AsyncMock()
        await bot.send_cards(send, data)
        self.assertGreater(send.await_count, 1)
        for item in data:
            validate(self, item)
        for call in send.call_args_list:
            embeds = call.kwargs['embeds']
            self.assertLessEqual(len(embeds), 10)
            self.assertLessEqual(sum(len(embed) for embed in embeds), 6000)

    def test_table_is_snapshot_and_never_claims_user_closed(self):
        t = trade()
        t['closure_alerted'] = True
        result = cards.position_cards([t], {})[0]
        self.assertIn('0.55980', result['description'])
        self.assertIn('not live', result['description'])
        self.assertIn('UNCONFIRMED', result['description'])
        alert = cards.tracker_closure_card(t)
        self.assertIn('has not been closed', alert['description'])

    def test_simulation_is_explicit(self):
        result = cards.activity_cards('[PAPER] NZDUSD closed P/L +1')[0]
        self.assertEqual(result['title'], 'SIMULATED ACCOUNT UPDATE')
        self.assertIn('Not your MT5 balance', result['footer']['text'])
        status = cards.scan_status_card({'tiers': {'5K': {'balance': 5000, 'total_pl': 0}}, 'trade_log': [{'pl': 10}, {'pl': -5}]})
        self.assertIn('50.0%', status['fields'][-1]['value'])
        validate(self, status)

    def test_no_unintended_mentions(self):
        result = cards.payload([cards.master_close_card('@everyone', {}, None, '1')])
        self.assertEqual(result['allowed_mentions'], {'parse': []})

    def test_missing_levels_are_distinct_from_zero_levels(self):
        self.assertEqual(cards.report_price('0.0000', protective=True), 'Not set')
        self.assertEqual(cards.report_price(None, protective=True), 'Not reported')
        self.assertEqual(cards.report_price('158.525', protective=True), '158.525')

if __name__ == '__main__':
    unittest.main(verbosity=2)
