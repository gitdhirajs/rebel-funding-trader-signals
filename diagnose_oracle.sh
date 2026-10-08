#!/bin/bash
# ============================================================
#  RebelGOAT Oracle Diagnostic Script
#  Run this on your Oracle server via SSH:
#    bash diagnose_oracle.sh
# ============================================================

echo ""
echo "========================================================"
echo "  RebelGOAT — Oracle Bridge Diagnostic"
echo "========================================================"

# --- 1. Is the Python scraper running? ---
echo ""
echo "[1] Python scraper process..."
if pgrep -fa "live_signals_scraper" > /dev/null; then
    echo "    ? Scraper IS running"
    pgrep -fa "live_signals_scraper"
else
    echo "    ? Scraper is NOT running"
fi

# --- 2. Is MT4 (Wine) running? ---
echo ""
echo "[2] MT4 / Wine terminal process..."
if pgrep -fa "terminal.exe\|terminal64.exe\|metatrader" > /dev/null; then
    echo "    ? MT4 terminal IS running"
    pgrep -fa "terminal.exe\|terminal64.exe\|metatrader"
else
    echo "    ? MT4 terminal is NOT running (wine terminal.exe is not active)"
fi

# --- 3. MT4_FILES_DIR env variable ---
echo ""
echo "[3] MT4_FILES_DIR environment variable..."
if [ -z "$MT4_FILES_DIR" ]; then
    echo "    ? MT4_FILES_DIR is NOT set — Python will write to the current directory instead!"
    echo "    Set it with:"
    echo "    export MT4_FILES_DIR=\"\$HOME/.wine/drive_c/Program Files (x86)/MetaTrader 4/MQL4/Files\""
else
    echo "    ? MT4_FILES_DIR = $MT4_FILES_DIR"
    if [ -d "$MT4_FILES_DIR" ]; then
        echo "    ? Directory EXISTS"
    else
        echo "    ? Directory does NOT exist — path is wrong!"
        echo "    Searching for the actual Files directory..."
        find ~/.wine -type d -name "Files" 2>/dev/null | grep -i "MQL4"
    fi
fi

# --- 4. Find actual MT4 Files directory ---
echo ""
echo "[4] Searching for MT4 MQL4/Files directory in Wine..."
FOUND=$(find ~/.wine -type d -name "Files" 2>/dev/null | grep -i "MQL4" | head -5)
if [ -n "$FOUND" ]; then
    echo "    ? Found:"
    echo "$FOUND" | while read line; do echo "       $line"; done
else
    echo "    ? Could not find MQL4/Files anywhere in ~/.wine"
    echo "    Searching ALL Files dirs..."
    find ~/.wine -type d -name "Files" 2>/dev/null | head -10
fi

# --- 5. Check commands.csv and account_state.csv ---
echo ""
echo "[5] Checking bridge CSV files..."

# In MT4_FILES_DIR
if [ -n "$MT4_FILES_DIR" ]; then
    CMD_FILE="$MT4_FILES_DIR/commands.csv"
    STATE_FILE="$MT4_FILES_DIR/account_state.csv"
    
    if [ -f "$CMD_FILE" ]; then
        echo "    ? commands.csv exists in MT4_FILES_DIR:"
        echo "       Content: $(cat "$CMD_FILE")"
        echo "       Modified: $(stat -c '%y' "$CMD_FILE")"
    else
        echo "    ? commands.csv does NOT exist in MT4_FILES_DIR"
    fi
    
    if [ -f "$STATE_FILE" ]; then
        echo "    ? account_state.csv exists (MT4 EA is writing):"
        head -3 "$STATE_FILE"
        echo "       Modified: $(stat -c '%y' "$STATE_FILE")"
    else
        echo "    ? account_state.csv does NOT exist — EA is NOT writing (not running or not attached)"
    fi
fi

# Also check current working directory
echo ""
echo "    Checking current dir for CSV files..."
ls -la *.csv 2>/dev/null || echo "    No .csv files in current dir"

# --- 6. Check executor_state.json ---
echo ""
echo "[6] executor_state.json (Python state)..."
if [ -f "executor_state.json" ]; then
    echo "    ? Found:"
    cat executor_state.json
else
    echo "    ? Not found in current dir"
fi

# --- 7. Recent Python logs (if using nohup) ---
echo ""
echo "[7] Recent scraper output..."
if [ -f "nohup.out" ]; then
    echo "    Last 30 lines of nohup.out:"
    echo "    ---"
    tail -30 nohup.out
else
    echo "    No nohup.out found — check your logs manually"
fi

# --- 8. Check if DRY_RUN is accidentally enabled ---
echo ""
echo "[8] DRY_RUN variable..."
if [ "$DRY_RUN" = "true" ]; then
    echo "    ? DRY_RUN=true — trades are being SIMULATED, not sent to MT4!"
else
    echo "    ? DRY_RUN is off (real trades will be sent)"
fi

# --- 9. Firewall / AutoTrading note ---
echo ""
echo "[9] MT4 EA checklist (manual check needed in VNC):"
echo "    [ ] EA attached to a chart (any chart — e.g., EURUSD M1)"
echo "    [ ] AutoTrading button enabled (top toolbar, green)"
echo "    [ ] EA 'Allow live trading' checkbox ticked in EA settings"
echo "    [ ] EA 'Allow DLL imports' if needed"

echo ""
echo "========================================================"
echo "  Diagnostic complete. Share the output above."
echo "========================================================"
