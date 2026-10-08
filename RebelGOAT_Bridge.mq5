//+------------------------------------------------------------------+
//|                                            RebelGOAT_Bridge.mq5  |
//|                                                    Rebel Funding  |
//|              MQL5 port — works with MetaTrader 5 terminal         |
//+------------------------------------------------------------------+
#property copyright "Rebel Funding"
#property link      ""
#property version   "2.00"

#include <Trade\Trade.mqh>

CTrade trade;

input string CommandFileName  = "commands.csv";
input string StateFileName    = "account_state.csv";
input int    TimerInterval    = 1;
input int    Slippage         = 3;

string lastProcessedCommandId = "";

int OnInit()
{
   trade.SetDeviationInPoints(Slippage);
   EventSetTimer(TimerInterval);
   Print("RebelGOAT Bridge EA v2 (MQL5) Started.");
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   Print("RebelGOAT Bridge EA v2 (MQL5) Stopped.");
}

void OnTimer()
{
   WriteAccountState();
   ReadAndExecuteCommands();
}

void WriteAccountState()
{
   int handle = FileOpen(StateFileName, FILE_WRITE|FILE_CSV|FILE_ANSI, ",");
   if(handle == INVALID_HANDLE) return;

   FileWrite(handle, "Balance", "Equity", "Margin", "FreeMargin");
   FileWrite(handle,
             AccountInfoDouble(ACCOUNT_BALANCE),
             AccountInfoDouble(ACCOUNT_EQUITY),
             AccountInfoDouble(ACCOUNT_MARGIN),
             AccountInfoDouble(ACCOUNT_FREEMARGIN));

   FileWrite(handle, "---POSITIONS---");
   FileWrite(handle, "Ticket","Symbol","Type","Lots","OpenPrice","CurrentPrice","Profit");

   int total = PositionsTotal();
   for(int i = 0; i < total; i++)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(!PositionSelectByTicket(ticket)) continue;
      FileWrite(handle,
                (long)ticket,
                PositionGetString(POSITION_SYMBOL),
                (int)PositionGetInteger(POSITION_TYPE),
                PositionGetDouble(POSITION_VOLUME),
                PositionGetDouble(POSITION_PRICE_OPEN),
                PositionGetDouble(POSITION_PRICE_CURRENT),
                PositionGetDouble(POSITION_PROFIT));
   }
   FileClose(handle);
}

void ReadAndExecuteCommands()
{
   int handle = FileOpen(CommandFileName, FILE_READ|FILE_CSV|FILE_ANSI, ",");
   if(handle == INVALID_HANDLE) return;

   string cmdId     = FileReadString(handle);
   string action    = FileReadString(handle);
   string symbol    = FileReadString(handle);
   string direction = FileReadString(handle);
   double lots      = StringToDouble(FileReadString(handle));
   FileClose(handle);

   if(cmdId == "" || cmdId == lastProcessedCommandId || action == "ACK") return;

   Print("Command: ", cmdId, " | ", action, " | ", symbol, " | ", direction, " | ", lots);

   if(action == "OPEN")
   {
      if(direction == "BUY")
      {
         double ask = SymbolInfoDouble(symbol, SYMBOL_ASK);
         if(!trade.Buy(lots, symbol, ask, 0, 0, "RebelGOAT"))
            Print("BUY failed — retcode:", trade.ResultRetcode(), " ", trade.ResultComment());
         else
            Print("BUY OK — ticket:", trade.ResultOrder());
      }
      else if(direction == "SELL")
      {
         double bid = SymbolInfoDouble(symbol, SYMBOL_BID);
         if(!trade.Sell(lots, symbol, bid, 0, 0, "RebelGOAT"))
            Print("SELL failed — retcode:", trade.ResultRetcode(), " ", trade.ResultComment());
         else
            Print("SELL OK — ticket:", trade.ResultOrder());
      }
   }
   else if(action == "CLOSE")
   {
      int ptype_target = (direction == "BUY") ? POSITION_TYPE_BUY : POSITION_TYPE_SELL;
      int total = PositionsTotal();
      for(int i = total-1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);
         if(ticket == 0) continue;
         if(!PositionSelectByTicket(ticket)) continue;
         if(PositionGetString(POSITION_SYMBOL) == symbol &&
            (int)PositionGetInteger(POSITION_TYPE) == ptype_target)
         {
            if(!trade.PositionClose(ticket, Slippage))
               Print("Close failed — ticket:", ticket, " retcode:", trade.ResultRetcode());
            else
               Print("Closed OK — ticket:", ticket);
         }
      }
   }

   lastProcessedCommandId = cmdId;

   int h = FileOpen(CommandFileName, FILE_WRITE|FILE_CSV|FILE_ANSI, ",");
   if(h != INVALID_HANDLE)
   {
      FileWrite(h, cmdId, "ACK", symbol, direction, lots);
      FileClose(h);
   }
}
