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
  return (
    <div
      onClick={onSelect}
      className={cn(
        onSelect && "cursor-pointer",
        "p-3 rounded-xl border border-border/70 bg-card hover:bg-muted/30 hover:border-border transition-all shadow-2xs space-y-2"
      )}
    >
      {/* Row 1: Instrument Name + Expiry Pill | Right-Aligned P&L */}
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0 space-y-1">
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className="font-bold text-sm text-foreground tracking-tight leading-tight" title={rawSym}>
              {opt.name}
            </span>
            {opt.expiry && (
              <span className="px-1.5 py-0.5 rounded text-[9px] font-mono font-semibold bg-muted text-muted-foreground border border-border/60 shrink-0">
                {opt.expiry}
              </span>
            )}
          </div>
          {/* Row 2: Mode · Side · Strategy · Qty · Time */}
          <div className="flex items-center gap-1.5 flex-wrap text-[10px]">
            {isLive ? (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[9px] font-bold bg-emerald-500/15 text-emerald-500 border border-emerald-500/30 shrink-0">
                <span className="size-1 rounded-full bg-emerald-500" />
                LIVE
              </span>
            ) : (
              <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-sky-500/15 text-sky-400 border border-sky-500/30 shrink-0">
                PAPER
              </span>
            )}
            <span className={cn(
              "px-1.5 py-0.5 rounded text-[9px] font-bold uppercase shrink-0",
              isCall
                ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border border-emerald-500/25"
                : "bg-rose-500/15 text-rose-600 dark:text-rose-400 border border-rose-500/25"
            )}>
              {trade.side}
            </span>
            <span className={cn(
              "px-1.5 py-0.5 rounded text-[9px] font-semibold shrink-0",
              isVixTrap
                ? "bg-purple-500/15 text-purple-600 dark:text-purple-400 border border-purple-500/25"
                : "bg-muted text-foreground/80 border border-border/60"
            )}>
              {strat}
            </span>
            {trade.qty != null && (
              <span className="text-muted-foreground font-mono">{trade.qty} qty</span>
            )}
            <span className="text-muted-foreground/50">·</span>
            <span className="text-muted-foreground font-mono">
              {trade.entry ? String(trade.entry).slice(0, 5) : "—"} → {trade.exit ? String(trade.exit).slice(0, 5) : "Open"}
            </span>
          </div>
        </div>

        <div className="text-right shrink-0">
          <div className={`text-base font-black font-mono tracking-tight leading-tight ${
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

      {/* Row 3: Price Flow + Exit Reason */}
      <div className="flex flex-wrap gap-1 items-center justify-between px-2 py-1.5 rounded-lg bg-muted/40 border border-border/50 text-[11px] font-mono">
        {buyPx > 0 ? (
          <div className="flex items-center gap-1">
            <span className="font-bold text-foreground">{ledger ? buyPx.toFixed(2) : "₹"+buyPx.toFixed(1)}</span>
            <span className="text-muted-foreground/60 text-[10px]">→</span>
            <span className="font-bold text-foreground">{ledger ? sellPx.toFixed(2) : sellPx > 0 ? `₹${sellPx.toFixed(1)}` : "Open"}</span>
          </div>
        ) : (
          <span className="text-[10px] text-muted-foreground">Market Price</span>
        )}

        {(Number(trade.max_fav || 0) > 0 || Number(trade.mfe_rs || 0) > 0) && (
          <span className="px-1.5 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/25 text-emerald-500 font-mono text-[9px] font-semibold">
            MFE
            {Number(trade.mfe_rs || 0) > 0 ? ` +₹${Math.round(Number(trade.mfe_rs)).toLocaleString("en-IN")}` : ""}
            {Number(trade.max_fav || 0) > 0 ? ` (+${Number(trade.max_fav).toFixed(1)} pt)` : ""}
          </span>
        )}

        {trade.exit_reason && (
          <span className="px-1.5 py-0.5 rounded bg-background/80 border border-border/60 text-muted-foreground font-sans text-[9px] font-semibold uppercase tracking-wider">
            {trade.exit_reason.replace(/_/g, " ")}
          </span>
        )}
      </div>
    </div>
  )
}
