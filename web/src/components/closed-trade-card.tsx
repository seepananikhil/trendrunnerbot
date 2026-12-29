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
  const hasMfe = Number(trade.max_fav || 0) > 0 || Number(trade.mfe_rs || 0) > 0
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
        "p-3.5 rounded-xl border border-border/70 bg-card hover:bg-muted/25 hover:border-border transition-all shadow-2xs space-y-2.5"
      )}
    >
      {/* Row 1: Instrument + Expiry | P&L + Points */}
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-1.5">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="font-bold text-sm text-foreground tracking-tight leading-none" title={rawSym}>
              {opt.name}
            </span>
            {opt.expiry && (
              <span className="px-1.5 py-0.5 rounded-md text-[9.5px] font-mono font-semibold bg-muted/70 text-muted-foreground shrink-0 leading-none">
                {opt.expiry}
              </span>
            )}
          </div>
          {/* Row 2: Borderless Tonal Meta Pills */}
          <div className="flex items-center gap-1.5 flex-wrap text-[10px]">
            <span className={cn(
              "inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[9px] font-bold shrink-0 leading-none",
              isLive ? "bg-emerald-500/12 text-emerald-500" : "bg-sky-500/12 text-sky-400"
            )}>
              <span className={cn("size-1 rounded-full", isLive ? "bg-emerald-500" : "bg-sky-400")} />
              {isLive ? "LIVE" : "PAPER"}
            </span>
            <span className={cn(
              "px-1.5 py-0.5 rounded-md text-[9px] font-bold uppercase shrink-0 leading-none",
              isCall
                ? "bg-emerald-500/12 text-emerald-600 dark:text-emerald-400"
                : "bg-rose-500/12 text-rose-600 dark:text-rose-400"
            )}>
              {trade.side}
            </span>
            <span className={cn(
              "px-1.5 py-0.5 rounded-md text-[9px] font-semibold shrink-0 leading-none",
              isVixTrap
                ? "bg-purple-500/12 text-purple-600 dark:text-purple-400"
                : "bg-muted/70 text-foreground/80"
            )}>
              {strat}
            </span>
            {qtyLabel && (
              <span className="text-muted-foreground font-mono text-[10px] leading-none">{qtyLabel}</span>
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

      {/* Row 3: Borderless Aligned Mini-Grid (Time | Price | Peak MFE) */}
      <div
        className={cn(
          "grid gap-2 px-2.5 py-2 rounded-lg bg-muted/40 font-mono",
          hasMfe ? "grid-cols-3" : "grid-cols-2"
        )}
      >
        <div className="min-w-0" title={trade.exit_reason ? `Exit: ${trade.exit_reason.replace(/_/g, " ")}` : undefined}>
          <div className="text-[9px] font-sans uppercase tracking-wider text-muted-foreground/75">Time</div>
          <div className="text-[11px] font-semibold text-foreground truncate">
            {trade.entry ? String(trade.entry).slice(0, 5) : "—"} → {trade.exit ? String(trade.exit).slice(0, 5) : "Open"}
          </div>
        </div>

        <div className="min-w-0">
          <div className="text-[9px] font-sans uppercase tracking-wider text-muted-foreground/75">Price</div>
          <div className="text-[11px] font-semibold text-foreground truncate">
            {buyPx > 0
              ? `${ledger ? buyPx.toFixed(1) : "₹" + buyPx.toFixed(1)} → ${ledger ? sellPx.toFixed(1) : sellPx > 0 ? "₹" + sellPx.toFixed(1) : "Open"}`
              : "Market"}
          </div>
        </div>

        {hasMfe && (
          <div className="min-w-0 text-right">
            <div className="text-[9px] font-sans uppercase tracking-wider text-muted-foreground/75">Peak (MFE)</div>
            <div className="text-[11px] font-bold text-emerald-500 truncate">
              {Number(trade.mfe_rs || 0) > 0 ? `+₹${Math.round(Number(trade.mfe_rs)).toLocaleString("en-IN")}` : ""}
              {Number(trade.max_fav || 0) > 0 ? `${Number(trade.mfe_rs || 0) > 0 ? " · " : ""}+${Number(trade.max_fav).toFixed(0)}p` : ""}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
