"""Read only the public close history of traders whose OPEN alerts reached Discord."""
import asyncio
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
import json
import time

import requests

import discord_messages as cards
import rebel_affordable as fx
import rebel_feed
import rebel_snapshot
import report_store
import report_timing

INTERVAL = 30
last_poll = {}


def check_rows(board, now, watching):
    """IST estimates at message creation. Never turn a history lookup into an OPEN confirmation."""
    def clock(t):
        return t.astimezone(fx.IST).strftime('%H:%M:%S')
    rows=[]
    if watching:
        due=last_poll.get('due')
        finished=last_poll.get('finished')
        if due and finished and (now-finished).total_seconds()<75:
            last='incomplete' if last_poll.get('failed') else clock(finished)
            soon='~'+clock(due) if due>now else 'due'
        elif not finished:
            last,soon='—','after alert'
        else:
            last,soon='overdue','unavailable'
    else:
        last,soon='—','Idle'
    rows.append(['Closures','30s',last,soon])
    completed=fx._time(board.get('completed_at'))
    if completed and 0<=(now-completed).total_seconds()<600:
        expected=completed+timedelta(minutes=5)
        try:
            status=json.loads((report_timing.ROOT/'top10_scan_status.json').read_bytes())
            duration=float(status['scan_seconds'])
            if fx._time(status['completed_at'])==completed and 0<duration<300:
                start=expected-timedelta(seconds=duration)
                prior=completed-timedelta(seconds=duration)
                rows.append(['Full search','5m',clock(prior),'~'+clock(start) if now<start else 'scheduled'])
        except (OSError,ValueError,KeyError,TypeError):
            pass
        rows.append(['Results' if len(rows)>1 else 'Full search','5m',clock(completed),
                     '~'+clock(expected) if now<expected else 'awaiting results'])
    else:
        rows.append(['Full search','5m','—','unavailable'])
    if board.get('fx_pool'):
        rows[0][0]='Close inbox'
        for row in rows:
            if row[0]=='Full search':row[0]='FX batch'
    pause=report_timing.feed_pause(now)
    if pause:return [['Feed','—','paused',pause]]
    return rows


def next_checks(board, now, watching):
    rows=check_rows(board,now,watching)
    return dict(name="Next checks · IST",value=fx.table(['Check','Every','Last','Next'],rows,(1,2,3)),inline=False)


def path():
    return report_store.QUEUE / "watch" / "active.json"


def load():
    try:
        return json.loads(path().read_bytes())
    except FileNotFoundError:
        return {}


def delivered(report, reported):
    """Called under the tracker's state lock after successful delivery, before queue removal."""
    current = load()
    active = {k:v for k,v in current.items() if k not in reported}
    for key in report.get("fx_keys", [])+report.get("watch_keys", []):
        p = report["masters"][key]
        name, ticket = key.rsplit("_", 1)
        trader = report["traders"][name]
        account = str(trader.get("public_id") or "")
        if key in reported or p.get("status") != "OPEN" or not account.isdecimal() or not ticket.isdecimal():
            continue
        if fx.account_key(account, report["source_updated_at"]) != trader.get("account_key"):
            continue
        info = trader["performance"]
        active[key] = dict(account=account, ticket=ticket, name=name, grade=info["grade"],
                           rank=info["shortlist"], symbol=fx.fx(p["symbol"]), stats=fx.trader_stats(trader),
                           side=p["direction"].upper(), opened=p["opened_at"],
                           risk=p.get("sl_usd"), source=p.get("sl_source"))
    if active != current:
        report_store.atomic_json(path(), active)
        print(f"[FX-WATCH] {len(active)} open tickets", flush=True)


def history(account, board):
    # Same public, read-only trade tab as the scanner. No login or broker connection.
    matches = [row for row in board["leaderboard"] if str(row.get("id")) == account]
    if len(matches) != 1:
        raise ValueError("Watched account unavailable on public leaderboard")
    response = rebel_feed.read_trade_tab(requests, "closedTrades", matches[0], timeout=(4, 8))
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list):
        raise ValueError("Invalid closed trade response")
    return data


def match(watches, rows, now):
    """Only a matching, dated close confirms a ticket. Absence proves nothing."""
    tickets = {w["ticket"]:(key,w) for key,w in watches.items()}
    found = {}
    for raw in rows:
        if not isinstance(raw, dict) or str(raw.get("orderId")) not in tickets:
            continue
        key, w = tickets[str(raw["orderId"])]
        try:
            row = rebel_feed.convert_trade(raw, closed=True)
        except (TypeError, ValueError):
            continue
        closed, opened = fx._time(row["Closed at"]), fx._time(w["opened"])
        if not (opened and closed and opened <= closed <= now):
            continue
        if fx.fx(row["Symbol"]) != w["symbol"] or row["Direction"] != w["side"]:
            continue
        if str(row["Status"]).upper() in ("OPEN","PENDING","CANCELED","CANCELLED","EXPIRED"):
            continue
        found[key] = dict(row, trader=w["name"], rank=w["rank"], symbol=w["symbol"],
                          direction=w["side"], order=w["ticket"], reported_signal=True)
    return found


