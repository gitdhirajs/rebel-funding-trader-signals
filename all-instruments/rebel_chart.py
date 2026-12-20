"""Optional reference chart for a completed report. Never drives orders or voting."""
from datetime import datetime, timezone, timedelta
from io import BytesIO
from statistics import mean
from urllib.parse import quote
import math

import requests

from rebel_stop_risk import market

INTERVAL = 900
IST = timezone(timedelta(hours=5, minutes=30))


def focus_symbol(report, new_keys):
    """Use the same stop and profit-factor order as the display for new reports."""
    activity = {}
    if 'pf_view' in report:
        from pf_priority import sort_key
        candidates = []
        for key in new_keys:
            p = report['masters'].get(key,{})
            name = key.rsplit('_',1)[0]
            if name not in report['checked_traders'] or p.get('status') not in ('OPEN','PENDING'):
                continue
            sym = p['symbol'].upper().replace('/', '').strip()
            if market(sym)[1]:
                candidates.append((p['status']!='OPEN',sort_key(report['traders'][name],p.get('priority')),sym))
        if report.get('ranking') and any(not pending and sym=='XAUUSD' for pending, _, sym in candidates):
            return 'XAUUSD'
        return min(candidates)[-1] if candidates else None
    for key in new_keys:
        position = report['masters'].get(key, {})
        name = key.rsplit('_', 1)[0]
        if name not in report['checked_traders'] or position.get('status') not in ('OPEN', 'PENDING'):
            continue
        symbol = str(position.get('symbol', '')).upper().replace('/', '').strip()
        if market(symbol)[1]:
            group = (position['status'] != 'OPEN', symbol)
            activity.setdefault(group, set()).add(int(report['traders'][name]['rank']))
    if not activity:
        return None
    return min(activity, key=lambda k: (k[0], -len(activity[k]), min(activity[k]), k[1]))[1]


def completed_bars(result, cutoff, limit=96, interval=INTERVAL):
    """Exclude forming, stale and malformed candles. Prices are O/H/L/C in that order."""
    q = result['indicators']['quote'][0]
    bars = []
    for t, *ohlc in zip(result['timestamp'], q['open'], q['high'], q['low'], q['close']):
        if t % interval or t + interval > cutoff:
            continue
        if not all(isinstance(v, (float, int)) and math.isfinite(v) and v > 0 for v in ohlc):
            continue
        op, hi, lo, close = ohlc
        if lo <= min(op, close) <= max(op, close) <= hi and (not bars or t > bars[-1][0]):
            bars.append([t, op, hi, lo, close])
    if len(bars) < 32 or cutoff - bars[-1][0] > 2100:
        return []
    return bars[-limit:]


