"""Write an offline Markdown preview, using local parquet files and test clocks only."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from math import sin
import pandas as pd

from riskmetrics_preview import Archive, Feed, STEP, Unavailable, calculate, context
from discord_messages import preview_top10_cards
from rebel_affordable import build

HERE = Path(__file__).resolve().parent


def diagnostic(archive, symbol, cutoff):
    """Arithmetic check only, in native archive time. No absolute-time attribution."""
    source,path = archive.resolve(symbol)
    data = archive.load(path)
    past = data.loc[data.time <= cutoff-STEP]
    if not past.symbol.eq(source).fillna(False).all():
        raise Unavailable('instrument mismatch')
    return calculate(zip(past.time,past.close),cutoff)


def example(root):
    """All prices, timestamps, session bounds and names here are synthetic."""
    t = datetime(2026,5,12,14,0,tzinfo=timezone.utc)
    minute = timedelta(minutes=1)
    (root/'M15').mkdir()
    (root/'symbol_map.csv').write_text("symbol,broker_name\nUSTEC.v,USTEC\nEUR/USD,EURUSD\n")
    spec = Feed("UTC", ((t-6*STEP,t+3*STEP),),True)
    for name,stem,base,scale in [('USTEC.v','USTEC_v',20000,32),('EUR/USD','EUR_USD',1.1,.001)]:
        df = pd.DataFrame(dict(time=pd.date_range(t-605*STEP,periods=608,freq='15min'),
                               symbol=name,close=[base+scale*sin(i*.31) for i in range(608)]))
        df.to_parquet(root/'M15'/(stem+'.parquet'),index=False)
    archive = Archive(root,{'USTEC.v':spec,'EUR/USD':spec})
    seen = t+minute
    pos = dict(symbol='USTEC.v', direction='BUY',status='OPEN',entry_at=(t-2*minute).isoformat(),
               opened_at=(t-2*minute).isoformat(),entry=19999.,stop_loss=None,rank=2)
    index = context(pos,seen,t+17*minute,archive,refresh=True)
    fx = dict(pos,symbol='EUR/USD',entry=1.1,stop_loss=1.097,take_profit=1.11)
    trader=dict(name="Fixture",rank=2,performance=dict(pf=2,adjusted=2,qualifies=True,sharpe=.3,
                win_rate=.6,active_days=5,losses=6,closes=15))
    report=dict(completed_at=seen.isoformat(), source_updated_at="14:01 12.05.2026",
                traders={'Fixture':trader},selected_count=1,checked_traders=['Fixture'],
                masters={'Fixture_1':pos,'Fixture_2':fx})
    quotes=dict(EURUSD=dict(at=seen.timestamp(),minimum=.01,bid=1.0999,ask=1.1,price_usd=1000,stops=0))
    build(report,set(),quotes)
    assert report['fx_keys']==['Fixture_2']
    preview=preview_top10_cards(report,seen_by_event={('Fixture_2','OPEN'):seen},
                                review_at=t+4*minute,archive=archive)
    assert all('USTEC' not in str(item) for item in preview)
    return index,preview


def main():
    archive=Archive()
    with TemporaryDirectory() as tmp:
        index,fx=example(Path(tmp))
    lines=['# Rebel Top 10 · Offline RiskMetrics preview','',
           '## #2 USTEC BUY · SKIP',
           'Reported age 16 hours. Estimated stop loss unknown. USTEC is outside the FX shortlist.',
           'Exact entry, first detection and review times were unavailable for this example. No time-aligned range is available.',
           'The saved bar clock and session schedule are unverified. No current price or entry recommendation is inferred.',
           '', '## M15 historical calculation check', '',
           'These prices use the file’s own clock. They cannot be matched to the screenshot. '
           'Each calculation stops at the close of the 17:45 bar on 8 June 2026. The later rows are excluded.',
           '', '| Instrument | Cutoff | Last close | Next close | 90% model range | σ | Relative volatility |',
           '|---|---|---:|---|---|---:|---|']
    for sym,digits in [('USTEC',2),('EURUSD',5)]:
        try:
            b=diagnostic(archive,sym,datetime(2026,6,8,18))
            lines.append(f'| {sym} | 18:00 | {b.close:.{digits}f} | 18:15 | {b.low:.{digits}f}–{b.high:.{digits}f} | {b.sigma:.3%} | {b.regime} |')
        except (OSError,Unavailable) as e:
            lines.append(f'| {sym} | unavailable | {e} | | | | |')
    lines+=['','## Synthetic USTEC timing test · SKIP','',
            'Trader side BUY. Known test clock and invented prices. Displayed for diagnostics only. The FX filter blocks this card.','']
    lines+=['- '+s for s in index]
    lines+=['','## Synthetic EURUSD alert preview','',
            'This fictional observation passes the original filter. The extra card follows the unchanged observation and ranking.','']
    for item in fx:
        lines+=['### '+item['title'],'',item['description'].replace('\n','  \n'),'']
    lines+=['## Interpretation','',
        'The experimental range describes the next scheduled M15 close. It gives no odds of winning a trade or reaching a target. '
        'Relative volatility compares the current sigma to the prior 500, using the 20th and 80th percentiles. '
        'The trader’s side, entry and stop never enter the calculation.']
    (HERE/'RiskMetrics preview.md').write_text('\n'.join(lines)+'\n',encoding='utf8')


if __name__=='__main__':
    main()
