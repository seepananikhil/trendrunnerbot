import { useEffect, useMemo, useState } from "react"
import { RefreshCw, Sparkles, TrendingUp, ShieldCheck, Flame, History } from "lucide-react"
import { Button } from "@/components/ui/button"
import { toast } from "sonner"

export function SwingPage() {
  const [data, setData] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [scanning, setScanning] = useState(false)
  const [tab, setTab] = useState<"positions" | "radar" | "trades">("positions")

  const load = async () => {
    try {
      const res = await fetch("/api/swing/state", { cache: "no-store", credentials: "include" })
      const json = await res.json()
      if (json.ok) setData(json)
    } catch {
      toast.error("Failed to load Swing state")
    } finally {
      setLoading(false)
    }
  }

  const runScan = async () => {
    setScanning(true)
    try {
      const res = await fetch("/api/swing/scan", { method: "POST", credentials: "include" })
      const json = await res.json()
      if (json.ok) {
        setData(json)
        toast.success(`Swing scan complete (${json.scan_date || "today"})`)
      } else {
        toast.error(json.error || "Scan failed")
      }
    } catch {
      toast.error("Swing scan request failed")
    } finally {
      setScanning(false)
    }
  }

  useEffect(() => {
    void load()
    const id = setInterval(load, 30000)
    return () => clearInterval(id)
  }, [])

  const s = data?.summary || {}
  const positions = data?.portfolio?.positions || []
  const watchlist = data?.watchlist || []
  const trades = data?.trades || []

  const chartData = useMemo(() => {
    const baseCap = Number(s.capital_allocated || 1500000)
    const sorted = [...trades].sort((a: any, b: any) => String(a.exit_date || "").localeCompare(String(b.exit_date || "")))
    let cumPnl = 0
    let peakEq = baseCap
    const pts: any[] = [{
      step: 0,
      date: data?.scan_date || "Start",
      symbol: "Start",
      pnl: 0,
      cumPnl: 0,
      drawdownPct: 0,
    }]
    sorted.forEach((t: any, idx: number) => {
      cumPnl += Number(t.pnl || 0)
      const eq = baseCap + cumPnl
      if (eq > peakEq) peakEq = eq
      const ddPct = peakEq > 0 ? ((eq - peakEq) / peakEq) * 100 : 0
      pts.push({
        step: idx + 1,
        date: t.exit_date || t.entry_date,
        symbol: t.symbol,
        pnl: Math.round(Number(t.pnl || 0)),
        cumPnl: Math.round(cumPnl),
        drawdownPct: Number(ddPct.toFixed(2)),
      })
    })
    if (positions.length > 0) {
      const openUnrl = positions.reduce((acc: number, p: any) => acc + Number(p.unrealized_pnl || 0), 0)
      const combPnl = cumPnl + openUnrl
      const combEq = baseCap + combPnl
      const combPeak = Math.max(peakEq, combEq)
      const combDd = combPeak > 0 ? ((combEq - combPeak) / combPeak) * 100 : 0
      pts.push({
        step: sorted.length + 1,
        date: data?.scan_date || "Open MTM",
        symbol: `${positions.length} Open`,
        pnl: Math.round(openUnrl),
        cumPnl: Math.round(combPnl),
        drawdownPct: Number(combDd.toFixed(2)),
      })
    }
    return pts
  }, [trades, positions, s.capital_allocated, data?.scan_date])

  return (
    <div className="p-4 max-w-7xl mx-auto space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-black flex items-center gap-2">
            <TrendingUp className="size-5 text-emerald-500" />
            ELITE_V7 Swing Paper Engine
          </h1>
          <p className="text-xs text-muted-foreground">
            {data?.config?.strategy || "ELITE_V7"} · Last scan: {data?.scan_date || "Pending"}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading}>
            <RefreshCw className={`size-3.5 mr-1 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </Button>
          <Button size="sm" onClick={() => void runScan()} disabled={scanning} className="bg-emerald-600 hover:bg-emerald-700 text-white">
            <Sparkles className="size-3.5 mr-1" />
            {scanning ? "Scanning..." : "Scan Now"}
          </Button>
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2.5">
        <div className="rounded-xl border bg-card p-3">
          <div className="text-[11px] text-muted-foreground">Paper Pool</div>
          <div className="text-sm font-black font-mono">₹{((s.capital_allocated || 1500000) / 100000).toFixed(2)}L</div>
        </div>
        <div className="rounded-xl border bg-card p-3">
          <div className="text-[11px] text-muted-foreground">Lot Size</div>
          <div className="text-sm font-black font-mono">₹{(s.base_position_size || 25000).toLocaleString("en-IN")}</div>
        </div>
        <div className="rounded-xl border bg-card p-3">
          <div className="text-[11px] text-muted-foreground">Deployed</div>
          <div className="text-sm font-black font-mono">₹{(s.total_invested || 0).toLocaleString("en-IN")}</div>
        </div>
        <div className="rounded-xl border bg-card p-3">
          <div className="text-[11px] text-muted-foreground">Realized P&L</div>
          <div className={`text-sm font-black font-mono ${(s.realized_pnl || 0) >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
            {(s.realized_pnl || 0) >= 0 ? "+" : ""}₹{Math.round(s.realized_pnl || 0).toLocaleString("en-IN")}
          </div>
        </div>
        <div className="rounded-xl border bg-card p-3">
          <div className="text-[11px] text-muted-foreground">Unrealized P&L</div>
          <div className={`text-sm font-black font-mono ${(s.unrealized_pnl || 0) >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
            {(s.unrealized_pnl || 0) >= 0 ? "+" : ""}₹{Math.round(s.unrealized_pnl || 0).toLocaleString("en-IN")}
          </div>
        </div>
        <div className="rounded-xl border bg-card p-3">
          <div className="text-[11px] text-muted-foreground">Combined P&L</div>
          <div className={`text-sm font-black font-mono ${(s.combined_pnl || 0) >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
            {(s.combined_pnl || 0) >= 0 ? "+" : ""}₹{Math.round(s.combined_pnl || 0).toLocaleString("en-IN")}
          </div>
        </div>
        <div className="rounded-xl border bg-card p-3">
          <div className="text-[11px] text-muted-foreground">Active / Radar</div>
          <div className="text-sm font-black font-mono">{s.active_positions || 0} / {s.radar_count || 0}</div>
        </div>
      </div>

      <div className="rounded-xl border bg-card p-4 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs font-bold flex items-center gap-1.5">
            <TrendingUp className="size-4 text-emerald-500" />
            Profit & Drawdown Curve (Realized + Open MTM)
          </div>
          <div className="text-[11px] font-mono text-muted-foreground">
            {trades.length} closed · {positions.length} open
          </div>
        </div>
        <div className="h-[190px] w-full">
          {(() => {
            const w = 800, h = 180, padL = 54, padR = 44, padT = 12, padB = 22
            const iw = w - padL - padR, ih = h - padT - padB
            const pVals = chartData.map((d: any) => d.cumPnl)
            const dVals = chartData.map((d: any) => d.drawdownPct)
            const minP = Math.min(0, ...pVals), maxP = Math.max(1000, ...pVals)
            const minD = Math.min(-1, ...dVals)
            const xAt = (i: number) => padL + (chartData.length <= 1 ? iw / 2 : (i / (chartData.length - 1)) * iw)
            const yP = (v: number) => padT + (1 - (v - minP) / Math.max(1, maxP - minP)) * ih
            const yD = (v: number) => padT + (v / Math.min(-0.1, minD)) * ih
            const pPts = chartData.map((d: any, i: number) => `${xAt(i).toFixed(1)},${yP(d.cumPnl).toFixed(1)}`).join(" ")
            const dPts = chartData.map((d: any, i: number) => `${xAt(i).toFixed(1)},${yD(d.drawdownPct).toFixed(1)}`).join(" ")
            const zeroY = yP(0)
            const areaPts = chartData.length > 1 ? `${xAt(0).toFixed(1)},${zeroY.toFixed(1)} ${pPts} ${xAt(chartData.length - 1).toFixed(1)},${zeroY.toFixed(1)}` : ""
            return (
              <svg viewBox={`0 0 ${w} ${h}`} className="w-full h-full">
                <line x1={padL} y1={zeroY} x2={w - padR} y2={zeroY} stroke="currentColor" strokeOpacity={0.2} strokeDasharray="3 3" />
                <text x={padL - 6} y={padT + 8} textAnchor="end" fontSize="10" fill="#10b981">+₹{(maxP / 1000).toFixed(0)}k</text>
                <text x={padL - 6} y={zeroY + 3} textAnchor="end" fontSize="10" fill="currentColor" opacity={0.6}>₹0</text>
                {minP < 0 && <text x={padL - 6} y={h - padB} textAnchor="end" fontSize="10" fill="#f43f5e">-₹{(Math.abs(minP) / 1000).toFixed(0)}k</text>}
                <text x={w - padR + 6} y={padT + 8} textAnchor="start" fontSize="10" fill="currentColor" opacity={0.6}>0%</text>
                <text x={w - padR + 6} y={h - padB} textAnchor="start" fontSize="10" fill="#f43f5e">{minD.toFixed(1)}%</text>
                {areaPts && <polygon points={areaPts} fill="#10b981" fillOpacity={0.14} />}
                {chartData.length > 1 && <polyline fill="none" stroke="#10b981" strokeWidth="2.2" points={pPts} />}
                {chartData.length > 1 && <polyline fill="none" stroke="#f43f5e" strokeWidth="1.8" strokeDasharray="4 2" points={dPts} />}
                {chartData.map((d: any, i: number) => (
                  <g key={i}>
                    <circle cx={xAt(i)} cy={yP(d.cumPnl)} r="3.5" fill="#10b981" />
                    <circle cx={xAt(i)} cy={yD(d.drawdownPct)} r="2.5" fill="#f43f5e" />
                  </g>
                ))}
                <text x={padL} y={h - 4} fontSize="10" fill="currentColor" opacity={0.6}>{chartData[0]?.date}</text>
                {chartData.length > 1 && <text x={w - padR} y={h - 4} textAnchor="end" fontSize="10" fill="currentColor" opacity={0.6}>{chartData[chartData.length - 1]?.date}</text>}
              </svg>
            )
          })()}
        </div>
        <div className="flex items-center gap-4 text-[11px] text-muted-foreground">
          <span className="flex items-center gap-1.5"><span className="size-2 rounded-full bg-emerald-500 inline-block" /> Cumulative Profit (₹)</span>
          <span className="flex items-center gap-1.5"><span className="size-2 rounded-full bg-rose-500 inline-block" /> Drawdown (%)</span>
        </div>
      </div>

      <div className="flex items-center gap-2 border-b pb-2">
        <Button variant={tab === "positions" ? "default" : "ghost"} size="sm" onClick={() => setTab("positions")}>
          <ShieldCheck className="size-3.5 mr-1" /> Active ({positions.length})
        </Button>
        <Button variant={tab === "radar" ? "default" : "ghost"} size="sm" onClick={() => setTab("radar")}>
          <Flame className="size-3.5 mr-1" /> Radar ({watchlist.length})
        </Button>
        <Button variant={tab === "trades" ? "default" : "ghost"} size="sm" onClick={() => setTab("trades")}>
          <History className="size-3.5 mr-1" /> Closed ({trades.length})
        </Button>
      </div>

      {tab === "positions" && (
        <div className="rounded-xl border bg-card overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-muted/50 text-muted-foreground uppercase text-[10px]">
              <tr>
                <th className="p-2.5">Symbol</th>
                <th className="p-2.5">Entry Date</th>
                <th className="p-2.5 text-right">Entry</th>
                <th className="p-2.5 text-right">CMP</th>
                <th className="p-2.5 text-right">Qty</th>
                <th className="p-2.5 text-right">Invested</th>
                <th className="p-2.5 text-right">P&L</th>
                <th className="p-2.5 text-right">Days</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {positions.length === 0 ? (
                <tr><td colSpan={8} className="p-6 text-center text-muted-foreground">No active positions yet. Radar setups will enter automatically on pullback.</td></tr>
              ) : positions.map((p: any) => (
                <tr key={p.symbol}>
                  <td className="p-2.5 font-mono font-bold">{p.symbol}</td>
                  <td className="p-2.5 font-mono">{p.entry_date}</td>
                  <td className="p-2.5 text-right font-mono">₹{Number(p.entry_price).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono">₹{Number(p.cmp).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono">{p.qty}</td>
                  <td className="p-2.5 text-right font-mono">₹{Math.round(p.invested).toLocaleString("en-IN")}</td>
                  <td className={`p-2.5 text-right font-mono font-bold ${(p.unrealized_pnl || 0) >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
                    {(p.unrealized_pnl || 0) >= 0 ? "+" : ""}₹{Math.round(p.unrealized_pnl || 0).toLocaleString("en-IN")} ({(p.unrealized_pnl_pct || 0).toFixed(1)}%)
                  </td>
                  <td className="p-2.5 text-right font-mono">{p.days_held}d</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === "radar" && (
        <div className="rounded-xl border bg-card overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-muted/50 text-muted-foreground uppercase text-[10px]">
              <tr>
                <th className="p-2.5">Symbol</th>
                <th className="p-2.5">Alert Date</th>
                <th className="p-2.5 text-right">Alert Px</th>
                <th className="p-2.5 text-right">CMP</th>
                <th className="p-2.5 text-right">Target PB</th>
                <th className="p-2.5 text-right">Floor</th>
                <th className="p-2.5 text-right">Wait</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {watchlist.length === 0 ? (
                <tr><td colSpan={7} className="p-6 text-center text-muted-foreground">No setups currently on Radar.</td></tr>
              ) : watchlist.map((w: any) => (
                <tr key={w.symbol}>
                  <td className="p-2.5 font-mono font-bold">{w.symbol}</td>
                  <td className="p-2.5 font-mono">{w.alert_date}</td>
                  <td className="p-2.5 text-right font-mono">₹{Number(w.alert_price).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono">₹{Number(w.current_price).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono text-emerald-500">₹{Number(w.target_pb_price).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono text-rose-500">₹{Number(w.blast_low).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono">{w.days_on_radar || 0}/8d</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === "trades" && (
        <div className="rounded-xl border bg-card overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-muted/50 text-muted-foreground uppercase text-[10px]">
              <tr>
                <th className="p-2.5">Symbol</th>
                <th className="p-2.5">Entry → Exit</th>
                <th className="p-2.5 text-right">Entry</th>
                <th className="p-2.5 text-right">Exit</th>
                <th className="p-2.5 text-right">P&L</th>
                <th className="p-2.5">Reason</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {trades.length === 0 ? (
                <tr><td colSpan={6} className="p-6 text-center text-muted-foreground">No closed trades yet.</td></tr>
              ) : [...trades].reverse().map((t: any, i: number) => (
                <tr key={`${t.symbol}-${i}`}>
                  <td className="p-2.5 font-mono font-bold">{t.symbol}</td>
                  <td className="p-2.5 font-mono">{t.entry_date} → {t.exit_date}</td>
                  <td className="p-2.5 text-right font-mono">₹{Number(t.entry_price).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono">₹{Number(t.exit_price).toFixed(2)}</td>
                  <td className={`p-2.5 text-right font-mono font-bold ${(t.pnl || 0) >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
                    {(t.pnl || 0) >= 0 ? "+" : ""}₹{Math.round(t.pnl || 0).toLocaleString("en-IN")} ({(t.pnl_pct || 0).toFixed(1)}%)
                  </td>
                  <td className="p-2.5 text-muted-foreground">{t.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

export default SwingPage
