import json
import csv
import re

transcript_file = r"C:\Users\Dhiraj\.gemini\antigravity-ide\brain\485d9cd2-6311-4b53-8ef1-a21486cb5b2e\.system_generated\logs\transcript_full.jsonl"
output_csv = r"c:\Users\Dhiraj\Documents\Rebel funding\Rebel-funding\trading_journal_aug21_31.csv"

trades = []

with open(transcript_file, 'r', encoding='utf-8') as f:
    for line in f:
        try:
            data = json.loads(line)
            if data.get('type') == 'USER_INPUT' and 'AZALYST PROPFIRM SCANNER' in data.get('content', ''):
                content = data['content']
                lines = content.split('\n')
                
                i = 0
                while i < len(lines):
                    if 'POSITION CLOSED (TRADER:' in lines[i]:
                        trader = lines[i].split('TRADER:')[1].split(')')[0].strip()
                        i += 1
                        date_str = lines[i].strip()
                        i += 1
                        if '---' in lines[i]:
                            i += 1
                        
                        parts = lines[i].strip().split()
                        symbol = parts[0] if len(parts) > 0 else ''
                        direction = parts[1] if len(parts) > 1 else ''
                        i += 1
                        
                        order_num = ""
                        result = ""
                        close_price = ""
                        prop_pl = ""
                        paper_pl = ""
                        worst = ""
                        best = ""
                        
                        while i < len(lines) and 'AZALYST PROPFIRM' not in lines[i] and '---' not in lines[i]:
                            curr_line = lines[i].strip()
                            if curr_line.startswith('Order #'):
                                order_num = curr_line.split(':')[1].strip()
                            elif curr_line.startswith('Result'):
                                result = curr_line.split(':')[1].strip()
                            elif curr_line.startswith('Close Price'):
                                close_price = curr_line.split(':')[1].strip()
                            elif curr_line.startswith('P/L') and not curr_line.startswith('[PAPER]'):
                                prop_pl = curr_line.split(':')[1].strip()
                            elif curr_line.startswith('[PAPER]') and 'closed' in curr_line:
                                if 'Final P/L:' in curr_line:
                                    paper_pl = curr_line.split('Final P/L:')[1].split('(')[0].strip()
                            elif curr_line.startswith('Path while open'):
                                if 'worst:' in curr_line:
                                    worst = curr_line.split('worst:')[1].split('best:')[0].strip()
                                if 'best:' in curr_line:
                                    best = curr_line.split('best:')[1].strip()
                            i += 1
                            
                        trades.append({
                            'Date': date_str,
                            'Trader': trader,
                            'Symbol': symbol,
                            'Direction': direction,
                            'Order #': order_num,
                            'Result': result,
                            'Close Price': close_price,
                            'Prop P/L': prop_pl,
                            'Paper P/L': paper_pl,
                            'Worst Drawdown': worst,
                            'Best Profit': best
                        })
                    else:
                        i += 1
        except Exception as e:
            pass

# Deduplicate by Order # to remove the bot's restart duplicate spam
unique_trades = {}
for t in trades:
    # Some 'UNKNOWN' trades don't have paper P/L. If we later get a version with paper P/L, keep the populated one.
    key = t['Order #']
    if not key:
        continue
    
    if key not in unique_trades:
        unique_trades[key] = t
    else:
        # If the existing one is missing Paper P/L but this one has it, replace it
        if not unique_trades[key]['Paper P/L'] and t['Paper P/L']:
            unique_trades[key] = t

sorted_trades = list(unique_trades.values())

with open(output_csv, 'w', newline='', encoding='utf-8') as f:
    writer = csv.DictWriter(f, fieldnames=['Date', 'Trader', 'Symbol', 'Direction', 'Order #', 'Result', 'Close Price', 'Prop P/L', 'Paper P/L', 'Worst Drawdown', 'Best Profit'])
    writer.writeheader()
    writer.writerows(sorted_trades)

print(f"Successfully extracted {len(sorted_trades)} unique trades to {output_csv}")
