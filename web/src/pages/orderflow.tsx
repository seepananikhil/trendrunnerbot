import { useCallback, useEffect, useState } from "react"
import { Activity, RefreshCw } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { cn } from "@/lib/utils"

interface StrategyRow {
  id: string
  label: string
  enabled: boolean
  mode: string
  trades: number
  today_trades: number
  wins: number
  win_rate: number
  net_points: number
  net_rupees: number
}

interface OrderFlowTrade {
  date: string
  strategy_id: string
  side: string
  spot_strike: string
  entry_time: string
  exit_time: string
  entry_price: number
  exit_price: number
  pnl_points: number
  pnl_rupees: number
  reason: string
  shadow: string
}

interface OrderFlowState {
  ok: boolean
  date: string
  symbol: string
  bars: {
    count: number
    first_hm: string
    last_hm: string
    last_close: number
    total_vol: number
    vwap: number
    cvd_pol: number
  }
  strategies: StrategyRow[]
  trades: OrderFlowTrade[]
  recent_logs: string[]
}

export function OrderFlowPage() {
  const [data, setData] = useState<OrderFlowState | null>(null)
  const [loading, setLoading] = useState(true)
  const [filterSid, setFilterSid] = useState<string>("ALL")

  const load = useCallback(async () => {
    try {
      const res = await fetch("/api/orderflow/state", { cache: "no-store" })
      if (res.ok) {
        const json = await res.json()
        setData(json)
      }
    } catch {
      // keep previous snapshot
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
    const id = setInterval(() => void load(), 15000)
    return () => clearInterval(id)
  }, [load])

  const filteredTrades = (data?.trades ?? []).filter(
    (t) => filterSid === "ALL" || t.strategy_id === filterSid
  )
  const totalPts = filteredTrades.reduce((a, t) => a + t.pnl_points, 0)
  const totalRs = filteredTrades.reduce((a, t) => a + t.pnl_rupees, 0)

  return (
    <div className="w-full max-w-6xl mx-auto p-2 sm:p-3 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-base font-black tracking-tight flex items-center gap-2">
            <Activity className="size-4 text-emerald-500" />
            <span>Order Flow Suite</span>
            <span className="text-[11px] font-mono font-bold px-2 py-0.5 rounded-full bg-muted border border-border/60">
              {data?.symbol ?? "NIFTY27JANFUT"}
            </span>
          </h1>
          <p className="text-[11px] text-muted-foreground">
            All 6 Futures VWAP/CVD strategies · Live-polling Kotak Neo 1m bars · Unified Performance ledger tracking
          </p>
        </div>
        <Button size="sm" variant="outline" onClick={() => void load()} className="h-8 gap-1.5 text-xs">
          <RefreshCw className={cn("size-3.5", loading && "animate-spin")} />
          <span>Refresh</span>
        </Button>
      </div>

      {/* Live Futures Bar Summary */}
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
        {[
          { label: "Today Bars", val: data?.bars.count ? `${data.bars.count} (${data.bars.first_hm}–${data.bars.last_hm})` : "0" },
          { label: "Last Futures", val: data?.bars.last_close ? data.bars.last_close.toFixed(1) : "—" },
          { label: "Session VWAP", val: data?.bars.vwap ? data.bars.vwap.toFixed(1) : "—" },
          {
            label: "CVD (Polarity)",
            val: data?.bars.count ? `${data.bars.cvd_pol >= 0 ? "+" : ""}${Math.round(data.bars.cvd_pol).toLocaleString()}` : "—",
            cls: (data?.bars.cvd_pol ?? 0) >= 0 ? "text-emerald-500" : "text-rose-500",
          },
          {
            label: "Filtered Net",
            val: `${totalPts >= 0 ? "+" : ""}${totalPts.toFixed(1)}p (₹${Math.round(totalRs).toLocaleString()})`,
            cls: totalPts >= 0 ? "text-emerald-500" : "text-rose-500",
          },
        ].map((k) => (
          <Card key={k.label}>
            <CardContent className="p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground font-semibold">{k.label}</div>
              <div className={cn("text-xs font-mono font-bold mt-0.5", k.cls)}>{k.val}</div>
            </CardContent>
          </Card>
        ))}
      </div>

      {/* 6 Strategy Status Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2">
        {(data?.strategies ?? []).map((s) => (
          <button
            key={s.id}
            type="button"
            onClick={() => setFilterSid(filterSid === s.id ? "ALL" : s.id)}
            className={cn(
              "text-left rounded-lg border p-2.5 transition-all cursor-pointer bg-card hover:bg-muted/30",
              filterSid === s.id ? "border-emerald-500/60 ring-1 ring-emerald-500/30" : "border-border/60"
            )}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-bold truncate">{s.label}</span>
              <span
                className={cn(
                  "text-[10px] font-mono font-bold px-1.5 py-0.5 rounded border shrink-0",
                  s.mode === "LIVE"
                    ? "bg-rose-500/15 text-rose-500 border-rose-500/30"
                    : s.mode === "PAPER"
                    ? "bg-amber-500/15 text-amber-500 border-amber-500/30"
                    : "bg-muted text-muted-foreground border-border/60"
                )}
              >
                {s.mode}
              </span>
            </div>
            <div className="mt-1.5 flex items-center justify-between text-[11px] font-mono">
              <span className="text-muted-foreground">
                {s.trades} tr ({s.today_trades} today) · {s.win_rate.toFixed(0)}% W
              </span>
              <span className={cn("font-bold", s.net_points >= 0 ? "text-emerald-500" : "text-rose-500")}>
                {s.net_points >= 0 ? "+" : ""}{s.net_points.toFixed(1)}p
              </span>
            </div>
          </button>
        ))}
      </div>

      {/* Closed Trades Table */}
      <Card>
        <CardHeader className="py-2.5 px-3 border-b border-border/60 flex flex-row items-center justify-between gap-2">
          <CardTitle className="text-sm font-bold">
            Order Flow Trades ({filteredTrades.length})
          </CardTitle>
          {filterSid !== "ALL" && (
            <Button size="sm" variant="ghost" onClick={() => setFilterSid("ALL")} className="h-6 text-[11px] px-2">
              Show All
            </Button>
          )}
        </CardHeader>
        <CardContent className="p-0 overflow-x-auto">
          {filteredTrades.length === 0 ? (
            <div className="p-6 text-center text-xs text-muted-foreground">
              No closed Order Flow paper/live trades recorded yet. Trades will appear here automatically as setups close today.
            </div>
          ) : (
            <table className="w-full text-[11px] border-collapse">
              <thead>
                <tr className="border-b border-border/60 text-[10px] uppercase tracking-wider text-muted-foreground bg-muted/30">
                  <th className="text-left py-2 px-2.5">Date</th>
                  <th className="text-left py-2 px-2">Strategy</th>
                  <th className="text-left py-2 px-2">Side</th>
                  <th className="text-left py-2 px-2">Strike</th>
                  <th className="text-left py-2 px-2">Time</th>
                  <th className="text-right py-2 px-2">Entry → Exit</th>
                  <th className="text-right py-2 px-2">Pts</th>
                  <th className="text-right py-2 px-2">Est ₹</th>
                  <th className="text-left py-2 px-2">Reason</th>
                </tr>
              </thead>
              <tbody>
                {filteredTrades.map((t, idx) => (
                  <tr key={`${t.date}-${t.strategy_id}-${t.entry_time}-${idx}`} className="border-b border-border/30 hover:bg-muted/20">
                    <td className="py-1.5 px-2.5 font-mono">{t.date}</td>
                    <td className="py-1.5 px-2 font-semibold">{t.strategy_id}</td>
                    <td className={cn("py-1.5 px-2 font-bold", t.side.includes("C") ? "text-emerald-500" : "text-rose-500")}>{t.side}</td>
                    <td className="py-1.5 px-2 font-mono">{t.spot_strike || "—"}</td>
                    <td className="py-1.5 px-2 font-mono">{t.entry_time} → {t.exit_time}</td>
                    <td className="py-1.5 px-2 text-right font-mono">{t.entry_price.toFixed(1)} → {t.exit_price.toFixed(1)}</td>
                    <td className={cn("py-1.5 px-2 text-right font-mono font-bold", t.pnl_points >= 0 ? "text-emerald-500" : "text-rose-500")}>
                      {t.pnl_points >= 0 ? "+" : ""}{t.pnl_points.toFixed(1)}
                    </td>
                    <td className={cn("py-1.5 px-2 text-right font-mono", t.pnl_rupees >= 0 ? "text-emerald-500" : "text-rose-500")}>
                      ₹{Math.round(t.pnl_rupees).toLocaleString()}
                    </td>
                    <td className="py-1.5 px-2 text-muted-foreground">
                      <div>{t.reason}</div>
                      {t.shadow && <div className="text-[9px] opacity-80">{t.shadow}</div>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </CardContent>
      </Card>

      {/* Recent Order Flow Logs */}
      <Card>
        <CardHeader className="py-2 px-3 border-b border-border/60">
          <CardTitle className="text-xs font-bold">Recent Order Flow Logs</CardTitle>
        </CardHeader>
        <CardContent className="p-2.5 bg-muted/20 font-mono text-[10px] max-h-56 overflow-y-auto space-y-0.5">
          {(data?.recent_logs ?? []).length === 0 ? (
            <div className="text-muted-foreground">No ORDERFLOW / VWAP_CVD_B1M log lines yet.</div>
          ) : (
            (data?.recent_logs ?? []).map((ln, i) => (
              <div key={i} className="whitespace-pre-wrap break-all text-foreground/90">{ln}</div>
            ))
          )}
        </CardContent>
      </Card>
    </div>
  )
}

export default OrderFlowPage
