import ast
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch
import rebel_feed as feed


class FeedTests(unittest.TestCase):
    def test_transient_connection_failure_retries_read_only_request(self):
        with patch.object(feed.requests, 'Session') as session:
            post = session.return_value.__enter__.return_value.post
            empty = Mock(is_redirect=False)
            empty.json.return_value=[]
            post.side_effect=[feed.requests.exceptions.SSLError(),empty,empty]
            trader = dict(id='42', viewGrant='fixture-42')
            self.assertEqual(feed.fetch_trader(trader)['closed'], [])
            for call in post.call_args_list:
                self.assertEqual(call.kwargs['headers']['X-View-Grant'], 'fixture-42')
                self.assertFalse(call.kwargs['allow_redirects'])
            self.assertEqual(post.call_count,3)
            post.side_effect=[feed.requests.Timeout(),feed.requests.Timeout()]
            with self.assertRaises(feed.requests.Timeout):
                feed.fetch_trader(trader)

    def test_missing_permission_stops_before_read(self):
        with patch.object(feed.requests.Session, 'post') as post:
            with self.assertRaises(ValueError):
                feed.fetch_trader(dict(id='42'))
            post.assert_not_called()

    def board(self):
        return dict(competition={'id': '1439', 'tradeGroupName': 'Competition-11/26'},
                    lastUpdate='13:10 26.11.2026', leaderboard=[dict(
                        id='1', name='Trader', profit=100, upl=-5, group='Competition-11/26')])

    def test_current_json_endpoint_preserves_ranking_contract(self):
        board = self.board()
        with patch.object(feed.requests, 'get') as get:
            get.return_value.json.return_value = board
            result = feed.fetch_leaderboard()
        self.assertEqual(get.call_args.args[0], feed.BASE_URL + '/api/koncept-leaderboard')
        get.return_value.raise_for_status.assert_called_once()
        self.assertEqual(result['competId'], '1439')
        self.assertEqual(result['lastUpdate'], board['lastUpdate'])
        self.assertEqual(result['leaderboard'], board['leaderboard'])
        self.assertNotIn('competId', board)

    def test_invalid_json_leaderboard_never_fetches_trades(self):
        invalid = [[], {'error': 'unavailable'}]
        for field, value in [('leaderboard', []), ('leaderboard', {}),
                             ('competition', None), ('lastUpdate', None),
                             ('lastUpdate', 'not a date')]:
            board = self.board()
            board[field] = value
            invalid.append(board)
        board = self.board()
        board['competition']['id'] = 'unknown'
        invalid.append(board)
        board = self.board()
        board['leaderboard'][0]['group'] = 'Competition-10/26'
        invalid.append(board)
        for board in invalid:
            with self.subTest(board=board), patch.object(feed.requests, 'get') as get, \
                    patch.object(feed, 'fetch_trader') as trader:
                get.return_value.json.return_value = board
                with self.assertRaises(ValueError):
                    feed.fetch_top10()
                trader.assert_not_called()

    def test_endpoint_http_failure_does_not_read_response_as_data(self):
        with patch.object(feed.requests, 'get') as get:
            get.return_value.raise_for_status.side_effect = feed.requests.HTTPError('503')
            with self.assertRaises(feed.requests.HTTPError):
                feed.fetch_leaderboard()
            get.return_value.json.assert_not_called()

    def test_preserves_opening_time_without_inventing_timezone(self):
        row = dict(orderId=141735033, symbol='XAU/USD', type='BUY',
                   openPrice='3912.0700', date='2026-11-03T07:29:43.263')
        self.assertEqual(feed.convert_trade(row)['Opened at'], row['date'])
        self.assertIsNone(feed.convert_trade(row, closed=True)['Opened at'])
        del row['date']
        self.assertIsNone(feed.convert_trade(row)['Opened at'])

    def test_confirmed_close_uses_close_time(self):
        row = dict(orderId=1, symbol='XAU/USD', type='BUY', openPrice='3700',
                   date='2026-12-15T16:30:00', closeTime='2026-12-15T16:55:23.456')
        self.assertEqual(feed.convert_trade(row, closed=True)['Closed at'], row['closeTime'])
        del row['closeTime']
        self.assertIsNone(feed.convert_trade(row, closed=True)['Closed at'])

    def test_streamed_leaderboard_and_unicode(self):
        data = {'leaderboard': [{'name': 'Pavol Š.', 'id': '1'}]}
        payload = '13:["$",null,{"traders":' + json.dumps(data) + '}]'
        html = ''.join('<script>self.__next_f.push(' + json.dumps([1, p]) + ')</script>'
                       for p in (payload[:23], payload[23:]))
        self.assertEqual(feed.parse_leaderboard(html), data)
        with self.assertRaises(ValueError):
            feed.parse_leaderboard('<html>Service unavailable</html>')

    def test_rank_includes_floating_profit_and_caps_at_ten(self):
        rows = [dict(id=str(i), name=f'T{i}', profit=i, upl=0) for i in range(50)]
        rows[0]['upl'] = 100
        selected = feed.select_top_traders({'leaderboard': rows})
        self.assertEqual([t['id'] for t in selected], ['0'] + [str(i) for i in range(49, 40, -1)])
        self.assertEqual([t['rank'] for t in selected], list(range(1, 11)))

    def test_all_symbols_and_pending_order_mapping(self):
        for symbol in ('XAU/USD', 'XAG/USD', 'BTCUSDT', 'AAPL.OQ', 'EUR/USD', 'NEW.SYMBOL'):
            row = dict(orderId=123, symbol=symbol, type='BUY LIMIT', openPrice='1.23450',
                       stopLoss='1.2', takeProfit='1.3', clearProfit=0)
            converted = feed.convert_trade(row)
            self.assertEqual(converted['Symbol'], symbol)
            self.assertEqual(converted['Status'], 'PENDING')
            self.assertEqual(converted['Order number'], '123')
            self.assertEqual(converted['Open price'], '1.23450')
            row['type'] = 'SELL'
            self.assertEqual(feed.convert_trade(row)['Status'], 'OPEN')
            row['status'] = 'LOSS'
            self.assertEqual(feed.convert_trade(row, True)['Status'], 'LOSS')
        with self.assertRaises(ValueError):
            feed.convert_trade({'orderId': 123})

    def test_fetches_only_selected_ten_and_retains_failure(self):
        rows = [dict(id=str(i), name=f'T{i}', profit=i, upl=0) for i in range(30)]
        def result(trader):
            if trader['id'] == '29':
                raise TimeoutError()
            return dict(trader=trader, current=[], closed=[])
        with patch.object(feed, 'fetch_leaderboard', return_value={'leaderboard': rows}), \
             patch.object(feed, 'fetch_trader', side_effect=result) as fetch:
            snapshot = feed.fetch_top10()
        self.assertEqual({c.args[0]['id'] for c in fetch.call_args_list}, {str(i) for i in range(20, 30)})
        self.assertEqual(len(snapshot['results']), 9)
        self.assertEqual(snapshot['errors'][0]['name'], 'T29')


class ScannerTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).with_name('live_signals_scraper_top10.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        definitions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in
                       ('run_scraper', 'has_symbol', 'closure_record', 'reconcile_missing_position')]
        self.positions = {'A_1': dict(symbol='XAU/USD', direction='BUY', entry='100'),
                          'A_2': dict(symbol='BTCUSDT', direction='SELL', entry='100'),
                          'Outside_3': dict(symbol='EUR/USD', status='OPEN'),
                          'Failed_4': dict(symbol='XAG/USD', status='OPEN')}
        self.feed = Mock()
        self.report_store = Mock()
        self.paper = Mock()
        self.paper.week_summary_if_due.return_value = None
        self.ns = dict(datetime=datetime, timezone=timezone, time=time, json=json, Path=Path,
                       __file__=str(Path(__file__).with_name('missing_fixture.py')),
                       rebel_feed=self.feed, paper=self.paper,
                       mt4=SimpleNamespace(is_configured=lambda: False, normalize_symbol=lambda x: x),
                       report_store=self.report_store, load_sent_signals=lambda: {'A_2_OPEN'},
                       load_open_positions=lambda: copy.deepcopy(self.positions),
                       save_open_positions=Mock(), save_sent_signals=Mock(),
                       group_and_send_signals=Mock(), send_discord_close=Mock(), post_discord=Mock(),
                       REPORT_SIGNAL_CARDS=[], SCAN_CLOSURES={}, SCAN_TRADERS={}, CHECKED_TRADERS=set(),
                       PAPER_LEDGER={}, MT4_ANCHORS={})
        exec(compile(ast.Module(body=definitions, type_ignores=[]), '<scanner>', 'exec'), self.ns)
        self.snapshot = dict(selected=[{'name': 'A'}, {'name': 'Failed'}], errors=[dict(name='Failed', rank=2, error='TimeoutError')],
                             source_updated_at='10:00 15.10.2026', results=[dict(
            trader=dict(name='A', rank=1, gain='50%', profit=100),
            current=[{'Order number': '5', 'Symbol': 'NEW.SYMBOL', 'Direction': 'BUY LIMIT',
                      'Status': 'PENDING', 'Open price': '1.1000',
                      'Opened at': '2026-11-03T07:29:43.263'}],
            closed=[{'Order number': '2', 'Symbol': 'BTCUSDT', 'Direction': 'SELL',
                     'P/L': 0, 'Close price': '100', 'Status': 'LOSS'}])])
        self.feed.fetch_top10.return_value = self.snapshot
        self.paper.record_close.return_value = None

    def test_missing_and_failed_positions_are_not_falsely_closed(self):
        self.ns['run_scraper']()
        self.feed.fetch_top10.assert_called_once_with(limit=150)
        report = self.report_store.enqueue.call_args.args[0]
        self.assertEqual(report['masters']['A_1']['status'], 'UNCONFIRMED')
        self.assertEqual(report['masters']['Outside_3']['status'], 'STALE')
        self.assertEqual(report['masters']['Failed_4']['status'], 'STALE')
        self.assertNotIn('A_2', report['masters'])
        self.assertEqual(set(report['closed']), {'A_2'})
        self.assertEqual(report['masters']['A_5']['status'], 'PENDING')
        self.assertEqual(report['masters']['A_5']['opened_at'], '2026-11-03T07:29:43.263')
        self.assertTrue(report['notify_owner'])
        self.assertIn('pf_view', report)
        self.assertEqual(report['traders']['A']['win_rate'], 'N/A')
        self.ns['group_and_send_signals'].assert_not_called()
        self.assertEqual(report['fx_keys'],[])

    def test_failed_scan_does_not_enqueue_success(self):
        self.snapshot['results'] = []
        with self.assertRaises(RuntimeError):
            self.ns['run_scraper']()
        self.report_store.enqueue.assert_not_called()
        self.ns['save_sent_signals'].assert_not_called()

    def test_report_is_queued_before_slow_price_bookkeeping(self):
        self.paper.poll_open_positions.side_effect = lambda _: self.report_store.enqueue.assert_called_once()
        self.ns['run_scraper']()


if __name__ == '__main__':
    unittest.main()
