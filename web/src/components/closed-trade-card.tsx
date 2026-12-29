import { Clock } from "lucide-react"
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
    option_pnl_points?: number | null
    spot_at_entry?: number | null
    nifty_in?: number | null
    nifty_out?: number | null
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
  const optIn = Number(trade.option_entry_price || 0)
  const optOut = Number(trade.option_exit_price || 0)
  const optPtsVal =
    trade.option_pnl_points != null && Number.isFinite(Number(trade.option_pnl_points))
      ? Number(trade.option_pnl_points)
      : optIn > 0 && optOut > 0
      ? optOut - optIn
      : null
  const fmtSigned = (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}`
  return (
    <div
      onClick={onSelect}
      className={cn(
        onSelect && "cursor-pointer",
        "px-3.5 py-3 rounded-xl border border-border/70 bg-card hover:bg-muted/20 hover:border-border transition-all shadow-2xs space-y-2.5 overflow-hidden"
      )}
    >
      {/* Row 1 & Row 2: Instrument + Expiry + LIVE/PAPER | P&L, Strategy · Lots | Opt Pts (+Spot Pts) */}
      <div className="space-y-1">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-1.5 min-w-0 flex-wrap">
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
              <span className={cn("size-1.5 rounded-full", isLive ? "bg-emerald-500" : "bg-sky-400")} />
              {isLive ? "LIVE" : "PAPER"}
            </span>
          </div>

          <div className={cn(
            "text-base font-black font-mono tracking-tight leading-none shrink-0",
            isProfitable ? "text-emerald-500 dark:text-emerald-400" : "text-rose-500 dark:text-rose-400"
          )}>
            {amount}
          </div>
        </div>

        <div className="flex items-center justify-between gap-2 text-[10.5px]">
          <div className="flex items-center gap-1.5 text-muted-foreground min-w-0">
            <span className={cn(
              "font-medium truncate",
              isVixTrap ? "text-purple-500 dark:text-purple-400" : "text-foreground/75"
            )}>
              {strat}
            </span>
            {qtyLabel && (
              <>
                <span className="opacity-40">·</span>
                <span className="font-mono text-[10.5px] whitespace-nowrap">{qtyLabel}</span>
              </>
            )}
          </div>

          <div className="flex items-center gap-1.5 font-mono text-[11px] shrink-0">
            {optPtsVal != null ? (
              <>
                <span className={cn(
                  "font-semibold",
                  optPtsVal >= 0 ? "text-emerald-500/90 dark:text-emerald-400/90" : "text-rose-500/90 dark:text-rose-400/90"
                )}>
                  {fmtSigned(optPtsVal)} pts
                </span>
                <span className="text-[10px] text-muted-foreground">
                  ({fmtSigned(pts)})
                </span>
              </>
            ) : (
              <span className={cn(
                "font-semibold",
                isProfitable ? "text-emerald-500/90 dark:text-emerald-400/90" : "text-rose-500/90 dark:text-rose-400/90"
              )}>
                {fmtSigned(pts)} pts
              </span>
            )}
          </div>
        </div>
      </div>

      {/* Divider + Row 3: Time | Option Price, then Spot right below Time */}
      {(() => {
        const spotIn = ledger ? buyPx : Number(trade.spot_at_entry || trade.nifty_in || 0)
        const spotOut = ledger ? sellPx : Number(trade.nifty_out || 0)
        const hasSpot = spotIn > 1000
        return (
          <div className="pt-2 border-t border-border/50 font-mono text-[10.5px] space-y-1">
            <div className="flex items-center justify-between gap-2">
              <span
                className="inline-flex items-center gap-1 text-muted-foreground whitespace-nowrap"
                title={trade.exit_reason ? `Exit: ${trade.exit_reason.replace(/_/g, " ")}` : undefined}
              >
                <Clock className="size-3 opacity-60 shrink-0" />
                <span className="text-foreground/90 font-medium">{trade.entry ? String(trade.entry).slice(0, 5) : "—"}</span>
                <span className="opacity-45">→</span>
                <span className="text-foreground/90 font-medium">{trade.exit ? String(trade.exit).slice(0, 5) : "Open"}</span>
              </span>

              {optIn > 0 ? (
                <span className="text-foreground font-semibold whitespace-nowrap">
                  ₹{optIn.toFixed(1)}
                  <span className="mx-1 opacity-40 font-normal">→</span>
                  {optOut > 0 ? `₹${optOut.toFixed(1)}` : "Open"}
                </span>
              ) : buyPx > 0 && !ledger ? (
                <span className="text-foreground font-semibold whitespace-nowrap">
                  ₹{buyPx.toFixed(1)}
                  <span className="mx-1 opacity-40 font-normal">→</span>
                  {sellPx > 0 ? `₹${sellPx.toFixed(1)}` : "Open"}
                </span>
              ) : null}
            </div>

            {hasSpot && (
              <div className="flex items-center gap-1.5 text-[10px] text-muted-foreground">
                <span className="font-sans uppercase tracking-wider text-[9px] opacity-75">Spot</span>
                <span className="whitespace-nowrap">
                  {spotIn.toFixed(1)}
                  <span className="mx-1 opacity-45">→</span>
                  {spotOut > 0 ? spotOut.toFixed(1) : "Open"}
                </span>
              </div>
            )}
          </div>
        )
      })()}
    </div>
  )
}
