from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import trader_reliability as ranks
import trade_tracker_bot as bot

class RankingTests(unittest.TestCase):
    def test_held_losses_remove_priority(self):
        rows={i:('XAU/USD',f'2026-11-{i+1:02d}',10 if i<8 else -5) for i in range(10)}
        rows[10]=('BTCUSDT','2026-11-12',500)
        flat=ranks.rating(rows,0)
        self.assertEqual((flat['pf'],flat['win_rate'],flat['closes']),(8,.8,10))
        self.assertTrue(flat['qualifies'])
        self.assertFalse(ranks.rating(rows,-100)['qualifies'])
        self.assertFalse(ranks.rating(dict(list(rows.items())[:7]),0)['qualifies'])

    def test_stale_rank_not_reused(self):
        now=datetime.now(timezone.utc)
        source=now.strftime('%H:%M %d.%m.%Y')
        snapshot=dict(source=source,published=now.timestamp(),source_first_seen=now.timestamp(),
                      traders={'A':dict(qualifies=True,pf=2,adjusted=1.5,score=1.3,win_rate=.8,closes=11,floating=-2)})
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'rank.json'
            path.write_text(json.dumps(snapshot))
            self.assertIn('A',ranks.for_report({'source_updated_at':source},path))
            snapshot['source_first_seen']-=3600
            path.write_text(json.dumps(snapshot))
            self.assertFalse(ranks.for_report({'source_updated_at':source},path))

    def test_rank_filters_review_only(self):
        records={'HighWR':(.95,1.3),'BetterPF':(.55,2),'Silver':(.99,8),'Bitcoin':(.99,9)}
        ratings={k:dict(pf=p,adjusted=p,score=p,win_rate=w,closes=20) for k,(w,p) in records.items()}
        masters={}
        lines=[]
        for i,(name,symbol) in enumerate(zip(records,['EURUSD','XAU/USD','XAG/USD','BTCUSDT']),1):
            masters[f'{name}_{i}']={'status':'OPEN'}
            lines.extend([f'{symbol} 1 #{i} BUY 10% 10% 1 0 2 O',f'Order {i} | NEWLY DETECTED','opened','CHECK on MT5'])
        report=dict(masters=masters,signals=[dict(title='Trader signals',description='\n'.join(lines))])
        with patch.object(ranks,'for_report',return_value=ratings):
            self.assertEqual(bot.review_candidate(report)['name'],'BetterPF')
        with patch.object(ranks,'for_report',return_value={}):
            self.assertIsNone(bot.review_candidate(report))
