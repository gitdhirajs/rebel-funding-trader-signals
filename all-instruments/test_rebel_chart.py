from datetime import datetime, timedelta, timezone
import unittest

import bernd_chart
import rebel_chart as chart


class MarketChartTests(unittest.TestCase):
    def test_complete_fresh_bars_only(self):
        q = dict(open=[100]*40, high=[103]*40, low=[98]*40, close=[101]*40)
        q['high'][5] = None
        result = dict(timestamp=[i*900 for i in range(40)], indicators={'quote':[q]})
        bars = chart.completed_bars(result, 39*900 + 450)
        self.assertEqual(len(bars), 38)
        self.assertEqual(bars[-1][0], 38*900)
        self.assertFalse(chart.completed_bars(result, 43*900))

    def test_repeated_turns_and_close_invalidation(self):
        bars = [[i*900, 100, 101, 99, 100] for i in range(40)]
        for i in [6, 20]:
            bars[i][3] = 96
            bars[i+5][2] = 105
        support, resistance = chart.levels(bars)
        self.assertEqual(support['touches'], 2)
        self.assertEqual(resistance['touches'], 2)
        self.assertLess(support['low'], 96)
        self.assertGreater(resistance['high'], 105)
        bars[-1][2] = 107
        self.assertIsNotNone(chart.levels(bars)[1])  # wick only
        bars[-1][4] = 106
        self.assertIsNone(chart.levels(bars)[1])
        bars[-1][3] = bars[-1][4] = 94
        self.assertIsNone(chart.levels(bars)[0])
        image = chart.render_chart(dict(bars=bars, ticker='GC=F', symbol='XAUUSD', proxy=True))
        self.assertTrue(image.startswith(b'\x89PNG'))

    def test_one_chart_selected_by_trader_not_order_count(self):
        masters = {f'A_{i}': dict(symbol='XAU/USD',status='OPEN') for i in range(50)}
        masters.update(B_1=dict(symbol='XAGUSD',status='OPEN'), C_2=dict(symbol='XAGUSD',status='OPEN'))
        traders = {name: dict(rank=i) for i, name in enumerate('ABC', 1)}
        report = dict(traders=traders, checked_traders=list(traders), masters=masters)
        self.assertEqual(chart.focus_symbol(report, masters), 'XAGUSD')
        self.assertEqual(chart.focus_symbol(report, ['A_1']), 'XAUUSD')
        self.assertIsNone(chart.focus_symbol(report, []))

    def test_bernd_only_for_matching_recent_snapshot_without_account_details(self):
        now = datetime.now(timezone.utc)
        signal = dict(symbol='GBPAUD=X', ltf='1d', risk_amount=10, lot_size=1,
                      qualifier_scores={'composite':8.65}, zone={'type':'supply'})
        scan = dict(scan_time=now.isoformat(), signals=[signal], ohlcv_cache={'GBPAUD=X':{'1d':[{}]}})
        self.assertIsNone(bernd_chart.matching_setup(scan, 'GC=F', now))
        self.assertIsNone(bernd_chart.matching_setup(scan, 'GBPAUD=X', now+timedelta(hours=7)))
        selected = bernd_chart.matching_setup(scan, 'GBPAUD=X', now)['signal']
        self.assertNotIn('risk_amount', selected)
        self.assertNotIn('lot_size', selected)
        self.assertEqual(selected['qualifier_scores'], signal['qualifier_scores'])
