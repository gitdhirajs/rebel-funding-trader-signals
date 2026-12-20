import json
from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import gold_consensus as gc


class ConsensusTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,16,10,3,tzinfo=timezone.utc)
        self.at=int(self.now.timestamp())//300*300-600
        self.model={'at':self.at, 'votes':[gc.vote('BUY','test') for _ in range(3)]}
        self.chart=dict(symbol='XAUUSD',ticker='GC=F',gold_model=self.model)
        self.ok=dict(label='BUY SETUP · REVIEW ONLY',reason='expires 10:15:00 IST',expires=self.now.timestamp()+500)
        self.rows=[[self.at-3900+i*300,100,102,98,101,100,58,42,100] for i in range(13)]
        self.rows[-1]=[self.at-300,100,103,100,102,100,60,40,101]

    def test_all_three_required_and_expire_early(self):
        result=gc.apply(self.ok,self.chart,self.now)
        self.assertEqual(result['label'],'BUY SETUP · 3/3 · REVIEW ONLY')
        self.assertEqual(result['expires'],self.at+900)
        self.assertIn('15:35:00 IST',result['reason'])
        for side in ['SELL','WAIT','UNAVAILABLE']:
            for index in range(3):
                self.model['votes'][index]['side']=side
                self.assertEqual(gc.apply(self.ok,self.chart,self.now)['label'],'SKIP')
                self.model['votes'][index]['side']='BUY'
        self.assertEqual(gc.apply(self.ok,None,self.now)['label'],'SKIP')
        self.assertEqual(gc.apply(self.ok,self.chart,self.now+timedelta(minutes=2))['label'],'SKIP')
        self.assertIsNone(gc.apply(None,self.chart,self.now))

    def test_vote_image_keeps_single_and_opposing_votes_separate(self):
        import io, rebel_chart
        from PIL import Image
        report=dict(checked_traders=['A','B'], traders={'A':dict(rank=4),'B':dict(rank=9)},
                    masters={'A_1':dict(symbol='XAUUSD',status='OPEN',direction='BUY',opened_at=self.now.isoformat()),
                             'B_2':dict(symbol='XAUUSD',status='OPEN',direction='SELL')})
        bars=[[self.at-i*900,100,102,99,101] for i in range(96,0,-1)]
        chart=dict(self.chart,bars=bars,proxy=True)
        for sides,counts in [(('WAIT','BUY','WAIT'),(1,0)),(('SELL','WAIT','WAIT'),(0,1)),
                             (('WAIT','BUY','SELL'),(1,1))]:
            self.model['votes']=[gc.vote(s,'test') for s in sides]
            decision=gc.apply(self.ok,chart,self.now)
            self.assertEqual(decision['label'],'SKIP')
            self.assertNotIn('watch',decision)
            self.assertEqual(gc.summary(chart,self.now)['label'],
                             f'BUY {counts[0]}/3 · SELL {counts[1]}/3')
            snapshot=rebel_chart.with_votes(chart,report,{'A_1'},self.now,decision)
            panel=snapshot['vote_panel']
            self.assertEqual([v['side'] for v in panel['votes']],list(sides))
            self.assertEqual(panel['ranks'],{'BUY':[4],'SELL':[9]})
            self.assertEqual(panel['fresh'],[4])
            self.assertNotIn('vote_panel',chart)
            with Image.open(io.BytesIO(rebel_chart.render_chart(snapshot))) as image:
                self.assertEqual(image.size,(1500,1620))

    def test_delayed_chart_can_show_votes_but_never_pass(self):
        import rebel_chart, gold_verdict
        scan=self.now.replace(minute=6,second=0)
        at=int(scan.timestamp())//300*300-600
        bars=[[at//900*900-900,100,102,99,101]]
        self.assertEqual(rebel_chart.gold_window(bars,at,scan),'display')
        self.assertIsNone(rebel_chart.gold_window(bars,at,scan+timedelta(minutes=4)))
        self.assertIsNone(rebel_chart.gold_window(bars,at-900,scan))
        self.assertIsNone(rebel_chart.gold_window([[bars[0][0]-900]],at,scan))
        report=dict(checked_traders=['A'],selected_count=1,completed_at=scan.isoformat(),
                    source_updated_at=scan.strftime('%H:%M %d.%m.%Y'),source_first_seen=scan.timestamp(),
                    masters={'A_1':dict(symbol='XAUUSD',status='OPEN',direction='BUY')})
        chart=dict(self.chart,bars=bars,gold_model=dict(self.model,at=at))
        result=gc.apply(gold_verdict.verdict(report,{'A_1'},chart,scan),chart,scan)
        self.assertIn('display only',result['reason'])
        self.assertEqual(result['label'],'SKIP')
        self.assertEqual(gc.summary(chart,scan)['side'],'BUY')

    def test_directional_watch_screen_and_expiry(self):
        import gold_verdict as gv
        approved={(0,'SELL'):'Rudra + Fabio SELL',(1,'SELL'):'Patrick + Fabio SELL',
                  (1,'BUY'):'Patrick + Fabio BUY'}
        self.assertEqual(set(gc.PAIR_HISTORY),set(approved.values()))
        for side,opposite in [('BUY','SELL'),('SELL','BUY')]:
            for i,name in enumerate(gc.NAMES):
                for third in ['WAIT',opposite,'UNAVAILABLE']:
                    self.model['votes']=[gc.vote(third if n==i else side,'test') for n in range(3)]
                    for base in [dict(self.ok,label=side+' SETUP · REVIEW ONLY'),gv._skip('Stop missing')]:
                        result=gc.apply(base,self.chart,self.now)
                        self.assertEqual(result['label'],'SKIP')
                        self.assertIsNone(gc.summary(self.chart,self.now)['side'])
                        if base['label']=='SKIP':
                            self.assertIn('Stop missing',result['reason'])
                        key=approved.get((i,side)) if third=='WAIT' else None
                        card=gv.card(result)
                        if not key:
                            self.assertNotIn('watch',result)
                            self.assertIsNone(result['expires'])
                            self.assertEqual(card['title'],'XAUUSD · SKIP')
                            self.assertIn('profit screen' if third=='WAIT' else 'third vote',result['reason'])
                            continue
                        self.assertEqual(result['history_key'],key)
                        self.assertEqual(card['title'],'XAUUSD · WATCH '+side+' 2/3')
                        self.assertIn(name.split()[0]+' WAIT',result['pair'])
                        self.assertIn('No paper review',result['reason'])
                        self.assertEqual('Small sample' in result['reason'],i==1)
                        self.assertEqual(result['expires'],self.at+900)
                        end=datetime.fromtimestamp(result['expires'],timezone.utc)
                        self.assertEqual(gv.at_dispatch([card],result['expires'],end)[0]['title'],'XAUUSD · SKIP')
                        self.assertNotIn('watch',gc.apply(base,self.chart,end))

    def test_no_fx_or_unverified_promotion(self):
        for symbol in 'EURUSD GBPUSD USDJPY AUDUSD NZDUSD USDCAD USDCHF'.split():
            for pair in ['Patrick + Fabio','Patrick + Rudra','Rudra + Fabio']:
                for direction in gc.SIDES:
                    self.assertIsNone(gc.watch_key(symbol,pair,direction,'WAIT'))
        self.assertNotIn('Patrick + Rudra',gc.history_table())
        self.assertNotIn('Rudra + Fabio BUY',gc.history_table())
        self.assertIn('42/78',gc.history_table())
        for row in [(4,9,0.9,.1,10),(4,9,2,-.1,10),(4,9,2,.1,-1)]:
            with patch.dict(gc.PAIR_HISTORY,{'Patrick + Fabio BUY':(row,row)}):
                self.assertIsNone(gc.watch_key('XAUUSD','Patrick + Fabio','BUY','WAIT'))

    def test_watch_on_image_and_expired_retry(self):
        import io, rebel_chart, trade_tracker_bot as bot
        from PIL import Image
        self.model['votes'][1]=gc.vote('WAIT','waiting')
        chart=dict(self.chart,bars=[[self.at-i*900,100,102,99,101] for i in range(96,0,-1)],proxy=True)
        result=gc.apply(self.ok,chart,self.now)
        snap=rebel_chart.with_votes(chart,dict(masters={}),set(),self.now,result)
        self.assertEqual(snap['vote_panel']['pair'],'Patrick + Fabio · Rudra WAIT')
        self.assertEqual(snap['vote_panel']['history_key'],'Patrick + Fabio BUY')
        self.assertEqual(json.loads(json.dumps(snap))['vote_panel']['history']['Patrick + Fabio BUY'][1][4],6.83)
        with Image.open(io.BytesIO(rebel_chart.render_chart(snap))) as image:
            self.assertEqual(image.size,(1500,1686))
        snap['vote_panel']['expiry']=1
        item=bot.discord.Embed(title='XAU trend models · BUY 2/3')
        with patch.object(rebel_chart,'render_chart',return_value=b'png') as render:
            bot.chart_files([item],dict(chart=snap,gold_panel=True))
        panel=render.call_args.args[0]['vote_panel']
        self.assertIsNone(panel['watch'])
        self.assertEqual(panel['decision'],'SKIP')
        self.assertEqual(snap['vote_panel']['watch'],'WATCH BUY 2/3')

    def test_sell_and_risk_veto(self):
        self.model['votes']=[gc.vote('SELL','test') for _ in range(3)]
        self.assertEqual(gc.apply(self.ok,self.chart,self.now)['label'],'SKIP')
        self.assertEqual(gc.apply(dict(self.ok,label='SKIP'),self.chart,self.now)['label'],'SKIP')
        self.assertEqual(gc.apply(dict(self.ok,label='SELL SETUP · REVIEW ONLY'),self.chart,self.now)['label'],
                         'SELL SETUP · 3/3 · REVIEW ONLY')

    def test_verified_flow_and_no_candle_fallback(self):
        self.assertEqual(gc.fabio(self.rows,self.at)['side'],'BUY')
        inverted=[[t,200-o,200-l,200-h,200-c,v,s,b,200-p] for t,o,h,l,c,v,b,s,p in self.rows]
        self.assertEqual(gc.fabio(inverted,self.at)['side'],'SELL')
        self.rows[-1][6:8]=[40,60]
        self.assertEqual(gc.fabio(self.rows,self.at)['side'],'WAIT')
        self.rows[-1][6:8]=[0,0]
        for data in [None,self.rows[:-1],self.rows]:
            self.assertEqual(gc.fabio(data,self.at)['side'],'UNAVAILABLE')

    def test_only_real_contract_and_complete_bars(self):
        with TemporaryDirectory() as td:
            path=Path(td)/'flow.json'
            item=dict(dataset='GLBX.MDP3',contract='GCG7',interval=300,bars=self.rows+[[self.at,1,2,3]])
            path.write_text(json.dumps(item))
            self.assertEqual(gc.real_flow(self.at,path),self.rows)
            path.write_text(json.dumps(dict(item,contract='XAUUSDT')))
            self.assertIsNone(gc.real_flow(self.at,path))

    def test_proxy_real_taker_volume_and_timestamp_validation(self):
        raw=[[t*1000,o,h,l,c,v,(t+300)*1000-1,p*v,15,b,p*b,0] for t,o,h,l,c,v,b,s,p in self.rows]
        with patch.object(gc,'real_flow',return_value=None), patch.object(gc.requests,'get') as get:
            get.return_value.json.return_value=raw
            v=gc.flow_vote(self.at)
            self.assertEqual(v['source'],'XAUUSDT perpetuals proxy')
            self.assertEqual(v['side'],'BUY')
            self.assertEqual(get.call_args.kwargs['params']['endTime'],self.at*1000-1)
            raw[-1][0]+=300000
            self.assertEqual(gc.flow_vote(self.at)['side'],'UNAVAILABLE')
            get.side_effect=gc.requests.Timeout()
            self.assertEqual(gc.flow_vote(self.at)['side'],'UNAVAILABLE')
        with patch.object(gc,'real_flow',return_value=self.rows), patch.object(gc.requests,'get') as get:
            self.assertEqual(gc.flow_vote(self.at)['source'],'GC futures')
            get.assert_not_called()

    def test_push_balance_breakout_both_sides(self):
        for sign,side in [(1,'BUY'),(-1,'SELL')]:
            bars=[[i*900,100,101,99,100] for i in range(96)]
            for i in range(4):
                bars[-8+i][1:]=[100+i,101.5+i,99.5+i,101+i]
            for i in range(3):
                bars[-4+i][1:]=[104,104.8,103.5,104.2]
            bars[-1][1:]=[104,106,103.9,105.5]
            if sign<0:
                bars=[[t,200-o,200-l,200-h,200-c] for t,o,h,l,c in bars]
            five=[[b[0]+j*300,*b[1:]] for b in bars for j in range(3)]
            with patch.object(gc.gold_setup,'trend',return_value=side):
                self.assertEqual(gc.patrick(bars,five,{b[0]:15 for b in five})['side'],side)
                self.assertEqual(gc.patrick(bars,five,{})['side'],'UNAVAILABLE')
                bars[-1][4]=bars[-2][4]
                self.assertEqual(gc.patrick(bars,five,{b[0]:15 for b in five})['side'],'WAIT')
