from datetime import datetime,timezone,timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import report_store
import report_timing as timing


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,15,18,0,tzinfo=timezone.utc)
        self.data=dict(id='scan',completed_at=(self.now-timedelta(seconds=7)).isoformat(),
                       scan_seconds=28,source_first_seen=self.now.timestamp()-300,
                       masters={'fresh':dict(opened_at='2026-12-15T17:52:00Z'),
                                'old':dict(opened_at='2026-12-15T12:00:00Z'),
                                'unknown':dict(opened_at=None)})

    def test_old_only_quiet(self):
        msg,ping=timing.dispatch(self.data,['old','unknown'],self.now)
        self.assertFalse(ping)
        self.assertIn('0/2',msg)
        self.assertIn('took 28s',msg)
        self.assertIn('queued 7s',msg)
        self.assertTrue(timing.dispatch(self.data,['fresh','old'],self.now)[1])
        self.assertTrue(timing.dispatch(self.data,[],self.now,closures=True)[1])

    def test_queue_delay_on_retry_keeps_personal_closure(self):
        later=self.now+timedelta(hours=6)
        text,notify=timing.dispatch(self.data,['fresh'],later)
        self.assertIn('DELAYED',text)
        self.assertIn('unchanged',text)
        self.assertFalse(notify)
        self.assertTrue(timing.dispatch(self.data,[],later,own=True,closures=True)[1])

    def test_health_command(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            report_store.atomic_json(root/'top10_scan_status.json',dict(self.data,
                checked_traders=['A'],selected_count=2,source_updated_at='17:55 15.12.2026'))
            self.assertIn('1/2 checked',timing.status(self.now,root))
            self.assertIn('1/2 checked',timing.status(self.now,root,as_table=True))
            self.assertIn('SCAN OVERDUE',timing.status(self.now+timedelta(minutes=11),root,as_table=True))
            self.assertIn('SCAN OVERDUE',timing.status(self.now+timedelta(minutes=11),root))

    def test_notify_systemd_without_subprocess(self):
        with patch.dict(timing.os.environ,{'NOTIFY_SOCKET':'@test'}),patch('socket.socket') as sock, \
             patch('socket.AF_UNIX',1,create=True):
            timing.heartbeat()
            sock.return_value.__enter__.return_value.sendto.assert_called_once_with(b'WATCHDOG=1','\0test')
