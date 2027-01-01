import { useEffect, useMemo, useState } from "react"
import { Pause, Play, Search, X } from "lucide-react"
import { getJSON } from "@/lib/api"

type Feed = { version: string; lines?: string[]; count?: number; time_ist?: string }

function parseLine(line: string) {
  const fields = /^\[([^\]]+)\] \[(\w+)\] \[([^\]]+)\] (.*)$/.exec(line)
  if (!fields) return { time: "", level: "", source: "", message: line }
  const [, time, level, source, message] = fields
  return { time, level, source, message }
}

const LEVELS = ["All levels", "INFO", "WARNING", "ERROR", "CRITICAL", "DEBUG", "WARN+"]
const QUICK_FILTERS: { label: string; query: string; level?: string }[] = [
  { label: "All", query: "" },
  { label: "Midpoint", query: "MIDPOINT" },
  { label: "Trend Runner", query: "OR [" },
  { label: "Order Flow", query: "ORDERFLOW" },
  { label: "VWAP+CVD B_1m", query: "VWAP_CVD_B1M" },
  { label: "9:40 Stocks", query: "MORNING_FNO" },
  { label: "NIFTY", query: "NIFTY" },
  { label: "SENSEX", query: "SENSEX" },
  { label: "SCRIP", query: "SCRIP" },
  { label: "Market Data", query: "market_data" },
  { label: "Warn + Error", query: "", level: "WARN+" },
]

export default function LogsPage() {
  const [lines, setLines] = useState<string[]>([])
  const [paused, setPaused] = useState(false)
  const [query, setQuery] = useState("")
  const [level, setLevel] = useState("All levels")
  const [state, setState] = useState("Connecting…")
  const [debouncedQuery, setDebouncedQuery] = useState("")

  useEffect(() => {
    const t = setTimeout(() => setDebouncedQuery(query.trim()), 350)
    return () => clearTimeout(t)
  }, [query])

  useEffect(() => {
    let stopped = false
    let busy = false
    let version = ""
    let timer: ReturnType<typeof setTimeout>
    async function update() {
      if (stopped || document.hidden || busy) return
      clearTimeout(timer)
      busy = true
      try {
        const params = new URLSearchParams({ version, lines: "600" })
        if (debouncedQuery) params.set("filter", debouncedQuery)
        if (level !== "All levels") params.set("level", level)
        const feed = await getJSON<Feed>("/api/execution-log?" + params.toString())
        if (stopped) return
        version = feed.version
        if (feed.lines) setLines([...feed.lines].reverse())
        setState(paused ? "Paused" : "Live · 5s")
      } catch {
        if (!stopped) setState("Connection lost · retrying")
      } finally {
        busy = false
        if (!stopped && !paused && !document.hidden) timer = setTimeout(update, 5000)
      }
    }
    void update()
    const onVisible = () => { if (!document.hidden) void update() }
    document.addEventListener("visibilitychange", onVisible)
    return () => {
      stopped = true
      clearTimeout(timer)
      document.removeEventListener("visibilitychange", onVisible)
    }
  }, [paused, debouncedQuery, level])

  const rows = useMemo(() => lines.map(parseLine), [lines])
  const warnCount = useMemo(() => lines.filter(l => l.includes("[WARNING]")).length, [lines])
  const errCount = useMemo(() => lines.filter(l => l.includes("[ERROR]") || l.includes("[CRITICAL]")).length, [lines])
  const activeQuick = QUICK_FILTERS.findIndex(f =>
    f.query.toLowerCase() === query.trim().toLowerCase() &&
    (f.level ? level === f.level : level === "All levels"))

  const applyQuick = (f: (typeof QUICK_FILTERS)[number]) => {
    setQuery(f.query)
    setLevel(f.level ?? "All levels")
  }

  return <section className="mx-auto max-w-[1480px] p-2 sm:p-4">
    <header className="flex flex-wrap items-center gap-3 mb-4">
      <h1 className="text-xl font-semibold tracking-tight">Live logs</h1>
      <span role="status" className="text-xs text-muted-foreground">{paused ? "Paused" : state}</span>
      <button className="ml-auto flex items-center gap-2 rounded-lg border px-3 h-9 text-xs hover:bg-muted"
        onClick={() => setPaused(!paused)}>
        {paused ? <Play size={14}/> : <Pause size={14}/>}{paused ? "Resume" : "Pause"}
      </button>
    </header>
    <div className="flex flex-wrap gap-2 mb-3">
      {QUICK_FILTERS.map((f, i) => (
        <button key={f.label} type="button" onClick={() => applyQuick(f)}
          className={
            "h-8 rounded-full border px-3 text-xs font-medium " +
            (i === activeQuick ? "bg-emerald-500/15 text-emerald-500 border-emerald-500/30" : "hover:bg-muted")
          }>
          {f.label}
        </button>
      ))}
      <span className="ml-auto self-center text-xs text-muted-foreground font-mono">
        {lines.length} loaded{warnCount ? ` · ${warnCount} WARNING` : ""}{errCount ? ` · ${errCount} ERROR` : ""}
      </span>
    </div>
    <div className="flex gap-2 mb-3 text-sm">
      <label className="flex min-w-0 flex-1 items-center gap-2 border rounded-lg px-3 h-10">
        <Search size={16} className="text-muted-foreground"/>
        <input type="search" aria-label="Search logs" className="w-full min-w-0 bg-transparent outline-none"
          placeholder="Search symbol, engine or message (server-side, e.g. MIDPOINT, NIFTY, SCRIP, 25550)" value={query} onChange={e => setQuery(e.target.value)}/>
        {query ? (
          <button type="button" aria-label="Clear search" className="text-muted-foreground hover:text-foreground" onClick={() => setQuery("")}>
            <X size={14}/>
          </button>
        ) : null}
      </label>
      <select aria-label="Log level" className="border rounded-lg px-2 bg-background" value={level} onChange={e => setLevel(e.target.value)}>
        {LEVELS.map(item => <option key={item}>{item}</option>)}
      </select>
    </div>
    <div className="rounded-xl border bg-card overflow-hidden">
      <div className="flex justify-between bg-muted/50 px-4 py-2 text-xs text-muted-foreground">
        <span>Newest first · IST</span><span>{rows.length} lines</span>
      </div>
      <div className="divide-y font-mono text-xs">
        {rows.map(({time, level: rowLevel, source, message}, index) =>
          <div key={index} className="grid grid-cols-[auto_auto_1fr] md:grid-cols-[9rem_5rem_12rem_1fr] gap-x-3 gap-y-1 px-4 py-3 hover:bg-muted/30">
            <time className="text-muted-foreground">{time}</time>
            <span className={rowLevel === "ERROR" || rowLevel === "CRITICAL" ? "text-rose-500" : rowLevel === "WARNING" ? "text-amber-500" : "text-emerald-500"}>{rowLevel}</span>
            <span className="break-all text-muted-foreground">{source}</span>
            <span className="col-span-full md:col-auto whitespace-pre-wrap break-words min-w-0">{message}</span>
          </div>)}
      </div>
      {!rows.length && <p className="p-10 text-center text-sm text-muted-foreground">
        {lines.length ? "No matching log entries" : state === "Connecting…" ? state : "No log entries yet"}
      </p>}
    </div>
  </section>
}
