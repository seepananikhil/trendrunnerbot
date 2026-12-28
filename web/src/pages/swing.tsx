import { useEffect, useState } from "react"
import { RefreshCw, Sparkles, TrendingUp, ShieldCheck, Flame, History, Wallet, Target, Activity } from "lucide-react"
import { Button } from "@/components/ui/button"
import { toast } from "sonner"

export function SwingPage() {
  const [data, setData] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [scanning, setScanning] = useState(false)
  const [savingMode, setSavingMode] = useState(false)
  const [tab, setTab] = useState<"positions" | "radar" | "trades">("positions")

  const toggleMode = async (nextMode: "paper" | "live") => {
    setSavingMode(true)
    try {
      const res = await fetch("/api/swing/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ mode: nextMode }),
      })
      const json = await res.json()
      if (json.ok) {
        setData(json)
        toast.success(`SS3 Swing switched to ${nextMode.toUpperCase()} mode`)
      } else {
        toast.error(json.error || "Failed to update mode")
      }
    } catch {
      toast.error("Failed to update SS3 mode")
    } finally {
      setSavingMode(false)
    }
  }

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
        toast.success(`SS3 scan complete (${json.scan_date || "today"})`)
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
  const cfg = data?.config || {}
  const positions = data?.portfolio?.positions || []
  const watchlist = data?.watchlist || []
  const trades = data?.trades || []

  const capital = Number(s.capital_allocated || cfg.capital_allocated || 300000)
  const lotSize = Number(s.base_position_size || cfg.base_position_size || 25000)
  const maxSlots = Number(cfg.max_open_positions || 12)
  const deployed = Number(s.total_invested || 0)
  const realized = Number(s.realized_pnl || 0)
  const running = Number(s.unrealized_pnl || 0)
  const combined = Number(s.combined_pnl || realized + running)
  const freeCash = Math.max(0, capital - deployed + realized)
  const utilPct = capital > 0 ? Math.min(100, (deployed / capital) * 100) : 0
  const maxWait = Number(cfg.cooldown_max_wait_days || 3)

  const fmtRs = (v: number, sign = false) => {
    const r = Math.round(v)
    const prefix = sign ? (r >= 0 ? "+" : "-") : r < 0 ? "-" : ""
    return `${prefix}₹${Math.abs(r).toLocaleString("en-IN")}`
  }

  return (
    <div className="p-4 max-w-7xl mx-auto space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 flex-wrap">
            <h1 className="text-lg font-black flex items-center gap-2">
              <TrendingUp className="size-5 text-emerald-500" />
              SS3 Swing Engine
            </h1>
            <span className={`text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded-full border ${
              (cfg.mode || "paper") === "live"
                ? "bg-rose-500/15 text-rose-500 border-rose-500/40"
                : "bg-emerald-500/15 text-emerald-500 border-emerald-500/30"
            }`}>
              Pure Chartink · {(cfg.mode || "paper").toUpperCase()}
            </span>
          </div>
          <p className="text-xs text-muted-foreground mt-0.5">
            {cfg.strategy || "SS3 Pure-Chartink (MCap > 1000 Cr · ₹100–₹3000 · Vol ≥ 6× · Wick ≥ 0.80 · Turn ₹10–1000 Cr · DD500 ≤ -10%)"}
          </p>
          <p className="text-[11px] text-muted-foreground font-mono mt-0.5">
            Last scan: {data?.scan_date || "Pending"} · Auto: 09:16 (Live Limit) · 15:25 &amp; 15:40 IST (Mon–Fri) · Opt Reserve: ₹{Number(cfg.option_reserve_cash || 50000).toLocaleString("en-IN")}
          </p>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <div className="flex items-center rounded-lg border p-0.5 bg-muted/40">
            <button
              type="button"
              disabled={savingMode}
              onClick={() => void toggleMode("paper")}
              className={`px-2.5 py-1 rounded-md text-[11px] font-bold transition ${
                (cfg.mode || "paper") !== "live" ? "bg-emerald-600 text-white" : "text-muted-foreground hover:text-foreground"
              }`}
            >
              PAPER
            </button>
            <button
              type="button"
              disabled={savingMode}
              onClick={() => void toggleMode("live")}
              className={`px-2.5 py-1 rounded-md text-[11px] font-bold transition ${
                (cfg.mode || "paper") === "live" ? "bg-rose-600 text-white" : "text-muted-foreground hover:text-foreground"
              }`}
            >
              LIVE
            </button>
          </div>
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

      {/* Primary P&L Hero Row: Realized / Running / Combined */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div className="rounded-xl border bg-card p-4">
          <div className="flex items-center justify-between text-xs text-muted-foreground mb-1">
            <span className="font-semibold flex items-center gap-1.5">
              <History className="size-3.5" /> Realized P&amp;L (Closed)
            </span>
            <span className="font-mono text-[11px]">{s.wins || 0}W / {s.losses || 0}L</span>
          </div>
          <div className={`text-2xl font-black font-mono ${realized >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
            {fmtRs(realized, true)}
          </div>
          <div className="text-[11px] text-muted-foreground mt-1 font-mono">
            {trades.length} closed trades · {trades.length > 0 ? `${Math.round(((s.wins || 0) / trades.length) * 100)}% WR` : "No exits yet"}
          </div>
        </div>

        <div className="rounded-xl border bg-card p-4">
          <div className="flex items-center justify-between text-xs text-muted-foreground mb-1">
            <span className="font-semibold flex items-center gap-1.5">
              <Activity className="size-3.5" /> Running P&amp;L (Open MTM)
            </span>
            <span className="font-mono text-[11px]">{positions.length} open</span>
          </div>
          <div className={`text-2xl font-black font-mono ${running >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
            {fmtRs(running, true)}
          </div>
          <div className="text-[11px] text-muted-foreground mt-1 font-mono">
            {deployed > 0 ? `${running >= 0 ? "+" : ""}${((running / deployed) * 100).toFixed(1)}% on ₹${Math.round(deployed).toLocaleString("en-IN")} deployed` : "Waiting for pullback entries"}
          </div>
        </div>

        <div className="rounded-xl border bg-card p-4">
          <div className="flex items-center justify-between text-xs text-muted-foreground mb-1">
            <span className="font-semibold flex items-center gap-1.5">
              <TrendingUp className="size-3.5" /> Combined Net P&amp;L
            </span>
            <span className="font-mono text-[11px]">Pool: ₹{(capital / 100000).toFixed(2)}L</span>
          </div>
          <div className={`text-2xl font-black font-mono ${combined >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
            {fmtRs(combined, true)}
          </div>
          <div className="text-[11px] text-muted-foreground mt-1 font-mono">
            {capital > 0 ? `${combined >= 0 ? "+" : ""}${((combined / capital) * 100).toFixed(1)}% on pool · Equity ₹${Math.round(capital + combined).toLocaleString("en-IN")}` : ""}
          </div>
        </div>
      </div>

      {/* Capital & Slots Bar */}
      <div className="rounded-xl border bg-card p-4 space-y-2.5">
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
          <div>
            <div className="text-[11px] text-muted-foreground flex items-center gap-1"><Wallet className="size-3" /> Deployed</div>
            <div className="font-mono font-black text-sm">{fmtRs(deployed)} <span className="text-[11px] font-normal text-muted-foreground">({utilPct.toFixed(0)}%)</span></div>
          </div>
          <div>
            <div className="text-[11px] text-muted-foreground">Free Cash</div>
            <div className="font-mono font-black text-sm">{fmtRs(freeCash)}</div>
          </div>
          <div>
            <div className="text-[11px] text-muted-foreground flex items-center gap-1"><Target className="size-3" /> Lot Size</div>
            <div className="font-mono font-black text-sm">{fmtRs(lotSize)}</div>
          </div>
          <div>
            <div className="text-[11px] text-muted-foreground">Slots / Radar</div>
            <div className="font-mono font-black text-sm">{positions.length} / {maxSlots} <span className="text-amber-500 font-normal">· {watchlist.length} radar</span></div>
          </div>
        </div>
        <div className="h-2 rounded-full bg-muted overflow-hidden">
          <div className="h-full bg-emerald-500 transition-all" style={{ width: `${utilPct}%` }} />
        </div>
      </div>

      {/* Tabs */}
      <div className="flex items-center gap-2 border-b pb-2">
        <Button variant={tab === "positions" ? "default" : "ghost"} size="sm" onClick={() => setTab("positions")}>
          <ShieldCheck className="size-3.5 mr-1" /> Open Positions ({positions.length})
        </Button>
        <Button variant={tab === "radar" ? "default" : "ghost"} size="sm" onClick={() => setTab("radar")}>
          <Flame className="size-3.5 mr-1" /> Radar ({watchlist.length})
        </Button>
        <Button variant={tab === "trades" ? "default" : "ghost"} size="sm" onClick={() => setTab("trades")}>
          <History className="size-3.5 mr-1" /> Closed Trades ({trades.length})
        </Button>
      </div>

      {/* Open Positions */}
      {tab === "positions" && (
        <div className="rounded-xl border bg-card overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-muted/50 text-muted-foreground uppercase text-[10px]">
              <tr>
                <th className="p-2.5">Symbol</th>
                <th className="p-2.5">Entry Date</th>
                <th className="p-2.5 text-right">Entry</th>
                <th className="p-2.5 text-right">CMP</th>
                <th className="p-2.5 text-right">SL</th>
                <th className="p-2.5 text-center">Shield</th>
                <th className="p-2.5 text-right">Qty / Inv</th>
                <th className="p-2.5 text-right">Running P&amp;L</th>
                <th className="p-2.5 text-right">Held</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {positions.length === 0 ? (
                <tr><td colSpan={9} className="p-6 text-center text-muted-foreground">No open positions yet. Chartink SS3 setups enter automatically on 40% pullback.</td></tr>
              ) : positions.map((p: any) => {
                const pnl = Number(p.unrealized_pnl || 0)
                const pct = Number(p.unrealized_pnl_pct || 0)
                return (
                  <tr key={p.symbol} className="hover:bg-muted/30">
                    <td className="p-2.5 font-mono font-bold">{p.symbol}</td>
                    <td className="p-2.5 font-mono text-muted-foreground">{p.entry_date}</td>
                    <td className="p-2.5 text-right font-mono">₹{Number(p.entry_price).toFixed(2)}</td>
                    <td className="p-2.5 text-right font-mono">₹{Number(p.cmp).toFixed(2)}</td>
                    <td className="p-2.5 text-right font-mono text-rose-500">₹{Number(p.sl_price || 0).toFixed(2)}</td>
                    <td className="p-2.5 text-center">
                      {p.be_active ? (
                        <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-500 text-[10px] font-bold">BE +0.5%</span>
                      ) : (
                        <span className="text-[10px] text-muted-foreground">SL</span>
                      )}
                    </td>
                    <td className="p-2.5 text-right font-mono">{p.qty} · ₹{Math.round(p.invested).toLocaleString("en-IN")}</td>
                    <td className={`p-2.5 text-right font-mono font-bold ${pnl >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
                      {fmtRs(pnl, true)} ({pct >= 0 ? "+" : ""}{pct.toFixed(1)}%)
                    </td>
                    <td className="p-2.5 text-right font-mono">{p.days_held || 0}d</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* Radar */}
      {tab === "radar" && (
        <div className="rounded-xl border bg-card overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-muted/50 text-muted-foreground uppercase text-[10px]">
              <tr>
                <th className="p-2.5">Symbol</th>
                <th className="p-2.5">Signal Date</th>
                <th className="p-2.5 text-right">BO Close</th>
                <th className="p-2.5 text-right">CMP</th>
                <th className="p-2.5 text-right">Pullback Target</th>
                <th className="p-2.5 text-right">Signal Low (Floor)</th>
                <th className="p-2.5 text-right">Wait</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {watchlist.length === 0 ? (
                <tr><td colSpan={7} className="p-6 text-center text-muted-foreground">No setups currently on Radar.</td></tr>
              ) : watchlist.map((w: any) => (
                <tr key={w.symbol} className="hover:bg-muted/30">
                  <td className="p-2.5 font-mono font-bold">{w.symbol}</td>
                  <td className="p-2.5 font-mono text-muted-foreground">{w.alert_date}</td>
                  <td className="p-2.5 text-right font-mono">₹{Number(w.alert_price).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono">₹{Number(w.current_price).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono font-bold text-emerald-500">₹{Number(w.target_pb_price).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono text-rose-500">₹{Number(w.blast_low).toFixed(2)}</td>
                  <td className="p-2.5 text-right font-mono">{w.days_on_radar || 0}/{maxWait}d</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Closed Trades */}
      {tab === "trades" && (
        <div className="rounded-xl border bg-card overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-muted/50 text-muted-foreground uppercase text-[10px]">
              <tr>
                <th className="p-2.5">Symbol</th>
                <th className="p-2.5">Entry Date</th>
                <th className="p-2.5">Exit Date</th>
                <th className="p-2.5 text-right">Entry</th>
                <th className="p-2.5 text-right">Exit</th>
                <th className="p-2.5 text-right">Realized P&amp;L</th>
                <th className="p-2.5 text-right">Held</th>
                <th className="p-2.5">Reason</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {trades.length === 0 ? (
                <tr><td colSpan={8} className="p-6 text-center text-muted-foreground">No closed trades yet.</td></tr>
              ) : [...trades].reverse().map((t: any, idx: number) => {
                const pnl = Number(t.pnl || 0)
                const pct = Number(t.pnl_pct || 0)
                return (
                  <tr key={`${t.symbol}-${t.exit_date}-${idx}`} className="hover:bg-muted/30">
                    <td className="p-2.5 font-mono font-bold">{t.symbol}</td>
                    <td className="p-2.5 font-mono text-muted-foreground">{t.entry_date}</td>
                    <td className="p-2.5 font-mono text-muted-foreground">{t.exit_date}</td>
                    <td className="p-2.5 text-right font-mono">₹{Number(t.entry_price).toFixed(2)}</td>
                    <td className="p-2.5 text-right font-mono">₹{Number(t.exit_price).toFixed(2)}</td>
                    <td className={`p-2.5 text-right font-mono font-bold ${pnl >= 0 ? "text-emerald-500" : "text-rose-500"}`}>
                      {fmtRs(pnl, true)} ({pct >= 0 ? "+" : ""}{pct.toFixed(1)}%)
                    </td>
                    <td className="p-2.5 text-right font-mono">{t.days_held || 0}d</td>
                    <td className="p-2.5 text-muted-foreground">{t.reason}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
