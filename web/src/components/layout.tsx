import { useEffect, type ReactNode } from "react"
import { NavLink, useLocation } from "react-router-dom"
import { useTheme } from "next-themes"
import { Activity, Terminal, FileText, FlaskConical, Moon, Settings, Sun, TrendingUp, Zap } from "lucide-react"
import { useStatus } from "@/lib/status"
import { cn } from "@/lib/utils"

export function Layout({ children }: { children: ReactNode }) {
  const { status } = useStatus()
  const { resolvedTheme, setTheme } = useTheme()
  const { pathname } = useLocation()
  const isDark = resolvedTheme === "dark"
  const isScalp = pathname === "/scalp"
  const isLive = pathname === "/live" || pathname === "/"
  const kotakInfo = (status as { kotak?: { connected?: boolean } } | null)?.kotak
  const kotakOk = Boolean(kotakInfo?.connected)
  const appTitle = "AlgoNeo"

  useEffect(() => {
    document.title = appTitle
  }, [appTitle])

  const linkCls = ({ isActive }: { isActive: boolean }) =>
    cn(
      "px-1.5 md:px-3 py-1.5 rounded-full text-xs font-semibold flex items-center gap-1.5 transition-all",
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
          <nav className="flex items-center gap-1 overflow-x-auto bg-muted/40 p-0.5 rounded-full border border-border/50">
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
            <NavLink to="/swing" className={linkCls}>
              <TrendingUp className="size-3.5" />
              <span>Swing</span>
            </NavLink>
            <NavLink to="/orderflow" className={linkCls}>
              <Activity className="size-3.5" />
              <span>Order Flow</span>
            </NavLink>
            <NavLink to="/logs" className={linkCls}>
              <Terminal className="size-3.5" />
              <span>Logs</span>
            </NavLink>
            <NavLink to="/settings" className={linkCls}>
              <Settings className="size-3.5" />
              <span>Settings</span>
            </NavLink>
            <NavLink to="/playground" className={linkCls}>
              <FlaskConical className="size-3.5" />
              <span>Test</span>
            </NavLink>
          </nav>
        </div>

        <div className="flex items-center gap-2">
          <span
            className={cn(
              "hidden md:block text-[10px] font-mono font-bold px-2.5 py-0.5 rounded-full border",
              kotakOk
                ? "bg-emerald-500/10 text-emerald-500 border-emerald-500/30"
                : "bg-amber-500/10 text-amber-500 border-amber-500/30"
            )}
          >
            {kotakOk ? "KOTAK LIVE" : "KOTAK OFFLINE"}
          </span>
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
    </div>
  )
}
