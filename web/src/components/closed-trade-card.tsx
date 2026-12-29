import { cn } from "@/lib/utils"
import { formatOptionParts, formatStrategyLabel } from "@/lib/format-option"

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
    option_entry_price?: number | null
    option_exit_price?: number | null
    max_fav?: number | null
    mfe_rs?: number | null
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
  const rawSym = trade.option || trade.symbol || ""
  const opt = formatOptionParts(rawSym)
  const strat = formatStrategyLabel(setupLabel)
  const isLive = Boolean(trade.mode && trade.mode.toUpperCase().includes("LIVE"))
  const isSensex = rawSym.toUpperCase().includes("SENSEX") || rawSym.toUpperCase().includes("BSESN")
  const lotSize = isSensex ? 20 : 65
  const qtyNum = trade.qty != null ? Number(trade.qty) : null
  const lotsNum = qtyNum != null && qtyNum > 0 ? Math.round((qtyNum / lotSize) * 10) / 10 : null
  const qtyLabel = qtyNum != null
    ? (lotsNum && lotsNum >= 1 ? `${lotsNum}L (${qtyNum} qty)` : `${qtyNum} qty`)
    : null
  return (
    <div
      onClick={onSelect}
      className={cn(
        onSelect && "cursor-pointer",
        "p-3.5 rounded-xl border border-border/70 bg-card hover:bg-muted/25 hover:border-border transition-all shadow-2xs space-y-2"
      )}
    >
      {/* Row 1: Instrument + Expiry + LIVE/PAPER | P&L + Points */}
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className="font-bold text-sm text-foreground tracking-tight leading-none" title={rawSym}>
              {opt.name}
            </span>
            {opt.expiry && (
              <span className="px-1.5 py-0.5 rounded-md text-[9.5px] font-mono font-semibold bg-muted/70 text-muted-foreground shrink-0 leading-none">
                {opt.expiry}
              </span>
            )}
            <span className={cn(
              "inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[9px] font-bold shrink-0 leading-none",
              isLive ? "bg-emerald-500/12 text-emerald-500" : "bg-sky-500/12 text-sky-400"
            )}>
              <span className={cn("size-1 rounded-full", isLive ? "bg-emerald-500" : "bg-sky-400")} />
              {isLive ? "LIVE" : "PAPER"}
            </span>
          </div>
          {/* Row 2: Strategy + Lots (qty) */}
          <div className="flex items-center gap-1.5 flex-wrap text-[11px] text-muted-foreground">
            <span className={cn(
              "font-medium leading-none",
              isVixTrap ? "text-purple-500 dark:text-purple-400" : "text-foreground/75"
            )}>
              {strat}
            </span>
            {qtyLabel && (
              <>
                <span className="opacity-40">·</span>
                <span className="font-mono text-[10px] leading-none">{qtyLabel}</span>
              </>
            )}
          </div>
        </div>

        <div className="text-right shrink-0">
          <div className={cn(
            "text-base font-black font-mono tracking-tight leading-tight",
            isProfitable ? "text-emerald-500 dark:text-emerald-400" : "text-rose-500 dark:text-rose-400"
          )}>
            {amount}
          </div>
          <div className={cn(
            "text-[11px] font-bold font-mono",
            isProfitable ? "text-emerald-600/80 dark:text-emerald-400/80" : "text-rose-600/80 dark:text-rose-400/80"
          )}>
            {pts >= 0 ? `+${pts.toFixed(1)}` : pts.toFixed(1)} pts
          </div>
        </div>
      </div>

      {/* Row 3: Clean 2-Line Footer (Time + Option Price | Spot) */}
      <div className="px-2.5 py-2 rounded-lg bg-muted/40 font-mono text-[11px] space-y-1">
        <div className="flex items-center justify-between gap-2">
          <span
            className="text-muted-foreground whitespace-nowrap"
            title={trade.exit_reason ? `Exit: ${trade.exit_reason.replace(/_/g, " ")}` : undefined}
          >
            {trade.entry ? String(trade.entry).slice(0, 5) : "—"}
            <span className="mx-1 opacity-50">→</span>
            {trade.exit ? String(trade.exit).slice(0, 5) : "Open"}
          </span>

          <span className="text-foreground font-semibold whitespace-nowrap">
            {Number(trade.option_entry_price || 0) > 0 ? (
              <>
                ₹{Number(trade.option_entry_price).toFixed(1)}
                <span className="mx-1 opacity-40 font-normal">→</span>
                {Number(trade.option_exit_price || 0) > 0 ? `₹${Number(trade.option_exit_price).toFixed(1)}` : "Open"}
              </>
            ) : buyPx > 0 ? (
              <>
                {ledger ? buyPx.toFixed(1) : "₹" + buyPx.toFixed(1)}
                <span className="mx-1 opacity-40 font-normal">→</span>
                {ledger ? sellPx.toFixed(1) : sellPx > 0 ? "₹" + sellPx.toFixed(1) : "Open"}
              </>
            ) : (
              "Market"
            )}
          </span>
        </div>

        {Number(trade.option_entry_price || 0) > 0 && buyPx > 0 && (
          <div className="flex items-center justify-between gap-2 text-[10px] text-muted-foreground pt-1 border-t border-border/30">
            <span className="font-sans uppercase tracking-wider text-[9px] opacity-80">Spot</span>
            <span className="whitespace-nowrap">
              {buyPx.toFixed(1)}
              <span className="mx-1 opacity-40">→</span>
              {sellPx > 0 ? sellPx.toFixed(1) : "Open"}
            </span>
          </div>
        )}
      </div>
    </div>
  )
}
