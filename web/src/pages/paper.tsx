import { useCallback, useEffect, useRef, useState } from "react"
import { AreaSeries, HistogramSeries, createChart, type IChartApi } from "lightweight-charts"
import { BarChart3, RefreshCw, Terminal, TrendingUp } from "lucide-react"
import { toast } from "sonner"
import { cn } from "@/lib/utils"
import { getJSON } from "@/lib/api"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Button } from "@/components/ui/button"

interface TradeRow {
  date?: string
  symbol?: string
  side?: string
  option?: string
  option_symbol?: string
  entry_time?: string
  exit_time?: string
  entry_price?: string | number
  exit_price?: string | number
  pnl_points?: string | number
  real_pnl_rs?: string | number
  pnl_rs?: string | number
  pnl_rupees?: string | number
  exit_reason?: string
}

interface EquityPoint {
  time: string
  daily_pnl: number
  cum_pnl: number
  capital: number
  opening_balance?: number | null
  closing_balance?: number | null
  high_balance?: number | null
  low_balance?: number | null
}

interface SeriesStats {
  starting_capital?: number
  current_capital?: number
  total_pnl?: number
  max_dd?: number
  equity_curve?: EquityPoint[]
}

interface PerfResp extends SeriesStats {
  real?: SeriesStats
  paper?: SeriesStats
}

interface PaperVariantSummary {
  variant: string
  trades: number
  wins: number
  total_pnl_rs: number
  total_pts: number
}

interface PaperVariantRow {
  date?: string
  symbol?: string
  side?: string
  entry_time?: string
  exit_time?: string
  exit_reason?: string
  variant?: string
  option_symbol?: string
  entry_price?: string | number
  exit_price?: string | number
  pnl_points?: string | number
  pnl_rupees?: string | number
}

interface StateResp {
  mtm_pnl?: number
  env?: { TRADING_MODE?: string }
  trades?: TradeRow[]
  paper_comparison?: {
    nifty?: PaperVariantSummary[]
    sensex?: PaperVariantSummary[]
    rows?: PaperVariantRow[]
  }
  api_orders?: Array<{
    time?: string
    symbol?: string
    side?: string
    qty?: number
    price?: number
    status?: string
    order_id?: string
  }>
  logs?: string[]
}

