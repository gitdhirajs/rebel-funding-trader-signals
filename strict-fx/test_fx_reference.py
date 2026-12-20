from datetime import datetime, timezone, timedelta
from decimal import Decimal
from email.utils import format_datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json

import rebel_affordable as a
import rebel_fx_reference as f
import riskmetrics_flow as rm
from test_rebel_affordable import example

T=datetime(2026,12,16,18,20,tzinfo=timezone.utc)
TS=T.timestamp()
SPECS=json.loads(f.SPECS.read_bytes())["instruments"]
def row(symbol='EURUSD',bid='1.09992',ask='1.10000',last='18:19:58'):
    return f'<Rate Symbol="{symbol}"><Bid>{bid}</Bid><Ask>{ask}</Ask><Last>{last}</Last></Rate>'

def parse(*rows,now=T):
    return f.parse_rates(('<Rates>'+''.join(rows)+'</Rates>').encode(),format_datetime(now),now.timestamp())

class Reference(TestCase):
    def setUp(self):
        self.raw=parse(row(),row('USDJPY','160','160.020'),row('EURJPY','175.1','175.12'),
                       row('EURGBP','0.8501','0.8503'),row('GBPUSD','1.29','1.291'))
        self.q=f.references(self.raw,SPECS)
        self.p=dict(symbol='EUR/USD',direction='BUY',status='OPEN',entry=1.1,stop_loss=1.097)
    def test_bid_ask_conversion(self):
        for code,unit in [('EURUSD',1000),('USDJPY',6.25),('EURJPY',6.25),('EURGBP',1291)]:
            self.assertEqual(Decimal(self.q[code]['price_usd']),Decimal(unit))
        self.raw.pop('USDJPY')
        self.assertNotIn('EURJPY',f.references(self.raw,SPECS))
        self.raw['GBPUSD']=(Decimal('1.29'),Decimal('1.291'),TS-50)
        self.assertNotIn('EURGBP',f.references(self.raw,SPECS))
    def test_spread_charge_and_rounding(self):
        self.assertEqual(a.estimate(self.p,self.q,TS),('eligible',3.35))
        self.assertEqual(a.estimate(dict(self.p,stop_loss=1.09536),self.q,TS),('eligible',4.99))
        for sl in (1.095359,1.09535,1.095):
            self.assertNotEqual(a.estimate(dict(self.p,stop_loss=sl),self.q,TS)[0],'eligible')
        wide=f.references(parse(row(bid='1.09960')),SPECS)
        self.assertEqual(a.estimate(self.p,wide,TS),('eligible',3.7))
        self.assertEqual(a.estimate(dict(self.p,direction='SELL',entry=1.09992,stop_loss=1.10292),self.q,TS),('eligible',3.35))
    def test_usd_base_at_stop(self):
        p=dict(self.p,symbol='USDJPY',entry=160.02,stop_loss=159.5)
        state,loss=a.estimate(p,self.q,TS)
        self.assertEqual(state,'eligible')
        self.assertGreaterEqual(loss,(.52+float(self.q['USDJPY']['buffer']))*1000/159.5+.10)
    def test_unusable_market(self):
        self.assertFalse(parse(row(),row()))
        for bad in [row('XAUUSD'),row(last='18:18:00'),row(last='18:20:10'),row(bid='nan'),
                    row(ask='1.09'),row(last='unknown'),row(bid='1.10')]:
            self.assertFalse(parse(bad))
        self.assertFalse(parse(row(last='18:19:58'),now=T+timedelta(days=3)))
        with self.assertRaises(ValueError):f.parse_rates(b'<Rates/>',format_datetime(T),TS+40)
        self.assertIsNone(a.estimate(self.p,self.q,TS+91)[1])
    def test_midnight(self):
        z=datetime(2026,12,16,0,0,10,tzinfo=timezone.utc)
        self.assertEqual(parse(row(last='23:59:55'),now=z)['EURUSD'][2],z.timestamp()-15)
    def test_contract_restrictions(self):
        self.assertEqual(set(SPECS),a.FX)
        for field,value in [('volume_min',.1),('trade_contract_size',10000),('currency_profit','CAD')]:
            specs={'EURUSD':dict(SPECS['EURUSD'],**{field:value})}
            self.assertNotIn('EURUSD',f.references(self.raw,specs))
    def test_preference_and_expiry(self):
        with TemporaryDirectory() as tmp:
            mt,ref=Path(tmp)/'mt',Path(tmp)/'ref'
            ref.write_text(json.dumps(dict(timestamp=TS,model=f.MODEL,quotes=self.q)))
            self.assertEqual(a.prices(TS,mt,ref)['EURUSD']['source'],'FXCM')
            _,q=example(T)
            mt.write_text(json.dumps(dict(timestamp=TS,model='fp_fx_001',quotes=q)))
            chosen=a.prices(TS,mt,ref)
            self.assertEqual(chosen['EURUSD']['source'],'MT5')
            self.assertEqual(chosen['USDJPY']['source'],'FXCM')
            self.assertNotIn('USDJPY',a.prices(TS+91,mt,ref))
            q['EURUSD']['at']=TS-190
            mt.write_text(json.dumps(dict(timestamp=TS,model='fp_fx_001',quotes=q)))
            self.assertEqual(a.prices(TS,mt,ref)['EURUSD']['source'],'FXCM')
            self.assertFalse(a.prices(TS+190,mt,ref))
    def test_labels_and_recheck(self):
        r,mt=example(T)
        r['masters']['T1_1']['stop_loss']=1.097
        a.build(r,set(),self.q,previous=r['affordable'])
        self.assertEqual(r['affordable']['reference_quotes'],5)
        self.assertIn('REFERENCE ONLY',str(a.cards(r)))
        self.assertIn('REFERENCE ONLY',str(rm.followup_batches(rm.job_for(r,1),T)))
        with patch.object(a,'prices',return_value=mt):a.recheck(r,T,latest=r['affordable'])
        self.assertNotIn('REFERENCE ONLY',str(a.cards(r)))
        self.assertEqual(r['masters']['T1_1']['sl_usd'],3.2)
        with patch.object(a,'prices',return_value=self.q):a.recheck(r,T,latest=r['affordable'])
        self.assertIn('REFERENCE ONLY',str(a.cards(r)))
        with patch.object(a,'prices',return_value={}):a.recheck(r,T,latest=r['affordable'])
        self.assertFalse(r['fx_keys'])
    def test_manual_label(self):
        with patch.object(a,'prices',return_value=self.q),patch.object(a,'datetime') as clock:
            clock.now.return_value=T
            self.assertIn("REFERENCE ONLY",a.manual_risk("!risk EURUSD BUY 1.1000 1.0970"))
