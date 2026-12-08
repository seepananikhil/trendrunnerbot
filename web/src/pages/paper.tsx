import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { CalendarDays, RefreshCw, TrendingUp, X } from "lucide-react"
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
  option_entry_price?: string | number
  option_exit_price?: string | number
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

interface StateResp {
  mtm_pnl?: number
  env?: { TRADING_MODE?: string }
  trades?: TradeRow[]
  paper_comparison?: {
    nifty?: PaperVariantSummary[]
    sensex?: PaperVariantSummary[]
  }
  api_orders?: Array<{ time?: string; symbol?: string }>
}

type IndexFilter = "ALL" | "NIFTY" | "SENSEX"

function tradePnlRs(t: TradeRow): number {
  return Number(t.pnl_rupees ?? t.real_pnl_rs ?? t.pnl_rs ?? 0) || 0
}

function toIsoDate(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, "0")
  const day = String(d.getDate()).padStart(2, "0")
  return `${y}-${m}-${day}`
}

function buildTradingWeeks(numWeeks = 20): { weeks: string[][]; monthLabels: Array<{ col: number; label: string }> } {
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  // Find Monday of current week
  const dow = today.getDay() // 0=Sun..6=Sat
  const diffToMon = dow === 0 ? -6 : 1 - dow
  const curMon = new Date(today)
  curMon.setDate(today.getDate() + diffToMon)

  const startMon = new Date(curMon)
  startMon.setDate(curMon.getDate() - (numWeeks - 1) * 7)

  const weeks: string[][] = []
  const monthLabels: Array<{ col: number; label: string }> = []
  let lastMonth = -1

  for (let w = 0; w < numWeeks; w++) {
    const col: string[] = []
    for (let d = 0; d < 5; d++) {
      const dt = new Date(startMon)
      dt.setDate(startMon.getDate() + w * 7 + d)
      if (d === 0 && dt.getMonth() !== lastMonth) {
        lastMonth = dt.getMonth()
        monthLabels.push({
          col: w,
          label: dt.toLocaleDateString("en-US", { month: "short" }),
        })
      }
      col.push(toIsoDate(dt))
    }
    weeks.push(col)
  }
  return { weeks, monthLabels }
}

