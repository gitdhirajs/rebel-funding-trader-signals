"""Run only message functions, with all network and trade execution mocked."""
import ast
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import discord_messages as cards

class ScannerMessageTests(unittest.TestCase):
    scanner_file = 'live_signals_scraper.py'

    def setUp(self):
        source = Path(__file__).with_name(self.scanner_file).read_text(encoding='utf-8')
        tree = ast.parse(source)
        names = {'post_cards', 'post_discord', 'group_and_send_signals', 'send_discord_close',
                 'closure_record', 'reconcile_missing_position'}
        subset = ast.Module(body=[node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names], type_ignores=[])
        self.http = Mock(return_value=SimpleNamespace(status_code=204))
        self.bridge = SimpleNamespace(is_configured=Mock(return_value=False))
        self.ns = dict(json=json, cards=cards, requests=SimpleNamespace(post=self.http, RequestException=RuntimeError),
                       DISCORD_WEBHOOK='https://example.invalid/webhook', datetime=datetime,
                       REPORT_SIGNAL_CARDS=[], SIGNALS_SENT_THIS_RUN=0, SENT_SIGNALS=set(),
                       OPEN_POSITIONS={}, SCAN_CLOSURES={}, save_sent_signals=Mock(), mt4=self.bridge,
                       rebel_stop_risk=SimpleNamespace(review_context=Mock(return_value=None)))
        exec(compile(subset, '<scanner message functions>', 'exec'), self.ns)

    def test_open_signal_is_embed_with_restricted_ping(self):
        self.ns['group_and_send_signals']([({'name': 'Master', 'rank': 1},
            {'Symbol': 'NZDUSD', 'Direction': 'BUY', 'Status': 'OPEN', 'Order number': '42', 'Open price': '.55980'})])
        self.http.assert_not_called()
        self.assertIn('NZDUSD', self.ns['REPORT_SIGNAL_CARDS'][0]['description'])
        self.ns['save_sent_signals'].assert_not_called()
        self.assertEqual(self.ns['SIGNALS_SENT_THIS_RUN'], 1)

    def test_master_closure_does_not_send_a_separate_message(self):
        self.ns['send_discord_close']('Master', {'symbol': 'NZDUSD'}, None, '42')
        self.http.assert_not_called()

    def test_missing_signal_is_retained_until_its_own_history_confirms_close(self):
        self.ns['OPEN_POSITIONS']['Trader_A_42'] = dict(symbol='CHFJPY', direction='SELL', entry='190.4140')
        self.ns['SENT_SIGNALS'].add('Trader_A_42_OPEN')
        trader = dict(name='Trader_A', rank=14)
        reconcile = self.ns['reconcile_missing_position']
        self.assertIsNone(reconcile('Trader_A_42', [{'Order number': '43'}], trader))
        self.assertEqual(self.ns['OPEN_POSITIONS']['Trader_A_42']['status'], 'UNCONFIRMED')
        self.assertEqual(self.ns['SCAN_CLOSURES'], {})
        history = {'Order number': '42', 'Close price': '190.1', 'Status': 'WIN'}
        self.assertEqual(reconcile('Trader_A_42', [history], trader), history)
        recorded = self.ns['SCAN_CLOSURES']['Trader_A_42']
        self.assertEqual(recorded['symbol'], 'CHFJPY')
        self.assertEqual(recorded['entry'], '190.4140')
        self.assertEqual(recorded['rank'], 14)
        self.assertTrue(recorded['reported_signal'])

    def test_multiple_symbols_are_queued_as_one_report(self):
        self.ns['group_and_send_signals']([
            ({'name': 'A', 'rank': 43, 'win_rate': '80%', 'gain': '120%'},
             {'Symbol': 'GBPUSD', 'Direction': 'BUY', 'Status': 'OPEN', 'Order number': '1'}),
            ({'name': 'B', 'rank': 45, 'win_rate': '60%', 'gain': '110%'},
             {'Symbol': 'DJ30', 'Direction': 'SELL', 'Status': 'OPEN', 'Order number': '2'})])
        self.http.assert_not_called()
        text = str(self.ns['REPORT_SIGNAL_CARDS'])
        for value in ('GBPUSD', 'DJ30', '120%', '110%', '80%', '60%'):
            self.assertIn(value, text)
        self.assertEqual(len(self.ns['REPORT_SIGNAL_CARDS']), 1)

    def test_earlier_scan_orders_are_excluded_from_report_and_voting(self):
        self.ns['SENT_SIGNALS'].add('A_1_OPEN')
        self.ns['group_and_send_signals']([
            ({'name': 'A', 'rank': 43}, {'Symbol': 'EURUSD', 'Direction': 'BUY', 'Status': 'OPEN', 'Order number': '1'}),
            ({'name': 'B', 'rank': 45}, {'Symbol': 'EURUSD', 'Direction': 'SELL', 'Status': 'OPEN', 'Order number': '2'})])
        report = self.ns['REPORT_SIGNAL_CARDS']
        self.assertEqual(len(report), 1)
        self.assertNotIn('#43', str(report))
        self.assertIn('EURUSD 1 #45', report[0]['description'])
        self.assertEqual(report[0]['description'].count('```text'), 1)
        self.assertNotIn('BUY', report[0]['description'])
        self.assertIn('SELL', report[0]['description'])
        self.assertIn('B_2_OPEN', self.ns['SENT_SIGNALS'])
        self.assertEqual(self.ns['SIGNALS_SENT_THIS_RUN'], 1)
        self.assertNotIn('Order 1 |', report[0]['description'])
        self.assertIn('Order 2 | NEWLY DETECTED', report[0]['description'])
        self.ns['REPORT_SIGNAL_CARDS'].clear()
        self.ns['group_and_send_signals']([
            ({'name': 'B', 'rank': 45}, {'Symbol': 'EURUSD', 'Direction': 'SELL', 'Status': 'OPEN', 'Order number': '2'})])
        self.assertEqual(self.ns['REPORT_SIGNAL_CARDS'], [])

    def test_same_scan_different_prices_count_distinct_new_traders_only(self):
        self.ns['SENT_SIGNALS'].add('Old_1_OPEN')
        rows = [({'name': name, 'rank': rank},
                 {'Symbol': 'XAUUSD', 'Direction': 'BUY', 'Status': 'OPEN',
                  'Order number': order, 'Open price': price})
                for name, rank, order, price in [('Old', 2, '1', '3912.07'),
                                                ('New A', 6, '2', '4112.00'),
                                                ('New A', 6, '3', '4113.50'),
                                                ('New B', 9, '4', '4115.20')]]
        self.ns['group_and_send_signals'](rows)
        description = '\n'.join(c['description'] for c in self.ns['REPORT_SIGNAL_CARDS'])
        self.assertNotIn('3912.07', description)
        self.assertNotIn('Order 1 |', description)
        for price in ('4112.00', '4113.50', '4115.20'):
            self.assertIn(price, description)
        self.assertEqual(description.count('XAUUSD 2 #'), 3)
        self.ns['REPORT_SIGNAL_CARDS'].clear()
        # The same still-open positions are not new on the following scan.
        self.ns['group_and_send_signals'](rows)
        self.assertEqual(self.ns['REPORT_SIGNAL_CARDS'], [])
        rows.append(({'name': 'Later', 'rank': 10},
                     {'Symbol': 'XAUUSD', 'Direction': 'BUY', 'Status': 'OPEN',
                      'Order number': '5', 'Open price': '4120.00'}))
        self.ns['group_and_send_signals'](rows)
        later = str(self.ns['REPORT_SIGNAL_CARDS'])
        self.assertIn('XAUUSD 1 #10', later)
        self.assertIn('4120.00', later)
        for price in ('3912.07', '4112.00', '4113.50', '4115.20'):
            self.assertNotIn(price, later)

    def test_old_opposing_majority_cannot_block_new_same_scan_buys(self):
        rows = []
        for i in range(5):
            self.ns['SENT_SIGNALS'].add(f'Old{i}_{i}_OPEN')
            rows.append(({'name': f'Old{i}', 'rank': i + 1},
                         {'Symbol': 'XAUUSD', 'Direction': 'SELL', 'Status': 'OPEN', 'Order number': str(i)}))
        rows += [({'name': 'New', 'rank': 9},
                  {'Symbol': 'XAUUSD', 'Direction': 'BUY', 'Status': 'OPEN', 'Order number': '99'})]
        self.bridge.is_configured.return_value = True
        self.bridge.execute_open = Mock(return_value=(False, 'mock execution'))
        self.ns['group_and_send_signals'](rows)
        self.bridge.execute_open.assert_called_once_with('XAUUSD', 'BUY')
        self.assertNotIn('SELL', str(self.ns['REPORT_SIGNAL_CARDS']))

    def test_pending_activation_is_a_new_event_once(self):
        self.ns['SENT_SIGNALS'].add('A_1_PENDING')
        rows = [({'name': 'A', 'rank': 1},
                 {'Symbol': 'XAUUSD', 'Direction': 'BUY', 'Status': 'OPEN', 'Order number': '1'})]
        self.ns['group_and_send_signals'](rows)
        self.assertIn('Order 1 | STATUS CHANGED', str(self.ns['REPORT_SIGNAL_CARDS']))
        self.ns['REPORT_SIGNAL_CARDS'].clear()
        self.ns['group_and_send_signals'](rows)
        self.assertEqual(self.ns['REPORT_SIGNAL_CARDS'], [])

    def test_new_tied_sides_are_not_repeated_on_later_scans(self):
        rows = [({'name': name, 'rank': rank},
                 {'Symbol': 'XAUUSD', 'Direction': side, 'Status': 'OPEN', 'Order number': str(rank)})
                for name, rank, side in [('A', 1, 'BUY'), ('B', 2, 'SELL')]]
        self.ns['group_and_send_signals'](rows)
        self.assertEqual(self.ns['SIGNALS_SENT_THIS_RUN'], 0)
        self.assertTrue(self.ns['REPORT_SIGNAL_CARDS'])
        self.ns['REPORT_SIGNAL_CARDS'].clear()
        self.ns['group_and_send_signals'](rows)
        self.assertEqual(self.ns['REPORT_SIGNAL_CARDS'], [])

    def test_multiple_cards_are_one_mentioned_message(self):
        self.ns['post_cards']([cards.card('USDJPY SELL', 'Order 1'), cards.card('USDJPY SELL', 'Order 2')], notify=True)
        self.http.assert_called_once()
        sent = self.http.call_args.kwargs['json']
        self.assertEqual(len(sent['embeds']), 2)
        self.assertEqual(sent['content'], '<@1363959528194052118>')

    def test_large_report_keeps_all_details_in_same_message(self):
        embeds = [cards.card('USDJPY SELL', 'x' * 1000 + str(i)) for i in range(12)]
        self.ns['post_cards'](embeds, notify=True)
        self.http.assert_called_once()
        kwargs = self.http.call_args.kwargs
        self.assertIn('files', kwargs)
        self.assertIn(b'11', kwargs['files']['file'][1])

class Top10ScannerMessageTests(ScannerMessageTests):
    scanner_file = 'live_signals_scraper_top10.py'


if __name__ == '__main__':
    unittest.main(verbosity=2)
