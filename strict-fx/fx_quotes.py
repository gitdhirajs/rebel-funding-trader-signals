"""FundingPips quote-only snapshot for Rebel research. Never sends an order or account data."""
import json,sys,time,math,subprocess,datetime as dt
from pathlib import Path
import psutil
from zoneinfo import ZoneInfo
HERE=Path(__file__).resolve().parent
import os
from rebel_affordable import FX as ALLOWED
SERVER = os.getenv("ORACLE_SSH_HOST", "")
TERMINAL = os.getenv("MT5_TERMINAL", r"C:\Program Files\MetaTrader 5\terminal64.exe")


def correct(a):
    return (a and str(a.login) == os.getenv("MT5_LOGIN") and
            a.server == os.getenv("MT5_SERVER") and a.currency == "USD")

FX=sorted(ALLOWED)
assert len(set(FX))==28 and all(len(x)==6 and x[:2]!="XA" for x in FX)

def snapshot(mt):
    out={}
    if not correct(mt.account_info()) or not mt.terminal_info().connected:return out
    offset=7*3600+dt.datetime.now(ZoneInfo("America/New_York")).utcoffset().total_seconds()
    added=[]
    try:
        for name in FX:
            i=mt.symbol_info(name)
            if i and not i.visible and not i.select and mt.symbol_select(name,True):added.append(name)
        if added:time.sleep(2.5)
        for name in FX:
            i=mt.symbol_info(name)
            tick=mt.symbol_info_tick(name)
            if not tick or not i or i.trade_mode!=mt.SYMBOL_TRADE_MODE_FULL:continue
            if not tick.ask>=tick.bid>0 or not -3<=time.time()+offset-tick.time<120:continue
            if i.volume_min!=.01 or i.trade_contract_size!=100000:continue
            delta=0.1 if name.endswith("JPY") else .001
            pnl=[mt.order_calc_profit(side,name,.01,tick.bid,tick.bid+delta*(1 if side else -1))
                 for side in (0,1)]
            if any(x is None or not math.isfinite(x) or x>=0 for x in pnl):continue
            out[name]=dict(bid=tick.bid,ask=tick.ask,price_usd=max(map(abs,pnl))/delta,
                           at=tick.time-offset,minimum=i.volume_min,stops=i.trade_stops_level*i.point)
    finally:
        for name in added:mt.symbol_select(name,False)
    if not correct(mt.account_info()) or not mt.terminal_info().connected:return {}
    return out

def main():
    ts=time.time()
    tickers={}
    if any((p.info.get("exe") or "").casefold()==TERMINAL.casefold() for p in psutil.process_iter(["exe"])):
        import MetaTrader5 as mt
        try:
            if mt.initialize(path=TERMINAL,timeout=6000):tickers=snapshot(mt)
        finally:mt.shutdown()
    q=dict(model="fp_fx_001",timestamp=ts,quotes=tickers)
    raw=json.dumps(q,allow_nan=False).encode()
    (HERE/"quotes.json").write_bytes(raw)
    if "--publish" in sys.argv:
        subprocess.run(["ssh","-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=12",
          "-i",os.environ["ORACLE_SSH_KEY"],SERVER,
          "umask 077; cd ~/.config && cat > rebel-fx-quotes.tmp && mv -f rebel-fx-quotes.tmp rebel-fx-quotes.json"],
          input=raw,creationflags=subprocess.CREATE_NO_WINDOW,timeout=30,check=True)
    if sys.stdout:print(len(tickers),"FX quotes")
if __name__=="__main__":main()
