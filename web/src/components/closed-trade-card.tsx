import { cn } from "@/lib/utils"

type Props = {
  trade: {
    side?: string
    option?: string
    symbol?: string
    mode?: string
    entry?: string
    exit?: string
    qty?: number | null
    exit_reason?: string
  }
  setupLabel: string
  isCall: boolean
  isVixTrap?: boolean
  amount: string
  isProfitable: boolean
  pts: number
  buyPx: number
  sellPx: number
  ledger?: boolean
  onSelect?: () => void
}

export function ClosedTradeCard({
  trade, setupLabel, isCall, isVixTrap, amount, isProfitable, pts, buyPx, sellPx, ledger, onSelect,
}: Props) {
  return (
    <div
      onClick={onSelect}
      className={cn(onSelect && "cursor-pointer", "p-3 rounded-xl border border-border/70 bg-card hover:bg-muted/40 hover:border-border transition-all shadow-xs space-y-2.5")}
    >
      {/* Top Row: Side & Contract + Big Highlighted P&L */}
      <div className="flex items-start justify-between gap-2">
        <div className="space-y-1 min-w-0">
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className={`px-1.5 py-0.5 rounded text-[9.5px] font-bold uppercase tracking-wider ${
              isCall
                ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border border-emerald-500/25"
                : "bg-rose-500/15 text-rose-600 dark:text-rose-400 border border-rose-500/25"
            }`}>
              {trade.side}
            </span>
            <span className="font-bold text-xs text-foreground font-sans">
              {trade.option || trade.symbol}
            </span>
            <span className={cn(
              "px-1.5 py-0.2 rounded text-[9px] font-bold uppercase tracking-wider shrink-0",
              isVixTrap
                ? "bg-purple-500/15 text-purple-600 dark:text-purple-400 border border-purple-500/25"
                : "bg-sky-500/15 text-sky-600 dark:text-sky-400 border border-sky-500/25"
            )}>
              {setupLabel}
            </span>
            {trade.mode && trade.mode.toUpperCase().includes("LIVE") ? (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.2 rounded text-[9px] font-bold bg-emerald-500/15 text-emerald-500 border border-emerald-500/30 shrink-0">
                <span className="size-1 rounded-full bg-emerald-500" />
                LIVE
              </span>
            ) : (
              <span className="px-1.5 py-0.2 rounded text-[9px] font-semibold bg-amber-500/15 text-amber-500 border border-amber-500/30 shrink-0">
                PAPER
              </span>
            )}
          </div>
          <div className="text-[10px] text-muted-foreground font-mono">
            {trade.entry || (ledger ? "—" : "09:30")} ➔ {trade.exit || (ledger ? "—" : "15:15")}
            {trade.qty != null && ` · ${trade.qty} Qty`}
          </div>
        </div>

        {/* Highlighted PnL & Sub-Points */}
        <div className="text-right shrink-0">
          <div className={`text-sm sm:text-base font-black font-mono tracking-tight ${
            isProfitable ? "text-emerald-500 dark:text-emerald-400" : "text-rose-500 dark:text-rose-400"
          }`}>
            {amount}
          </div>
          <div className={`text-[11px] font-bold font-mono ${
            isProfitable ? "text-emerald-600/80 dark:text-emerald-400/80" : "text-rose-600/80 dark:text-rose-400/80"
          }`}>
            {pts >= 0 ? `+${pts.toFixed(1)}` : pts.toFixed(1)} pts
          </div>
        </div>
      </div>

      {/* Bottom Row: Clean Price Flow & Exit Reason Badge */}
      <div className="flex flex-wrap gap-1 items-center justify-between pt-1 border-t border-border/40 text-[11px] font-mono">
        {buyPx > 0 ? (
          <div className="flex items-center gap-1.5">
            <span className="text-[10px] uppercase font-semibold text-muted-foreground tracking-wider">{ledger ? "Entry → exit" : "Price"}</span>
            <span className="font-bold text-foreground">{ledger ? buyPx.toFixed(2) : "₹"+buyPx.toFixed(1)}</span>
            <span className="text-muted-foreground/60 text-[10px]">➔</span>
            <span className="font-bold text-foreground">{ledger ? sellPx.toFixed(2) : sellPx > 0 ? `₹${sellPx.toFixed(1)}` : "Open"}</span>
          </div>
        ) : (
          <span className="text-[10px] text-muted-foreground">Market Price</span>
        )}

        {trade.exit_reason && (
          <span className="px-1.5 py-0.2 rounded bg-muted text-muted-foreground font-sans text-[9px] uppercase tracking-wider">
            {trade.exit_reason.replace(/_/g, " ")}
          </span>
        )}
      </div>
    </div>
  )
}