export function PaperPage() {
  const [state, setState] = useState<StateResp | null>(null)
  const [perf, setPerf] = useState<PerfResp | null>(null)
  const [telemetry, setTelemetry] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [modeTab, setModeTab] = useState<"real" | "paper">("paper")
  const [calFilter, setCalFilter] = useState<IndexFilter>("ALL")
  const [selectedDay, setSelectedDay] = useState<string | null>(null)
  const [hoveredDay, setHoveredDay] = useState<string | null>(null)
  const modeInitialized = useRef(false)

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

  const trades = state?.trades ?? []
  const orders = state?.api_orders ?? []
  const activeStats: SeriesStats = (modeTab === "real" ? perf?.real : perf?.paper) ?? perf ?? {}
  const activeCurve = activeStats.equity_curve ?? []
  const startCap = activeStats.starting_capital ?? 100000
  const curCap = activeStats.current_capital ?? startCap
  const totPnl = activeStats.total_pnl ?? 0
  const retPct = startCap > 0 ? ((totPnl / startCap) * 100).toFixed(1) : "0.0"

  const winDays = activeCurve.filter((p) => p.daily_pnl > 0).length
  const lossDays = activeCurve.filter((p) => p.daily_pnl < 0).length

  // Aggregate daily stats by date & symbol from trades
  const dailyByDate = useMemo(() => {
    const map = new Map<
      string,
      { all: number; nifty: number; sensex: number; niftyCount: number; sensexCount: number; totalCount: number }
    >()
    for (const t of trades) {
      const d = String(t.date ?? "").slice(0, 10)
      if (!d) continue
      const cur = map.get(d) ?? { all: 0, nifty: 0, sensex: 0, niftyCount: 0, sensexCount: 0, totalCount: 0 }
      const pnl = tradePnlRs(t)
      const sym = String(t.symbol ?? "").toUpperCase()
      cur.all += pnl
      cur.totalCount += 1
      if (sym === "NIFTY") {
        cur.nifty += pnl
        cur.niftyCount += 1
      } else if (sym === "SENSEX") {
        cur.sensex += pnl
        cur.sensexCount += 1
      }
      map.set(d, cur)
    }
    return map
  }, [trades])

  const { weeks, monthLabels } = useMemo(() => buildTradingWeeks(20), [])

  const maxAbsPnl = useMemo(() => {
    let m = 1000
    dailyByDate.forEach((v) => {
      const val = Math.abs(calFilter === "NIFTY" ? v.nifty : calFilter === "SENSEX" ? v.sensex : v.all)
      if (val > m) m = val
    })
    return m
  }, [dailyByDate, calFilter])

  const cellClass = (dateStr: string) => {
    const rec = dailyByDate.get(dateStr)
    if (!rec) return "bg-muted/30 border-border/40"
    const count = calFilter === "NIFTY" ? rec.niftyCount : calFilter === "SENSEX" ? rec.sensexCount : rec.totalCount
    if (count === 0) return "bg-muted/30 border-border/40"
    const val = calFilter === "NIFTY" ? rec.nifty : calFilter === "SENSEX" ? rec.sensex : rec.all
    const ratio = Math.min(1, Math.abs(val) / maxAbsPnl)
    if (val > 0) {
      if (ratio >= 0.66) return "bg-emerald-500 border-emerald-400"
      if (ratio >= 0.33) return "bg-emerald-500/65 border-emerald-500/70"
      return "bg-emerald-500/35 border-emerald-500/50"
    }
    if (val < 0) {
      if (ratio >= 0.66) return "bg-rose-500 border-rose-400"
      if (ratio >= 0.33) return "bg-rose-500/65 border-rose-500/70"
      return "bg-rose-500/35 border-rose-500/50"
    }
    return "bg-amber-500/40 border-amber-500/50"
  }

  const niftyAll = useMemo(() => trades.filter((t) => String(t.symbol ?? "").toUpperCase() === "NIFTY"), [trades])
  const sensexAll = useMemo(() => trades.filter((t) => String(t.symbol ?? "").toUpperCase() === "SENSEX"), [trades])

  const visibleNifty = useMemo(
    () => (selectedDay ? niftyAll.filter((t) => String(t.date ?? "").slice(0, 10) === selectedDay) : niftyAll).slice().reverse(),
    [niftyAll, selectedDay],
  )
  const visibleSensex = useMemo(
    () => (selectedDay ? sensexAll.filter((t) => String(t.date ?? "").slice(0, 10) === selectedDay) : sensexAll).slice().reverse(),
    [sensexAll, selectedDay],
  )

  const inspectDay = hoveredDay ?? selectedDay
  const inspectRec = inspectDay ? dailyByDate.get(inspectDay) : undefined

  const renderTradePanel = (title: string, badgeColor: string, list: TradeRow[]) => {
    const totalRs = list.reduce((acc, t) => acc + tradePnlRs(t), 0)
    const wins = list.filter((t) => tradePnlRs(t) > 0).length
    const wr = list.length > 0 ? Math.round((wins / list.length) * 100) : 0
    return (
      <Card>
        <CardHeader className="py-2.5 px-4 border-b border-border/60">
          <div className="flex items-center justify-between gap-2">
            <CardTitle className="text-xs font-bold uppercase tracking-wider flex items-center gap-2">
              <span className={cn("size-2 rounded-full", badgeColor)} />
              {title}
              <span className="text-[10px] font-mono font-normal text-muted-foreground">
                {list.length}T · {wr}% WR
              </span>
            </CardTitle>
            <span className={cn("text-sm font-black font-mono", totalRs >= 0 ? "text-emerald-500" : "text-rose-500")}>
              {totalRs >= 0 ? "+" : "-"}₹{Math.abs(Math.round(totalRs)).toLocaleString("en-IN")}
            </span>
          </div>
        </CardHeader>
        <CardContent className="p-3 max-h-[360px] overflow-y-auto space-y-2">
          {list.length === 0 ? (
            <div className="text-xs font-mono text-muted-foreground text-center py-6">
              {selectedDay ? `No ${title} trades on ${selectedDay}.` : `No ${title} trades yet.`}
            </div>
          ) : (
            list.map((t, i) => {
              const pnl = tradePnlRs(t)
              const spotPts = Number(t.pnl_points ?? 0)
              const optIn = Number(t.option_entry_price ?? 0)
              const optOut = Number(t.option_exit_price ?? 0)
              const hasOpt = optIn > 0 && optOut > 0
              const optPts = hasOpt ? optOut - optIn : 0
              const pxIn = hasOpt ? optIn : Number(t.entry_price ?? 0)
              const pxOut = hasOpt ? optOut : Number(t.exit_price ?? 0)
              const displayPts = hasOpt ? optPts : spotPts
              return (
                <div key={i} className="flex items-center justify-between gap-3 p-2.5 rounded-xl border border-border/60 bg-muted/20 text-xs font-mono">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <span className="font-bold text-foreground truncate">{t.option_symbol || t.option || t.symbol}</span>
                      <span className={cn(
                        "text-[10px] px-1.5 py-0.5 rounded font-bold",
                        String(t.side).toUpperCase() === "LONG" ? "bg-emerald-500/15 text-emerald-500" : "bg-rose-500/15 text-rose-500",
                      )}>
                        {t.side}
                      </span>
                      {t.exit_reason && (
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-muted text-muted-foreground">
                          {t.exit_reason}
                        </span>
                      )}
                      {!hasOpt && (
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-500">
                          SPOT/FUT
                        </span>
                      )}
                    </div>
                    <div className="text-[10px] text-muted-foreground mt-0.5">
                      {t.date} · {t.entry_time} → {t.exit_time}
                      {pxIn > 0 && pxOut > 0 ? ` · ${hasOpt ? "₹" : ""}${pxIn.toFixed(1)} → ${hasOpt ? "₹" : ""}${pxOut.toFixed(1)}` : ""}
                    </div>
                  </div>
                  <div className="text-right shrink-0">
                    <div className={cn("font-black text-sm", pnl >= 0 ? "text-emerald-500" : "text-rose-500")}>
                      {pnl >= 0 ? "+" : "-"}₹{Math.abs(Math.round(pnl)).toLocaleString("en-IN")}
                    </div>
                    {Number.isFinite(displayPts) && displayPts !== 0 && (
                      <div className="text-[10px] text-muted-foreground">
                        {displayPts >= 0 ? "+" : ""}{displayPts.toFixed(1)} pts
                        {hasOpt && Number.isFinite(spotPts) && spotPts !== 0 ? ` (Spot ${spotPts >= 0 ? "+" : ""}${spotPts.toFixed(0)}p)` : ""}
                      </div>
                    )}
                  </div>
                </div>
              )
            })
          )}
        </CardContent>
      </Card>
    )
  }

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 py-4 space-y-4">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="inline-flex rounded-lg border border-border bg-muted/40 p-0.5">
          <button
            type="button"
            onClick={() => setModeTab("real")}
            className={cn(
              "px-3 py-1 rounded-md text-xs font-bold transition-colors",
              modeTab === "real" ? "bg-emerald-500/20 text-emerald-500" : "text-muted-foreground hover:text-foreground",
            )}
          >
            Real Portfolio
          </button>
          <button
            type="button"
            onClick={() => setModeTab("paper")}
            className={cn(
              "px-3 py-1 rounded-md text-xs font-bold transition-colors",
              modeTab === "paper" ? "bg-sky-500/20 text-sky-400" : "text-muted-foreground hover:text-foreground",
            )}
          >
            Paper Simulation
          </button>
        </div>
        <Button size="sm" variant="outline" onClick={() => void load()} disabled={loading} className="h-7 gap-1.5 text-xs">
          <RefreshCw className={cn("size-3.5", loading && "animate-spin")} />
          Refresh
        </Button>
      </div>

      {/* LIVE IN-POSITION BANNER */}
      {(() => {
        const liveIndices = (["nifty", "sensex"] as const)
          .map((k) => ({ key: k, data: telemetry?.[k] }))
          .filter((x) => x.data?.in_position && x.data?.active_position)
        if (liveIndices.length === 0) return null
        return (
          <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-3.5 py-2 flex flex-wrap items-center gap-3 text-xs">
            <span className="inline-flex items-center gap-1.5 font-bold uppercase tracking-wider text-emerald-500">
              <span className="size-2 rounded-full bg-emerald-500 animate-pulse" />
              In Position
            </span>
            {liveIndices.map(({ key, data }) => {
              const pos = data.active_position
              const pts = Number(pos.option_pnl_pts ?? pos.pnl_pts ?? 0)
              const pnlRs = Number(pos.option_pnl_rs ?? pos.real_pnl_rs ?? 0)
              const isProfit = pnlRs >= 0
              return (
                <div key={key} className="flex items-center gap-2 px-2.5 py-1 rounded-lg bg-background/70 border border-border/60">
                  <span className="font-bold text-foreground">{key.toUpperCase()} {pos.side}</span>
                  <span className="font-mono text-[11px] text-muted-foreground">{pos.option_symbol || `${pos.strike} ${pos.opt_type}`}</span>
                  <span className={cn("font-mono font-bold", isProfit ? "text-emerald-500" : "text-rose-500")}>
                    {isProfit ? "+" : "-"}₹{Math.abs(Math.round(pnlRs)).toLocaleString("en-IN")} ({pts >= 0 ? "+" : ""}{pts.toFixed(1)}p)
                  </span>
                </div>
              )
            })}
          </div>
        )
      })()}

      {/* 4 COMPACT KPI CARDS */}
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
            <CardTitle className="text-[11px] uppercase tracking-wider text-muted-foreground">Win / Loss Days</CardTitle>
          </CardHeader>
          <CardContent className="pb-3 px-4">
            <div className="text-xl font-black font-mono text-foreground">
              {winDays}W / {lossDays}L
            </div>
            <div className="text-[11px] font-mono text-muted-foreground">
              {activeCurve.length} tracked day(s)
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-1 pt-3 px-4">
            <CardTitle className="text-[11px] uppercase tracking-wider text-muted-foreground">Trades / Orders</CardTitle>
          </CardHeader>
          <CardContent className="pb-3 px-4">
            <div className="text-xl font-black font-mono">{trades.length} / {orders.length}</div>
            <div className="text-[11px] font-mono text-muted-foreground">
              NIFTY: {niftyAll.length} · SENSEX: {sensexAll.length}
            </div>
          </CardContent>
        </Card>
      </div>

      {/* GIT-STYLE P&L CALENDAR HEATMAP */}
      <Card>
        <CardHeader className="py-2.5 px-4 border-b border-border/60">
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <CardTitle className="text-xs font-bold uppercase tracking-wider flex items-center gap-2">
              <CalendarDays className="size-4 text-emerald-500" />
              P&amp;L Calendar
              {selectedDay && (
                <button
                  type="button"
                  onClick={() => setSelectedDay(null)}
                  className="inline-flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded-full bg-sky-500/15 text-sky-400 hover:bg-sky-500/25"
                >
                  {selectedDay} <X className="size-3" />
                </button>
              )}
            </CardTitle>
            <div className="inline-flex rounded-lg border border-border bg-muted/40 p-0.5 text-[11px] font-bold">
              {(["ALL", "NIFTY", "SENSEX"] as const).map((f) => (
                <button
                  key={f}
                  type="button"
                  onClick={() => setCalFilter(f)}
                  className={cn(
                    "px-2.5 py-0.5 rounded-md transition-colors",
                    calFilter === f ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {f}
                </button>
              ))}
            </div>
          </div>
        </CardHeader>
        <CardContent className="p-4 space-y-3">
          <div className="overflow-x-auto">
            <div className="inline-block min-w-max">
              {/* Month Labels */}
              <div className="flex items-center pl-8 mb-1 text-[10px] font-mono text-muted-foreground relative h-4">
                {monthLabels.map((m) => (
                  <span
                    key={`${m.col}-${m.label}`}
                    style={{ left: `${32 + m.col * 20}px` }}
                    className="absolute"
                  >
                    {m.label}
                  </span>
                ))}
              </div>
              <div className="flex items-start gap-1.5">
                {/* Day of week labels */}
                <div className="flex flex-col gap-1 text-[10px] font-mono text-muted-foreground pr-1 pt-0.5 w-7">
                  <span className="h-4 leading-4">Mon</span>
                  <span className="h-4 leading-4 opacity-0">Tue</span>
                  <span className="h-4 leading-4">Wed</span>
                  <span className="h-4 leading-4 opacity-0">Thu</span>
                  <span className="h-4 leading-4">Fri</span>
                </div>
                {/* Weeks columns */}
                <div className="flex gap-1">
                  {weeks.map((col, wIdx) => (
                    <div key={wIdx} className="flex flex-col gap-1">
                      {col.map((dateStr) => {
                        const rec = dailyByDate.get(dateStr)
                        const isSel = selectedDay === dateStr
                        const tip = rec
                          ? `${dateStr}: Total ${rec.all >= 0 ? "+" : "-"}₹${Math.abs(Math.round(rec.all))} (NIFTY ${rec.nifty >= 0 ? "+" : "-"}₹${Math.abs(Math.round(rec.nifty))}, SENSEX ${rec.sensex >= 0 ? "+" : "-"}₹${Math.abs(Math.round(rec.sensex))})`
                          : `${dateStr}: No trades`
                        return (
                          <button
                            key={dateStr}
                            type="button"
                            title={tip}
                            onMouseEnter={() => setHoveredDay(dateStr)}
                            onMouseLeave={() => setHoveredDay(null)}
                            onClick={() => setSelectedDay((prev) => (prev === dateStr ? null : dateStr))}
                            className={cn(
                              "size-4 rounded-[3px] border transition-transform hover:scale-110",
                              cellClass(dateStr),
                              isSel && "ring-2 ring-sky-400 ring-offset-1 ring-offset-background",
                            )}
                          />
                        )
                      })}
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>

          <div className="flex items-center justify-between gap-2 flex-wrap text-[11px] font-mono pt-1 border-t border-border/40">
            <div className="text-muted-foreground">
              {inspectDay ? (
                inspectRec ? (
                  <span>
                    <strong className="text-foreground">{inspectDay}</strong> ·{" "}
                    <span className={inspectRec.nifty >= 0 ? "text-emerald-500" : "text-rose-500"}>
                      NIFTY {inspectRec.nifty >= 0 ? "+" : "-"}₹{Math.abs(Math.round(inspectRec.nifty)).toLocaleString("en-IN")} ({inspectRec.niftyCount}T)
                    </span>{" "}
                    ·{" "}
                    <span className={inspectRec.sensex >= 0 ? "text-emerald-500" : "text-rose-500"}>
                      SENSEX {inspectRec.sensex >= 0 ? "+" : "-"}₹{Math.abs(Math.round(inspectRec.sensex)).toLocaleString("en-IN")} ({inspectRec.sensexCount}T)
                    </span>{" "}
                    ·{" "}
                    <strong className={inspectRec.all >= 0 ? "text-emerald-500" : "text-rose-500"}>
                      Total {inspectRec.all >= 0 ? "+" : "-"}₹{Math.abs(Math.round(inspectRec.all)).toLocaleString("en-IN")}
                    </strong>
                  </span>
                ) : (
                  <span><strong className="text-foreground">{inspectDay}</strong> · No trades recorded</span>
                )
              ) : (
                <span>Hover or click any day square to inspect &amp; filter NIFTY / SENSEX trades</span>
              )}
            </div>
            <div className="flex items-center gap-1.5 text-[10px] text-muted-foreground">
              <span>Loss</span>
              <span className="size-3 rounded-[2px] bg-rose-500 inline-block" />
              <span className="size-3 rounded-[2px] bg-rose-500/45 inline-block" />
              <span className="size-3 rounded-[2px] bg-muted/40 border border-border/50 inline-block" />
              <span className="size-3 rounded-[2px] bg-emerald-500/45 inline-block" />
              <span className="size-3 rounded-[2px] bg-emerald-500 inline-block" />
              <span>Profit</span>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* SEPARATE NIFTY & SENSEX TRADE PANELS (LIVE-PAGE STYLE) */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {renderTradePanel("NIFTY", "bg-sky-400", visibleNifty)}
        {renderTradePanel("SENSEX", "bg-amber-400", visibleSensex)}
      </div>

      {/* COMPACT PAPER COMPARISON SUMMARY */}
      <Card>
        <CardHeader className="py-2 px-4 border-b border-border/60">
          <CardTitle className="text-xs font-bold uppercase tracking-wider flex items-center justify-between gap-2">
            <span className="flex items-center gap-1.5">
              <TrendingUp className="size-3.5 text-sky-400" />
              Paper Strike Comparison (NIFTY ±100 · SENSEX ±300)
            </span>
            <span className="text-[10px] font-mono text-muted-foreground">
              Mode: {(state?.env?.TRADING_MODE ?? "paper").toUpperCase()}
            </span>
          </CardTitle>
        </CardHeader>
        <CardContent className="p-3 space-y-2.5">
          {[
            { title: "NIFTY", items: state?.paper_comparison?.nifty ?? [] },
            { title: "SENSEX", items: state?.paper_comparison?.sensex ?? [] },
          ].map((grp) => (
            <div key={grp.title} className="space-y-1">
              <div className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">{grp.title}</div>
              <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
                {grp.items.map((item) => {
                  const wr = item.trades > 0 ? Math.round((item.wins / item.trades) * 100) : 0
                  return (
                    <div key={item.variant} className="rounded-lg border border-border/60 bg-muted/20 p-2 font-mono">
                      <div className="text-[10px] font-bold text-muted-foreground">{item.variant}</div>
                      <div className={cn("text-sm font-black", item.total_pnl_rs >= 0 ? "text-emerald-500" : "text-rose-500")}>
                        {item.total_pnl_rs >= 0 ? "+" : "-"}₹{Math.abs(Math.round(item.total_pnl_rs)).toLocaleString("en-IN")}
                      </div>
                      <div className="text-[10px] text-muted-foreground">
                        {item.trades}T · {wr}% · {item.total_pts >= 0 ? "+" : ""}{item.total_pts.toFixed(1)}p
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  )
}
