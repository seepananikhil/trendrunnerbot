import { useState, useMemo, useCallback, useEffect, useRef } from "react"
import { cn } from "@/lib/utils"
import { toast } from "sonner"
import {
  Radio,
  Clock,
  Target,
  X,
  Minus,
  GripVertical,
  LogOut,
  ShieldCheck,
  ShieldAlert,
  Zap,

  TrendingUp,
  Loader2,
  PanelRightClose,
  Maximize2,
  ArrowUpRight,
  ArrowDownRight,
  ChevronDown,
  Check,
  Terminal,
} from "lucide-react"
import { CandleChart } from "@/components/candle-chart"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  fmtRs,
  pnlClass,
  postJSON,
  usePoll,
  type DayData,
  type OptionTrade,
  type RuleTrade,
} from "@/lib/api"
import { useStatus } from "@/lib/status"

function toRuleTrade(trade: OptionTrade): RuleTrade {
  const slNum = Number(trade.sl)
  const tgtNum = Number(trade.target)
  const entryPx = Number(trade.spot_at_entry || trade.nifty_in || trade.buy_price) || 0
  const exitPx = Number(trade.nifty_out || trade.sell_price) || 0
  const pnlPts = Number(trade.nifty_points ?? trade.pnl_points ?? 0) || 0
  const entryStr = String(trade.entry || (trade as any).entry_time || "09:15").slice(0, 5)
  const exitStr = trade.exit ? String(trade.exit).slice(0, 5) : ""
  return {
    side: trade.side || "CALL",
    entry: entryStr,
    entry_price: entryPx,
    sl: !Number.isNaN(slNum) && Number.isFinite(slNum) && slNum > 0 ? slNum : Number.NaN,
    target: !Number.isNaN(tgtNum) && Number.isFinite(tgtNum) && tgtNum > 0 ? tgtNum : Number.NaN,
    exit: exitStr,
    exit_price: exitPx,
    reason: trade.exit_reason || (trade.is_open ? "open" : ""),
    pnl_points: pnlPts,
    setup: trade.trigger_label || trade.strategy,
  }
}