export function PaperPage() {
  const [state, setState] = useState<StateResp | null>(null)
  const [perf, setPerf] = useState<PerfResp | null>(null)
  const [telemetry, setTelemetry] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [modeTab, setModeTab] = useState<"real" | "paper">("paper")
  const modeInitialized = useRef(false)
  const capChartRef = useRef<HTMLDivElement | null>(null)
  const payoffChartRef = useRef<HTMLDivElement | null>(null)

  const load = useCallback(async () => {
    try {
      const [stData, pfData, telData] = await Promise.all([
        getJSON<StateResp>("/api/state", 5000),
        getJSON<PerfResp>("/api/performance", 5000),
        getJSON<any>("/api/strategy-telemetry", 5000).catch(() => null),
      ])
      setState(stData)
      setPerf(pfData)
      if (telData) setTelemetry(telData)
      if (!modeInitialized.current) {
        modeInitialized.current = true
        const isLive = String(stData?.env?.TRADING_MODE ?? "paper").toLowerCase() === "live"
        setModeTab(isLive ? "real" : "paper")
      }
    } catch {
      toast.error("Failed to fetch performance data")
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const loop = async () => {
      await load()
      if (!cancelled) timer = setTimeout(() => void loop(), 3000)
    }
    void loop()
    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
    }
  }, [load])

  const activeStats = modeTab === "real" ? perf?.real : perf?.paper
  const activeCurve = activeStats?.equity_curve ?? []

  useEffect(() => {
    if (!capChartRef.current || !payoffChartRef.current || activeCurve.length === 0) return

    const commonOpts = {
      layout: { background: { color: "transparent" }, textColor: "#94a3b8", fontSize: 11 },
      grid: { vertLines: { color: "rgba(148,163,184,0.08)" }, horzLines: { color: "rgba(148,163,184,0.08)" } },
      rightPriceScale: { borderColor: "rgba(148,163,184,0.15)" },
      timeScale: { borderColor: "rgba(148,163,184,0.15)" },
      height: 220,
    }

    const capChart: IChartApi = createChart(capChartRef.current, { ...commonOpts, width: capChartRef.current.clientWidth })
    const lineColor = modeTab === "real" ? "#10b981" : "#38bdf8"
    const topColor = modeTab === "real" ? "rgba(16, 185, 129, 0.32)" : "rgba(56, 189, 248, 0.32)"
    const bottomColor = modeTab === "real" ? "rgba(16, 185, 129, 0.02)" : "rgba(56, 189, 248, 0.02)"
    const area = capChart.addSeries(AreaSeries, {
      lineColor,
      topColor,
      bottomColor,
      lineWidth: 2,
    })
    area.setData(activeCurve.map((pt) => ({ time: pt.time as any, value: pt.closing_balance ?? pt.capital })))
    capChart.timeScale().fitContent()

    const payChart: IChartApi = createChart(payoffChartRef.current, { ...commonOpts, width: payoffChartRef.current.clientWidth })
    const hist = payChart.addSeries(HistogramSeries, { priceFormat: { type: "price", precision: 0, minMove: 1 } })
    hist.setData(
      activeCurve.map((pt) => ({
        time: pt.time as any,
        value: pt.daily_pnl,
        color: pt.daily_pnl >= 0 ? "#10b981" : "#ef4444",
      }))
    )
    payChart.timeScale().fitContent()

    const onResize = () => {
      if (capChartRef.current) capChart.applyOptions({ width: capChartRef.current.clientWidth })
      if (payoffChartRef.current) payChart.applyOptions({ width: payoffChartRef.current.clientWidth })
    }
    window.addEventListener("resize", onResize)
    return () => {
      window.removeEventListener("resize", onResize)
      capChart.remove()
      payChart.remove()
    }
  }, [activeCurve, modeTab])

  const trades = (state?.trades ?? []).slice().reverse()
  const orders = (state?.api_orders ?? []).slice().reverse()
  const logs = (state?.logs ?? []).slice(-40).reverse()
  const startCap = activeStats?.starting_capital ?? (modeTab === "real" ? 0 : 100000)
  const curCap = activeStats?.current_capital ?? startCap
  const totPnl = activeStats?.total_pnl ?? 0
  const maxDd = activeStats?.max_dd ?? 0
  const retPct = startCap > 0 ? ((totPnl / startCap) * 100).toFixed(1) : "0.0"
  const winDays = activeCurve.filter((c) => c.daily_pnl > 0).length
  const lossDays = activeCurve.filter((c) => c.daily_pnl < 0).length

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div className="inline-flex items-center rounded-lg border border-border/70 bg-muted/40 p-1">
          <button
            type="button"
            onClick={() => setModeTab("real")}
            className={cn(
              "px-3 py-1.5 rounded-md text-xs font-bold tracking-wide transition-colors",
              modeTab === "real" ? "bg-emerald-500/20 text-emerald-400 border border-emerald-500/40" : "text-muted-foreground hover:text-foreground"
            )}
          >
            Real Portfolio
          </button>
          <button
            type="button"
            onClick={() => setModeTab("paper")}
            className={cn(
              "px-3 py-1.5 rounded-md text-xs font-bold tracking-wide transition-colors",
              modeTab === "paper" ? "bg-sky-500/20 text-sky-400 border border-sky-500/40" : "text-muted-foreground hover:text-foreground"
            )}
          >
            Paper Simulation
          </button>
        </div>
        <Button variant="outline" size="sm" onClick={() => void load()} className="h-8 px-3 text-xs gap-1.5">
          <RefreshCw className={cn("size-3.5", loading && "animate-spin")} />
          Refresh
        </Button>
      </div>

      {(telemetry?.state?.sensex?.in_position || telemetry?.state?.nifty?.in_position) && (
        <div className="flex flex-wrap items-center gap-2 px-3 py-2 rounded-lg bg-emerald-500/12 border border-emerald-500/40">
          <span className="inline-flex items-center gap-1.5 text-[11px] font-black uppercase tracking-wider text-emerald-500 mr-1">
            <span className="relative flex h-2 w-2">
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
              <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500" />
            </span>
            IN POSITION
          </span>
          {(["sensex", "nifty"] as const).map((idxKey) => {
            const st = telemetry?.state?.[idxKey]
            const pos = st?.active_position
            if (!st?.in_position || !pos) return null
            const spot = st.spot || pos.entry_price
            const pts = pos.side === "LONG" ? (spot - pos.entry_price) : (pos.entry_price - spot)
            const lotQty = idxKey === "sensex" ? 20 : 65
            const hasRealOpt = pos.option_pnl_rs != null && pos.option_ltp != null
            const pnlRs = hasRealOpt ? Number(pos.option_pnl_rs) : pts * 0.65 * (pos.base_lots || 1) * lotQty
            const isProfit = pnlRs >= 0
            return (
              <div
                key={idxKey}
                className="flex items-center gap-2 px-2.5 py-1 rounded-md bg-background/80 border border-border/70 text-xs"
              >
                <span className="font-bold text-foreground">{pos.option_symbol || pos.option || idxKey.toUpperCase()}</span>
                {hasRealOpt ? (
                  <span className="font-mono text-[11px] text-muted-foreground">
                    ₹{Number(pos.option_entry_price).toFixed(1)} → ₹{Number(pos.option_ltp).toFixed(1)}
                  </span>
                ) : (
                  <span className="font-mono text-[11px] text-muted-foreground">@{Number(pos.entry_price).toFixed(1)}</span>
                )}
                <span className={cn("font-mono font-bold", isProfit ? "text-emerald-500" : "text-rose-500")}>
                  {isProfit ? "+" : "-"}₹{Math.abs(Math.round(pnlRs)).toLocaleString("en-IN")}
                  <span className="text-[10px] font-normal ml-1 opacity-80">
                    ({pts >= 0 ? "+" : ""}{pts.toFixed(1)}p)
                  </span>
                </span>
                {pos.current_sl != null && (
                  <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-500 font-mono font-semibold">
                    SL {Number(pos.current_sl).toFixed(1)}
                  </span>
                )}
              </div>
            )
          })}
        </div>
      )}

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <Card>
          <CardHeader className="pb-1 pt-3 px-4">
            <CardTitle className={cn("text-[11px] uppercase tracking-wider", modeTab === "real" ? "text-emerald-500" : "text-sky-400")}>
              {modeTab === "real" ? "Real Account Balance" : "Paper Growing Capital"}
            </CardTitle>
          </CardHeader>
          <CardContent className="pb-3 px-4">
            <div className="text-xl font-black font-mono text-foreground">
              ₹{Math.round(curCap).toLocaleString("en-IN")}
            </div>
            <div className={cn("text-[11px] font-mono font-bold", totPnl >= 0 ? "text-emerald-500" : "text-rose-500")}>
              {totPnl >= 0 ? "+" : "-"}₹{Math.abs(Math.round(totPnl)).toLocaleString("en-IN")} ({retPct}%)
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-1 pt-3 px-4">
            <CardTitle className="text-[11px] uppercase tracking-wider text-muted-foreground">Broker MTM Today</CardTitle>
          </CardHeader>
          <CardContent className="pb-3 px-4">
            <div className={cn("text-xl font-black font-mono", (state?.mtm_pnl ?? 0) >= 0 ? "text-emerald-500" : "text-rose-500")}>
              {(state?.mtm_pnl ?? 0) >= 0 ? "+" : "-"}₹{Math.abs(Math.round(state?.mtm_pnl ?? 0)).toLocaleString("en-IN")}
            </div>
            <div className="text-[11px] font-mono text-muted-foreground">Start: ₹{Math.round(startCap).toLocaleString("en-IN")}</div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-1 pt-3 px-4">
            <CardTitle className="text-[11px] uppercase tracking-wider text-muted-foreground">Max Drawdown</CardTitle>
          </CardHeader>
          <CardContent className="pb-3 px-4">
            <div className="text-xl font-black font-mono text-rose-500">
              -₹{Math.abs(Math.round(maxDd)).toLocaleString("en-IN")}
            </div>
            <div className="text-[11px] font-mono text-muted-foreground">
              Days: {winDays}W / {lossDays}L
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-1 pt-3 px-4">
            <CardTitle className="text-[11px] uppercase tracking-wider text-muted-foreground">Trades / Orders</CardTitle>
          </CardHeader>
          <CardContent className="pb-3 px-4">
            <div className="text-xl font-black font-mono">{trades.length} / {orders.length}</div>
            <div className="text-[11px] font-mono text-muted-foreground">{activeCurve.length} tracked day(s)</div>
          </CardContent>
        </Card>
      </div>

      {/* CAPITAL GROWTH & DAILY PAYOFF GRAPHS */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <Card>
          <CardHeader className="py-2.5 px-4 border-b border-border/60">
            <CardTitle className="text-xs font-bold uppercase tracking-wider flex items-center gap-2">
              <TrendingUp className={cn("size-4", modeTab === "real" ? "text-emerald-500" : "text-sky-400")} />
              {modeTab === "real" ? "Real Daily Balance Growth" : "Paper Capital Growth"}
            </CardTitle>
          </CardHeader>
          <CardContent className="p-3">
            {activeCurve.length === 0 ? (
              <div className="h-[220px] flex items-center justify-center text-xs font-mono text-muted-foreground">
                No {modeTab} daily records yet.
              </div>
            ) : (
              <div ref={capChartRef} className="w-full h-[220px]" />
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="py-2.5 px-4 border-b border-border/60">
            <CardTitle className="text-xs font-bold uppercase tracking-wider flex items-center gap-2">
              <BarChart3 className="size-4 text-sky-500" />
              Daily Payoff Chart (Win / Loss Days)
            </CardTitle>
          </CardHeader>
          <CardContent className="p-3">
            {activeCurve.length === 0 ? (
              <div className="h-[220px] flex items-center justify-center text-xs font-mono text-muted-foreground">
                No daily payoffs recorded yet.
              </div>
            ) : (
              <div ref={payoffChartRef} className="w-full h-[220px]" />
            )}
          </CardContent>
        </Card>
      </div>

      {/* DAILY BALANCE LEDGER */}
      <Card>
        <CardHeader className="py-2.5 px-4 border-b border-border/60">
          <CardTitle className="text-xs font-bold uppercase tracking-wider">
            {modeTab === "real" ? "Real Account Daily Balance History" : "Paper Daily Balance History"} ({activeCurve.length})
          </CardTitle>
        </CardHeader>
        <CardContent className="p-0 overflow-x-auto max-h-[260px]">
          {activeCurve.length === 0 ? (
            <div className="text-xs font-mono text-muted-foreground text-center py-6">No daily balance history recorded yet.</div>
          ) : (
            <table className="w-full text-xs font-mono">
              <thead className="bg-muted/40 text-muted-foreground border-b border-border/50">
                <tr>
                  <th className="text-left px-3 py-2">Date</th>
                  <th className="text-right px-3 py-2">Opening</th>
                  <th className="text-right px-3 py-2">High</th>
                  <th className="text-right px-3 py-2">Low</th>
                  <th className="text-right px-3 py-2">Closing</th>
                  <th className="text-right px-3 py-2">Day P&amp;L</th>
                </tr>
              </thead>
              <tbody>
                {activeCurve.slice().reverse().map((pt) => {
                  const openV = pt.opening_balance ?? (pt.capital - pt.daily_pnl)
                  const closeV = pt.closing_balance ?? pt.capital
                  return (
                    <tr key={pt.time} className="border-b border-border/30 hover:bg-muted/20">
                      <td className="px-3 py-1.5 font-semibold">{pt.time}</td>
                      <td className="px-3 py-1.5 text-right">₹{Math.round(openV).toLocaleString("en-IN")}</td>
                      <td className="px-3 py-1.5 text-right text-muted-foreground">{pt.high_balance ? `₹${Math.round(pt.high_balance).toLocaleString("en-IN")}` : "—"}</td>
                      <td className="px-3 py-1.5 text-right text-muted-foreground">{pt.low_balance ? `₹${Math.round(pt.low_balance).toLocaleString("en-IN")}` : "—"}</td>
                      <td className="px-3 py-1.5 text-right font-bold">₹{Math.round(closeV).toLocaleString("en-IN")}</td>
                      <td className={cn("px-3 py-1.5 text-right font-bold", pt.daily_pnl >= 0 ? "text-emerald-500" : "text-rose-500")}>
                        {pt.daily_pnl >= 0 ? "+" : "-"}₹{Math.abs(Math.round(pt.daily_pnl)).toLocaleString("en-IN")}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        </CardContent>
      </Card>

      {/* 4-WAY PAPER COMPARISON (NIFTY +-100 & SENSEX +-300) */}
      <Card>
        <CardHeader className="py-2.5 px-4 border-b border-border/60">
          <CardTitle className="text-xs font-bold uppercase tracking-wider flex items-center justify-between gap-2">
            <span>Live Paper 4-Way Comparison (NIFTY ±100 · SENSEX ±300)</span>
            <span className="text-[10px] font-mono text-muted-foreground">
              Mode: {(state?.env?.TRADING_MODE ?? "paper").toUpperCase()}
            </span>
          </CardTitle>
        </CardHeader>
        <CardContent className="p-3 space-y-3">
          {[
            {
              title: "NIFTY (ATM · MONTH ATM · OTM -100 · OTM +100 · FUT)",
              items: state?.paper_comparison?.nifty ?? [
                { variant: "ATM", trades: 0, wins: 0, total_pnl_rs: 0, total_pts: 0 },
                { variant: "MONTH ATM", trades: 0, wins: 0, total_pnl_rs: 0, total_pts: 0 },
                { variant: "OTM -100", trades: 0, wins: 0, total_pnl_rs: 0, total_pts: 0 },
                { variant: "OTM +100", trades: 0, wins: 0, total_pnl_rs: 0, total_pts: 0 },
                { variant: "FUT", trades: 0, wins: 0, total_pnl_rs: 0, total_pts: 0 },
              ],
            },
            {
              title: "SENSEX (ATM · MONTH ATM · OTM -300 · OTM +300 · FUT)",
              items: state?.paper_comparison?.sensex ?? [
                { variant: "ATM", trades: 0, wins: 0, total_pnl_rs: 0, total_pts: 0 },
                { variant: "MONTH ATM", trades: 0, wins: 0, total_pnl_rs: 0, total_pts: 0 },
                { variant: "OTM -300", trades: 0, wins: 0, total_pnl_rs: 0, total_pts: 0 },
                { variant: "OTM +300", trades: 0, wins: 0, total_pnl_rs: 0, total_pts: 0 },
                { variant: "FUT", trades: 0, wins: 0, total_pnl_rs: 0, total_pts: 0 },
              ],
            },
          ].map((grp) => (
            <div key={grp.title} className="space-y-1.5">
              <div className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground">{grp.title}</div>
              <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5">
                {grp.items.map((item) => {
                  const wr = item.trades > 0 ? Math.round((item.wins / item.trades) * 100) : 0
                  return (
                    <div key={item.variant} className="rounded-lg border border-border/60 bg-muted/20 p-2.5 font-mono">
                      <div className="text-[11px] font-bold text-muted-foreground">{item.variant}</div>
                      <div className={cn("text-base font-black", item.total_pnl_rs >= 0 ? "text-emerald-500" : "text-rose-500")}>
                        {item.total_pnl_rs >= 0 ? "+" : "-"}₹{Math.abs(Math.round(item.total_pnl_rs)).toLocaleString("en-IN")}
                      </div>
                      <div className="text-[10px] text-muted-foreground">
                        {item.trades}T · {wr}% WR · {item.total_pts >= 0 ? "+" : ""}{item.total_pts.toFixed(1)} pts
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          ))}

          {(state?.paper_comparison?.rows?.length ?? 0) > 0 && (
            <div className="overflow-x-auto max-h-[220px]">
              <table className="w-full text-[11px] font-mono">
                <thead className="bg-muted/40 text-muted-foreground border-b border-border/50">
                  <tr>
                    <th className="text-left px-2 py-1.5">Date / Time</th>
                    <th className="text-left px-2 py-1.5">Index</th>
                    <th className="text-left px-2 py-1.5">Variant</th>
                    <th className="text-left px-2 py-1.5">Contract</th>
                    <th className="text-right px-2 py-1.5">Entry → Exit</th>
                    <th className="text-right px-2 py-1.5">Pts</th>
                    <th className="text-right px-2 py-1.5">P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {(state?.paper_comparison?.rows ?? []).slice().reverse().slice(0, 24).map((r, idx) => {
                    const pnl = Number(r.pnl_rupees ?? 0)
                    const hasPnl = String(r.pnl_rupees ?? "").trim() !== ""
                    return (
                      <tr key={idx} className="border-b border-border/30">
                        <td className="px-2 py-1 text-muted-foreground">{r.date} {r.entry_time}→{r.exit_time}</td>
                        <td className="px-2 py-1 font-bold">{r.symbol} {r.side}</td>
                        <td className="px-2 py-1 font-bold text-sky-400">{r.variant}</td>
                        <td className="px-2 py-1">{r.option_symbol}</td>
                        <td className="px-2 py-1 text-right">{r.entry_price || "—"} → {r.exit_price || "—"}</td>
                        <td className="px-2 py-1 text-right">{r.pnl_points !== "" && r.pnl_points !== undefined ? Number(r.pnl_points).toFixed(1) : "—"}</td>
                        <td className={cn("px-2 py-1 text-right font-bold", !hasPnl ? "text-muted-foreground" : pnl >= 0 ? "text-emerald-500" : "text-rose-500")}>
                          {!hasPnl ? "N/A" : `${pnl >= 0 ? "+" : "-"}₹${Math.abs(Math.round(pnl)).toLocaleString("en-IN")}`}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <Card>
          <CardHeader className="py-3 px-4 border-b border-border/60">
            <CardTitle className="text-sm font-bold flex items-center gap-2">
              <TrendingUp className="size-4 text-emerald-500" />
              Recent Paper &amp; Strategy Trades ({trades.length})
            </CardTitle>
          </CardHeader>
          <CardContent className="p-3 max-h-[360px] overflow-y-auto space-y-2">
            {trades.length === 0 ? (
              <div className="text-xs font-mono text-muted-foreground text-center py-8">No trades recorded yet today.</div>
            ) : (
              trades.map((t, i) => {
                const pnl = Number(t.pnl_rupees ?? t.real_pnl_rs ?? t.pnl_rs ?? 0)
                return (
                  <div key={i} className="flex items-center justify-between p-2.5 rounded-xl border border-border/60 bg-muted/20 text-xs font-mono">
                    <div>
                      <div className="font-bold text-foreground">
                        {t.option_symbol || t.option || t.symbol} <span className="text-muted-foreground">({t.side})</span>
                      </div>
                      <div className="text-[10px] text-muted-foreground">
                        {t.date} · {t.entry_time} → {t.exit_time} · {t.exit_reason || "—"}
                      </div>
                    </div>
                    <div className={cn("font-black text-sm", pnl >= 0 ? "text-emerald-500" : "text-rose-500")}>
                      {pnl >= 0 ? "+" : "-"}₹{Math.abs(Math.round(pnl)).toLocaleString("en-IN")}
                    </div>
                  </div>
                )
              })
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="py-3 px-4 border-b border-border/60">
            <CardTitle className="text-sm font-bold flex items-center gap-2">
              <Terminal className="size-4 text-sky-500" />
              Live Engine Stream &amp; Orders ({orders.length})
            </CardTitle>
          </CardHeader>
          <CardContent className="p-3 max-h-[360px] overflow-y-auto space-y-1.5 font-mono text-[11px]">
            {logs.length === 0 ? (
              <div className="text-muted-foreground text-center py-8">Waiting for engine logs...</div>
            ) : (
              logs.map((line, i) => (
                <div key={i} className="px-2 py-1 rounded bg-muted/30 text-muted-foreground break-all">
                  {line}
                </div>
              ))
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
