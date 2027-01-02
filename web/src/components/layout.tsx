import { useEffect, useState, type ReactNode } from "react"
import { NavLink, useLocation } from "react-router-dom"
import { useTheme } from "next-themes"
import { Activity, ArrowUpCircle, ChevronDown, Power, RefreshCw, Terminal, FileText, FlaskConical, Moon, Settings, Sun, TrendingUp, X, Zap } from "lucide-react"
import { useStatus } from "@/lib/status"
import { cn } from "@/lib/utils"

interface HealthCheck {
  name: string
  status: "ok" | "warn" | "err" | string
  detail: string
}

interface HealthPayload {
  ok: boolean
  summary: { ok: number; warn: number; err: number; total: number }
  ts: string
  checks: HealthCheck[]
}

interface UpdateInfo {
  ok: boolean
  available: boolean
  local_sha: string
  remote_sha: string
  behind_count: number
  commits: string[]
}

export function Layout({ children }: { children: ReactNode }) {
  const { status } = useStatus()
  const { resolvedTheme, setTheme } = useTheme()
  const { pathname } = useLocation()
  const isDark = resolvedTheme === "dark"
  const isScalp = pathname === "/scalp"
  const isLive = pathname === "/live" || pathname === "/"
  const isMoreActive = pathname === "/swing" || pathname === "/orderflow" || pathname === "/playground"
  const [moreOpen, setMoreOpen] = useState(false)
  const kotakInfo = (status as { kotak?: { connected?: boolean } } | null)?.kotak
  const kotakOk = Boolean(kotakInfo?.connected)
  const appTitle = "AlgoNeo"
  const [updateInfo, setUpdateInfo] = useState<UpdateInfo | null>(null)
  const [updateModalOpen, setUpdateModalOpen] = useState(false)
  const [dismissedSha, setDismissedSha] = useState<string>("")
  const [updating, setUpdating] = useState(false)
  const [updateMsg, setUpdateMsg] = useState<string>("")
  const [health, setHealth] = useState<HealthPayload | null>(null)
  const [healthOpen, setHealthOpen] = useState(false)
  const [healthLoading, setHealthLoading] = useState(false)
  const [killOpen, setKillOpen] = useState(false)
  const [killConfirm, setKillConfirm] = useState("")
  const [killing, setKilling] = useState(false)
  const [killMsg, setKillMsg] = useState("")
  const isEmergencyKilled = Boolean(health?.checks?.some((c) => c.detail.includes("EMERGENCY KILLED")))

  const resumeTrading = async () => {
    setKilling(true)
    setKillMsg("")
    try {
      const token = typeof window !== "undefined" ? localStorage.getItem("algo_auth") : null
      const headers: Record<string, string> = {}
      if (token) headers["Authorization"] = `Bearer ${token}`
      const res = await fetch("/api/kill-switch/off", { method: "POST", headers })
      const d = await res.json()
      setKillMsg(d?.message || (res.ok ? "Trading RESUMED." : "Resume failed."))
      void refreshHealth()
    } catch (e) {
      setKillMsg(`Error: ${String(e)}`)
    } finally {
      setKilling(false)
    }
  }

  const triggerEmergencyKill = async () => {
    if (killConfirm.trim().toUpperCase() !== "KILL") return
    setKilling(true)
    setKillMsg("")
    try {
      const token = typeof window !== "undefined" ? localStorage.getItem("algo_auth") : null
      const headers: Record<string, string> = { "Content-Type": "application/json" }
      if (token) headers["Authorization"] = `Bearer ${token}`
      const res = await fetch("/api/emergency-kill", {
        method: "POST",
        headers,
        body: JSON.stringify({ confirm: "KILL" }),
      })
      const d = await res.json()
      setKillMsg(d?.message || d?.error || (res.ok ? "Emergency Kill executed." : "Kill failed."))
      setKillConfirm("")
      void refreshHealth()
    } catch (e) {
      setKillMsg(`Error: ${String(e)}`)
    } finally {
      setKilling(false)
    }
  }

  const refreshHealth = async () => {
    setHealthLoading(true)
    try {
      const token = typeof window !== "undefined" ? localStorage.getItem("algo_auth") : null
      const headers: Record<string, string> = {}
      if (token) headers["Authorization"] = `Bearer ${token}`
      const res = await fetch("/api/health", { cache: "no-store", headers })
      if (res.ok) {
        const d: HealthPayload = await res.json()
        setHealth(d)
      }
    } catch {
      // ignore transient network errors
    } finally {
      setHealthLoading(false)
    }
  }

  useEffect(() => {
    void refreshHealth()
    const id = setInterval(() => void refreshHealth(), 30_000)
    return () => clearInterval(id)
  }, [])

  useEffect(() => {
    document.title = appTitle
  }, [appTitle])

  useEffect(() => {
    let stopped = false
    const check = async () => {
      try {
        const res = await fetch("/api/update/status", { cache: "no-store" })
        if (!res.ok || stopped) return
        const d: UpdateInfo = await res.json()
        if (!stopped && d?.ok) setUpdateInfo(d)
      } catch {
        // ignore transient network errors
      }
    }
    void check()
    const id = setInterval(() => void check(), 5 * 60 * 1000)
    return () => {
      stopped = true
      clearInterval(id)
    }
  }, [])

  const applyUpdate = async () => {
    setUpdating(true)
    setUpdateMsg("Pulling latest code from origin/main...")
    try {
      const res = await fetch("/api/update/apply", { method: "POST" })
      const d = await res.json()
      if (!res.ok || !d?.ok) {
        setUpdateMsg(`Update failed: ${d?.error || "Unknown error"}`)
        setUpdating(false)
        return
      }
      setUpdateMsg(`Updated to ${d.sha}. Restarting server... reloading in 6s`)
      setTimeout(() => {
        window.location.reload()
      }, 6500)
    } catch (e) {
      setUpdateMsg(`Update failed: ${String(e)}`)
      setUpdating(false)
    }
  }

  const linkCls = ({ isActive }: { isActive: boolean }) =>
    cn(
      "px-1.5 md:px-3 py-1.5 rounded-full text-xs font-semibold flex items-center gap-1.5 whitespace-nowrap shrink-0 transition-all",
      isActive
        ? "bg-emerald-500/15 text-emerald-500 border border-emerald-500/30 shadow-2xs"
        : "text-muted-foreground hover:text-foreground hover:bg-muted/60 border border-transparent"
    )

  return (
    <div className={cn("flex flex-col bg-background text-foreground", isLive ? "h-screen overflow-hidden" : "min-h-screen")}>
      <header
        className={cn(
          "sticky top-0 z-40 h-12 border-b border-border/60 bg-card/85 backdrop-blur-md px-3 sm:px-4 items-center justify-between gap-3",
          isScalp ? "hidden md:flex" : "flex"
        )}
      >
        <div className="flex min-w-0 items-center gap-2 sm:gap-4">
          <NavLink to="/live" className="hidden md:flex items-center gap-2 font-black tracking-tight text-sm whitespace-nowrap shrink-0">
            <span className="size-7 rounded-xl bg-gradient-to-br from-emerald-500/25 to-cyan-500/20 border border-emerald-500/30 text-emerald-400 flex items-center justify-center shadow-xs">
              <Zap className="size-4" />
            </span>
            <span className="hidden sm:inline">{appTitle}</span>
          </NavLink>
          <nav className="relative flex items-center gap-0.5 bg-muted/40 p-0.5 rounded-full border border-border/50">
            <NavLink to="/live" className={linkCls}>
              <Activity className="size-3.5" />
              <span>Live</span>
            </NavLink>
            <NavLink to="/scalp" className={linkCls}>
              <Zap className="size-3.5" />
              <span>Scalp</span>
            </NavLink>
            <NavLink to="/performance" className={linkCls}>
              <FileText className="size-3.5" />
              <span>Performance</span>
            </NavLink>
            <NavLink to="/logs" className={linkCls}>
              <Terminal className="size-3.5" />
              <span>Logs</span>
            </NavLink>
            <NavLink to="/settings" className={linkCls}>
              <Settings className="size-3.5" />
              <span>Settings</span>
            </NavLink>
            <div className="relative">
              <button
                type="button"
                onClick={() => setMoreOpen((v) => !v)}
                className={cn(
                  "px-2 md:px-2.5 py-1.5 rounded-full text-xs font-semibold flex items-center gap-1 whitespace-nowrap shrink-0 transition-all cursor-pointer",
                  isMoreActive
                    ? "bg-emerald-500/15 text-emerald-500 border border-emerald-500/30 shadow-2xs"
                    : "text-muted-foreground hover:text-foreground hover:bg-muted/60 border border-transparent"
                )}
              >
                <span>More</span>
                <ChevronDown className={cn("size-3 transition-transform", moreOpen && "rotate-180")} />
              </button>
              {moreOpen && (
                <>
                  <div className="fixed inset-0 z-40" onClick={() => setMoreOpen(false)} />
                  <div className="absolute left-0 top-full mt-1.5 z-50 w-36 rounded-xl border border-border bg-card shadow-xl p-1 space-y-0.5">
                    <NavLink
                      to="/swing"
                      onClick={() => setMoreOpen(false)}
                      className={({ isActive }) =>
                        cn(
                          "flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-xs font-semibold transition-colors",
                          isActive ? "bg-emerald-500/15 text-emerald-500" : "hover:bg-muted text-foreground"
                        )
                      }
                    >
                      <TrendingUp className="size-3.5" />
                      <span>Swing</span>
                    </NavLink>
                    <NavLink
                      to="/orderflow"
                      onClick={() => setMoreOpen(false)}
                      className={({ isActive }) =>
                        cn(
                          "flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-xs font-semibold transition-colors",
                          isActive ? "bg-emerald-500/15 text-emerald-500" : "hover:bg-muted text-foreground"
                        )
                      }
                    >
                      <Activity className="size-3.5" />
                      <span>Order Flow</span>
                    </NavLink>
                    <NavLink
                      to="/playground"
                      onClick={() => setMoreOpen(false)}
                      className={({ isActive }) =>
                        cn(
                          "flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-xs font-semibold transition-colors",
                          isActive ? "bg-emerald-500/15 text-emerald-500" : "hover:bg-muted text-foreground"
                        )
                      }
                    >
                      <FlaskConical className="size-3.5" />
                      <span>Test</span>
                    </NavLink>
                  </div>
                </>
              )}
            </div>
          </nav>
        </div>

        <div className="flex items-center gap-2">
          {updateInfo?.available && updateInfo.remote_sha !== dismissedSha && (
            <button
              type="button"
              onClick={() => { setUpdateMsg(""); setUpdateModalOpen(true) }}
              className="flex items-center gap-1.5 text-[10px] font-mono font-bold px-2.5 py-0.5 rounded-full border bg-sky-500/15 text-sky-400 border-sky-500/40 hover:bg-sky-500/25 transition-colors cursor-pointer animate-pulse"
              title="New update available on origin/main"
            >
              <ArrowUpCircle className="size-3" />
              <span>Update ({updateInfo.behind_count})</span>
            </button>
          )}
          <button
            type="button"
            onClick={() => { setHealthOpen(true); void refreshHealth() }}
            className={cn(
              "flex items-center gap-1.5 text-[10px] font-mono font-bold px-2.5 py-0.5 rounded-full border whitespace-nowrap shrink-0 cursor-pointer transition-colors",
              health?.summary?.err
                ? "bg-rose-500/15 text-rose-400 border-rose-500/40 hover:bg-rose-500/25"
                : health?.summary?.warn
                ? "bg-amber-500/10 text-amber-400 border-amber-500/35 hover:bg-amber-500/20"
                : kotakOk
                ? "bg-emerald-500/10 text-emerald-500 border-emerald-500/30 hover:bg-emerald-500/20"
                : "bg-amber-500/10 text-amber-500 border-amber-500/30 hover:bg-amber-500/20"
            )}
            title="Click to view live Broker, Feed, Orders & Daily Sync Health"
          >
            <span
              className={cn(
                "size-1.5 rounded-full",
                health?.summary?.err ? "bg-rose-500" : health?.summary?.warn ? "bg-amber-500" : "bg-emerald-500"
              )}
            />
            <span>
              {health?.summary
                ? `Health ${health.summary.ok}/${health.summary.total}`
                : kotakOk
                ? "KOTAK LIVE"
                : "KOTAK OFFLINE"}
            </span>
          </button>
          <button
            type="button"
            onClick={() => { setKillMsg(""); setKillConfirm(""); setKillOpen(true); void refreshHealth() }}
            className={cn(
              "flex items-center gap-1 text-[10px] font-mono font-bold px-2.5 py-0.5 rounded-full border whitespace-nowrap shrink-0 cursor-pointer transition-colors",
              isEmergencyKilled
                ? "bg-emerald-600/20 text-emerald-400 border-emerald-500/50 hover:bg-emerald-600/30 animate-pulse"
                : "bg-rose-500/15 text-rose-400 border-rose-500/40 hover:bg-rose-500/25"
            )}
            title={isEmergencyKilled ? "Trading is KILLED — click to resume" : "Open Emergency Kill Switch"}
          >
            <Power className="size-3" />
            <span>{isEmergencyKilled ? "RESUME" : "KILL"}</span>
          </button>
          <button
            type="button"
            onClick={() => setTheme(isDark ? "light" : "dark")}
            className="size-8 rounded-full border border-border/60 bg-background flex items-center justify-center text-muted-foreground hover:text-foreground cursor-pointer"
            title="Toggle theme"
          >
            {isDark ? <Sun className="size-4 text-amber-500" /> : <Moon className="size-4 text-indigo-500" />}
          </button>
        </div>
      </header>
      <main className={cn("flex-1 min-h-0 w-full", (isScalp || isLive) ? "p-0" : "p-2")}>{children}</main>
      {healthOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4" onClick={() => setHealthOpen(false)}>
          <div className="w-full max-w-md rounded-xl border border-border bg-card shadow-xl p-4 space-y-3" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 font-bold text-sm">
                <Activity className="size-4 text-emerald-500" />
                <span>System Health &amp; Daily Checklist</span>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => void refreshHealth()}
                  className="text-muted-foreground hover:text-foreground cursor-pointer p-1"
                  title="Refresh health checks"
                >
                  <RefreshCw className={cn("size-3.5", healthLoading && "animate-spin")} />
                </button>
                <button
                  type="button"
                  onClick={() => setHealthOpen(false)}
                  className="text-muted-foreground hover:text-foreground cursor-pointer p-1"
                >
                  <X className="size-4" />
                </button>
              </div>
            </div>
            {health?.ts && (
              <div className="text-[10px] font-mono text-muted-foreground">
                Updated {health.ts} · {health.summary.ok} OK · {health.summary.warn} Warn · {health.summary.err} Error
              </div>
            )}
            <div className="space-y-1.5 max-h-[60vh] overflow-y-auto pr-0.5">
              {(health?.checks ?? []).map((chk, idx) => (
                <div key={idx} className="flex items-start gap-2 rounded-lg border border-border/60 bg-muted/25 px-2.5 py-2 text-xs">
                  <span
                    className={cn(
                      "mt-1 size-2 rounded-full shrink-0",
                      chk.status === "ok" ? "bg-emerald-500" : chk.status === "err" ? "bg-rose-500" : "bg-amber-500"
                    )}
                  />
                  <div className="min-w-0">
                    <div className="font-semibold text-[11px] leading-tight">{chk.name}</div>
                    <div className="text-[10px] font-mono text-muted-foreground break-words">{chk.detail}</div>
                  </div>
                </div>
              ))}
              {!health && (
                <div className="text-xs text-muted-foreground py-4 text-center">Loading health status…</div>
              )}
            </div>
            <div className="flex justify-end pt-1">
              <button
                type="button"
                onClick={() => setHealthOpen(false)}
                className="px-3 h-8 rounded-md border border-border text-xs hover:bg-muted cursor-pointer"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
      {killOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4" onClick={() => setKillOpen(false)}>
          <div className="w-full max-w-sm rounded-xl border border-rose-500/40 bg-card shadow-xl p-4 space-y-3" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between">
              <div className={cn("flex items-center gap-2 font-bold text-sm", isEmergencyKilled ? "text-emerald-400" : "text-rose-400")}>
                <Power className="size-4" />
                <span>{isEmergencyKilled ? "Trading is Frozen (KILLED)" : "Emergency Kill Switch"}</span>
              </div>
              <button
                type="button"
                onClick={() => setKillOpen(false)}
                className="text-muted-foreground hover:text-foreground cursor-pointer p-1"
              >
                <X className="size-4" />
              </button>
            </div>
            {isEmergencyKilled ? (
              <div className="space-y-3">
                <p className="text-xs text-muted-foreground">
                  All new entries are currently frozen. Verify open broker positions are clean, then resume when ready.
                </p>
                <div className="flex items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setKillOpen(false)}
                    className="px-3 h-8 rounded-md border border-border text-xs hover:bg-muted cursor-pointer"
                  >
                    Close
                  </button>
                  <button
                    type="button"
                    disabled={killing}
                    onClick={() => void resumeTrading()}
                    className="px-3 h-8 rounded-md bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-bold cursor-pointer disabled:opacity-50"
                  >
                    {killing ? "Resuming..." : "Resume Trading"}
                  </button>
                </div>
              </div>
            ) : (
              <div className="space-y-3">
                <p className="text-xs text-muted-foreground">
                  This will immediately freeze all new entries, square off open live Kotak positions, send a Telegram alert, and keep this panel open for verification. Type <code className="font-mono font-bold text-foreground">KILL</code> to unlock:
                </p>
                <input
                  type="text"
                  autoFocus
                  value={killConfirm}
                  onChange={(e) => setKillConfirm(e.target.value)}
                  placeholder="Type KILL"
                  className="w-full h-9 rounded-md border border-border bg-background px-3 text-xs font-mono uppercase focus:outline-none focus:ring-1 focus:ring-rose-500"
                />
                <div className="flex items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setKillOpen(false)}
                    className="px-3 h-8 rounded-md border border-border text-xs hover:bg-muted cursor-pointer"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    disabled={killing || killConfirm.trim().toUpperCase() !== "KILL"}
                    onClick={() => void triggerEmergencyKill()}
                    className="px-3 h-8 rounded-md bg-rose-600 hover:bg-rose-500 text-white text-xs font-bold cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    {killing ? "Killing..." : "Emergency Kill"}
                  </button>
                </div>
              </div>
            )}
            {killMsg && (
              <div className="text-[11px] font-mono rounded-md border border-border/60 bg-muted/40 px-2.5 py-1.5">
                {killMsg}
              </div>
            )}
          </div>
        </div>
      )}
      {updateModalOpen && updateInfo?.available && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4">
          <div className="w-full max-w-md rounded-xl border border-border bg-card shadow-xl p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 font-bold text-sm">
                <ArrowUpCircle className="size-4 text-sky-400" />
                <span>New Update Available</span>
              </div>
              <button
                type="button"
                disabled={updating}
                onClick={() => { setDismissedSha(updateInfo.remote_sha); setUpdateModalOpen(false) }}
                className="text-muted-foreground hover:text-foreground cursor-pointer"
              >
                <X className="size-4" />
              </button>
            </div>
            <p className="text-xs text-muted-foreground">
              Server is <span className="font-mono font-bold text-foreground">{updateInfo.behind_count} commit(s)</span> behind{" "}
              <code className="font-mono">origin/main</code>{" "}
              (<span className="font-mono">{updateInfo.local_sha}</span> → <span className="font-mono text-sky-400">{updateInfo.remote_sha}</span>).
            </p>
            {updateInfo.commits.length > 0 && (
              <div className="rounded-lg border border-border/60 bg-muted/30 p-2 font-mono text-[10px] space-y-1 max-h-40 overflow-y-auto">
                {updateInfo.commits.map((c, idx) => (
                  <div key={idx} className="truncate">{c}</div>
                ))}
              </div>
            )}
            {updateMsg && (
              <div className="text-[11px] font-mono text-sky-400 bg-sky-500/10 border border-sky-500/30 rounded-md px-2.5 py-1.5">
                {updateMsg}
              </div>
            )}
            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                disabled={updating}
                onClick={() => { setDismissedSha(updateInfo.remote_sha); setUpdateModalOpen(false) }}
                className="px-3 h-8 rounded-md border border-border text-xs hover:bg-muted cursor-pointer"
              >
                Later
              </button>
              <button
                type="button"
                disabled={updating}
                onClick={() => void applyUpdate()}
                className="flex items-center gap-1.5 px-3 h-8 rounded-md bg-sky-600 hover:bg-sky-500 text-white text-xs font-bold cursor-pointer disabled:opacity-60"
              >
                <RefreshCw className={cn("size-3.5", updating && "animate-spin")} />
                <span>{updating ? "Updating..." : "Update & Restart"}</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