// ----------------------------------------------------------------------
// Dedicated Interactive Active Trade Card Component with Direct TP & TL
// ----------------------------------------------------------------------
function ActiveTradeCard({
  trade,
  onUpdateTpTl,
  onSquareOff,
}: {
  trade: OptionTrade
  onUpdateTpTl: (trade: OptionTrade, tp: number, tl: number) => Promise<void>
  onSquareOff: (trade: OptionTrade) => void
}) {
  const sym = trade.option || trade.symbol
  const isSensex = (trade.symbol || trade.option || "").toUpperCase().includes("SENSEX")
  const [tpVal, setTpVal] = useState<number>(() => trade.tp_pts || 0)
  const [tlVal, setTlVal] = useState<number>(() => trade.tl_pts || 0)
  const [isBusy, setIsBusy] = useState(false)
  const [justSaved, setJustSaved] = useState(false)

  // Sync with live trades polling updates
  useEffect(() => {
    if (trade.tp_pts !== undefined) setTpVal(trade.tp_pts || 0)
    if (trade.tl_pts !== undefined) setTlVal(trade.tl_pts || 0)
  }, [trade.tp_pts, trade.tl_pts])

  const pnl = trade.option_pnl_rs ?? trade.pnl_rs ?? (trade.futures_pnl_rs ?? 0)
  const pts = trade.nifty_points ?? trade.pnl_points ?? 0
  const isProfitable = pnl >= 0
  const isIndexSetup = Boolean(trade.spot_at_entry || trade.nifty_in)
  const entryPx = Number((isIndexSetup ? (trade.spot_at_entry || trade.nifty_in) : trade.buy_price) || trade.spot_at_entry || trade.nifty_in || trade.buy_price || 0)
  const curLtp = Number((isIndexSetup ? (trade.nifty_out || (entryPx ? (trade.side === "CALL" || trade.side === "BUY" ? entryPx + pts : entryPx - pts) : 0)) : trade.sell_price) || trade.sell_price || trade.nifty_out || (entryPx ? entryPx + pts : 0))

  const targetPx = tpVal > 0 && entryPx > 0 ? (entryPx + tpVal).toFixed(1) : null
  const stopPx = tlVal > 0 && entryPx > 0 ? Math.max(0.05, entryPx - tlVal).toFixed(1) : null

  const handleSave = async (newTp = tpVal, newTl = tlVal) => {
    setIsBusy(true)
    try {
      await onUpdateTpTl(trade, newTp, newTl)
      setJustSaved(true)
      setTimeout(() => setJustSaved(false), 2000)
    } finally {
      setIsBusy(false)
    }
  }

  const tpPresets = isSensex ? [40, 80, 120, 200] : [10, 20, 30, 50]
  const tlPresets = isSensex ? [20, 40, 60, 100] : [5, 10, 15, 25]

  return (
    <div className="p-3 rounded-lg border border-border bg-card shadow-2xs hover:border-border/80 transition-all space-y-2.5">
      {/* Header: Option Symbol + Side Badge + Realtime PnL + Square Off */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-1.5 min-w-0">
          <span className="font-bold text-xs text-foreground truncate font-sans">
            {sym}
          </span>
          {trade.mode && trade.mode.toUpperCase().includes("LIVE") ? (
            <span className="inline-flex items-center gap-1 px-1.5 py-0.2 rounded text-[9px] font-bold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30 shrink-0">
              <span className="size-1 rounded-full bg-emerald-400 animate-pulse" />
              LIVE
            </span>
          ) : (
            <span className="px-1.5 py-0.2 rounded text-[9px] font-semibold bg-amber-500/15 text-amber-400 border border-amber-500/30 shrink-0">
              PAPER
            </span>
          )}
          <span
            className={`px-1.5 py-0.2 rounded text-[10px] font-bold uppercase shrink-0 ${
              trade.side === "CALL" || trade.side === "BUY"
                ? "bg-emerald-100 text-emerald-800 border border-emerald-300 dark:bg-emerald-950 dark:text-emerald-400 dark:border-emerald-600/40"
                : "bg-rose-100 text-rose-800 border border-rose-300 dark:bg-rose-950 dark:text-rose-400 dark:border-rose-600/40"
            }`}
          >
            {trade.side}
          </span>
          <span className="text-[10px] text-muted-foreground font-mono">
            ({trade.qty || 1} qty)
          </span>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <div className="text-right">
            <div className={`text-sm sm:text-base font-black font-mono tracking-tight ${isProfitable ? "text-emerald-500 dark:text-emerald-400" : "text-rose-500 dark:text-rose-400"}`}>
              {isProfitable ? "+" : ""}{fmtRs(pnl)}
            </div>
            <div className={`text-[11px] font-bold font-mono ${isProfitable ? "text-emerald-600/80 dark:text-emerald-400/80" : "text-rose-600/80 dark:text-rose-400/80"}`}>
              {pts >= 0 ? `+${pts.toFixed(1)}` : pts.toFixed(1)} pts
            </div>
          </div>

          <Button
            variant="outline"
            size="sm"
            className="h-6 text-[10px] px-2 border-rose-400/50 text-rose-700 hover:bg-rose-50 hover:text-rose-800 dark:border-rose-500/40 dark:text-rose-400 font-semibold cursor-pointer"
            onClick={() => onSquareOff(trade)}
            title="Square Off Position Immediately"
          >
            Square Off
          </Button>
        </div>
      </div>

      {/* Clean Traded Price Summary Row */}
      <div className="flex items-center justify-between p-2 rounded-lg bg-muted/40 border border-border/50 text-[11px] font-mono">
        <div className="flex items-center gap-1.5">
          <span className="text-[10px] uppercase font-semibold text-muted-foreground tracking-wider">Price</span>
          <span className="font-bold text-foreground">
            {Number(trade.buy_price || 0) > 0 ? `₹${Number(trade.buy_price).toFixed(1)}` : (entryPx > 0 ? `₹${entryPx.toFixed(1)}` : "--")}
          </span>
          <span className="text-muted-foreground/60 text-[10px]">➔</span>
          <span className="font-bold text-foreground">
            {curLtp > 0 ? `₹${curLtp.toFixed(1)}` : "--"}
          </span>
        </div>
        <span className="text-[10px] text-muted-foreground">{trade.entry || "09:30"}</span>
      </div>

      {/* Interactive Bracket Inputs: TP & TL */}
      <div className="space-y-1.5 pt-0.5">
        <div className="flex items-center justify-between">
          <span className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground flex items-center gap-1">
            <Zap className="w-3 h-3 text-amber-500" /> Bracket Targets
          </span>
          {justSaved && (
            <span className="text-[10px] font-bold text-emerald-600 dark:text-emerald-400 flex items-center gap-0.5 animate-fadeIn">
              <Check className="w-3 h-3" /> Saved
            </span>
          )}
        </div>

        <div className="grid grid-cols-2 gap-2">
          {/* Target Profit (TP) */}
          <div className="p-1.5 rounded-md bg-emerald-500/5 border border-emerald-500/30 space-y-1">
            <div className="flex items-center justify-between">
              <span className="text-[10px] font-bold text-emerald-600 dark:text-emerald-400 uppercase">
                TP (Target)
              </span>
              {targetPx && (
                <span className="text-[10px] font-mono text-emerald-600 dark:text-emerald-400 font-bold" title={`Target Price: ₹${targetPx}`}>
                  🎯 ₹{targetPx}
                </span>
              )}
            </div>
            <div className="flex items-center gap-1">
              <input
                type="number"
                min={0}
                max={500}
                step={isSensex ? 10 : 5}
                value={tpVal === 0 ? "" : tpVal}
                placeholder="0 pt"
                onChange={(e) => setTpVal(Math.max(0, parseFloat(e.target.value) || 0))}
                onBlur={() => handleSave()}
                onKeyDown={(e) => {
                  if (e.key === "Enter") handleSave()
                }}
                className="w-full px-1.5 py-0.5 rounded font-mono font-bold text-xs text-emerald-600 dark:text-emerald-400 bg-background border border-border focus:outline-none focus:ring-1 focus:ring-emerald-500"
              />
              <span className="text-[10px] text-muted-foreground font-mono">pt</span>
            </div>
            {/* Quick chips */}
            <div className="flex items-center gap-1 pt-0.5">
              {tpPresets.map((pts) => (
                <button
                  key={pts}
                  type="button"
                  onClick={() => {
                    setTpVal(pts)
                    handleSave(pts, tlVal)
                  }}
                  className={`text-[9px] font-mono px-1 py-0.2 rounded border transition-colors cursor-pointer ${
                    tpVal === pts
                      ? "bg-emerald-600 text-white border-emerald-600"
                      : "bg-muted/60 text-muted-foreground border-border hover:bg-emerald-500/20 hover:text-emerald-600"
                  }`}
                >
                  +{pts}
                </button>
              ))}
            </div>
          </div>

          {/* Target Loss / Stop Loss (TL) */}
          <div className="p-1.5 rounded-md bg-rose-500/5 border border-rose-500/30 space-y-1">
            <div className="flex items-center justify-between">
              <span className="text-[10px] font-bold text-rose-600 dark:text-rose-400 uppercase">
                TL (Stop Loss)
              </span>
              {stopPx && (
                <span className="text-[10px] font-mono text-rose-600 dark:text-rose-400 font-bold" title={`Stop Price: ₹${stopPx}`}>
                  🛑 ₹{stopPx}
                </span>
              )}
            </div>
            <div className="flex items-center gap-1">
              <input
                type="number"
                min={0}
                max={500}
                step={isSensex ? 10 : 5}
                value={tlVal === 0 ? "" : tlVal}
                placeholder="0 pt"
                onChange={(e) => setTlVal(Math.max(0, parseFloat(e.target.value) || 0))}
                onBlur={() => handleSave()}
                onKeyDown={(e) => {
                  if (e.key === "Enter") handleSave()
                }}
                className="w-full px-1.5 py-0.5 rounded font-mono font-bold text-xs text-rose-600 dark:text-rose-400 bg-background border border-border focus:outline-none focus:ring-1 focus:ring-rose-500"
              />
              <span className="text-[10px] text-muted-foreground font-mono">pt</span>
            </div>
            {/* Quick chips */}
            <div className="flex items-center gap-1 pt-0.5">
              {tlPresets.map((pts) => (
                <button
                  key={pts}
                  type="button"
                  onClick={() => {
                    setTlVal(pts)
                    handleSave(tpVal, pts)
                  }}
                  className={`text-[9px] font-mono px-1 py-0.2 rounded border transition-colors cursor-pointer ${
                    tlVal === pts
                      ? "bg-rose-600 text-white border-rose-600"
                      : "bg-muted/60 text-muted-foreground border-border hover:bg-rose-500/20 hover:text-rose-600"
                  }`}
                >
                  -{pts}
                </button>
              ))}
            </div>
          </div>
        </div>

        {/* Update Button */}
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={isBusy}
          onClick={() => handleSave()}
          className="w-full h-6 text-[10px] font-bold border-border bg-muted/40 hover:bg-muted text-foreground flex items-center justify-center gap-1 cursor-pointer"
        >
          {isBusy ? (
            <>
              <Loader2 className="w-3 h-3 animate-spin" /> Saving Bracket...
            </>
          ) : justSaved ? (
            <>
              <Check className="w-3 h-3 text-emerald-500" /> Saved to Kotak & Sentinel
            </>
          ) : (
            <>
              Update TP / TL Bracket
            </>
          )}
        </Button>
      </div>
    </div>
  )
}

function ActiveStrategyPositionCard({
  symbol,
  state,
  currentLtp,
  onSelectSymbol,
  isLiveMode,
}: {
  symbol: "SENSEX" | "NIFTY"
  state: any
  currentLtp?: number
  onSelectSymbol: () => void
  isLiveMode?: boolean
}) {
  if (!state?.in_position || !state?.active_position) return null
  const pos = state.active_position
  const spot = (currentLtp && currentLtp > 0) ? currentLtp : (state.spot || pos.entry_price)
  const isLong = pos.side === "LONG" || pos.side === "CALL"
  const ptsDiff = isLong ? (spot - pos.entry_price) : (pos.entry_price - spot)
  const isProfit = ptsDiff >= 0
  const lotSize = pos.lot_size || (symbol === "SENSEX" ? 20 : 65)
  const lots = (pos.base_lots || 1) + (pos.pyramided ? 1 : 0)

  // Real option P&L from live broker option quote only (no spot-delta estimates)
  const hasRealOpt = pos.option_ltp != null && pos.option_entry_price != null && Number(pos.option_entry_price) > 0
  const optPts = pos.option_points ?? pos.option_pnl_pts ?? (hasRealOpt ? (Number(pos.option_ltp) - Number(pos.option_entry_price)) : null)
  const realPnl: number | null = pos.option_pnl_rs != null
    ? Number(pos.option_pnl_rs)
    : (pos.real_pnl_rs != null
      ? Number(pos.real_pnl_rs)
      : (hasRealOpt
        ? ((Number(pos.option_ltp) - Number(pos.option_entry_price)) * (pos.base_lots || 1) * lotSize + (pos.pyramided && pos.pyramid_option_entry ? (Number(pos.option_ltp) - Number(pos.pyramid_option_entry)) * lotSize : 0))
        : null))
  const displayPnl = realPnl
  const isPnlPositive = (displayPnl ?? 0) >= 0

  const isLockingProfit = pos.current_sl && (isLong ? pos.current_sl > pos.entry_price : pos.current_sl < pos.entry_price)
  const lockedPts = isLockingProfit ? Math.abs(pos.current_sl - pos.entry_price) : 0

  return (
    <div
      onClick={onSelectSymbol}
      className="p-3 rounded-lg border border-emerald-500/40 bg-linear-to-br from-emerald-500/10 via-card to-card shadow-xs hover:border-emerald-500/70 transition-all cursor-pointer space-y-2.5"
    >
      {/* Header: Pulsing Live Beacon, Symbol, Mode, Side, and Live Money P&L */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-1.5 min-w-0">
          <span className="relative flex h-2.5 w-2.5 shrink-0">
            <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
            <span className="relative inline-flex rounded-full h-2.5 w-2.5 bg-emerald-500" />
          </span>
          <span className="font-extrabold text-xs text-foreground truncate font-sans">
            {symbol} Trend Runner
          </span>
          <span className={`px-1.5 py-0.2 rounded text-[9px] font-extrabold tracking-wide uppercase shrink-0 ${
            isLiveMode
              ? "bg-emerald-500/20 text-emerald-400 border border-emerald-500/30"
              : "bg-sky-500/20 text-sky-400 border border-sky-500/30"
          }`}>
            {isLiveMode ? "LIVE" : "PAPER"}
          </span>
          <span className={`px-1.5 py-0.2 rounded text-[9px] font-bold uppercase shrink-0 ${
            isLong
              ? "bg-emerald-500/20 text-emerald-400 border border-emerald-500/30"
              : "bg-rose-500/20 text-rose-400 border border-rose-500/30"
          }`}>
            {pos.side}
          </span>
        </div>

        {/* Real-time Money P&L & Index Points */}
        <div className="text-right shrink-0">
          <div className={`text-sm font-extrabold font-mono ${displayPnl == null ? "text-muted-foreground" : isPnlPositive ? "text-emerald-500" : "text-rose-500"}`}>
            {displayPnl == null ? "—" : `${isPnlPositive ? "+" : ""}${fmtRs(displayPnl)}`}
          </div>
          <div className="text-[10px] text-muted-foreground font-mono">
            {isProfit ? "+" : ""}{ptsDiff.toFixed(1)} pt spot
          </div>
        </div>
      </div>

      {/* Contract & Live Option Premium Box */}
      <div className="p-2 rounded bg-muted/50 border border-border/70 space-y-1">
        <div className="flex items-center justify-between text-xs">
          <div className="flex items-center gap-1.5 min-w-0">
            <span className="font-mono font-bold text-foreground text-xs truncate">
              {pos.option_symbol || pos.option}
            </span>
            <span className="text-[10px] text-muted-foreground font-mono shrink-0">
              ({lots}L · {lots * lotSize}Q)
            </span>
          </div>
          <div className="text-[10px] text-muted-foreground font-mono shrink-0">
            Entry: <strong className="text-foreground">{pos.entry_time}</strong>
          </div>
        </div>

        {/* Real Option Premium Row */}
        {hasRealOpt && (
          <div className="flex items-center justify-between pt-1 border-t border-border/50 text-[11px] font-mono">
            <div>
              <span className="text-muted-foreground text-[10px]">Opt Entry: </span>
              <span className="font-bold text-foreground">₹{Number(pos.option_entry_price).toFixed(1)}</span>
              {pos.pyramided && pos.pyramid_option_entry && (
                <span className="text-[9px] text-muted-foreground ml-1">(L2: ₹{Number(pos.pyramid_option_entry).toFixed(1)})</span>
              )}
            </div>
            <div>
              <span className="text-muted-foreground text-[10px]">Opt LTP: </span>
              <span className="font-bold text-emerald-500">₹{Number(pos.option_ltp).toFixed(1)}</span>
              <span className={`text-[10px] font-bold ml-1 ${(optPts ?? 0) >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
                {optPts != null ? `(${optPts >= 0 ? "+" : ""}${Number(optPts).toFixed(1)}pt)` : ""}
              </span>
            </div>
          </div>
        )}
      </div>

      {/* 4-Stat Metric Grid */}
      <div className="grid grid-cols-2 gap-2 text-[11px]">
        {/* Entry Spot */}
        <div className="p-1.5 rounded bg-background/60 border border-border/50">
          <div className="text-[10px] text-muted-foreground font-medium">Entry Spot</div>
          <div className="font-mono font-bold text-foreground text-xs">
            {Number(pos.entry_price).toLocaleString("en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}
          </div>
          <div className="text-[9px] text-muted-foreground">OR High: {state.or_high ? Number(state.or_high).toFixed(1) : "-"}</div>
        </div>

        {/* Current Spot */}
        <div className="p-1.5 rounded bg-background/60 border border-border/50">
          <div className="text-[10px] text-muted-foreground font-medium">Current Spot</div>
          <div className="font-mono font-bold text-foreground text-xs">
            {Number(spot).toLocaleString("en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}
          </div>
          <div className="text-[9px] text-muted-foreground">Peak: {pos.peak_high ? Number(pos.peak_high).toFixed(1) : "-"}</div>
        </div>

        {/* Trailing Stop Loss */}
        <div className="p-1.5 rounded bg-amber-500/5 border border-amber-500/30">
          <div className="text-[10px] text-amber-600 dark:text-amber-400 font-bold flex items-center justify-between">
            <span>Trailing SL</span>
            {isLockingProfit && (
              <span className="text-[9px] font-mono text-emerald-500 font-bold">
                +{lockedPts.toFixed(0)}pt Lock
              </span>
            )}
          </div>
          <div className="font-mono font-bold text-amber-600 dark:text-amber-400 text-xs">
            {Number(pos.current_sl).toLocaleString("en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}
          </div>
          <div className="text-[9px] text-muted-foreground font-mono">
            Init: {Number(pos.initial_sl).toFixed(1)}
          </div>
        </div>

        {/* Max Favorable Excursion */}
        <div className="p-1.5 rounded bg-background/60 border border-border/50">
          <div className="text-[10px] text-muted-foreground font-medium">Max Fav Excursion</div>
          <div className="font-mono font-bold text-emerald-500 text-xs">
            +{pos.max_fav ? Number(pos.max_fav).toFixed(1) : "0.0"} pts
          </div>
          <div className="text-[9px] text-muted-foreground">
            Stage: {pos.stage ? String(pos.stage).replace("STAGE1_", "") : "TREND"}
          </div>
        </div>
      </div>

      {/* Protection / Status Pill Footer */}
      <div className="flex items-center justify-between pt-0.5 text-[10px]">
        {isLockingProfit ? (
          <span className="inline-flex items-center gap-1 text-emerald-500 font-semibold">
            <ShieldCheck className="size-3" /> Profit Locked (+{lockedPts.toFixed(1)} pts)
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 text-amber-500 font-semibold">
            <ShieldAlert className="size-3" /> Initial SL Active ({pos.sl_pts} pts)
          </span>
        )}
        <span className="text-muted-foreground hover:text-foreground text-[10px] font-semibold underline underline-offset-2">
          View on Chart &rarr;
        </span>
      </div>
    </div>
  )
}



export function LivePage() {
  const { status, reload: reloadStatus } = useStatus()
  const today = status?.now?.slice(0, 10) ?? new Date().toISOString().slice(0, 10)

  // Chart view: SENSEX, NIFTY, or DUAL split
  const [activeChart, setActiveChart] = useState<"SENSEX" | "NIFTY" | "DUAL">("DUAL")
  const [, setSelectedTrade] = useState<OptionTrade | null>(null)

  // Side Panel state: open / collapsed, and active tab
  const [isSidePanelOpen, setIsSidePanelOpen] = useState(false)
  const [sideTab, setSideTab] = useState<"ACTIVE" | "CLOSED" | "ENGINES" | "SUMMARY">("ACTIVE")

  // Scalp Widget State
  const [showScalpBar, setShowScalpBar] = useState(true)
  const [scalpSpot, setScalpSpot] = useState<"NIFTY" | "SENSEX">("NIFTY")
  const [scalpLots, setScalpLots] = useState(1)
  const [scalpOptionType, setScalpOptionType] = useState<"CE" | "PE">("CE")

  const [scalpTp, setScalpTp] = useState<number>(0)
  const [scalpTs, setScalpTs] = useState<number>(0)
  const [scalpBusy, setScalpBusy] = useState(false)
  // Default position: within chart canvas, cleanly ABOVE the bottom x-axis (time scale)
  const [scalpPos, setScalpPos] = useState<{ x: number; y: number }>(() => {
    if (typeof window === "undefined") return { x: 500, y: 780 }
    const widgetW = 270
    const x = Math.max(70, Math.round((window.innerWidth - widgetW) / 2))
    const y = Math.max(110, window.innerHeight - 56 - 44)
    return { x, y }
  })
  const [isDraggingScalp, setIsDraggingScalp] = useState(false)
  const [hasDraggedMinScalp, setHasDraggedMinScalp] = useState(false)
  const [dragOffset, setDragOffset] = useState<{ x: number; y: number }>({ x: 0, y: 0 })
  const [isScalpMinimized, setIsScalpMinimized] = useState(true)

  // Drag handlers for floating scalper
  const handleDragStart = (e: React.MouseEvent) => {
    setIsDraggingScalp(true)
    setHasDraggedMinScalp(true)
    const el = (e.currentTarget as HTMLElement).closest(".fixed") as HTMLElement
    const rect = el ? el.getBoundingClientRect() : { left: scalpPos.x, top: scalpPos.y }
    setDragOffset({
      x: e.clientX - rect.left,
      y: e.clientY - rect.top,
    })
    setScalpPos({
      x: rect.left,
      y: rect.top,
    })
  }

  const handleMouseMove = useCallback(
    (e: MouseEvent) => {
      if (!isDraggingScalp) return
      const sidePanelW = isSidePanelOpen ? (window.innerWidth >= 1024 ? 384 : 320) : 0
      const widgetW = isScalpMinimized ? 270 : 315
      const widgetH = isScalpMinimized ? 40 : 310

      const minX = 70
      const maxX = Math.max(minX, window.innerWidth - sidePanelW - 75 - widgetW)
      const minY = 100
      // Always keep above the bottom x-axis time scale
      const maxY = Math.max(minY, window.innerHeight - 56 - widgetH)

      const newX = Math.min(maxX, Math.max(minX, e.clientX - dragOffset.x))
      const newY = Math.min(maxY, Math.max(minY, e.clientY - dragOffset.y))
      setScalpPos({ x: newX, y: newY })
    },
    [isDraggingScalp, dragOffset, isSidePanelOpen, isScalpMinimized]
  )

  // Keep scalper within chart when side panel toggles
  useEffect(() => {
    setScalpPos((pos) => {
      const sidePanelW = isSidePanelOpen ? (window.innerWidth >= 1024 ? 384 : 320) : 0
      const widgetW = isScalpMinimized ? 270 : 315
      const rightLimit = window.innerWidth - sidePanelW - 75 - widgetW
      if (pos.x > rightLimit) {
        return { ...pos, x: Math.max(70, rightLimit) }
      }
      return pos
    })
  }, [isSidePanelOpen, isScalpMinimized])

  const handleMouseUp = useCallback(() => {
    setIsDraggingScalp(false)
  }, [])

  useEffect(() => {
    if (isDraggingScalp) {
      window.addEventListener("mousemove", handleMouseMove)
      window.addEventListener("mouseup", handleMouseUp)
      return () => {
        window.removeEventListener("mousemove", handleMouseMove)
        window.removeEventListener("mouseup", handleMouseUp)
      }
    }
  }, [isDraggingScalp, handleMouseMove, handleMouseUp])

  // Exit dialog states
  const [exitTarget, setExitTarget] = useState<OptionTrade | null>(null)
  const [exitBusy, setExitBusy] = useState(false)
  const [exitAllConfirmOpen, setExitAllConfirmOpen] = useState(false)
  const [exitAllBusy, setExitAllBusy] = useState(false)

  // Strategy Engines Live Telemetry & Heartbeat
  const strategyTelemetry = usePoll<{
    ok: boolean
    now: string
    state: Record<string, any>
    logs: Array<{ time: string; symbol: string; engine: string; level: string; message: string }>
  }>("/api/strategy-telemetry", 1000)

  // Polling feeds: Day candle data
  const niftyDay = usePoll<DayData>(today ? `/api/day?date=${today}&symbol=NIFTY&full=1` : null, 2500)
  const sensexDay = usePoll<DayData>(today ? `/api/day?date=${today}&symbol=SENSEX&full=1` : null, 2500)

  // Polling feeds: All strategy and broker positions (strictly for today)
  const liveTradesPoll = usePoll<OptionTrade[]>(today ? `/api/trades?date=${today}` : "/api/trades", 2500)

  const [tradeModeFilter, setTradeModeFilter] = useState<"LIVE" | "PAPER">("PAPER")
  const modeFilterInit = useRef(false)
  useEffect(() => {
    if (!modeFilterInit.current && status?.mode) {
      modeFilterInit.current = true
      setTradeModeFilter(String(status.mode).toUpperCase() === "LIVE" ? "LIVE" : "PAPER")
    }
  }, [status?.mode])

  const lastKnownTradesRef = useRef<OptionTrade[]>([])
  const tradesList = useMemo(() => {
    const raw = (liveTradesPoll.data && liveTradesPoll.data.length > 0)
      ? liveTradesPoll.data
      : (liveTradesPoll.data ?? lastKnownTradesRef.current)
    if (raw && raw.length > 0) {
      lastKnownTradesRef.current = raw
    }
    return (raw || []).filter((t) => {
      const mode = (t.mode || "").toLowerCase()
      if (mode === "paper") {
        return false
      }
      return true
    })
  }, [liveTradesPoll.data])

  const isLiveTrade = useCallback((t: OptionTrade) => {
    return Boolean(
      (t.mode && t.mode.toUpperCase().includes("LIVE")) ||
      t.strategy === "kotak_live" ||
      (t.trigger_label && t.trigger_label.toLowerCase().includes("kotak"))
    )
  }, [])

  const liveTrades = useMemo(() => tradesList.filter(isLiveTrade), [tradesList, isLiveTrade])
  const paperTrades = useMemo(() => tradesList.filter((t) => !isLiveTrade(t)), [tradesList, isLiveTrade])

  const computeMetrics = useCallback((trades: OptionTrade[]) => {
    const open = trades.filter((t) => t.is_open !== false && (!t.exit || t.exit === "" || t.exit_reason === "open") && (!t.date || t.date === today))
    const closed = trades.filter((t) => (t.is_open === false || (t.exit && t.exit !== "" && t.exit_reason !== "open")) && (!t.date || t.date === today))
    let runningPnl = 0
    let investedCapital = 0
    open.forEach((t) => {
      const pnl = Number(t.option_pnl_rs ?? t.pnl_rs ?? (t.futures_pnl_rs ?? 0)) || 0
      runningPnl += pnl
      const buyVal = Number(t.buy_value_rs)
      const buyPx = Number(t.buy_price)
      const qty = Number(t.qty) || 1
      investedCapital += !Number.isNaN(buyVal) && buyVal > 0 ? buyVal : (!Number.isNaN(buyPx) && buyPx > 0 ? buyPx * qty : 0)
    })
    let realizedPnl = 0
    let points = 0
    let winners = 0
    let losers = 0
    closed.forEach((t) => {
      const pnl = Number(t.net_rs ?? t.pnl_rs ?? 0) || 0
      realizedPnl += pnl
      points += Number(t.nifty_points ?? t.pnl_points ?? 0) || 0
      if (pnl > 0) winners++
      else if (pnl < 0) losers++
    })
    const winRate = (winners + losers) > 0 ? (winners / (winners + losers)) * 100 : 0
    return {
      open,
      closed,
      totalPnl: runningPnl + realizedPnl,
      runningPnl,
      investedCapital,
      realizedPnl,
      points,
      openCount: open.length,
      closedCount: closed.length,
      winners,
      losers,
      winRate,
    }
  }, [today])

  const liveMetrics = useMemo(() => computeMetrics(liveTrades), [liveTrades, computeMetrics])
  const paperMetrics = useMemo(() => computeMetrics(paperTrades), [paperTrades, computeMetrics])

  // Active view metrics based on selected tradeModeFilter
  const activeMetrics = tradeModeFilter === "LIVE" ? liveMetrics : paperMetrics
  const openTrades = activeMetrics.open
  const closedTrades = activeMetrics.closed
  const summaryMetrics = activeMetrics

  // Current market LTPs
  const niftyLtp = status?.last_tick?.ltp ?? (niftyDay.data?.candles?.at(-1)?.close ?? 24540)
  const sensexLtp = status?.sensex_last_tick?.ltp ?? (sensexDay.data?.candles?.at(-1)?.close ?? 74385)

  // Compute ATM strikes for scalp widget
  const currentAtmStrike = useMemo(() => {
    if (scalpSpot === "SENSEX") {
      return Math.round(sensexLtp / 100) * 100
    }
    return Math.round(niftyLtp / 50) * 50
  }, [scalpSpot, sensexLtp, niftyLtp])

  // Selectable Strike (default ATM, or +/- strikes)
  const [customStrike, setCustomStrike] = useState<number | null>(null)
  const strikeStep = scalpSpot === "SENSEX" ? 100 : 50
  const activeStrike = customStrike ?? currentAtmStrike

  const strikeChoices = useMemo(() => {
    const arr: number[] = []
    // Wide strike range: 25 strikes below to 25 strikes above ATM (51 strikes total!)
    for (let i = -25; i <= 25; i++) {
      arr.push(currentAtmStrike + i * strikeStep)
    }
    // If user typed a custom strike outside this range, include it dynamically
    if (customStrike && !arr.includes(customStrike)) {
      arr.push(customStrike)
      arr.sort((a, b) => a - b)
    }
    return arr
  }, [currentAtmStrike, strikeStep, customStrike])

  // Check if there is an active running position for the selected scalp spot
  const activeSpotTrade = useMemo(() => {
    return openTrades.find((t) => {
      const sym = (t.symbol || t.strategy || t.option || "").toUpperCase()
      return sym.includes(scalpSpot)
    })
  }, [openTrades, scalpSpot])

  // Active Strategy Positions (Apex Duo Trend Runner SENSEX & NIFTY)
  const activeSensexStrategy = strategyTelemetry.data?.state?.sensex?.in_position ? strategyTelemetry.data.state.sensex : null
  const activeNiftyStrategy = strategyTelemetry.data?.state?.nifty?.in_position ? strategyTelemetry.data.state.nifty : null
  const strategyActiveCount = (activeSensexStrategy ? 1 : 0) + (activeNiftyStrategy ? 1 : 0)

  // Running strategy index points
  const strategyLivePts = useMemo(() => {
    let pts = 0
    if (activeSensexStrategy?.active_position) {
      const pos = activeSensexStrategy.active_position
      const spot = activeSensexStrategy.spot || pos.entry_price
      pts += (pos.side === "LONG" || pos.side === "CALL") ? (spot - pos.entry_price) : (pos.entry_price - spot)
    }
    if (activeNiftyStrategy?.active_position) {
      const pos = activeNiftyStrategy.active_position
      const spot = activeNiftyStrategy.spot || pos.entry_price
      pts += (pos.side === "LONG" || pos.side === "CALL") ? (spot - pos.entry_price) : (pos.entry_price - spot)
    }
    return pts
  }, [activeSensexStrategy, activeNiftyStrategy])

  // Running strategy real option P&L (₹) — real quotes only, no spot-delta estimates
  const strategyLiveEstPnl = useMemo(() => {
    let pnl = 0
    for (const st of [activeSensexStrategy, activeNiftyStrategy]) {
      const pos = st?.active_position as any
      if (!pos) continue
      if (pos.option_pnl_rs != null) {
        pnl += Number(pos.option_pnl_rs)
      } else if (pos.real_pnl_rs != null) {
        pnl += Number(pos.real_pnl_rs)
      }
    }
    return pnl
  }, [activeSensexStrategy, activeNiftyStrategy])

  // Aggregate active count (manual scalp trades + running automated strategy trades)
  const totalActiveCount = openTrades.length + strategyActiveCount

  // Engine Test Playground state
  const [pgSym, setPgSym] = useState<"NIFTY" | "SENSEX">("NIFTY")
  const [pgOptType, setPgOptType] = useState<"CE" | "PE">("CE")
  const [pgHoldSec, setPgHoldSec] = useState<number>(2)
  const [pgBusy, setPgBusy] = useState<boolean>(false)
  const [pgResult, setPgResult] = useState<any>(null)
  const [pgError, setPgError] = useState<string>("")

  const runPlayground = async (action: "check" | "roundtrip") => {
    setPgBusy(true)
    setPgError("")
    try {
      const res = await fetch("/api/test-roundtrip", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, symbol: pgSym, opt_type: pgOptType, hold_sec: pgHoldSec }),
      })
      const json = await res.json()
      if (!res.ok || !json.ok) {
        setPgError(json.error || `HTTP ${res.status}`)
      } else {
        setPgResult(json)
        if (action === "roundtrip") {
          toast.success(`Roundtrip ${json.opt_sym}: ₹${Number(json.pnl_rs || 0).toFixed(2)}`)
        }
      }
    } catch (err: any) {
      setPgError(String(err?.message || err))
    } finally {
      setPgBusy(false)
    }
  }



  // Map trades to chart markers & active levels
  const sensexChartTrades = useMemo(() => {
    const list = tradesList
      .filter((t) => t.symbol?.toUpperCase().includes("SENSEX") || t.symbol?.includes("BSESN"))
      .map(toRuleTrade)

    const sensexPos = strategyTelemetry.data?.state?.sensex?.active_position
    if (strategyTelemetry.data?.state?.sensex?.in_position && sensexPos) {
      list.push({
        side: (sensexPos.side === "LONG" ? "CALL" : "PUT") as RuleTrade["side"],
        entry: String(sensexPos.entry_time || "09:45").slice(0, 5),
        entry_price: Number(sensexPos.entry_price) || 0,
        sl: Number(sensexPos.current_sl || sensexPos.initial_sl) || Number.NaN,
        target: Number(sensexPos.target) || Number.NaN,
        exit: "",
        exit_price: Number.NaN,
        reason: "open",
        pnl_points: Number((strategyTelemetry.data.state.sensex.spot || sensexPos.entry_price) - sensexPos.entry_price),
        setup: sensexPos.stage || "Trend Runner",
      })
    }
    return list
  }, [tradesList, strategyTelemetry.data?.state?.sensex])

  const niftyChartTrades = useMemo(() => {
    const list = tradesList
      .filter((t) => !t.symbol || t.symbol?.toUpperCase().includes("NIFTY") || t.symbol?.includes("NSEI"))
      .map(toRuleTrade)

    const niftyPos = strategyTelemetry.data?.state?.nifty?.active_position
    if (strategyTelemetry.data?.state?.nifty?.in_position && niftyPos) {
      list.push({
        side: (niftyPos.side === "LONG" ? "CALL" : "PUT") as RuleTrade["side"],
        entry: String(niftyPos.entry_time || "09:45").slice(0, 5),
        entry_price: Number(niftyPos.entry_price) || 0,
        sl: Number(niftyPos.current_sl || niftyPos.initial_sl) || Number.NaN,
        target: Number(niftyPos.target) || Number.NaN,
        exit: "",
        exit_price: Number.NaN,
        reason: "open",
        pnl_points: Number((strategyTelemetry.data.state.nifty.spot || niftyPos.entry_price) - niftyPos.entry_price),
        setup: niftyPos.stage || "Trend Runner",
      })
    }
    return list
  }, [tradesList, strategyTelemetry.data?.state?.nifty])

  // Handle clicking a trade card / row -> immediately load respective chart & highlight
  const handleSelectTrade = useCallback((trade: OptionTrade) => {
    setSelectedTrade(trade)
    const sym = (trade.symbol || trade.strategy || "").toUpperCase()
    if (activeChart !== "DUAL") {
      if (sym.includes("SENSEX") || sym.includes("BSESN")) {
        setActiveChart("SENSEX")
      } else {
        setActiveChart("NIFTY")
      }
    }
  }, [activeChart])

  // Scalp Order Submission (BUY CE, BUY PE, or SELL)
  const handleScalpOrder = async (action: "BUY" | "SELL", optionType: "CE" | "PE" = "CE") => {
    setScalpBusy(true)
    try {
      const res = await postJSON<{ ok: boolean; message?: string }>("/api/scalp-order", {
        symbol: scalpSpot,
        action,
        option_type: optionType,
        lots: scalpLots,
        strike: activeStrike,
        tp: scalpTp,
        ts: scalpTs,
        is_live: true,
      })
      toast.success(res.message || `${action} ${optionType} Scalp executed`)
      liveTradesPoll.reload()
      if (activeChart !== "DUAL" && activeChart !== scalpSpot) {
        setActiveChart(scalpSpot)
      }
    } catch (err) {
      toast.error(`Scalp order failed: ${err instanceof Error ? err.message : String(err)}`)
    } finally {
      setScalpBusy(false)
    }
  }

  // Quick exit current spot position from scalp widget
  const handleScalpExit = async () => {
    setScalpBusy(true)
    try {
      const targetOption = activeSpotTrade?.option || ""
      const res = await postJSON<{ ok: boolean; message?: string }>("/api/scalp-order", {
        symbol: scalpSpot,
        action: "EXIT",
        target_option: targetOption,
      })
      toast.success(res.message || `Squared off ${scalpSpot} position`)
      liveTradesPoll.reload()
    } catch (err) {
      toast.error(`Exit failed: ${err instanceof Error ? err.message : String(err)}`)
    } finally {
      setScalpBusy(false)
    }
  }

  // Update TP/TL on active position
  const handleUpdateActiveTpTl = async (
    tradeToUpdate = activeSpotTrade,
    overrideTp?: number,
    overrideTl?: number
  ) => {
    if (!tradeToUpdate) return
    setScalpBusy(true)
    try {
      const sym = tradeToUpdate.raw_symbol || tradeToUpdate.option || tradeToUpdate.symbol
      const tp = overrideTp !== undefined ? overrideTp : scalpTp
      const tl = overrideTl !== undefined ? overrideTl : scalpTs
      const isSensex = (sym || "").toUpperCase().includes("SENSEX")
      const res = await postJSON<{ ok: boolean; message?: string }>("/api/update-tp-tl", {
        symbol: sym,
        tp_pts: tp,
        tl_pts: tl,
        entry_price: tradeToUpdate.spot_at_entry || tradeToUpdate.nifty_in || tradeToUpdate.buy_price || 0,
        qty: tradeToUpdate.qty || (isSensex ? 20 : 65),
      })
      toast.success(res.message || `Updated TP/TL for ${tradeToUpdate.option || sym} (TP: +${tp}pt | TL: -${tl}pt)`)
      liveTradesPoll.reload()
    } catch (err) {
      toast.error(`Update TP/TL failed: ${err instanceof Error ? err.message : String(err)}`)
    } finally {
      setScalpBusy(false)
    }
  }



  // Square off single position handler (Dialog confirm)
  const handleSquareOffPosition = async () => {
    if (!exitTarget) return
    setExitBusy(true)
    try {
      await postJSON("/api/exit-position", {
        symbol: exitTarget.option || exitTarget.symbol,
        qty: exitTarget.qty || 1,
      })
      toast.success(`Exited position: ${exitTarget.option || exitTarget.symbol}`)
      setExitTarget(null)
      liveTradesPoll.reload()
    } catch (err) {
      toast.error(`Exit failed: ${err instanceof Error ? err.message : String(err)}`)
    } finally {
      setExitBusy(false)
    }
  }

  // Square off all positions handler
  const handleSquareOffAll = async () => {
    setExitAllBusy(true)
    try {
      await postJSON("/api/exit-all", {})
      toast.success("All positions squared off successfully")
      setExitAllConfirmOpen(false)
      liveTradesPoll.reload()
    } catch (err) {
      toast.error(`Exit all failed: ${err instanceof Error ? err.message : String(err)}`)
    } finally {
      setExitAllBusy(false)
    }
  }

  // Kill Switch Toggle
  const handleKillSwitchToggle = async () => {
    try {
      const isStopped = status?.kill_switch
      const url = isStopped ? "/api/kill-switch/off" : "/api/kill-switch/on"
      await postJSON(url)
      toast.success(isStopped ? "System resumed" : "Emergency Kill Switch Activated")
      reloadStatus()
    } catch (err) {
      toast.error(`Kill switch action failed: ${err instanceof Error ? err.message : String(err)}`)
    }
  }

  return (
    <div className="flex flex-col h-full w-full flex-1 min-h-0 bg-background text-foreground overflow-hidden font-sans">
      {/* 1. TOP HEADER / TICKER BAR */}
      <header className="flex-none bg-card border-b border-border px-3 py-1.5 flex flex-nowrap items-center justify-between shadow-xs z-20 overflow-x-auto whitespace-nowrap gap-2">
        <div className="flex items-center space-x-3 shrink-0">
          {/* Status Indicator / Emergency Halt */}
          <button
            type="button"
            onClick={handleKillSwitchToggle}
            className="flex items-center space-x-2 px-2 py-0.5 rounded-md hover:bg-muted/70 transition-colors cursor-pointer group"
            title={status?.kill_switch ? "Trading is HALTED - Click to Resume" : "Trading is ACTIVE - Click for Emergency Halt"}
          >
            <span className="relative flex h-2.5 w-2.5">
              <span className={`animate-ping absolute inline-flex h-full w-full rounded-full opacity-75 ${status?.kill_switch ? "bg-rose-400" : "bg-emerald-400"}`}></span>
              <span className={`relative inline-flex rounded-full h-2.5 w-2.5 ${status?.kill_switch ? "bg-rose-500" : "bg-emerald-500"}`}></span>
            </span>
            <span className={`text-xs font-semibold tracking-wider uppercase ${status?.kill_switch ? "text-rose-600 dark:text-rose-400 font-bold" : "text-muted-foreground group-hover:text-foreground"} hidden sm:inline`}>
              {status?.kill_switch ? "HALTED" : status?.mode === "LIVE" ? "LIVE" : "PAPER"}
            </span>
          </button>

          {/* Risk Guardian Indicator */}
          {status?.risk_guardian?.is_locked ? (
            <div 
              className="flex items-center space-x-1.5 px-2.5 py-0.5 rounded-md bg-rose-500/15 border border-rose-500/40 text-rose-600 dark:text-rose-400 font-bold text-xs shadow-xs"
              title={status?.risk_guardian?.lock_info?.reason || 'Max daily loss limit breached. All trades locked for today.'}
            >
              <ShieldAlert className="w-3.5 h-3.5 text-rose-500 shrink-0 animate-pulse" />
              <span>GUARDIAN LOCKED (-Rs. {(status?.risk_guardian?.daily_loss_limit || status?.daily_loss_limit || 2000).toLocaleString('en-IN')})</span>
              <button
                type="button"
                onClick={async () => {
                  if (confirm("Reset Risk Guardian? This will anchor your current P&L as the baseline and give you a fresh loss buffer.")) {
                    try {
                      const res = await postJSON<{ ok: boolean; message: string }>("/api/risk-guardian/reset", {})
                      toast.success(res.message || "Risk Guardian reset successfully!")
                      reloadStatus()
                    } catch (err: any) {
                      toast.error(err?.message || "Failed to reset Risk Guardian")
                    }
                  }
                }}
                className="ml-1 px-2 py-0.5 rounded bg-rose-600 hover:bg-rose-700 text-white font-bold text-[10px] tracking-wide cursor-pointer shadow-xs transition"
              >
                Reset & Unlock
              </button>
            </div>
          ) : status?.risk_guardian?.enabled ? (
            <div 
              className="hidden md:flex items-center space-x-1.5 px-2 py-0.5 rounded-md bg-muted/60 text-muted-foreground text-[11px] font-medium border border-border/50 shrink-0"
              title={`Max Daily Loss: Rs. ${(status?.risk_guardian?.daily_loss_limit || 2000).toLocaleString('en-IN')} | Remaining Buffer: Rs. ${Math.max(0, status?.risk_guardian?.remaining_buffer || 0).toLocaleString('en-IN')} | Per-Trade SL: -Rs. ${(status?.risk_guardian?.per_trade_loss_limit || 650).toLocaleString('en-IN')}/lot (-${status?.risk_guardian?.per_trade_loss_pct || 20}%)`}
            >
              <ShieldCheck className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
              <span>Loss Guard: ₹{(status?.risk_guardian?.daily_loss_limit || 2000).toLocaleString('en-IN')}</span>
            </div>
          ) : null}



        </div>

        {/* Center / Right: Scalper Toggle, Chart Switcher, Side Panel Toggle */}
        <div className="flex items-center space-x-2 shrink-0">
          {/* Strategy Engines Side Panel Toggle */}
          <button
            type="button"
            onClick={() => {
              if (isSidePanelOpen && sideTab === "ENGINES") {
                setIsSidePanelOpen(false)
              } else {
                setIsSidePanelOpen(true)
                setSideTab("ENGINES")
              }
            }}
            className={`px-2.5 py-1 rounded-md transition-all flex items-center gap-1.5 font-bold text-xs border shadow-xs cursor-pointer ${
              isSidePanelOpen && sideTab === "ENGINES"
                ? "bg-emerald-500/25 border-emerald-500 text-emerald-400 ring-1 ring-emerald-500/40"
                : "bg-emerald-500/10 border-emerald-500/30 text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/20"
            }`}
            title="Toggle Live Logs & Engines Panel"
          >
            <span className="relative flex h-2 w-2">
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75"></span>
              <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500"></span>
            </span>
            <Terminal className="w-3.5 h-3.5" />
            <span>Live Logs</span>
          </button>

          {/* Scalper Toggle Button */}
          <button
            onClick={() => setShowScalpBar(!showScalpBar)}
            className={`px-2.5 py-1 rounded-md transition-all flex items-center gap-1.5 font-bold text-xs border shadow-xs ${
              showScalpBar
                ? "bg-amber-500/15 border-amber-500/40 text-amber-600 dark:text-amber-400 ring-1 ring-amber-500/30"
                : "bg-muted text-muted-foreground border-border hover:text-foreground"
            }`}
            title="Toggle Fast Scalp Widget"
          >
            <Zap className={`w-3.5 h-3.5 ${showScalpBar ? "fill-amber-500" : ""}`} />
            <span>Scalper</span>
          </button>

          {/* Real Live Broker Net P&L Button */}
          {(() => {
            const brokerMtm = Number((status as { kotak_mtm?: number } | null)?.kotak_mtm || 0)
            const displayLivePnl = liveMetrics.totalPnl !== 0 ? liveMetrics.totalPnl : brokerMtm
            return (
              <button
                type="button"
                onClick={() => {
                  setTradeModeFilter("LIVE")
                  setIsSidePanelOpen(true)
                  setSideTab(liveMetrics.openCount > 0 ? "ACTIVE" : "SUMMARY")
                }}
                className={`flex items-center space-x-1 px-2 py-1 rounded-md border text-xs font-mono font-bold shadow-xs transition-all cursor-pointer select-none ${
                  displayLivePnl > 0
                    ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/20"
                    : displayLivePnl < 0
                    ? "bg-rose-500/10 border-rose-500/30 text-rose-600 dark:text-rose-400 hover:bg-rose-500/20"
                    : "bg-muted/60 border-border text-foreground hover:bg-muted"
                } ${isSidePanelOpen && tradeModeFilter === "LIVE" ? "ring-2 ring-primary/40" : ""}`}
                title="Kotak Neo Real Broker P&L (Click to view Live trades)"
              >
                <span className="inline-flex size-2 rounded-full bg-rose-500 animate-pulse" />
                <span className="text-[10px] font-sans font-semibold text-muted-foreground uppercase tracking-wide">Live:</span>
                <span>
                  {displayLivePnl >= 0 ? "+" : ""}{fmtRs(displayLivePnl)}
                </span>
              </button>
            )
          })()}

          {/* Paper Apex Duo Net P&L Button */}
          <button
            type="button"
            onClick={() => {
              setTradeModeFilter("PAPER")
              setIsSidePanelOpen(true)
              setSideTab(totalActiveCount > 0 ? "ACTIVE" : "SUMMARY")
            }}
            className={`flex items-center space-x-1 px-2 py-1 rounded-md border text-xs font-mono font-bold shadow-xs transition-all cursor-pointer select-none ${
              (paperMetrics.totalPnl + strategyLiveEstPnl) > 0
                ? "bg-sky-500/10 border-sky-500/30 text-sky-600 dark:text-sky-400 hover:bg-sky-500/20"
                : (paperMetrics.totalPnl + strategyLiveEstPnl) < 0
                ? "bg-rose-500/10 border-rose-500/30 text-rose-600 dark:text-rose-400 hover:bg-rose-500/20"
                : "bg-muted/60 border-border text-foreground hover:bg-muted"
            } ${isSidePanelOpen && tradeModeFilter === "PAPER" ? "ring-2 ring-sky-500/40" : ""}`}
            title="Apex Duo Paper P&L (Click to view Paper trades)"
          >
            {strategyActiveCount > 0 ? (
              <span className="relative flex h-2 w-2 shrink-0">
                <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-sky-400 opacity-75" />
                <span className="relative inline-flex rounded-full h-2 w-2 bg-sky-400" />
              </span>
            ) : (
              <span className="inline-flex size-2 rounded-full bg-sky-400" />
            )}
            <span className="text-[10px] font-sans font-semibold text-muted-foreground uppercase tracking-wide">Paper:</span>
            <span>
              {(paperMetrics.totalPnl + strategyLiveEstPnl) >= 0 ? "+" : ""}{fmtRs(paperMetrics.totalPnl + strategyLiveEstPnl)}
            </span>
            {(paperMetrics.points !== 0 || strategyLivePts !== 0) && (
              <span className="text-[10px] text-muted-foreground font-normal">
                ({(paperMetrics.points + strategyLivePts) > 0 ? "+" : ""}{(paperMetrics.points + strategyLivePts).toFixed(0)}pt)
              </span>
            )}
            <ChevronDown className={`w-3 h-3 text-muted-foreground transition-transform duration-200 ${isSidePanelOpen ? "rotate-180" : ""}`} />
          </button>

          {/* Chart View Switcher */}
          <div className="flex items-center bg-muted/70 p-0.5 rounded-lg border border-border">
            <button
              onClick={() => { setActiveChart("SENSEX"); setScalpSpot("SENSEX"); setSelectedTrade(null) }}
              className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-all flex items-center gap-1.5 ${
                activeChart === "SENSEX"
                  ? "bg-primary text-primary-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              {strategyTelemetry.data?.state?.sensex?.in_position && (
                <span className="relative flex h-2 w-2 shrink-0">
                  <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
                  <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500" />
                </span>
              )}
              <span>SENSEX</span>
            </button>
            <button
              onClick={() => { setActiveChart("NIFTY"); setScalpSpot("NIFTY"); setSelectedTrade(null) }}
              className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-all flex items-center gap-1.5 ${
                activeChart === "NIFTY"
                  ? "bg-primary text-primary-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              {strategyTelemetry.data?.state?.nifty?.in_position && (
                <span className="relative flex h-2 w-2 shrink-0">
                  <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
                  <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500" />
                </span>
              )}
              <span>NIFTY</span>
            </button>
            <button
              onClick={() => { setActiveChart("DUAL"); setSelectedTrade(null) }}
              className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-all ${
                activeChart === "DUAL"
                  ? "bg-primary text-primary-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              Dual Split
            </button>
          </div>


        </div>
      </header>

      {/* 1.5 FLOATING QUICK SCALP WIDGET (LARGER, COMFORTABLE WITH TP, TS & HIGH-VISIBILITY LOTS) */}
      {showScalpBar && (
        isScalpMinimized ? (
          /* MINIMIZED FLOATING PILL */
          <div
            style={
              hasDraggedMinScalp
                ? { left: `${scalpPos.x}px`, top: `${scalpPos.y}px` }
                : {
                    left: isSidePanelOpen ? "calc((100vw - 384px) / 2)" : "50%",
                    transform: "translateX(-50%)",
                    bottom: "38px",
                  }
            }
            className="fixed z-40 flex items-center gap-2 px-3 py-1.5 rounded-full bg-card/95 dark:bg-card/95 border border-border shadow-xl backdrop-blur-md cursor-grab active:cursor-grabbing select-none transition-all opacity-95 hover:opacity-100 hover:shadow-primary/10 ring-1 ring-border/50 animate-fadeIn text-xs"
            onMouseDown={handleDragStart}
          >
            <GripVertical className="w-3.5 h-3.5 text-muted-foreground" />
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                const nextSpot = scalpSpot === "NIFTY" ? "SENSEX" : "NIFTY"
                setScalpSpot(nextSpot)
                setCustomStrike(null)
                if (activeChart !== "DUAL") setActiveChart(nextSpot)
              }}
              className="font-bold text-foreground flex items-center gap-1 hover:text-primary transition-colors cursor-pointer px-1.5 py-0.5 rounded hover:bg-muted"
              title="Click to toggle Spot (NIFTY ⮂ SENSEX)"
            >
              <Zap className="w-3.5 h-3.5 text-amber-500 fill-amber-500" />
              <span>{scalpSpot}</span>
              <span className="text-muted-foreground font-mono font-normal">({scalpLots}L)</span>
            </button>

            {/* Minimized Strike Stepper & Dropdown */}
            <div className="flex items-center gap-0.5 bg-muted/80 px-1 py-0.5 rounded border border-border/70 shadow-2xs">
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  setCustomStrike(activeStrike - strikeStep)
                }}
                className="px-1 text-[11px] text-muted-foreground hover:text-foreground font-bold hover:bg-muted rounded cursor-pointer"
                title={`Strike down (-${strikeStep} pt)`}
              >
                -
              </button>
              <select
                value={activeStrike}
                onChange={(e) => {
                  e.stopPropagation()
                  setCustomStrike(Number(e.target.value))
                }}
                onClick={(e) => e.stopPropagation()}
                className="bg-transparent font-mono font-bold text-xs text-foreground focus:outline-none cursor-pointer text-center px-0.5"
                title="Select Any Strike Price"
              >
                {strikeChoices.map((stk) => (
                  <option key={stk} value={stk} className="bg-popover text-popover-foreground">
                    {stk} {stk === currentAtmStrike ? "(ATM)" : stk > currentAtmStrike ? `(+${stk - currentAtmStrike})` : `(${stk - currentAtmStrike})`}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  setCustomStrike(activeStrike + strikeStep)
                }}
                className="px-1 text-[11px] text-muted-foreground hover:text-foreground font-bold hover:bg-muted rounded cursor-pointer"
                title={`Strike up (+${strikeStep} pt)`}
              >
                +
              </button>
            </div>

            {activeSpotTrade && (
              <span className={`font-mono text-xs font-bold ${pnlClass(activeSpotTrade.option_pnl_rs ?? activeSpotTrade.pnl_rs ?? 0)}`}>
                {(activeSpotTrade.option_pnl_rs ?? activeSpotTrade.pnl_rs ?? 0) >= 0 ? "+" : ""}
                {fmtRs(activeSpotTrade.option_pnl_rs ?? activeSpotTrade.pnl_rs ?? 0)}
              </span>
            )}

            <div className="flex items-center gap-1.5 border-l border-border pl-1.5 ml-0.5">
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  setScalpOptionType((t) => (t === "CE" ? "PE" : "CE"))
                }}
                className={`px-1.5 py-0.5 rounded text-[10px] font-bold cursor-pointer transition-colors ${
                  scalpOptionType === "CE"
                    ? "bg-emerald-600 text-white"
                    : "bg-rose-600 text-white"
                }`}
                title="Click to toggle CE / PE"
              >
                {scalpOptionType}
              </button>
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); handleScalpOrder("BUY", scalpOptionType) }}
                disabled={scalpBusy}
                className="px-2.5 py-1 rounded text-[10px] font-bold bg-emerald-600 hover:bg-emerald-700 text-white shadow-2xs cursor-pointer"
                title={`Buy ${scalpSpot} ${activeStrike} ${scalpOptionType}`}
              >
                BUY
              </button>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  if (activeSpotTrade) {
                    handleScalpExit()
                  } else {
                    handleScalpOrder("SELL", scalpOptionType)
                  }
                }}
                disabled={scalpBusy}
                className="px-2.5 py-1 rounded text-[10px] font-bold bg-rose-600 hover:bg-rose-700 text-white shadow-2xs cursor-pointer"
                title={activeSpotTrade ? "Square Off Position" : `Sell ${scalpSpot} ${activeStrike} ${scalpOptionType}`}
              >
                SELL
              </button>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  setScalpPos((pos) => {
                    const sideW = isSidePanelOpen ? (window.innerWidth >= 1024 ? 384 : 320) : 0
                    const maxX = Math.max(70, window.innerWidth - sideW - 80 - 285)
                    const maxY = Math.max(105, window.innerHeight - 56 - 310)
                    return {
                      x: Math.min(pos.x, maxX),
                      y: Math.min(pos.y, maxY),
                    }
                  })
                  setIsScalpMinimized(false)
                }}
                className="p-1 hover:bg-muted rounded text-muted-foreground hover:text-foreground ml-0.5 cursor-pointer"
                title="Expand Scalper"
              >
                <Maximize2 className="w-3 h-3" />
              </button>
            </div>
          </div>
        ) : (
          /* EXPANDED PRO FLOATING SCALPER PANEL (COMPACT 315px, SL/TP READY & KOTAK SYNC) */
          <div
            style={{ left: `${scalpPos.x}px`, top: `${scalpPos.y}px` }}
            className="fixed z-40 w-[315px] bg-card/95 dark:bg-card/95 backdrop-blur-md border border-border shadow-2xl rounded-xl overflow-hidden select-none animate-fadeIn transition-shadow hover:shadow-primary/10 ring-1 ring-border/50 text-xs"
          >
            {/* Draggable Header */}
            <div
              onMouseDown={handleDragStart}
              className="flex items-center justify-between px-3 py-1.5 bg-muted/60 dark:bg-muted/40 border-b border-border/70 cursor-grab active:cursor-grabbing"
            >
              <div className="flex items-center space-x-1.5">
                <GripVertical className="w-3.5 h-3.5 text-muted-foreground" />
                <Zap className="w-3.5 h-3.5 text-amber-500 fill-amber-500" />
                <span className="font-bold text-[11px] tracking-wider uppercase text-foreground">Scalper</span>
                <span
                  className="px-1.5 py-0.2 text-[9px] font-extrabold rounded bg-emerald-500/20 border border-emerald-500/50 text-emerald-600 dark:text-emerald-400 tracking-wide uppercase"
                  title="All scalper orders are executed strictly as LIVE real orders on Kotak Neo (Zero Brokerage)."
                >
                  LIVE (Kotak)
                </span>
                <span className="text-[10px] font-mono font-bold text-foreground bg-muted px-1.5 py-0.2 rounded border border-border">
                  {scalpSpot} {activeStrike} {scalpOptionType}
                </span>
              </div>
              <div className="flex items-center space-x-1">
                <button
                  type="button"
                  onClick={() => {
                    setScalpPos((_pos) => {
                      const sideW = isSidePanelOpen ? (window.innerWidth >= 1024 ? 384 : 320) : 0
                      const widgetW = 270
                      const centerX = Math.max(70, Math.round((window.innerWidth - sideW - widgetW) / 2))
                      return {
                        x: centerX,
                        y: Math.max(110, window.innerHeight - 56 - 44),
                      }
                    })
                    setHasDraggedMinScalp(false); setIsScalpMinimized(true)
                  }}
                  className="p-1 hover:bg-muted rounded text-muted-foreground hover:text-foreground cursor-pointer"
                  title="Minimize to Pill"
                >
                  <Minus className="w-3 h-3" />
                </button>
                <button
                  type="button"
                  onClick={() => setShowScalpBar(false)}
                  className="p-1 hover:bg-muted rounded text-muted-foreground hover:text-foreground cursor-pointer"
                  title="Close Scalper"
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            </div>

            {/* Widget Content */}
            <div className="p-2.5 space-y-2">
              {status?.risk_guardian?.is_locked ? (
                <div className="p-2 rounded-md bg-rose-500/15 border border-rose-500/40 text-rose-600 dark:text-rose-400 text-[11px] font-semibold flex items-center justify-between gap-1.5 shadow-xs">
                  <div className="flex items-center gap-1.5">
                    <ShieldAlert className="w-4 h-4 shrink-0 text-rose-500 animate-pulse" />
                    <div className="leading-tight">
                      <div>Daily Loss Limit Breached (-Rs. {(status?.risk_guardian?.daily_loss_limit || status?.daily_loss_limit || 2000).toLocaleString('en-IN')})</div>
                      <div className="text-[10px] font-normal opacity-90">Auto-closing active. Trading halted for the day.</div>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={async () => {
                      if (confirm("Reset Risk Guardian? This will anchor your current P&L as the baseline and give you a fresh loss buffer.")) {
                        try {
                          const res = await postJSON<{ ok: boolean; message: string }>("/api/risk-guardian/reset", {})
                          toast.success(res.message || "Risk Guardian reset successfully!")
                          reloadStatus()
                        } catch (err: any) {
                          toast.error(err?.message || "Failed to reset Risk Guardian")
                        }
                      }
                    }}
                    className="px-2 py-1 rounded bg-rose-600 hover:bg-rose-700 text-white font-bold text-[10px] tracking-wide shrink-0 cursor-pointer shadow-xs transition"
                  >
                    Reset & Unlock
                  </button>
                </div>
              ) : (
                <div className="px-2 py-1 rounded bg-muted/40 border border-border/40 text-[10px] text-muted-foreground flex items-center justify-between">
                  <span className="flex items-center gap-1">
                    <ShieldCheck className="w-3 h-3 text-emerald-500" />
                    <span>Risk Guard: -₹{(status?.risk_guardian?.daily_loss_limit || 2000).toLocaleString('en-IN')}</span>
                  </span>
                  <span className="font-mono text-amber-500 font-medium">
                    Per-Trade SL: -₹{status?.risk_guardian?.per_trade_loss_limit || 650}/lot (-{status?.risk_guardian?.per_trade_loss_pct || 20}%) [Dynamic]
                  </span>
                </div>
              )}

              {/* Row 1: Spot Selector (NIFTY vs SENSEX) */}
              <div className="grid grid-cols-2 gap-1.5 p-0.5 bg-muted/60 rounded-md border border-border">
                <button
                  type="button"
                  onClick={() => {
                    setScalpSpot("NIFTY")
                    setCustomStrike(null)
                    if (activeChart !== "DUAL") setActiveChart("NIFTY")
                  }}
                  className={`py-1 text-[11px] font-bold rounded transition-all text-center flex items-center justify-center gap-1.5 cursor-pointer ${
                    scalpSpot === "NIFTY"
                      ? "bg-primary text-primary-foreground shadow-2xs font-extrabold"
                      : "text-muted-foreground hover:text-foreground hover:bg-muted"
                  }`}
                  title="Select NSE NIFTY"
                >
                  <span>NIFTY</span>
                  <span className="font-mono text-[10px] opacity-85 font-normal">{Math.round(niftyLtp)}</span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setScalpSpot("SENSEX")
                    setCustomStrike(null)
                    if (activeChart !== "DUAL") setActiveChart("SENSEX")
                  }}
                  className={`py-1 text-[11px] font-bold rounded transition-all text-center flex items-center justify-center gap-1.5 cursor-pointer ${
                    scalpSpot === "SENSEX"
                      ? "bg-primary text-primary-foreground shadow-2xs font-extrabold"
                      : "text-muted-foreground hover:text-foreground hover:bg-muted"
                  }`}
                  title="Select BSE SENSEX"
                >
                  <span>SENSEX</span>
                  <span className="font-mono text-[10px] opacity-85 font-normal">{Math.round(sensexLtp)}</span>
                </button>
              </div>

              {/* Row 2: Strike Selector & CE / PE Toggle */}
              <div className="flex items-center justify-between gap-1.5">
                {/* Strike Selector: 51 Strikes Dropdown + Direct Number Input + ATM Button */}
                <div className="flex items-center space-x-1.5 flex-1 min-w-0">
                  <span className="text-muted-foreground font-semibold shrink-0 text-[11px]">Strike:</span>
                  <select
                    value={activeStrike}
                    onChange={(e) => setCustomStrike(Number(e.target.value))}
                    className="w-full bg-background border border-border rounded px-1.5 py-0.5 font-mono font-bold text-foreground focus:outline-none focus:ring-1 focus:ring-primary cursor-pointer h-7 text-xs shadow-2xs"
                    title="Select Strike Price"
                  >
                    {strikeChoices.map((stk) => (
                      <option key={stk} value={stk}>
                        {stk} {stk === currentAtmStrike ? "★ (ATM)" : stk > currentAtmStrike ? `(+${stk - currentAtmStrike})` : `(${stk - currentAtmStrike})`}
                      </option>
                    ))}
                  </select>
                  <input
                    type="number"
                    step={strikeStep}
                    value={activeStrike}
                    onChange={(e) => setCustomStrike(Number(e.target.value))}
                    className="w-20 bg-background border border-border rounded px-1 py-0.5 font-mono font-bold text-foreground text-xs text-center focus:outline-none focus:ring-1 focus:ring-primary h-7 shadow-2xs"
                    title="Or type any custom strike directly"
                    placeholder="Strike"
                  />
                  {customStrike !== null && customStrike !== currentAtmStrike && (
                    <button
                      type="button"
                      onClick={() => setCustomStrike(null)}
                      className="px-1.5 py-0.5 rounded text-[10px] font-bold bg-muted hover:bg-muted/80 text-muted-foreground hover:text-foreground h-7 border border-border cursor-pointer shrink-0"
                      title="Reset to ATM Strike"
                    >
                      ATM
                    </button>
                  )}
                </div>

                {/* Option Type: CE / PE Toggle Buttons */}
                <div className="flex items-center p-0.5 bg-muted/80 rounded border border-border h-7 shrink-0 shadow-2xs">
                  <button
                    type="button"
                    onClick={() => setScalpOptionType("CE")}
                    className={`px-2.5 py-0.5 text-xs font-bold rounded transition-all cursor-pointer ${
                      scalpOptionType === "CE"
                        ? "bg-emerald-600 text-white shadow-2xs font-extrabold"
                        : "text-muted-foreground hover:text-foreground"
                    }`}
                    title="Call Option (CE)"
                  >
                    CE
                  </button>
                  <button
                    type="button"
                    onClick={() => setScalpOptionType("PE")}
                    className={`px-2.5 py-0.5 text-xs font-bold rounded transition-all cursor-pointer ${
                      scalpOptionType === "PE"
                        ? "bg-rose-600 text-white shadow-2xs font-extrabold"
                        : "text-muted-foreground hover:text-foreground"
                    }`}
                    title="Put Option (PE)"
                  >
                    PE
                  </button>
                </div>
              </div>

              {/* Row 3: Lots & Quantity Stepper */}
              <div className="flex items-center justify-between p-1.5 rounded bg-muted/30 border border-border/70 text-[11px]">
                <div className="flex items-center space-x-1.5">
                  <span className="text-muted-foreground font-semibold">Lots:</span>
                  <div className="flex items-center border border-border rounded bg-background overflow-hidden h-6 shadow-2xs">
                    <button
                      type="button"
                      onClick={() => setScalpLots((l) => Math.max(1, l - 1))}
                      className="w-6 h-full hover:bg-muted text-foreground font-bold flex items-center justify-center cursor-pointer text-sm border-r border-border/70 active:bg-muted/80"
                      title="Decrease Lots (-)"
                    >
                      −
                    </button>
                    <input
                      type="number"
                      min={1}
                      max={50}
                      value={scalpLots}
                      onChange={(e) => setScalpLots(Math.max(1, parseInt(e.target.value) || 1))}
                      className="w-8 text-center font-mono font-bold text-foreground bg-transparent text-xs focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => setScalpLots((l) => Math.min(50, l + 1))}
                      className="w-6 h-full hover:bg-muted text-foreground font-bold flex items-center justify-center cursor-pointer text-sm border-l border-border/70 active:bg-muted/80"
                      title="Increase Lots (+)"
                    >
                      +
                    </button>
                  </div>
                  <span className="text-muted-foreground font-mono text-[10px]">
                    ={scalpLots * (scalpSpot === "SENSEX" ? 20 : 65)}Q
                  </span>
                </div>

                <div className="flex items-center gap-1">
                  {[1, 2, 3, 5].map((lt) => (
                    <button
                      key={`lot-preset-${lt}`}
                      type="button"
                      onClick={() => setScalpLots(lt)}
                      className={`px-1.5 py-0.5 text-[9px] font-mono font-bold rounded border transition-colors ${
                        scalpLots === lt
                          ? "bg-primary text-primary-foreground border-primary shadow-2xs"
                          : "bg-background border-border text-muted-foreground hover:text-foreground hover:bg-muted"
                      }`}
                    >
                      {lt}L
                    </button>
                  ))}
                </div>
              </div>

              {/* Row 4: Compact, Ergonomic TP & SL Boxes */}
              <div className="grid grid-cols-2 gap-2">
                {/* TP (Target Profit Pts) Box */}
                <div className="p-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/5 dark:bg-emerald-950/20 space-y-1">
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="text-emerald-600 dark:text-emerald-400 font-bold flex items-center gap-1">
                      <Target className="w-3 h-3" /> TP (Target)
                    </span>
                    {scalpTp > 0 && (
                      <button
                        type="button"
                        onClick={() => setScalpTp(0)}
                        className="text-[9px] text-muted-foreground hover:text-rose-500 font-mono"
                      >
                        clear
                      </button>
                    )}
                  </div>
                  <div className="relative">
                    <span className="absolute left-2 top-1/2 -translate-y-1/2 font-mono font-bold text-[11px] text-emerald-600">+</span>
                    <input
                      type="number"
                      min={0}
                      max={1000}
                      step={scalpSpot === "SENSEX" ? 10 : 5}
                      value={scalpTp === 0 ? "" : scalpTp}
                      placeholder="0"
                      onChange={(e) => setScalpTp(Math.max(0, parseFloat(e.target.value) || 0))}
                      className="w-full pl-5 pr-6 py-0.5 font-mono font-bold text-xs text-emerald-600 dark:text-emerald-400 bg-background border border-emerald-500/40 rounded shadow-2xs focus:outline-none focus:ring-1 focus:ring-emerald-500 h-6.5 text-center"
                      title="Target Profit Points (0 = off)"
                    />
                    <span className="absolute right-1.5 top-1/2 -translate-y-1/2 font-mono text-[9px] text-muted-foreground">pt</span>
                  </div>
                  {/* TP Presets */}
                  <div className="grid grid-cols-4 gap-0.5 pt-0.5">
                    {[10, 15, 25, 40].map((pt) => (
                      <button
                        key={`tp-${pt}`}
                        type="button"
                        onClick={() => setScalpTp(pt)}
                        className={`py-0.5 text-[9px] font-mono font-bold rounded border transition-colors ${
                          scalpTp === pt
                            ? "bg-emerald-600 text-white border-emerald-600 shadow-2xs"
                            : "bg-background border-border hover:bg-muted text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        +{pt}
                      </button>
                    ))}
                  </div>
                </div>

                {/* TL (Stop Loss Pts) Box */}
                <div className="p-1.5 rounded-lg border border-rose-500/30 bg-rose-500/5 dark:bg-rose-950/20 space-y-1">
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="text-rose-600 dark:text-rose-400 font-bold flex items-center gap-1">
                      <ShieldAlert className="w-3 h-3" /> TL / SL (Stop)
                    </span>
                    {scalpTs > 0 && (
                      <button
                        type="button"
                        onClick={() => setScalpTs(0)}
                        className="text-[9px] text-muted-foreground hover:text-rose-500 font-mono"
                      >
                        clear
                      </button>
                    )}
                  </div>
                  <div className="relative">
                    <span className="absolute left-2 top-1/2 -translate-y-1/2 font-mono font-bold text-[11px] text-rose-600">−</span>
                    <input
                      type="number"
                      min={0}
                      max={1000}
                      step={scalpSpot === "SENSEX" ? 10 : 5}
                      value={scalpTs === 0 ? "" : scalpTs}
                      placeholder="0"
                      onChange={(e) => setScalpTs(Math.max(0, parseFloat(e.target.value) || 0))}
                      className="w-full pl-5 pr-6 py-0.5 font-mono font-bold text-xs text-rose-600 dark:text-rose-400 bg-background border border-rose-500/40 rounded shadow-2xs focus:outline-none focus:ring-1 focus:ring-rose-500 h-6.5 text-center"
                      title="Stop Loss Points (0 = off)"
                    />
                    <span className="absolute right-1.5 top-1/2 -translate-y-1/2 font-mono text-[9px] text-muted-foreground">pt</span>
                  </div>
                  {/* TL Presets */}
                  <div className="grid grid-cols-4 gap-0.5 pt-0.5">
                    {[5, 10, 15, 25].map((pt) => (
                      <button
                        key={`tl-${pt}`}
                        type="button"
                        onClick={() => setScalpTs(pt)}
                        className={`py-0.5 text-[9px] font-mono font-bold rounded border transition-colors ${
                          scalpTs === pt
                            ? "bg-rose-600 text-white border-rose-600 shadow-2xs"
                            : "bg-background border-border hover:bg-muted text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        -{pt}
                      </button>
                    ))}
                  </div>
                </div>
              </div>

              {/* Row 5: Action Buttons */}
              <div className="grid grid-cols-2 gap-1.5 pt-0.5">
                <Button
                  size="sm"
                  disabled={scalpBusy || Boolean(status?.risk_guardian?.is_locked)}
                  onClick={() => handleScalpOrder("BUY", scalpOptionType)}
                  className={`h-8 text-xs font-bold flex items-center justify-center gap-1 shadow-sm ${
                    status?.risk_guardian?.is_locked
                      ? "bg-muted text-muted-foreground border border-border cursor-not-allowed"
                      : "bg-emerald-600 hover:bg-emerald-700 text-white cursor-pointer"
                  }`}
                  title={
                    status?.risk_guardian?.is_locked
                      ? "Trading locked by Risk Guardian (Max Daily Loss reached)"
                      : `Buy ${scalpSpot} ${activeStrike} ${scalpOptionType}${scalpTp > 0 ? ` TP:${scalpTp}pt` : ""}${scalpTs > 0 ? ` TS:${scalpTs}pt` : ""}`
                  }
                >
                  {scalpBusy ? (
                    <Loader2 className="w-3 h-3 animate-spin" />
                  ) : status?.risk_guardian?.is_locked ? (
                    <ShieldAlert className="w-3.5 h-3.5 text-rose-500" />
                  ) : (
                    <ArrowUpRight className="w-3.5 h-3.5" />
                  )}
                  <span>
                    {status?.risk_guardian?.is_locked
                      ? "BUY LOCKED"
                      : `BUY ${scalpOptionType} (LIVE)`}
                  </span>
                </Button>

                <Button
                  size="sm"
                  disabled={scalpBusy}
                  onClick={() => {
                    if (activeSpotTrade) {
                      handleScalpExit()
                    } else {
                      handleScalpOrder("SELL", scalpOptionType)
                    }
                  }}
                  className="h-8 text-xs font-bold bg-rose-600 hover:bg-rose-700 text-white flex items-center justify-center gap-1 shadow-sm cursor-pointer"
                  title={activeSpotTrade ? "Square Off Active Position" : `Sell ${scalpSpot} ${activeStrike} ${scalpOptionType}`}
                >
                  {scalpBusy ? <Loader2 className="w-3 h-3 animate-spin" /> : <ArrowDownRight className="w-3.5 h-3.5" />}
                  <span>{activeSpotTrade ? "EXIT (LIVE)" : `SELL ${scalpOptionType} (LIVE)`}</span>
                </Button>
              </div>

              {/* Row 6: Active Position Card & Kotak Sync */}
              {activeSpotTrade && (
                <div className="bg-muted/70 border border-border/80 p-2 rounded-lg space-y-1.5 animate-fadeIn">
                  <div className="flex items-center justify-between text-xs">
                    <div className="truncate mr-1 min-w-0">
                      <span className="font-bold text-foreground text-xs block truncate">
                        {activeSpotTrade.option || activeSpotTrade.symbol}
                      </span>
                      <span className="text-[10px] text-muted-foreground font-mono">
                        ₹{Number(activeSpotTrade.buy_price || activeSpotTrade.nifty_in || 0).toFixed(1)} ({activeSpotTrade.qty}Q)
                      </span>
                    </div>
                    <span className={`font-mono font-bold text-xs ${pnlClass(activeSpotTrade.option_pnl_rs ?? activeSpotTrade.pnl_rs ?? 0)}`}>
                      {(activeSpotTrade.option_pnl_rs ?? activeSpotTrade.pnl_rs ?? 0) >= 0 ? "+" : ""}
                      {fmtRs(activeSpotTrade.option_pnl_rs ?? activeSpotTrade.pnl_rs ?? 0)}
                    </span>
                  </div>

                  <div className="flex items-center gap-1.5 pt-0.5">
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={scalpBusy}
                      onClick={() => handleUpdateActiveTpTl(activeSpotTrade)}
                      className="flex-1 h-7 text-[11px] font-bold border-emerald-500/60 bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-600 dark:text-emerald-400 flex items-center justify-center gap-1 shadow-xs cursor-pointer"
                      title="Update SL and TP directly on Kotak Neo order book"
                    >
                      <Zap className="w-3 h-3 fill-emerald-500" />
                      <span>Sync TP/SL Kotak</span>
                    </Button>

                    <Button
                      size="sm"
                      variant="destructive"
                      disabled={scalpBusy}
                      onClick={handleScalpExit}
                      className="h-7 text-[11px] font-bold bg-rose-600 hover:bg-rose-700 text-white flex items-center justify-center gap-1 shadow-xs cursor-pointer px-2.5"
                    >
                      {scalpBusy ? <Loader2 className="w-3 h-3 animate-spin" /> : <LogOut className="w-3 h-3" />}
                      <span>Exit</span>
                    </Button>
                  </div>
                </div>
              )}
            </div>
          </div>
        )
      )}

      {/* 2. MAIN WORKSPACE CONTAINER */}
      <div className="flex-1 min-h-0 flex flex-col md:flex-row overflow-hidden relative">
        {/* LEFT / CENTER: FULL-WIDTH / FLEX-1 CANDLESTICK CHART */}
        <div className="flex-1 min-w-0 flex flex-col overflow-hidden bg-background">
          {/* CANDLESTICK CHART CANVAS */}
          <main className="flex-1 min-h-0 p-1.5 grid gap-1.5 overflow-hidden" style={{
            gridTemplateColumns: activeChart === "DUAL" ? "minmax(0, 1fr) minmax(0, 1fr)" : "minmax(0, 1fr)",
            gridTemplateRows: "minmax(0, 1fr)"
          }}>
            {/* NIFTY CHART */}
            {(activeChart === "NIFTY" || activeChart === "DUAL") && (
              <div className="flex flex-col min-w-0 min-h-0 h-full bg-card border border-border rounded-lg overflow-hidden shadow-xs relative">
                <div className="flex-none px-3 py-1.5 bg-muted/40 border-b border-border flex items-center justify-between text-xs gap-2">
                  {/* Left: Index Info & Spot */}
                  <div className="flex items-center space-x-2 min-w-0 overflow-x-auto">
                    <span className="font-bold text-foreground tracking-wide shrink-0">NSE NIFTY 50</span>
                    <span className="text-[10px] px-1.5 py-0.2 rounded bg-muted text-muted-foreground font-mono shrink-0">1m</span>
                    <span className="text-muted-foreground font-mono text-[11px] shrink-0">
                      Spot: <span className="font-bold text-foreground">{niftyLtp.toLocaleString("en-IN", { maximumFractionDigits: 1 })}</span>
                    </span>
                    {(niftyDay.data?.vix?.close != null || sensexDay.data?.vix?.close != null) && (() => {
                      const vx = niftyDay.data?.vix ?? sensexDay.data?.vix
                      if (!vx?.close) return null
                      return (
                        <div className="flex items-baseline gap-1 px-1.5 py-0.5 rounded border border-border/60 bg-muted/40 font-mono text-xs shrink-0" title={`India VIX: ${vx.close.toFixed(2)}`}>
                          <span className="text-[10px] font-bold text-muted-foreground uppercase">VIX</span>
                          <span className="text-xs font-bold text-foreground">{vx.close.toFixed(2)}</span>
                          {vx.change_pct != null && (
                            <span className={cn("text-[10px] font-semibold", vx.change_pct > 0 ? "text-amber-500" : "text-sky-500")}>
                              {vx.change_pct >= 0 ? "+" : ""}{vx.change_pct.toFixed(2)}%
                            </span>
                          )}
                        </div>
                      )
                    })()}
                  </div>

                  {/* Right: Side Panel Toggle Button */}
                  {activeChart === "NIFTY" && (
                    <button
                      type="button"
                      onClick={() => setIsSidePanelOpen(!isSidePanelOpen)}
                      className={`px-2 py-0.5 rounded text-[11px] font-semibold border transition-all flex items-center gap-1.5 cursor-pointer shadow-2xs shrink-0 ${
                        isSidePanelOpen
                          ? "bg-primary text-primary-foreground border-primary"
                          : "bg-background/80 hover:bg-muted text-muted-foreground hover:text-foreground border-border"
                      }`}
                      title={isSidePanelOpen ? "Collapse Trades Side Panel" : "Open Trades & Positions Panel"}
                    >
                      <PanelRightClose className={`w-3.5 h-3.5 transition-transform ${!isSidePanelOpen ? "rotate-180" : ""}`} />
                      <span>Trades ({totalActiveCount})</span>
                    </button>
                  )}
                </div>
                <div className="flex-1 min-h-0 relative">
                  <CandleChart
                    date={today}
                    symbol="NIFTY"
                    candles={niftyDay.data?.candles ?? []}
                    forming={niftyDay.data?.forming}
                    currentPrice={niftyLtp}
                    setup={niftyDay.data?.setup}
                    trades={niftyChartTrades}
                    showKeyLevels={true}
                    showTradeLevels={true}
                    className="h-full w-full"
                    zoomable={true}
                    resetKey={`nifty-${activeChart}`}
                  />
                </div>
              </div>
            )}
            {/* SENSEX CHART */}
            {(activeChart === "SENSEX" || activeChart === "DUAL") && (
              <div className="flex flex-col min-w-0 min-h-0 h-full bg-card border border-border rounded-lg overflow-hidden shadow-xs relative">
                <div className="flex-none px-3 py-1.5 bg-muted/40 border-b border-border flex items-center justify-between text-xs gap-2">
                  {/* Left: Index Info & Spot & Active Trade Status */}
                  <div className="flex items-center space-x-2 min-w-0 overflow-x-auto">
                    <span className="font-bold text-foreground tracking-wide shrink-0">BSE SENSEX</span>
                    <span className="text-[10px] px-1.5 py-0.2 rounded bg-muted text-muted-foreground font-mono shrink-0">1m</span>
                    <span className="text-muted-foreground font-mono text-[11px] shrink-0">
                      Spot: <span className="font-bold text-foreground">{sensexLtp.toLocaleString("en-IN", { maximumFractionDigits: 1 })}</span>
                    </span>
                    {(sensexDay.data?.vix?.close != null || niftyDay.data?.vix?.close != null) && (() => {
                      const vx = sensexDay.data?.vix ?? niftyDay.data?.vix
                      if (!vx?.close) return null
                      return (
                        <div className="flex items-baseline gap-1 px-1.5 py-0.5 rounded border border-border/60 bg-muted/40 font-mono text-xs shrink-0" title={`India VIX: ${vx.close.toFixed(2)}`}>
                          <span className="text-[10px] font-bold text-muted-foreground uppercase">VIX</span>
                          <span className="text-xs font-bold text-foreground">{vx.close.toFixed(2)}</span>
                          {vx.change_pct != null && (
                            <span className={cn("text-[10px] font-semibold", vx.change_pct > 0 ? "text-amber-500" : "text-sky-500")}>
                              {vx.change_pct >= 0 ? "+" : ""}{vx.change_pct.toFixed(2)}%
                            </span>
                          )}
                        </div>
                      )
                    })()}

                    {/* Integrated In-Trade Pill removed — active position shown in /paper only */}
                  </div>

                  {/* Right: Side Panel Toggle Button */}
                  {(activeChart === "SENSEX" || activeChart === "DUAL") && (
                    <button
                      type="button"
                      onClick={() => setIsSidePanelOpen(!isSidePanelOpen)}
                      className={`px-2 py-0.5 rounded text-[11px] font-semibold border transition-all flex items-center gap-1.5 cursor-pointer shadow-2xs shrink-0 ${
                        isSidePanelOpen
                          ? "bg-primary text-primary-foreground border-primary"
                          : "bg-background/80 hover:bg-muted text-muted-foreground hover:text-foreground border-border"
                      }`}
                      title={isSidePanelOpen ? "Collapse Trades Side Panel" : "Open Trades & Positions Panel"}
                    >
                      <PanelRightClose className={`w-3.5 h-3.5 transition-transform ${!isSidePanelOpen ? "rotate-180" : ""}`} />
                      <span>Trades ({totalActiveCount})</span>
                    </button>
                  )}
                </div>
                <div className="flex-1 min-h-0 relative">
                  <CandleChart
                    date={today}
                    symbol="SENSEX"
                    candles={sensexDay.data?.candles ?? []}
                    forming={sensexDay.data?.forming}
                    currentPrice={sensexLtp}
                    setup={sensexDay.data?.setup}
                    trades={sensexChartTrades}
                    showKeyLevels={true}
                    showTradeLevels={true}
                    className="h-full w-full"
                    zoomable={true}
                    resetKey={`sensex-${activeChart}`}
                  />
                </div>
              </div>
            )}

          </main>
        </div>

        {/* SIDE PANEL */}
        {isSidePanelOpen && (
          <aside className="w-80 lg:w-96 flex-none bg-card border-l border-border flex flex-col shadow-xs overflow-hidden z-10 animate-fadeIn">
            {/* Header: Clean Segmented Tabs & Collapse Button */}
            <div className="flex-none p-2 border-b border-border bg-muted/30 flex items-center justify-between gap-1.5">
              <div className="flex items-center bg-muted/80 p-0.5 rounded-lg border border-border flex-1">
                <button
                  onClick={() => setSideTab("ACTIVE")}
                  className={`flex-1 py-1 text-[11px] font-semibold rounded transition-all flex items-center justify-center gap-1 cursor-pointer ${
                    sideTab === "ACTIVE"
                      ? "bg-background text-foreground shadow-xs font-bold"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <Radio className={`w-2.5 h-2.5 ${totalActiveCount > 0 ? "text-emerald-500 animate-pulse" : "text-muted-foreground"}`} />
                  <span>Active</span>
                  <span className={`px-1 py-0.2 rounded text-[9px] font-mono font-bold leading-none ${
                    totalActiveCount > 0 ? "bg-emerald-500 text-white" : "bg-muted text-muted-foreground"
                  }`}>
                    {totalActiveCount}
                  </span>
                </button>
                <button
                  onClick={() => setSideTab("CLOSED")}
                  className={`flex-1 py-1 text-[11px] font-semibold rounded transition-all flex items-center justify-center gap-1 cursor-pointer ${
                    sideTab === "CLOSED"
                      ? "bg-background text-foreground shadow-xs font-bold"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <Clock className="w-2.5 h-2.5 text-muted-foreground" />
                  <span>Closed</span>
                  <span className="px-1 py-0.2 rounded text-[9px] font-mono font-bold bg-muted text-muted-foreground leading-none">
                    {closedTrades.length}
                  </span>
                </button>
                <button
                  onClick={() => setSideTab("ENGINES")}
                  className={`flex-1 py-1 text-[11px] font-semibold rounded transition-all flex items-center justify-center gap-1 cursor-pointer ${
                    sideTab === "ENGINES"
                      ? "bg-background text-foreground shadow-xs font-bold"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <Terminal className="w-2.5 h-2.5 text-emerald-500" />
                  <span>Logs</span>
                </button>
                <button
                  onClick={() => setSideTab("SUMMARY")}
                  className={`flex-1 py-1 text-[11px] font-semibold rounded transition-all flex items-center justify-center gap-1 cursor-pointer ${
                    sideTab === "SUMMARY"
                      ? "bg-background text-foreground shadow-xs font-bold"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <TrendingUp className="w-2.5 h-2.5 text-primary" />
                  <span>Summary</span>
                </button>
              </div>

              <button
                onClick={() => setIsSidePanelOpen(false)}
                className="p-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-muted cursor-pointer transition-colors"
                title="Collapse Side Panel"
              >
                <PanelRightClose className="w-4 h-4" />
              </button>
            </div>

            {/* MODE SWITCHER: REAL LIVE VS APEX DUO PAPER */}
            <div className="px-3 pt-2 pb-1.5 border-b border-border/70 bg-muted/20">
              <div className="grid grid-cols-2 gap-1.5 p-0.5 bg-muted/80 rounded-md border border-border">
                <button
                  type="button"
                  onClick={() => setTradeModeFilter("LIVE")}
                  className={`py-1 text-xs font-bold rounded flex items-center justify-center gap-1.5 transition-all cursor-pointer ${
                    tradeModeFilter === "LIVE"
                      ? "bg-background text-foreground shadow-2xs font-extrabold"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <span className="size-2 rounded-full bg-rose-500" />
                  <span>Real Live (Kotak)</span>
                  <span className="text-[10px] font-mono opacity-80">({liveMetrics.openCount + liveMetrics.closedCount})</span>
                </button>
                <button
                  type="button"
                  onClick={() => setTradeModeFilter("PAPER")}
                  className={`py-1 text-xs font-bold rounded flex items-center justify-center gap-1.5 transition-all cursor-pointer ${
                    tradeModeFilter === "PAPER"
                      ? "bg-background text-foreground shadow-2xs font-extrabold"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <span className="size-2 rounded-full bg-sky-400" />
                  <span>Apex Duo (Paper)</span>
                  <span className="text-[10px] font-mono opacity-80">({paperMetrics.openCount + strategyActiveCount + paperMetrics.closedCount})</span>
                </button>
              </div>
            </div>

            {/* TAB CONTENTS */}
            <div className="flex-1 overflow-y-auto">
              {/* TAB 1: ACTIVE */}
              {sideTab === "ACTIVE" && (
                <div className="p-3 space-y-2.5">
                  {/* Automated Strategy Active Positions (Apex Duo Trend Runner) */}
                  {activeSensexStrategy && (
                    <ActiveStrategyPositionCard
                      symbol="SENSEX"
                      state={activeSensexStrategy}
                      currentLtp={sensexLtp}
                      onSelectSymbol={() => {
                        setActiveChart("SENSEX")
                        setScalpSpot("SENSEX")
                      }}
                      isLiveMode={tradeModeFilter === "LIVE"}
                    />
                  )}
                  {activeNiftyStrategy && (
                    <ActiveStrategyPositionCard
                      symbol="NIFTY"
                      state={activeNiftyStrategy}
                      currentLtp={niftyLtp}
                      onSelectSymbol={() => {
                        setActiveChart("NIFTY")
                        setScalpSpot("NIFTY")
                      }}
                      isLiveMode={tradeModeFilter === "LIVE"}
                    />
                  )}

                  {/* Manual / Scalp Open Positions */}
                  {openTrades.map((trade, idx) => (
                    <ActiveTradeCard
                      key={`active-trade-${idx}-${trade.option || trade.symbol}`}
                      trade={trade}
                      onUpdateTpTl={async (t: OptionTrade, tp: number, tl: number) => {
                        await handleUpdateActiveTpTl(t, tp, tl)
                      }}
                      onSquareOff={(t: OptionTrade) => setExitTarget(t)}
                    />
                  ))}

                  {/* Empty state when neither strategy nor manual trades are open */}
                  {!activeSensexStrategy && !activeNiftyStrategy && openTrades.length === 0 && (
                    <div className="flex flex-col items-center justify-center py-16 text-center text-muted-foreground px-4">
                      <ShieldCheck className="w-9 h-9 mb-2 text-muted-foreground/50" />
                      <div className="text-xs font-semibold text-foreground">No Active Positions</div>
                      <div className="text-[11px] mt-1 text-muted-foreground">Automated strategy and manual positions will appear here live</div>
                    </div>
                  )}
                </div>
              )}

              {/* TAB 2: CLOSED TRADES */}
              {sideTab === "CLOSED" && (
                <div className="p-3 space-y-2">
                  {closedTrades.length === 0 ? (
                    <div className="flex flex-col items-center justify-center py-16 text-center text-muted-foreground px-4">
                      <Clock className="w-9 h-9 mb-2 text-muted-foreground/50" />
                      <div className="text-xs font-semibold text-foreground">No Closed Trades Yet</div>
                      <div className="text-[11px] mt-1 text-muted-foreground">Trades will appear here as they are squared off or hit targets</div>
                    </div>
                  ) : (
                    closedTrades.map((trade, idx) => {
                      const pnl = trade.net_rs ?? trade.pnl_rs ?? 0
                      const pts = trade.nifty_points ?? trade.pnl_points ?? 0
                      const isProfitable = pnl >= 0
                      const buyPx = Number(trade.buy_price || 0)
                      const sellPx = Number(trade.sell_price || 0)
                      const isCall = trade.side === "CALL" || trade.side === "BUY" || trade.side === "CE"
                      const stageRaw = String((trade as any).stage || (trade as any).setup || trade.trigger_label || trade.mode || "").toUpperCase()
                      const stratRaw = String(trade.strategy || "").toUpperCase()
                      const isVixTrap = stageRaw.includes("TRAP") || stratRaw.includes("TRAP")
                      const isReentry = stageRaw.includes("REENTRY") || stratRaw.includes("REENTRY")
                      const setupLabel = isVixTrap ? "VIX Trap" : isReentry ? "Re-Entry Runner" : "Trend Runner"

                      return (
                        <div
                          key={`closed-card-${idx}`}
                          onClick={() => handleSelectTrade(trade)}
                          className="p-3 rounded-xl border border-border/70 bg-card hover:bg-muted/40 hover:border-border cursor-pointer transition-all shadow-xs space-y-2.5"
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
                                {trade.entry || "09:30"} ➔ {trade.exit || "15:15"}
                                {trade.qty != null && ` · ${trade.qty} Qty`}
                              </div>
                            </div>

                            {/* Highlighted PnL & Sub-Points */}
                            <div className="text-right shrink-0">
                              <div className={`text-sm sm:text-base font-black font-mono tracking-tight ${
                                isProfitable ? "text-emerald-500 dark:text-emerald-400" : "text-rose-500 dark:text-rose-400"
                              }`}>
                                {isProfitable ? "+" : ""}{fmtRs(pnl)}
                              </div>
                              <div className={`text-[11px] font-bold font-mono ${
                                isProfitable ? "text-emerald-600/80 dark:text-emerald-400/80" : "text-rose-600/80 dark:text-rose-400/80"
                              }`}>
                                {pts >= 0 ? `+${pts.toFixed(1)}` : pts.toFixed(1)} pts
                              </div>
                            </div>
                          </div>

                          {/* Bottom Row: Clean Price Flow & Exit Reason Badge */}
                          <div className="flex items-center justify-between pt-1 border-t border-border/40 text-[11px] font-mono">
                            {buyPx > 0 ? (
                              <div className="flex items-center gap-1.5">
                                <span className="text-[10px] uppercase font-semibold text-muted-foreground tracking-wider">Price</span>
                                <span className="font-bold text-foreground">₹{buyPx.toFixed(1)}</span>
                                <span className="text-muted-foreground/60 text-[10px]">➔</span>
                                <span className="font-bold text-foreground">{sellPx > 0 ? `₹${sellPx.toFixed(1)}` : "Open"}</span>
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
                    })
                  )}
                </div>
              )}

              {/* TAB: ENGINES TELEMETRY & BAR AUDIT */}
              {sideTab === "ENGINES" && (
                <div className="p-3 space-y-3">
                  {/* Status Banner */}
                  <div className="p-2.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <span className="relative flex h-2 w-2">
                        <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75"></span>
                        <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500"></span>
                      </span>
                      <span className="font-bold text-xs text-foreground">Apex Engines Active</span>
                    </div>
                    <span className="text-[10px] font-mono text-muted-foreground">{strategyTelemetry.data?.now}</span>
                  </div>

                  {/* NIFTY Mini Card */}
                  <div className="p-2.5 rounded-lg border bg-muted/30 space-y-1.5 text-xs font-mono">
                    <div className="flex items-center justify-between font-sans">
                      <span className="font-bold text-sky-400">NSE NIFTY</span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-sky-500/10 text-sky-400 border border-sky-500/30">
                        {strategyTelemetry.data?.state?.nifty?.status || "MONITORING"}
                      </span>
                    </div>
                    <div className="flex justify-between text-muted-foreground">
                      <span>Spot LTP:</span>
                      <span className="text-foreground font-bold">{strategyTelemetry.data?.state?.nifty?.spot ? strategyTelemetry.data.state.nifty.spot.toLocaleString("en-IN") : "--"}</span>
                    </div>
                    <div className="flex justify-between text-muted-foreground">
                      <span>15m OR:</span>
                      <span className="text-foreground">{strategyTelemetry.data?.state?.nifty?.or_low || "--"} – {strategyTelemetry.data?.state?.nifty?.or_high || "--"}</span>
                    </div>
                    <div className="flex justify-between text-muted-foreground">
                      <span>OR Width:</span>
                      <span className="text-sky-400">{strategyTelemetry.data?.state?.nifty?.or_range ? `${strategyTelemetry.data.state.nifty.or_range} pt` : "--"}</span>
                    </div>
                  </div>

                  {/* SENSEX Mini Card */}
                  <div className="p-2.5 rounded-lg border bg-muted/30 space-y-1.5 text-xs font-mono">
                    <div className="flex items-center justify-between font-sans">
                      <span className="font-bold text-purple-400">BSE SENSEX</span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-purple-500/10 text-purple-400 border border-purple-500/30">
                        {strategyTelemetry.data?.state?.sensex?.status || "MONITORING"}
                      </span>
                    </div>
                    <div className="flex justify-between text-muted-foreground">
                      <span>Spot LTP:</span>
                      <span className="text-foreground font-bold">{strategyTelemetry.data?.state?.sensex?.spot ? strategyTelemetry.data.state.sensex.spot.toLocaleString("en-IN") : "--"}</span>
                    </div>
                    <div className="flex justify-between text-muted-foreground">
                      <span>15m OR:</span>
                      <span className="text-foreground">{strategyTelemetry.data?.state?.sensex?.or_low || "--"} – {strategyTelemetry.data?.state?.sensex?.or_high || "--"}</span>
                    </div>
                    <div className="flex justify-between text-muted-foreground">
                      <span>OR Width:</span>
                      <span className="text-sky-400">{strategyTelemetry.data?.state?.sensex?.or_range ? `${strategyTelemetry.data.state.sensex.or_range} pt` : "--"}</span>
                    </div>
                  </div>

                  {/* VIX Bias */}
                  <div className="p-2 rounded-lg border bg-muted/20 flex items-center justify-between text-xs">
                    <span className="text-muted-foreground">India VIX Bias:</span>
                    <span className={`font-mono font-bold ${Number(strategyTelemetry.data?.state?.nifty?.vix_chg ?? 0) <= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                      {strategyTelemetry.data?.state?.nifty?.vix_chg ? `${strategyTelemetry.data.state.nifty.vix_chg > 0 ? "+" : ""}${strategyTelemetry.data.state.nifty.vix_chg}%` : "0.0%"}
                    </span>
                  </div>

                  {/* 50% Midpoint Mini Card */}
                  <div className="p-2.5 rounded-lg border bg-muted/30 space-y-1.5 text-xs font-mono">
                    <div className="flex items-center justify-between font-sans">
                      <span className="font-bold text-amber-400">50% MIDPOINT (NIFTY)</span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-400 border border-amber-500/30">
                        {(strategyTelemetry.data?.state as any)?.midpoint?.status || "WAITING"}
                      </span>
                    </div>
                    <div className="flex justify-between text-muted-foreground">
                      <span>Bar / Trades:</span>
                      <span className="text-foreground">
                        {(strategyTelemetry.data?.state as any)?.midpoint?.bar_time || "--:--"} · {(strategyTelemetry.data?.state as any)?.midpoint?.trades_today ?? 0}T
                      </span>
                    </div>
                    {(strategyTelemetry.data?.state as any)?.midpoint?.active_position && (
                      <div className="flex justify-between text-emerald-400">
                        <span>Active:</span>
                        <span className="font-bold">
                          {(strategyTelemetry.data?.state as any).midpoint.active_position.option_symbol}
                        </span>
                      </div>
                    )}
                  </div>

                  {(strategyTelemetry.data?.state as any)?.midpoint_sensex && (
                    <div className="p-2.5 rounded-lg border bg-muted/30 space-y-1.5 text-xs font-mono">
                      <div className="flex items-center justify-between font-sans">
                        <span className="font-bold text-amber-400">50% MIDPOINT (SENSEX)</span>
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-400 border border-amber-500/30">
                          {(strategyTelemetry.data?.state as any)?.midpoint_sensex?.status || "WAITING"}
                        </span>
                      </div>
                      <div className="flex justify-between text-muted-foreground">
                        <span>Bar / Trades:</span>
                        <span className="text-foreground">
                          {(strategyTelemetry.data?.state as any)?.midpoint_sensex?.bar_time || "--:--"} · {(strategyTelemetry.data?.state as any)?.midpoint_sensex?.trades_today ?? 0}T
                        </span>
                      </div>
                    </div>
                  )}

                  {/* Live Activity Log */}
                  <div className="space-y-1.5 pt-1">
                    <div className="text-[11px] font-semibold text-muted-foreground flex items-center justify-between px-0.5">
                      <span className="flex items-center gap-1.5 text-foreground font-bold">
                        <Terminal className="w-3.5 h-3.5 text-emerald-400" /> Live Execution Stream
                      </span>
                      <span className="text-[10px] text-emerald-400 font-mono bg-emerald-500/10 px-1.5 py-0.5 rounded border border-emerald-500/20">
                        ● Live Sync (2s)
                      </span>
                    </div>
                    <div className="h-[430px] overflow-y-auto space-y-2 rounded-xl border border-zinc-800 bg-zinc-950 p-3 font-mono text-[11px] shadow-inner select-text">
                      {strategyTelemetry.data?.logs?.length ? (
                        strategyTelemetry.data.logs.slice(0, 50).map((log: any, i: number) => {
                          const isSignal = log.level === "SIGNAL"
                          const isOrder = log.level === "ORDER" || log.message?.includes("ENTRY") || log.message?.includes("EXIT")
                          const isError = log.level === "ERROR" || log.level === "WARN"
                          return (
                            <div key={i} className="border-b border-zinc-800/80 pb-2 last:border-0 last:pb-0">
                              <div className="flex items-center gap-1.5 text-[10px]">
                                <span className="text-zinc-500 font-bold">[{log.time}]</span>
                                <span className={`px-1.5 py-0.2 rounded font-bold text-[9px] ${
                                  log.symbol === "NIFTY"
                                    ? "bg-sky-500/20 text-sky-400 border border-sky-500/30"
                                    : "bg-purple-500/20 text-purple-400 border border-purple-500/30"
                                }`}>
                                  {log.symbol}
                                </span>
                                <span className={`px-1.5 py-0.2 rounded font-bold text-[9px] ${
                                  isSignal
                                    ? "bg-amber-500/20 text-amber-300 border border-amber-500/40 animate-pulse"
                                    : isOrder
                                    ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                                    : isError
                                    ? "bg-rose-500/20 text-rose-300 border border-rose-500/40"
                                    : "bg-zinc-800 text-zinc-400"
                                }`}>
                                  {log.level}
                                </span>
                              </div>
                              <div className={`text-[11px] mt-1 leading-snug ${
                                isSignal
                                  ? "text-amber-300 font-semibold"
                                  : isOrder
                                  ? "text-emerald-300 font-semibold"
                                  : isError
                                  ? "text-rose-400"
                                  : "text-zinc-200"
                              }`}>
                                {log.message}
                              </div>
                            </div>
                          )
                        })
                      ) : (
                        <div className="flex flex-col items-center justify-center h-full text-zinc-500 py-12 text-center">
                          <Terminal className="w-8 h-8 mb-2 text-zinc-700" />
                          <span className="text-xs font-semibold text-zinc-400">Live Console Connected</span>
                          <span className="text-[11px] text-zinc-600 mt-1">Listening for incoming 1-minute bars & signals...</span>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Engine Test Playground */}
                  <div className="rounded-xl border border-border/70 bg-muted/20 p-3 space-y-2.5">
                    <div className="flex items-center justify-between">
                      <span className="text-[11px] font-bold text-foreground flex items-center gap-1.5">
                        <Zap className="w-3.5 h-3.5 text-amber-400" /> Engine Test Playground
                      </span>
                      <span className="text-[10px] font-mono text-muted-foreground">Real Kotak · 1 Lot</span>
                    </div>
                    <div className="grid grid-cols-3 gap-1.5 text-[11px]">
                      <select
                        value={pgSym}
                        onChange={(e) => setPgSym(e.target.value as "NIFTY" | "SENSEX")}
                        className="h-7 rounded-md border border-border bg-background px-2 font-semibold"
                        disabled={pgBusy}
                      >
                        <option value="NIFTY">NIFTY</option>
                        <option value="SENSEX">SENSEX</option>
                      </select>
                      <select
                        value={pgOptType}
                        onChange={(e) => setPgOptType(e.target.value as "CE" | "PE")}
                        className="h-7 rounded-md border border-border bg-background px-2 font-semibold"
                        disabled={pgBusy}
                      >
                        <option value="CE">ATM CE</option>
                        <option value="PE">ATM PE</option>
                      </select>
                      <select
                        value={pgHoldSec}
                        onChange={(e) => setPgHoldSec(Number(e.target.value))}
                        className="h-7 rounded-md border border-border bg-background px-2 font-semibold"
                        disabled={pgBusy}
                      >
                        <option value={1}>Hold 1s</option>
                        <option value={2}>Hold 2s</option>
                        <option value={3}>Hold 3s</option>
                        <option value={5}>Hold 5s</option>
                      </select>
                    </div>
                    <div className="grid grid-cols-2 gap-1.5">
                      <Button
                        size="sm"
                        variant="outline"
                        className="h-7 text-[11px] font-semibold cursor-pointer"
                        disabled={pgBusy}
                        onClick={() => void runPlayground("check")}
                      >
                        {pgBusy ? "Running..." : "Check Quote & WS"}
                      </Button>
                      <Button
                        size="sm"
                        variant="destructive"
                        className="h-7 text-[11px] font-semibold cursor-pointer"
                        disabled={pgBusy}
                        onClick={() => void runPlayground("roundtrip")}
                      >
                        {pgBusy ? "Executing..." : "Live BUY → SELL"}
                      </Button>
                    </div>
                    {pgError && (
                      <div className="text-[11px] font-mono text-rose-400 bg-rose-500/10 border border-rose-500/30 rounded-md px-2 py-1.5">
                        {pgError}
                      </div>
                    )}
                    {pgResult && !pgError && (
                      <div className="text-[11px] font-mono bg-zinc-950 text-zinc-200 border border-zinc-800 rounded-md p-2 space-y-1">
                        {pgResult.action === "check" ? (
                          <>
                            <div>Spot {pgResult.symbol}: <span className="text-emerald-400 font-bold">{pgResult.spot}</span> (ATM {pgResult.strike})</div>
                            <div>CE: {pgResult.ce?.symbol || "—"} @ ₹{pgResult.ce?.ltp ?? 0}</div>
                            <div>PE: {pgResult.pe?.symbol || "—"} @ ₹{pgResult.pe?.ltp ?? 0}</div>
                            <div className="text-zinc-400">WS: market={String(pgResult.ws?.market_ws)} order={String(pgResult.ws?.order_ws)}</div>
                          </>
                        ) : (
                          <>
                            <div className="font-bold text-amber-300">{pgResult.opt_sym} × {pgResult.qty}</div>
                            <div>BUY #{pgResult.buy_oid} @ ₹{pgResult.buy_px} ({pgResult.buy_ms}ms)</div>
                            <div>SELL #{pgResult.sell_oid} @ ₹{pgResult.sell_px} ({pgResult.sell_ms}ms)</div>
                            <div className={Number(pgResult.pnl_rs) >= 0 ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"}>
                              Real P&L: ₹{Number(pgResult.pnl_rs) >= 0 ? "+" : ""}{pgResult.pnl_rs}
                            </div>
                          </>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* TAB 3: POSITION & SESSION SUMMARY */}
              {sideTab === "SUMMARY" && (
                <div className="p-3.5 space-y-3 animate-fadeIn">
                  {/* Session Net P&L Card */}
                  <div className={`p-4 rounded-xl border text-center shadow-xs transition-all ${
                    summaryMetrics.totalPnl >= 0
                      ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-600 dark:text-emerald-400"
                      : "bg-rose-500/10 border-rose-500/30 text-rose-600 dark:text-rose-400"
                  }`}>
                    <div className="text-[10px] uppercase font-bold tracking-wider text-muted-foreground flex items-center justify-center gap-1.5">
                      <span className={`size-2 rounded-full ${tradeModeFilter === "LIVE" ? "bg-rose-500" : "bg-sky-400"}`} />
                      <span>{tradeModeFilter === "LIVE" ? "Kotak Neo Real Live P&L (Net)" : "Apex Duo Paper P&L (Net)"}</span>
                    </div>
                    <div className="text-2xl font-black font-mono tracking-tight mt-1">
                      {summaryMetrics.totalPnl >= 0 ? "+" : ""}{fmtRs(summaryMetrics.totalPnl)}
                    </div>
                    {tradeModeFilter === "PAPER" && summaryMetrics.points !== 0 && (
                      <div className="text-xs font-mono font-bold text-sky-400 mt-0.5">
                        {summaryMetrics.points > 0 ? "+" : ""}{summaryMetrics.points.toFixed(1)} Index Points Captured
                      </div>
                    )}
                  </div>

                  {/* Realized & Unrealized Breakdown */}
                  <div className="grid grid-cols-2 gap-2 text-center text-xs">
                    <div className="bg-muted/30 p-2.5 rounded-lg border border-border shadow-2xs">
                      <div className="text-[10px] uppercase text-muted-foreground font-semibold">Unrealized MTM</div>
                      <div className={`font-mono font-bold text-sm mt-0.5 ${pnlClass(summaryMetrics.runningPnl)}`}>
                        {summaryMetrics.runningPnl >= 0 ? "+" : ""}{fmtRs(summaryMetrics.runningPnl)}
                      </div>
                      <div className="text-[9px] text-muted-foreground font-mono mt-0.5">{openTrades.length} open pos</div>
                    </div>
                    <div className="bg-muted/30 p-2.5 rounded-lg border border-border shadow-2xs">
                      <div className="text-[10px] uppercase text-muted-foreground font-semibold">Realized P&L</div>
                      <div className={`font-mono font-bold text-sm mt-0.5 ${pnlClass(summaryMetrics.realizedPnl)}`}>
                        {summaryMetrics.realizedPnl >= 0 ? "+" : ""}{fmtRs(summaryMetrics.realizedPnl)}
                      </div>
                      <div className="text-[9px] text-muted-foreground font-mono mt-0.5">{closedTrades.length} closed</div>
                    </div>
                  </div>

                  {/* Capital & Win Rate Stats */}
                  <div className="space-y-1.5 bg-muted/20 p-3 rounded-lg border border-border text-xs">
                    <div className="flex items-center justify-between py-1 border-b border-border/40">
                      <span className="text-muted-foreground">Win Rate</span>
                      <span className="font-mono font-bold text-foreground">
                        {summaryMetrics.winRate.toFixed(0)}%
                        <span className="text-[10px] font-normal text-muted-foreground ml-1">
                          ({summaryMetrics.winners}W / {summaryMetrics.losers}L)
                        </span>
                      </span>
                    </div>
                    <div className="flex items-center justify-between py-1 border-b border-border/40">
                      <span className="text-muted-foreground">Invested Capital</span>
                      <span className="font-mono font-bold text-foreground">{fmtRs(summaryMetrics.investedCapital)}</span>
                    </div>
                    <div className="flex items-center justify-between py-1 border-b border-border/40">
                      <span className="text-muted-foreground">Total Executed Trades</span>
                      <span className="font-mono font-bold text-foreground">{summaryMetrics.openCount + summaryMetrics.closedCount}</span>
                    </div>
                    <div className="flex items-center justify-between py-1">
                      <span className="text-muted-foreground">Guardian Loss Buffer</span>
                      <span className="font-mono font-bold text-emerald-500">
                        ₹{Math.max(0, status?.risk_guardian?.remaining_buffer || 0).toLocaleString('en-IN')}
                      </span>
                    </div>
                  </div>

                  {/* Engine Test Playground */}
                  <div className="rounded-xl border border-border/70 bg-muted/20 p-3 space-y-2.5">
                    <div className="flex items-center justify-between">
                      <span className="text-[11px] font-bold text-foreground flex items-center gap-1.5">
                        <Zap className="w-3.5 h-3.5 text-amber-400" /> Engine Test Playground
                      </span>
                      <span className="text-[10px] font-mono text-muted-foreground">Real Kotak · 1 Lot</span>
                    </div>
                    <div className="grid grid-cols-3 gap-1.5 text-[11px]">
                      <select
                        value={pgSym}
                        onChange={(e) => setPgSym(e.target.value as "NIFTY" | "SENSEX")}
                        className="h-7 rounded-md border border-border bg-background px-2 font-semibold"
                        disabled={pgBusy}
                      >
                        <option value="NIFTY">NIFTY</option>
                        <option value="SENSEX">SENSEX</option>
                      </select>
                      <select
                        value={pgOptType}
                        onChange={(e) => setPgOptType(e.target.value as "CE" | "PE")}
                        className="h-7 rounded-md border border-border bg-background px-2 font-semibold"
                        disabled={pgBusy}
                      >
                        <option value="CE">ATM CE</option>
                        <option value="PE">ATM PE</option>
                      </select>
                      <select
                        value={pgHoldSec}
                        onChange={(e) => setPgHoldSec(Number(e.target.value))}
                        className="h-7 rounded-md border border-border bg-background px-2 font-semibold"
                        disabled={pgBusy}
                      >
                        <option value={1}>Hold 1s</option>
                        <option value={2}>Hold 2s</option>
                        <option value={3}>Hold 3s</option>
                        <option value={5}>Hold 5s</option>
                      </select>
                    </div>
                    <div className="grid grid-cols-2 gap-1.5">
                      <Button
                        size="sm"
                        variant="outline"
                        className="h-7 text-[11px] font-semibold cursor-pointer"
                        disabled={pgBusy}
                        onClick={() => void runPlayground("check")}
                      >
                        {pgBusy ? "Running..." : "Check Quote & WS"}
                      </Button>
                      <Button
                        size="sm"
                        variant="destructive"
                        className="h-7 text-[11px] font-semibold cursor-pointer"
                        disabled={pgBusy}
                        onClick={() => void runPlayground("roundtrip")}
                      >
                        {pgBusy ? "Executing..." : "Live BUY → SELL"}
                      </Button>
                    </div>
                    {pgError && (
                      <div className="text-[11px] font-mono text-rose-400 bg-rose-500/10 border border-rose-500/30 rounded-md px-2 py-1.5">
                        {pgError}
                      </div>
                    )}
                    {pgResult && !pgError && (
                      <div className="text-[11px] font-mono bg-zinc-950 text-zinc-200 border border-zinc-800 rounded-md p-2 space-y-1">
                        {pgResult.action === "check" ? (
                          <>
                            <div>Spot {pgResult.symbol}: <span className="text-emerald-400 font-bold">{pgResult.spot}</span> (ATM {pgResult.strike})</div>
                            <div>CE: {pgResult.ce?.symbol || "—"} @ ₹{pgResult.ce?.ltp ?? 0}</div>
                            <div>PE: {pgResult.pe?.symbol || "—"} @ ₹{pgResult.pe?.ltp ?? 0}</div>
                            <div className="text-zinc-400">WS: market={String(pgResult.ws?.market_ws)} order={String(pgResult.ws?.order_ws)}</div>
                          </>
                        ) : (
                          <>
                            <div className="font-bold text-amber-300">{pgResult.opt_sym} × {pgResult.qty}</div>
                            <div>BUY #{pgResult.buy_oid} @ ₹{pgResult.buy_px} ({pgResult.buy_ms}ms)</div>
                            <div>SELL #{pgResult.sell_oid} @ ₹{pgResult.sell_px} ({pgResult.sell_ms}ms)</div>
                            <div className={Number(pgResult.pnl_rs) >= 0 ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"}>
                              Real P&L: ₹{Number(pgResult.pnl_rs) >= 0 ? "+" : ""}{pgResult.pnl_rs}
                            </div>
                          </>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* Side Panel Footer (Only when active trades exist) */}
            {sideTab === "ACTIVE" && openTrades.length > 0 && (
              <div className="p-2.5 border-t border-border bg-muted/20 flex-none">
                <Button
                  variant="destructive"
                  size="sm"
                  className="w-full text-xs font-semibold h-8 bg-rose-600 hover:bg-rose-700 text-white flex items-center justify-center gap-1.5 shadow-xs"
                  onClick={() => setExitAllConfirmOpen(true)}
                >
                  <LogOut className="w-3.5 h-3.5" />
                  <span>Square Off All ({openTrades.length})</span>
                </Button>
              </div>
            )}
          </aside>
        )}

      </div>

      {/* MODAL: SINGLE POSITION SQUARE OFF CONFIRMATION */}
      <Dialog open={!!exitTarget} onOpenChange={(open) => !open && setExitTarget(null)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="text-base font-semibold text-rose-600 dark:text-rose-500 flex items-center gap-2">
              <LogOut className="h-4 w-4" /> Square Off Position
            </DialogTitle>
            <DialogDescription className="text-xs text-muted-foreground">
              Are you sure you want to exit this position immediately at current market price?
            </DialogDescription>
          </DialogHeader>

          {exitTarget && (
            <div className="rounded-lg border bg-muted/30 p-3 space-y-2 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Contract</span>
                <span className="font-bold text-foreground">{exitTarget.option || exitTarget.symbol}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Side</span>
                <span className={`px-2 py-0.5 rounded font-bold text-[10px] ${
                  exitTarget.side === "CALL" 
                    ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-400" 
                    : "bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-400"
                }`}>
                  {exitTarget.side}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Quantity</span>
                <span className="font-mono font-bold text-foreground">{exitTarget.qty || 1}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Entry Price</span>
                <span className="font-mono font-bold text-foreground">₹{exitTarget.buy_price != null ? Number(exitTarget.buy_price).toFixed(2) : "-"}</span>
              </div>
              <div className="flex items-center justify-between border-t border-border pt-1.5">
                <span className="text-muted-foreground">Current P&L</span>
                <span className={`font-mono font-bold ${pnlClass(exitTarget.option_pnl_rs ?? exitTarget.pnl_rs ?? 0)}`}>
                  {(exitTarget.option_pnl_rs ?? exitTarget.pnl_rs ?? 0) >= 0 ? "+" : ""}
                  {fmtRs(exitTarget.option_pnl_rs ?? exitTarget.pnl_rs ?? 0)}
                </span>
              </div>
            </div>
          )}

          <DialogFooter className="gap-2 sm:gap-0">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={exitBusy}
              onClick={() => setExitTarget(null)}
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              disabled={exitBusy}
              onClick={handleSquareOffPosition}
              className="font-semibold bg-rose-600 hover:bg-rose-700 text-white"
            >
              {exitBusy ? (
                <>
                  <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> Exiting...
                </>
              ) : (
                "Confirm Square Off"
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* MODAL: EXIT ALL POSITIONS CONFIRMATION */}
      <Dialog open={exitAllConfirmOpen} onOpenChange={(open) => !open && setExitAllConfirmOpen(false)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="text-base font-semibold text-rose-600 dark:text-rose-500 flex items-center gap-2">
              <LogOut className="h-4 w-4" /> Square Off ALL Active Positions
            </DialogTitle>
            <DialogDescription className="text-xs text-muted-foreground">
              Are you sure you want to close ALL {openTrades.length} open positions immediately at market?
            </DialogDescription>
          </DialogHeader>

          <div className="rounded-lg border bg-muted/30 p-2.5 max-h-[220px] overflow-y-auto divide-y divide-border/40 space-y-1.5 text-xs">
            {openTrades.map((t, i) => {
              const pnl = t.option_pnl_rs ?? t.pnl_rs ?? (t.futures_pnl_rs ?? 0)
              return (
                <div key={`exit-all-${i}`} className="pt-1.5 first:pt-0 flex items-center justify-between">
                  <div>
                    <div className="font-bold text-foreground">{t.option || t.symbol}</div>
                    <div className="text-[10px] text-muted-foreground font-mono">{t.strategy} · Qty {t.qty || 1}</div>
                  </div>
                  <div className={`font-mono font-bold text-xs ${pnlClass(pnl)}`}>
                    {pnl >= 0 ? "+" : ""}{fmtRs(pnl)}
                  </div>
                </div>
              )
            })}
          </div>

          <DialogFooter className="gap-2 sm:gap-0">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={exitAllBusy}
              onClick={() => setExitAllConfirmOpen(false)}
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              disabled={exitAllBusy}
              onClick={handleSquareOffAll}
              className="font-semibold bg-rose-600 hover:bg-rose-700 text-white"
            >
              {exitAllBusy ? (
                <>
                  <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> Closing All...
                </>
              ) : (
                `Yes, Close All (${openTrades.length})`
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      
    </div>
  )
}
