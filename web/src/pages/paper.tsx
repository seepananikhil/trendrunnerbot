import { useCallback, useEffect, useRef, useState } from "react"
import { AreaSeries, HistogramSeries, createChart, type IChartApi } from "lightweight-charts"
import { BarChart3, RefreshCw, Terminal, TrendingUp } from "lucide-react"
import { toast } from "sonner"
import { cn } from "@/lib/utils"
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
}

interface PerfResp {
  starting_capital?: number
  current_capital?: number
  total_pnl?: number
  max_dd?: number
  equity_curve?: EquityPoint[]
}

interface StateResp {
  mtm_pnl?: number
  trades?: TradeRow[]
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
  const [loading, setLoading] = useState(true)
  const capChartRef = useRef<HTMLDivElement | null>(null)
  const payoffChartRef = useRef<HTMLDivElement | null>(null)

  const load = useCallback(async () => {
    try {
      const [stRes, pfRes] = await Promise.all([fetch("/api/state"), fetch("/api/performance")])
      if (stRes.ok) setState(await stRes.json())
      if (pfRes.ok) setPerf(await pfRes.json())
    } catch {
      toast.error("Failed to fetch paper & performance data")
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
    const t = setInterval(() => void load(), 3000)
    return () => clearInterval(t)
  }, [load])

  const curve = perf?.equity_curve ?? []

  useEffect(() => {
    if (!capChartRef.current || !payoffChartRef.current || curve.length === 0) return

    const commonOpts = {
      layout: { background: { color: "transparent" }, textColor: "#94a3b8", fontSize: 11 },
      grid: { vertLines: { color: "rgba(148,163,184,0.08)" }, horzLines: { color: "rgba(148,163,184,0.08)" } },
      rightPriceScale: { borderColor: "rgba(148,163,184,0.15)" },
      timeScale: { borderColor: "rgba(148,163,184,0.15)" },
      height: 220,
    }

    const capChart: IChartApi = createChart(capChartRef.current, { ...commonOpts, width: capChartRef.current.clientWidth })
    const area = capChart.addSeries(AreaSeries, {
      lineColor: "#10b981",
      topColor: "rgba(16, 185, 129, 0.35)",
      bottomColor: "rgba(16, 185, 129, 0.02)",
      lineWidth: 2,
    })
    area.setData(curve.map((pt) => ({ time: pt.time as any, value: pt.capital })))
    capChart.timeScale().fitContent()

    const payChart: IChartApi = createChart(payoffChartRef.current, { ...commonOpts, width: payoffChartRef.current.clientWidth })
    const hist = payChart.addSeries(HistogramSeries, { priceFormat: { type: "price", precision: 0, minMove: 1 } })
    hist.setData(
      curve.map((pt) => ({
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
  }, [curve])

  const trades = (state?.trades ?? []).slice().reverse()
  const orders = (state?.api_orders ?? []).slice().reverse()
  const logs = (state?.logs ?? []).slice(-40).reverse()
  const startCap = perf?.starting_capital ?? 100000
  const curCap = perf?.current_capital ?? startCap
  const totPnl = perf?.total_pnl ?? 0
  const maxDd = perf?.max_dd ?? 0
  const retPct = startCap > 0 ? ((totPnl / startCap) * 100).toFixed(1) : "0.0"
  const winDays = curve.filter((c) => c.daily_pnl > 0).length
  const lossDays = curve.filter((c) => c.daily_pnl < 0).length

  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <Card>
          <CardHeader className="pb-1 pt-3 px-4">
            <CardTitle className="text-[11px] uppercase tracking-wider text-muted-foreground">Growing Capital</CardTitle>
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
            <div className="text-[11px] font-mono text-muted-foreground">Base: ₹{Math.round(startCap).toLocaleString("en-IN")}</div>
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
          <CardContent className="pb-3 px-4 flex items-center justify-between">
            <div className="text-xl font-black font-mono">{trades.length} / {orders.length}</div>
            <Button variant="outline" size="sm" onClick={() => void load()} className="h-7 px-2 text-xs">
              <RefreshCw className={cn("size-3.5", loading && "animate-spin")} />
            </Button>
          </CardContent>
        </Card>
      </div>

      {/* CAPITAL GROWTH & DAILY PAYOFF GRAPHS */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <Card>
          <CardHeader className="py-2.5 px-4 border-b border-border/60">
            <CardTitle className="text-xs font-bold uppercase tracking-wider flex items-center gap-2">
              <TrendingUp className="size-4 text-emerald-500" />
              Capital Growth Curve (Day-by-Day)
            </CardTitle>
          </CardHeader>
          <CardContent className="p-3">
            {curve.length === 0 ? (
              <div className="h-[220px] flex items-center justify-center text-xs font-mono text-muted-foreground">
                No daily closed trades yet to plot capital curve.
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
            {curve.length === 0 ? (
              <div className="h-[220px] flex items-center justify-center text-xs font-mono text-muted-foreground">
                No daily payoffs recorded yet.
              </div>
            ) : (
              <div ref={payoffChartRef} className="w-full h-[220px]" />
            )}
          </CardContent>
        </Card>
      </div>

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