def gold_window(bars, at, scanned):
    # The reference can lag while the last M5 still covers the latest completed M15.
    if not bars:
        return None
    age = scanned.timestamp() - bars[-1][0]
    if INTERVAL <= age <= 2100:
        return 'current'
    if (isinstance(at, (float, int)) and at % 300 == 0
            and 0 <= scanned.timestamp() - at < 900
            and bars[-1][0]+INTERVAL == at//INTERVAL*INTERVAL):
        return 'display'
    return None


def fetch_chart(symbol, scanned):
    """Use the same ticker mapping as the risk review, with a longer OHLC history."""
    broker, ticker = market(symbol)
    if not ticker:
        return None
    gold = symbol == 'XAUUSD'
    response = requests.get('https://query1.finance.yahoo.com/v8/finance/chart/' + quote(ticker, safe=''),
                            params={'range': '60d', 'interval': '5m' if gold else '15m'},
                            headers={'User-Agent': 'Mozilla/5.0'}, timeout=(3, 7) if gold else (2, 4))
    response.raise_for_status()
    data = response.json()['chart']['result'][0]
    cutoff = scanned.timestamp()
    if gold:
        import gold_setup, gold_consensus
        # A delayed quote can fall inside the final nominally completed candle.
        cutoff = min(cutoff, data['meta']['regularMarketTime'])
        five = completed_bars(data, cutoff, limit=18000, interval=300)
        bars = gold_setup.quarters(five)
        if len(bars)<96 or not gold_window(bars, five[-1][0]+300, scanned):
            return None
    else:
        bars = completed_bars(data, cutoff, limit=6000)
    if not bars:
        return None
    snapshot = dict(symbol=symbol, ticker=ticker, bars=bars[-96:], proxy=ticker not in (broker, broker + '=X'))
    if gold:
        end = int(scanned.timestamp())//300*300
        bias_cache = {}
        # Compare at the last available completed M5 close, never a later forming candle.
        at = five[-1][0]+300
        check = gold_setup.evaluate(five[-120:],bars,at,bias_cache)
        snapshot['gold_model'] = dict(at=at, check=check,
                                      votes=gold_consensus.build(five,bars,data,check,at))
        snapshot['gold_checks'] = {str(t):gold_setup.evaluate(five[-120:], bars, t, bias_cache)
                                   for t in range(end-900, end+1, 300)}
    if len(bars) >= 96:
        from rebel_structure import market_snapshot
        snapshot['structure'] = market_snapshot(bars)
    return snapshot


def _zone(bars, atr, resistance):
    """Cluster confirmed turns, discarding any whose outer edge was later broken."""
    sign, field = (1, 2) if resistance else (-1, 3)
    prices = [b[field] * sign for b in bars]
    closes = [b[4] * sign for b in bars]
    padding = 0.15 * atr
    turns = []
    for i in range(2, len(bars) - 2):
        value = prices[i]
        if value <= max(prices[i-2:i]) or value < max(prices[i+1:i+3]):
            continue
        # A turn needs a move away from the wick and no subsequent close through it.
        if value - min(closes[i+1:i+3]) < 0.6 * atr or max(closes[i+1:]) > value + padding:
            continue
        turns.append((value, i))
    candidates = []
    for price, _ in turns:
        touches = []
        for p, i in turns:
            if abs(p-price) <= padding and (not touches or i - touches[-1][1] >= 4):
                touches.append((p, i))
        if not touches:
            continue
        low, high = price - padding, price + padding
        distance = max(0, low - closes[-1])
        candidates.append((len(touches) < 2, distance, -len(touches), -touches[-1][1],
                           min(low*sign, high*sign), max(low*sign, high*sign), touches[0][1]))
    if not candidates:
        return None
    _, _, count, last, low, high, start = min(candidates)
    return dict(low=low, high=high, start=start, last=-last, touches=-count)


def levels(bars):
    ranges = [max(b[2], a[4]) - min(b[3], a[4]) for a, b in zip(bars[-15:-1], bars[-14:])]
    atr = mean(ranges)
    if atr <= 0:
        return None, None
    return _zone(bars, atr, False), _zone(bars, atr, True)


def with_votes(chart, report, keys, scanned, decision):
    """Freeze one-sided Rebel ranks and the model votes without mutating the shared price cache."""
    import gold_verdict
    import gold_consensus
    panel=gold_verdict.comparison(report,keys,chart,scanned)
    summary=gold_consensus.summary(chart,scanned)
    return dict(chart, vote_panel=dict(votes=summary['votes'], at=summary['at'],
                ranks=panel['ranks'], fresh=panel['fresh'], scanned=scanned.timestamp(),
                incomplete=bool(report.get('errors')), decision=decision['label'],
                delayed=scanned.timestamp()-chart['bars'][-1][0]>2100 if chart.get('bars') else False,
                watch=decision.get('watch'),pair=decision.get('pair'),
                history=gold_consensus.PAIR_HISTORY,period=gold_consensus.HISTORY_PERIOD,
                history_key=decision.get('history_key'),
                expiry=decision.get('expires')))


def _vote_header(image, panel, font):
    from PIL import Image, ImageDraw
    import gold_consensus
    watch=panel.get('watch')
    offset=490 if watch else 424
    table_y=offset
    history=panel.get('history')
    if history:
        offset+=326
    full=Image.new('RGB',(1500,image.height+offset),'#111923')
    full.paste(image,(0,offset))
    d=ImageDraw.Draw(full)
    ink,muted='#f2f6ff','#b4c1d5'
    palette={'BUY':'#47dfb7','SELL':'#ff8589','WAIT':'#efc677','UNAVAILABLE':'#afbdce'}
    def txt(x,y,s,size=25,color=ink,weight=False,anchor='lm',maxwidth=None):
        face=font(size,weight)
        while maxwidth and size>16 and d.textlength(s,font=face)>maxwidth:
            size-=1
            face=font(size,weight)
        d.text((x,y),s,font=face,fill=color,anchor=anchor)
    def clock(stamp):
        return datetime.fromtimestamp(stamp,IST).strftime('%H:%M')
    votes=panel['votes']
    counts={k:sum(v['side']==k for v in votes) for k in ('BUY','SELL')}
    txt(36,46,'XAUUSD   /   TREND MODELS',35,ink,True)
    txt(640,46,'BUY  '+str(counts['BUY'])+'/3',32,palette['BUY'],True,'mm')
    txt(875,46,'SELL  '+str(counts['SELL'])+'/3',32,palette['SELL'],True,'mm')
    decision=panel['decision']
    side=decision.split()[0]
    title='FINAL   SKIP' if side=='SKIP' else side+'   /   PAPER REVIEW'
    if watch:
        title=watch
        side='WAIT'
        d.rounded_rectangle((36,423,1464,477),10,fill='#302b23')
        txt(58,450,panel['pair'],27,palette['WAIT'],True,maxwidth=860)
        txt(1442,450,'No paper review · 3/3 required',26,ink,True,'rm',505)
    d.rounded_rectangle((1052,14,1464,78),12,fill='#302b23' if watch else '#263548')
    txt(1258,46,title,32,palette.get(side,ink),True,'mm',380)
    for col,idx in enumerate((2,1,0)):
        v=votes[idx]
        x=36+col*482
        color=palette[v['side']]
        d.rounded_rectangle((x,100,x+464,278),14,fill='#1d2938')
        d.rounded_rectangle((x+17,118,x+23,258),3,fill=color)
        txt(x+42,136,gold_consensus.NAMES[idx],31,ink,True)
        txt(x+42,191,v['side'],46,color,True,maxwidth=405)
        txt(x+42,245,v['reason'],24,muted,maxwidth=405)
    if panel.get('replay'):
        txt(36,320,'HISTORICAL EXAMPLE   /   '+panel['replay'],28,palette['WAIT'],True)
        txt(1464,320,'Rebel positions unavailable',25,muted,False,'rm')
    for col,key in enumerate(() if panel.get('replay') else ('BUY','SELL')):
        x=36+col*728
        ranks=panel['ranks'][key]
        text='  '.join('#'+str(n)+('+' if n in panel['fresh'] else '') for n in ranks) or 'None'
        txt(x,320,'Rebel '+key,28,palette[key],True)
        txt(x+185,320,text,28,ink,True,maxwidth=520)
    d.line((36,354,1464,354),fill='#354354',width=2)
    stamp=clock(panel['at']) if panel['at'] else 'unavailable'
    when='Models '+stamp+'   /   Scan '+clock(panel['scanned'])+' IST'
    source=votes[2].get('source','No verified order flow')
    note='Partial scan' if panel['incomplete'] else '+ fresh opening'
    if panel.get('delayed'):
        note='Delayed M15'
    if panel['expiry']:
        until='Expires '+clock(panel['expiry'])+' IST'
        note=note+' · '+until if panel['incomplete'] or panel.get('delayed') else until
    txt(36,390,when+'     •     Fabio \u00b7 '+source+'     •     '+note,24,muted,maxwidth=1420)
    if history:
        y=table_y
        accent=palette['WAIT']
        selected=panel.get('history_key') if watch else None
        d.line((36,y,1464,y),fill='#354354',width=2)
        txt(36,y+30,'XAUUSD   /   FILTERED REPLAY',27,ink,True)
        txt(1464,y+30,panel['period']+'   /   10 min delay   /   third vote WAIT',23,muted,False,'rm',885)
        txt(37,y+95,'PAIR / SIDE',21,muted,True)
        for x,caption in ((354,'BASELINE'),(919,'FILTERED LIMITS + SPREAD')):
            txt(x+263,y+68,caption,22,ink,True,'mm')
            for dx,h in zip((50,160,254,362,482),('W / N','Win %','PF','Daily SR','USD/oz')):
                txt(x+dx,y+101,h,21,muted,False,'mm')
        for i,(name,rows) in enumerate(history.items()):
            yy=y+140+44*i
            hit=name==selected
            color=accent if hit else ink
            d.rounded_rectangle((36,yy-20,1464,yy+20),6,fill='#403523' if hit else '#1c2939')
            if hit:
                d.rectangle((36,yy-18,43,yy+18),fill=accent)
            mark=' *' if rows[1][1]<20 else ''
            txt(49,yy,name+mark,24,color,True,maxwidth=295)
            for x,row in zip((354,919),rows):
                for dx,val in zip((50,160,254,362,482),gold_consensus.history_values(row)):
                    txt(x+dx,yy,val,23,color,hit,'mm',103)
        d.line((902,y+58,902,y+248),fill='#435368',width=2)
        note='Spot replay · $9.90 SL · $19.80 TP · 60 min max · $0.10 cost · one ounce'
        if watch and not selected:
            note='No matching study for this vote. The third model must be at WAIT.'
        txt(36,y+270,note,22,accent if watch and not selected else muted,maxwidth=1420)
        txt(36,y+303,'* Under 20 trades · in-sample   /   1 at a time · 2/day · full hours   /   W / N = wins / trades · SR = Sharpe',21,muted,maxwidth=1420)
    return full


def render_chart(snapshot):
    """Render only the saved bars so a delivery retry cannot move the levels."""
    from PIL import Image, ImageDraw, ImageFont
    bars, ticker = snapshot['bars'], snapshot['ticker']
    support, resistance = levels(bars)
    green, red, ink, muted = '#39d4b0', '#ff7875', '#f1f5fc', '#b0bbcc'
    context_data = snapshot.get('structure')
    image = Image.new('RGB', (1500, 1220 if context_data else 870), '#171c24')
    d = ImageDraw.Draw(image, 'RGBA')
    def font(size, bold=False):
        for family in (('DejaVuSans-Bold.ttf', 'arialbd.ttf') if bold else ('DejaVuSans.ttf', 'arial.ttf')):
            try:
                return ImageFont.truetype(family, size)
            except OSError:
                continue
        return ImageFont.load_default(size=size)
    small, normal, strong, heading = font(22), font(25), font(27, True), font(39, True)

    def text(x, y, value, face=small, color=ink, anchor='lm'):
        d.text((x, y), value, font=face, fill=color, anchor=anchor)

    def time_at(t):
        return datetime.fromtimestamp(t, IST)

    close = bars[-1][4]
    decimals = 2 if close >= 1000 or ticker == 'GC=F' else 3 if close >= 10 else 5
    def price(value):
        return f'{value:.{decimals}f}'

    name = {'GC=F': 'Gold futures', 'SI=F': 'Silver futures', '^NDX': 'Nasdaq 100 index'}.get(ticker, ticker)
    name = f'{name}   /   {ticker}' if name != ticker else ticker
    text(36, 47, name, heading)
    text(1460, 47, '15 MIN   /   ' + time_at(bars[-1][0]+INTERVAL).strftime('%d %b %Y   %H:%M IST'),
         normal, muted, 'rm')
    context = f"{snapshot['symbol']} reference only • prices may differ from broker" if snapshot['proxy'] else 'Reference prices'
    text(36, 97, f'Yahoo Finance   •   {context}', normal, muted)
    left, right, top, bottom = 38, 1240, 141, 650
    d.rounded_rectangle((left, top, right, bottom), 10, fill='#202833')
    low, high = min(b[3] for b in bars), max(b[2] for b in bars)
    span = max(high - low, close * 0.0001)
    low -= span * 0.08
    high += span * 0.08
    step = (right-left-24) / len(bars)
    def x(i):
        return int(left + 12 + step*(i+0.5))
    def y(v):
        return int(bottom - (v-low)/(high-low)*(bottom-top))

    for j in range(6):
        i = round(j*(len(bars)-1)/5)
        d.line((x(i), top, x(i), bottom), fill='#303946')
        text(max(103, min(x(i), right-66)), bottom+30, time_at(bars[i][0]).strftime('%d %b %H:%M'),
             small, muted, 'mm')
    tags = [(y(close), 'Close', price(close), '#c4d6f0')]
    for zone, label, color, fill in [(support, 'S', green, (57,212,176,48)),
                                     (resistance, 'R', red, (255,120,117,48))]:
        if not zone:
            continue
        x0 = x(zone['start'])
        yt, yb = y(zone['high']), y(zone['low'])
        d.rectangle((x0,yt,right,yb),fill=fill)
        for yy in (yt, yb):
            d.line((x0, yy, right, yy), fill=color, width=2)
        tags.append(((yt+yb)//2, label, price((zone['low']+zone['high'])/2), color))

    for j in range(1, 6):
        val = low + (high-low)*j/6
        yy = y(val)
        d.line((left, yy, right, yy), fill=(160,188,220,35))
        if all(abs(yy-tag[0]) > 76 for tag in tags):
            text(right+30, yy, price(val), small, muted)
    for i, (_, op, hi, lo, cl) in enumerate(bars):
        color = green if cl >= op else red
        center, radius = x(i), max(2, int(step*0.33))
        d.line((center, y(hi), center, y(lo)), fill=color, width=2)
        a, b = sorted((y(op), y(cl)))
        d.rectangle((center-radius, a, center+radius, max(a+2, b)), fill=color)
    for xx in range(left, right-5, 15):
        d.line((xx,y(close),xx+6,y(close)), fill='#c4d6f0', width=2)
    last = top-50
    for j, (yy, label, value, color) in enumerate(sorted(tags)):
        target = min(max(yy, last+50), bottom-50*(len(tags)-j-1))
        d.line((right, yy, right+24, target), fill=color, width=2)
        d.rounded_rectangle((right+24,target-21,1470,target+21),7,fill=color)
        text(right+36, target, label, small, '#101824')
        text(1457, target, value, normal, '#101824', 'rm')
        last = target
    for x0, label, zone, color in [(36,'SUPPORT',support,green),(765,'RESISTANCE',resistance,red)]:
        d.rounded_rectangle((x0,726,x0+698,838),12,fill='#242e3a')
        text(x0+23, 757, label, strong, color)
        if zone:
            n = zone['touches']
            age = len(bars)-1-zone['last']
            text(x0+674,757,f"{n} turn{'s' if n != 1 else ''} • last {age} bars ago",small,muted,'rm')
            text(x0+23, 804, f"{price(zone['low'])} – {price(zone['high'])}", strong)
        else:
            text(x0+23,804,'No confirmed zone',normal,muted)
    if context_data:
        def band(z):
            return f"{price(z['low'])} – {price(z['high'])}" if z else '—'

        text(39,884,'TIMEFRAME',small,muted)
        text(364,884,'SUPPORT / LOW',small,green)
        text(927,884,'RESISTANCE / HIGH',small,red)
        for idx,(tf,title) in enumerate([('h1','1 hour'),('h4','4 hours'),('daily','Daily'),('prior','Prior session')]):
            yy = 941 + 56*idx
            d.line((38,yy-29,1460,yy-29),fill='#37404c')
            text(39,yy,title,normal)
            if tf == 'prior':
                prior = context_data['prior']
                left_value, right_value = (price(prior[0]),price(prior[1])) if prior else ('—','—')
            else:
                info = context_data['levels'].get(tf,{})
                left_value, right_value = band(info.get('support')),band(info.get('resistance'))
            text(364,yy,left_value,normal)
            text(927,yy,right_value,normal)
        text(39,1177,'Completed candles  •  UTC sessions  •  — no confirmed level or insufficient history',small,muted)
    if snapshot.get('vote_panel'):
        image = _vote_header(image,snapshot['vote_panel'],font)
    out = BytesIO()
    image.save(out, format='PNG')
    return out.getvalue()
