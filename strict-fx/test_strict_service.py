"""Boundary checks for the published read-only FX service."""
import json
import unittest
from unittest.mock import patch
import mt4_bridge
import rebel_affordable as fx
import rebel_snapshot
import rebel_fx_reference as ref


class Strict(unittest.TestCase):
    def test_universe_and_no_execution(self):
        self.assertEqual(len(fx.FX), 28)
        self.assertEqual(set(json.loads(ref.SPECS.read_bytes())['instruments']), set(fx.FX))
        for symbol in ('BTCUSD','XAUUSD','USOIL','US500'):
            self.assertEqual(fx.estimate(dict(symbol=symbol), {}, 0), ('outside FX', None))
        self.assertFalse(mt4_bridge.is_configured())
        with self.assertRaises(RuntimeError):
            mt4_bridge.execute_open('EURUSD', 'BUY')

    def test_wrong_feed_is_refused(self):
        data = dict(started=100,finished=110,selected=[],results=[])
        with patch.object(rebel_snapshot, 'enabled', return_value=True), \
             patch.object(rebel_snapshot, 'read', return_value=data):
            with self.assertRaisesRegex(ValueError, 'automatic screening'):
                rebel_snapshot.next_board({})
