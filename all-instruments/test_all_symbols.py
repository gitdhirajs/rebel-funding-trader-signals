"""Exercise the historical all-symbol scanner with a synthetic current-format feed."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import live_signals_scraper_top10 as scanner
import mt4_bridge
import report_store


class Symbols(unittest.TestCase):
    def test_scan_all_symbols_without_trading(self):
        names = ['EUR/USD', 'XAUUSD', 'BTCUSD', 'USOIL', 'SPX500']
        rows = [{'Order number':str(i), 'Symbol':symbol, 'Direction':'BUY',
                 'Status':'OPEN', 'Open price':'1.1000', 'Stop loss':'1.0900',
                 'Take profit':'1.1200', 'Opened at':'2026-12-17T06:00:00Z'}
                for i, symbol in enumerate(names)]
        master = dict(name='Sample', rank=1, profit=200, gain='0.25%', id='1', upl=0)
        snapshot = dict(source_updated_at='06:01 17.12.2026', errors=[], selected=[master],
                        results=[dict(trader=master, current=rows, closed=[])])
        with TemporaryDirectory() as tmp, patch.object(scanner, '__file__', str(Path(tmp)/'scanner.py')), \
             patch.object(scanner.rebel_feed, 'fetch_top10', return_value=snapshot) as feed, \
             patch.object(scanner, 'POSITIONS_FILE', str(Path(tmp)/'positions.json')), \
             patch.object(scanner, 'STATE_FILE', str(Path(tmp)/'sent.json')), \
             patch.object(scanner.paper, 'poll_open_positions'), \
             patch.object(scanner.paper, 'week_summary_if_due', return_value=None), \
             patch.object(report_store, 'QUEUE', Path(tmp)/'queue'), \
             patch.object(scanner.requests, 'post', side_effect=AssertionError('no network')):
            scanner.run_scraper()
            feed.assert_called_once_with(limit=10)
            report = json.loads(report_store.pending()[0].read_bytes())
            self.assertEqual({p['symbol'] for p in report['masters'].values()}, set(names))
            self.assertTrue(report['signals'])
            self.assertFalse(mt4_bridge.is_configured())
            with self.assertRaises(RuntimeError):
                mt4_bridge.execute_open('EURUSD', 'BUY')