async def poll(active, cooldown):
    started=datetime.now(timezone.utc)
    failed=set()
    groups = {}
    for key,w in active.items():
        groups.setdefault(w["account"], {})[key] = w
    cached=rebel_snapshot.enabled()
    histories={}
    if cached and groups:
        try:
            histories=rebel_snapshot.read('closures',75)['rows']
        except (OSError,ValueError,KeyError,TypeError,EOFError):
            failed.update(groups)
    # Share one current leaderboard across the batch, without persisting grants.
    board_task = None
    async def check(account, watches, slot):
        nonlocal board_task
        if cached:
            rows=histories.get(account)
            if not isinstance(rows,list):
                failed.add(account)
                return {}
            return match(watches,rows,datetime.now(timezone.utc))
        if time.monotonic() < cooldown.get("until", 0):
            failed.add(account)
            return {}
        try:
            if board_task is None:
                board_task = asyncio.create_task(asyncio.to_thread(rebel_feed.fetch_leaderboard))
            board = await board_task
            await asyncio.sleep(.65 * slot)
            if time.monotonic() < cooldown.get("until", 0):
                failed.add(account)
                return {}
            rows = await asyncio.to_thread(history, account, board)
            return match(watches, rows, datetime.now(timezone.utc))
        except Exception as exc:
            failed.add(account)
            response = getattr(exc,"response",None)
            if getattr(response,"status_code",None)==429:
                delay = response.headers.get("Retry-After","60")
                cooldown["until"] = time.monotonic() + max(30,int(delay) if delay.isdecimal() else 60)
            print(f"[FX-WATCH] History unavailable ({type(exc).__name__}), retaining tickets", flush=True)
            return {}
    results = await asyncio.gather(*(check(a,w,i) for i,(a,w) in enumerate(groups.items())))
    closed = {k:v for group in results for k,v in group.items()}
    finished=datetime.now(timezone.utc)
    due=max(started+timedelta(seconds=INTERVAL),
            finished+timedelta(seconds=max(0,cooldown.get('until',0)-time.monotonic())))
    last_poll.update(due=due,finished=finished,failed=bool(failed))
    print(f"[FX-WATCH] {datetime.now(timezone.utc):%H:%M:%S} UTC · {len(groups)} accounts · "
          f"{len(active)} tickets · {len(closed)} confirmed", flush=True)
    return closed


def enqueue(active, closed, reported):
    # A regular scan could have completed during the network reads.
    live = load()
    closed = {k:v for k,v in closed.items() if k not in reported and live.get(k)==active[k]}
    if not closed:
        return
    now = datetime.now(timezone.utc)
    report_store.enqueue(dict(id=now.strftime("%Y%m%dT%H%M%S%fZ-fast"), source="top10",
        fast_close=True, completed_at=now.isoformat(), masters={}, traders={}, signals=[],
        closed=closed, checked_traders=[], pf_view={"research":True}))


def outcome(row):
    status = str(row.get("Status","")).upper()
    if status in ("CANCELLED","CANCELED","EXPIRED"):
        return status
    try:
        value = Decimal(str(row.get("P/L")).replace(",",""))
        if value.is_finite():
            return "PROFIT" if value>0 else "LOSS" if value<0 else "FLAT"
    except InvalidOperation:
        pass
    return {"WIN":"PROFIT","PROFIT":"PROFIT","LOSS":"LOSS","BREAKEVEN":"FLAT"}.get(status,"UNKNOWN")


def result_cards(closed, active, traders=None):
    rows=[]
    for key,row in closed.items():
        watch=active.get(key,{})
        stamp=fx._time(row.get("Closed at"))
        when=stamp.astimezone(fx.IST).strftime("%H:%M:%S") if stamp else "unknown"
        name,ticket=key.rsplit("_",1)
        symbol=fx.fx(row.get("symbol") or row.get("Symbol"))
        side=row.get("direction") or row.get("Direction")
        stats=watch.get('stats')
        label='At alert'
        if watch.get('source')=='WATCH':label='Watch only'
        trader=(traders or {}).get(name)
        if not stats and trader and (not watch or str(trader.get('public_id'))==watch.get('account')):
            stats=fx.trader_stats(trader)
            label='At scan'
        rows.append([cards.clean(symbol,9),cards.clean(side,12).upper(),watch.get("grade") or "—",
                     outcome(row),when,fx._short_name(name),cards.clean(ticket,24),fx.stats_line(stats,label)])
    output=[]
    for i in range(0,len(rows),20):
        part=rows[i:i+20]
        grid=fx.table(['Pair','Side','Grade','Result','IST'],[r[:5] for r in part]).splitlines()[1:-1]
        lines=[grid[0]]
        for line,(_,_,_,_,_,name,ticket,stats) in zip(grid[1:],part):
            if len(lines)>1:lines.append('')
            lines.extend([line,f"  {name.strip()} · Ticket {ticket}",'  '+stats])
        body='```text\n'+'\n'.join(lines)+'\n```'
        output.append(cards.card('Closed trades',body+'\nRebel trader results only. Check your own position in MT5.',cards.GREY))
    return output
