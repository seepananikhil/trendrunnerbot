import { useState } from "react"
import { toast } from "sonner"
import { Terminal, Zap } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { usePoll } from "@/lib/api"

export function PlaygroundPage() {
  const [sym, setSym] = useState<"NIFTY" | "SENSEX">("NIFTY")
  const [optType, setOptType] = useState<"CE" | "PE">("CE")
  const [holdSec, setHoldSec] = useState<number>(2)
  const [busy, setBusy] = useState<boolean>(false)
  const [result, setResult] = useState<any>(null)
  const [error, setError] = useState<string>("")

  const debugInfo = usePoll<any>("/api/debug-logs?lines=25&filter=midpoint", 3000)

  const runAction = async (action: "check" | "roundtrip" | "engine_e2e") => {
    setBusy(true)
    setError("")
    try {
      const res = await fetch("/api/test-roundtrip", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, symbol: sym, opt_type: optType, hold_sec: holdSec }),
      })
      const json = await res.json()
      if (!res.ok || !json.ok) {
        setError(json.error || `HTTP ${res.status}`)
      } else {
        setResult(json)
        if (action === "roundtrip" || action === "engine_e2e") {
          toast.success(`${action === "engine_e2e" ? "Engine E2E" : "Roundtrip"} ${json.opt_sym}: ₹${Number(json.pnl_rs || 0).toFixed(2)}`)
        }
        void debugInfo.reload()
      }
    } catch (err: any) {
      setError(String(err?.message || err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="max-w-5xl mx-auto p-4 sm:p-6 space-y-5">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-black tracking-tight flex items-center gap-2">
            <Zap className="w-5 h-5 text-amber-400" /> Engine Test Playground
          </h1>
          <p className="text-xs text-muted-foreground mt-0.5">
            Independently resolve real Kotak ATM options &amp; LTPs or execute a 1-lot live BUY → SELL roundtrip.
          </p>
        </div>
        <span className="text-[11px] font-mono px-2.5 py-1 rounded-full border border-border bg-muted/40">
          Real Kotak · 1 Lot
        </span>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-sm font-bold">Real-Market Roundtrip</CardTitle>
            <CardDescription className="text-xs">
              Resolves live spot, real option contract, places 1-lot BUY, waits Hold seconds, then squares off with SELL.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="grid grid-cols-3 gap-2 text-xs">
              <label className="space-y-1">
                <span className="text-[10px] uppercase font-bold text-muted-foreground">Index</span>
                <select
                  value={sym}
                  onChange={(e) => setSym(e.target.value as "NIFTY" | "SENSEX")}
                  className="w-full h-8 rounded-md border border-border bg-background px-2 font-semibold"
                  disabled={busy}
                >
                  <option value="NIFTY">NIFTY</option>
                  <option value="SENSEX">SENSEX</option>
                </select>
              </label>
              <label className="space-y-1">
                <span className="text-[10px] uppercase font-bold text-muted-foreground">Option</span>
                <select
                  value={optType}
                  onChange={(e) => setOptType(e.target.value as "CE" | "PE")}
                  className="w-full h-8 rounded-md border border-border bg-background px-2 font-semibold"
                  disabled={busy}
                >
                  <option value="CE">ATM CE</option>
                  <option value="PE">ATM PE</option>
                </select>
              </label>
              <label className="space-y-1">
                <span className="text-[10px] uppercase font-bold text-muted-foreground">Hold</span>
                <select
                  value={holdSec}
                  onChange={(e) => setHoldSec(Number(e.target.value))}
                  className="w-full h-8 rounded-md border border-border bg-background px-2 font-semibold"
                  disabled={busy}
                >
                  <option value={1}>1s</option>
                  <option value={2}>2s</option>
                  <option value={3}>3s</option>
                  <option value={5}>5s</option>
                </select>
              </label>
            </div>

            <div className="grid grid-cols-3 gap-2 pt-1">
              <Button
                variant="outline"
                size="sm"
                className="font-semibold cursor-pointer"
                disabled={busy}
                onClick={() => void runAction("check")}
              >
                {busy ? "Running..." : "Check Quote & WS"}
              </Button>
              <Button
                variant="secondary"
                size="sm"
                className="font-semibold cursor-pointer"
                disabled={busy}
                onClick={() => void runAction("engine_e2e")}
              >
                {busy ? "Running..." : "Dummy Engine E2E"}
              </Button>
              <Button
                variant="destructive"
                size="sm"
                className="font-semibold cursor-pointer"
                disabled={busy}
                onClick={() => void runAction("roundtrip")}
              >
                {busy ? "Executing..." : "Live BUY → SELL"}
              </Button>
            </div>

            {error && (
              <div className="text-xs font-mono text-rose-400 bg-rose-500/10 border border-rose-500/30 rounded-md px-3 py-2">
                {error}
              </div>
            )}

            {result && !error && (
              <div className="text-xs font-mono bg-zinc-950 text-zinc-200 border border-zinc-800 rounded-md p-3 space-y-1">
                {result.action === "check" ? (
                  <>
                    <div>Spot {result.symbol}: <span className="text-emerald-400 font-bold">{result.spot}</span> (ATM {result.strike})</div>
                    <div>CE: {result.ce ? `${result.ce.symbol} @ ₹${result.ce.ltp}` : "Quote unavailable"}</div>
                    <div>PE: {result.pe ? `${result.pe.symbol} @ ₹${result.pe.ltp}` : "Quote unavailable"}</div>
                    <div className="text-zinc-400">WS: market={String(result.ws?.market_ws)} · order={String(result.ws?.order_ws)}</div>
                  </>
                ) : (
                  <>
                    <div className="font-bold text-amber-300">{result.opt_sym} × {result.qty}</div>
                    {result.signal && <div className="text-sky-300">Signal: {result.signal}</div>}
                    <div>BUY #{result.buy_oid} @ ₹{result.buy_px} ({result.buy_ms}ms)</div>
                    <div>SELL #{result.sell_oid} @ ₹{result.sell_px} ({result.sell_ms}ms)</div>
                    <div className={Number(result.pnl_rs) >= 0 ? "text-emerald-400 font-bold" : "text-rose-400 font-bold"}>
                      Real P&L: ₹{Number(result.pnl_rs) >= 0 ? "+" : ""}{result.pnl_rs}
                    </div>
                  </>
                )}
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-sm font-bold flex items-center gap-1.5">
              <Terminal className="w-4 h-4 text-emerald-400" /> Live Engine Snapshot
            </CardTitle>
            <CardDescription className="text-xs">
              Real-time Kotak WebSocket, Midpoint status &amp; recent `live_orders` rows.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-2.5 font-mono text-[11px]">
            <div className="rounded-md border border-border/60 bg-muted/20 p-2.5 space-y-1">
              <div>Token: {debugInfo.data?.token?.valid ? `VALID (${debugInfo.data?.token?.ucc})` : "OFFLINE"}</div>
              <div>WS: market={String(debugInfo.data?.ws?.market_ws ?? false)} · order={String(debugInfo.data?.ws?.order_ws ?? false)}</div>
              <div>Midpoint NIFTY: {debugInfo.data?.telemetry?.midpoint?.status || "—"} · Bar {debugInfo.data?.telemetry?.midpoint?.bar_time || "--:--"} · Spot {debugInfo.data?.telemetry?.midpoint?.spot ?? "—"}</div>
            </div>
            <div className="rounded-md border border-zinc-800 bg-zinc-950 text-zinc-300 p-2.5 max-h-48 overflow-y-auto space-y-1">
              {(debugInfo.data?.orders_csv_tail || []).length > 0 ? (
                debugInfo.data.orders_csv_tail.map((ln: string, i: number) => <div key={i} className="truncate">{ln}</div>)
              ) : (
                <div className="text-zinc-500">No live orders logged today yet.</div>
              )}
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
