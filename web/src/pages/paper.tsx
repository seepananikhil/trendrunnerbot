import { ClosedTradeCard } from "@/components/closed-trade-card"
import { useEffect, useState } from "react"
import { Maximize2, Minimize2, CalendarDays, ChevronLeft, ChevronRight, RefreshCw, X } from "lucide-react"
import { useStatus } from "@/lib/status"
import { getJSON } from "@/lib/api"
import { compactPnl, summarize, type Daily } from "./strategy-report"

type Trade = {
  mode: string; strategy_id: string; symbol: string; side: string; option: string
  entry_time: string; exit_time: string; qty: number; entry_price: number
  exit_price: number; pnl_rupees: number; pnl_points: number; exit_reason: string
}
const names: Record<string,string> = {
  trend_runner: "Trend Runner", midpoint: "50% Midpoint", sensex_swing5: "SENSEX 5-Bar Swing"
}
const money = (v:number) => v.toLocaleString("en-IN", {style:"currency",currency:"INR",signDisplay:"exceptZero"})
const tone = (v:number) => v > 0 ? "text-emerald-500" : v < 0 ? "text-rose-500" : ""
const control = "h-9 rounded-lg border bg-background px-2 text-xs font-medium hover:bg-muted disabled:opacity-40"
const pad = (v:number) => String(v).padStart(2,"0")
const monthKey = (d:Date) => d.getFullYear()+"-"+pad(d.getMonth()+1)

export function PaperPage() {
  const [days,setDays] = useState<Daily[]>([])
  const [status,setStatus] = useState("Loading closed trades…")
  const { status: engine } = useStatus()
  const mtm = engine?.kotak_mtm
  const tradingDay = engine?.today ?? new Date().toLocaleDateString("sv-SE", {timeZone:"Asia/Kolkata"})
  const [strategy,setStrategy] = useState("ALL")
  const [symbol,setSymbol] = useState("ALL")
  const [month,setMonth] = useState(() => tradingDay.slice(0,7))
  const [monthly,setMonthly] = useState(false)
  const [mode,setMode] = useState("COMBINED")
  const [picked,setDate] = useState<string | undefined>()
  const [expanded,setExpanded] = useState(false)
  const [trades,setTrades] = useState<Trade[]>([])
  const [detailStatus,setDetailStatus] = useState("")
  const [refresh,setRefresh] = useState(0)

  useEffect(() => {
    let active = true
    async function load() {
      try {
        const data = await getJSON<{by_strategy_mode:{daily:Daily[]}}>("/api/performance",8000)
        if (!active) return
        if (!Array.isArray(data.by_strategy_mode?.daily)) throw Error()
        setDays(data.by_strategy_mode.daily)
        setStatus("")
      } catch {
        if (active) setStatus("Ledger unavailable. Check your connection and refresh. Previous results may be stale.")
      }
    }
    void load()
    const timer = setInterval(() => {
      if (!document.hidden) void load()
    },10000)
    return () => {active = false; clearInterval(timer)}
  },[refresh])

  const filtered = days.filter(d => (strategy === "ALL" || d.strategy_id === strategy) &&
    (symbol === "ALL" || d.symbol === symbol))
  const current = filtered.filter(d => d.date.startsWith(month))
  const report = monthly ? current : filtered
  const calendar = current.filter(d => mode === "COMBINED" || mode === d.mode)
  const date = picked ?? calendar.at(-1)?.date ?? ""
  const selected = summarize(calendar.filter(d => d.date === date))
  useEffect(() => {
    if (!date) return
    let active = true
    setDetailStatus("Loading…")
    setTrades([])
    const query = new URLSearchParams({date,mode,strategy,symbol})
    getJSON<{trades:Trade[]}>("/api/performance/trades?"+query,8000).then(data => {
      if (!active) return
      setTrades(data.trades)
      setDetailStatus(data.trades.length ? "" : "No trades")
    }).catch(() => {if (active) setDetailStatus("Could not load trades. Try refreshing.")})
    return () => {active = false}
  },[date,mode,strategy,symbol,refresh,selected.trades,selected.net])

  const [year,m] = month.split("-").map(Number)
  const label = new Date(year,m-1,1).toLocaleDateString("en-IN",{month:"long",year:"numeric"})
  const offset = (new Date(year,m-1,1).getDay()+6)%7
  const count = new Date(year,m,0).getDate()
  const [hover,setHover] = useState("")
  const today = tradingDay.slice(0,7)
  const first = days[0]?.date.slice(0,7) || today
  const jump = (key:string) => {setMonth(key); setDate(undefined); setHover("")}
  const shift = (step:number) => jump(monthKey(new Date(year,m-1+step,1)))
  const selectDay = (key:string) => {
    setDate(key)
    if (!key) {setExpanded(false); return}
    setMonth(key.slice(0,7))
    if(window.innerWidth<640) requestAnimationFrame(()=>document.getElementById("day-trades-panel")?.scrollIntoView({block:"nearest",behavior:"smooth"}))
  }
  const dates = [...new Set(filtered.filter(d=>mode==="COMBINED" || d.mode===mode).map(d=>d.date))].sort()
  const prev = dates.findLast(d=>d<date)
  const next = dates.find(d=>d>date)
  const nav = "grid size-8 place-items-center rounded-md border bg-background disabled:opacity-40"
  const modeName = mode[0]+mode.slice(1).toLowerCase()
  const total = summarize(calendar)
  const paperStats = summarize(report.filter(d=>d.mode==="PAPER"))
  const liveStats = summarize(report.filter(d=>d.mode==="LIVE"))
  const stats = (key:string) => summarize(calendar.filter(d=>d.date===key))
  const inspect = hover || date
  const info = stats(inspect)
  const weeks = Array.from({length:6},(_,w)=>Array.from({length:5},(_,j)=>{
    const day = w*7+j+1-offset
    return day>0 && day<=count ? month+"-"+pad(day) : ""
  })).filter(week=>week.some(Boolean))
  const peak = Math.max(1000,...calendar.map(d=>Math.abs(stats(d.date).net)))
  function heat(net:number,trades:number) {
    if(!trades) return "bg-muted/30 border-border/40"
    const intensity = Math.abs(net)/peak
    if(net>0) return intensity>=0.66?"bg-emerald-500":intensity>=0.33?"bg-emerald-500/65":"bg-emerald-500/35"
    if(net<0) return intensity>=0.66?"bg-rose-500":intensity>=0.33?"bg-rose-500/65":"bg-rose-500/35"
    return "bg-amber-500/40"
  }
  return <div className="mx-auto max-w-[1480px] space-y-3 p-2 sm:p-4 tabular-nums">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div><h1 className="text-xl font-semibold tracking-tight">Strategy performance</h1>
        <p className="text-xs text-muted-foreground">Closed trades · {monthly ? label : days.length ? "Since "+days[0].date : "All history"}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <button className={control} onClick={() => {
          setStrategy("ALL")
          setSymbol("ALL")
          setMode("COMBINED")
          selectDay(tradingDay)
        }}>Today's trades ({summarize(days.filter(d => d.date === tradingDay)).trades})</button>
        <select className={control} aria-label="Strategy" value={strategy} onChange={e => {setStrategy(e.target.value); setDate(undefined)}}>
          <option value="ALL">All strategies</option>
          {[...new Set(days.map(d=>d.strategy_id))].map(id=>id && <option key={id} value={id}>{names[id] || id}</option>)}
        </select>
        <select className={control} aria-label="Symbol" value={symbol} onChange={e=>{setSymbol(e.target.value); setDate(undefined)}}>
          <option value="ALL">All symbols</option>
          {[...new Set(days.map(d=>d.symbol))].map(id=>id && <option key={id}>{id}</option>)}
        </select>
        <select className={control} aria-label="Report period" value={monthly ? month : "ALL"} onChange={e=>{
          setMonthly(e.target.value !== "ALL")
          if(e.target.value !== "ALL"){setMonth(e.target.value); setDate(undefined)}
        }}>
          <option value="ALL">All history</option>
          {[...new Set([month,...days.map(d=>d.date.slice(0,7))])].sort().reverse().map(key=><option key={key}>{key}</option>)}
        </select>
        {(strategy!=="ALL" || symbol!=="ALL" || monthly || mode!=="COMBINED") &&
          <button className={control} onClick={()=>{setStrategy("ALL");setSymbol("ALL");setMonthly(false);setMode("COMBINED");jump(today)}}>Reset</button>}
        <button className={control} aria-label="Refresh" onClick={()=>setRefresh(r=>r+1)}><RefreshCw size={15}/></button>
      </div>
    </header>

    {/* STATS CARDS */}
    <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
      <div className="rounded-xl border border-border/60 bg-muted/20 px-3 py-2 min-w-0">
        <div className="text-[10px] font-bold uppercase tracking-wider text-sky-400">Paper Net P&L</div>
        <div className={"my-1 text-lg font-semibold sm:text-2xl "+tone(paperStats.net)}>{paperStats.trades ? money(paperStats.net) : "—"}</div>
        <div className="text-xs text-muted-foreground">{paperStats.trades} trades · {paperStats.winRate}% win</div>
      </div>
      <div className="rounded-xl border border-border/60 bg-muted/20 px-3 py-2 min-w-0">
        <div className="text-[10px] font-bold uppercase tracking-wider text-emerald-500">Live Net P&L</div>
        <div className={"my-1 text-lg font-semibold sm:text-2xl "+tone(liveStats.net)}>{liveStats.trades ? money(liveStats.net) : "—"}</div>
        <div className="text-xs text-muted-foreground">{liveStats.trades} trades · {liveStats.winRate}% win</div>
      </div>
      <div className="rounded-xl border border-border/60 bg-muted/20 px-3 py-2 min-w-0">
        <div className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">Broker MTM Today</div>
        <div className={"my-1 text-lg font-semibold sm:text-2xl "+tone(mtm ?? 0)}>{mtm == null ? "—" : money(mtm)}</div>
        <div className="text-xs text-muted-foreground">Kotak live account</div>
      </div>
      <div className="rounded-xl border border-border/60 bg-muted/20 px-3 py-2 min-w-0">
        <div className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">Ledger Trades</div>
        <div className="my-1 text-lg font-semibold text-foreground">{paperStats.trades + liveStats.trades}</div>
        <div className="text-xs text-muted-foreground">Closed-trade ledger</div>
      </div>
    </div>

    {status && <p role="status" className="text-sm">{status}</p>}
    <section className="overflow-hidden rounded-xl border bg-card">
      <div className="grid grid-cols-2 divide-x">
        {["LIVE","PAPER"].map(key=>{
          const r = summarize(report.filter(d=>d.mode===key))
          return <div key={key} className="px-4 py-3">
            <div className="flex items-center gap-2 text-sm font-medium"><span className={"size-2 rounded-full "+(key==="LIVE"?"bg-rose-500":"bg-sky-500")}/>{key==="LIVE"?"Live":"Paper"} P&amp;L</div>
            <div className={"my-1 text-lg font-semibold sm:text-2xl "+tone(r.net)}>{r.trades ? money(r.net) : "—"}</div>
            <div className="text-xs text-muted-foreground">{r.trades} trades {r.trades>0 && "· "+r.winRate+"% win rate"}</div>
          </div>
        })}
      </div>
      {!days.length && !status && <p className="border-t px-4 py-3 text-sm text-muted-foreground">No closed trades yet. Results will appear after the first trade closes.</p>}
    </section>
    {/* MODE TABS MOVED INSIDE CALENDAR CARD */}
    <section className="rounded-xl border bg-card text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b px-3 py-1.5">
        <h2 className="flex items-center gap-2 font-bold uppercase tracking-wider"><CalendarDays className="size-4 text-emerald-500"/>P&amp;L calendar</h2>
        <span>{total.trades} trades · {total.winRate}% wins</span>
        <div className="flex items-center gap-1">
          <button className={control} aria-label="Previous month" disabled={month<=first} onClick={()=>shift(-1)}><ChevronLeft size={14}/></button>
          <input className={control} type="month" aria-label="Jump to month" min={first} max={today} value={month}
            onChange={e=>{if(e.target.value>=first && e.target.value<=today) jump(e.target.value)}}/>
          <button className={control} aria-label="Next month" disabled={month>=today} onClick={()=>shift(1)}><ChevronRight size={14}/></button>
          {month!==today && <button className="text-sky-500" onClick={()=>jump(today)}>This month</button>}
        </div>
      </div>
      {/* MODE TABS INSIDE CALENDAR */}
      <div className="grid grid-cols-3 gap-1 rounded-md border bg-muted/80 p-0.5 text-xs font-semibold mx-2">
        {["Combined","Paper","Live"].map(k=><button key={k} aria-pressed={mode===k.toUpperCase()}
          className="flex items-center justify-center gap-1 rounded px-2 py-2 aria-pressed:bg-background aria-pressed:shadow-sm"
          onClick={()=>{setMode(k.toUpperCase()); setDate(undefined)}}>
          <span className={"size-2 rounded-full "+(k==="Combined"?"bg-violet-500":k==="Paper"?"bg-sky-400":"bg-rose-500")}/>
          {k} ({summarize(current.filter(d=>k==="Combined" || k.toUpperCase()===d.mode)).trades})
        </button>)}
      </div>
      <div className={"grid items-start gap-3 p-2 sm:p-3 "+(expanded && date ? "grid-cols-1":"grid-cols-1 md:grid-cols-[minmax(290px,35%)_minmax(0,1fr)]")}>
        {!(expanded && date) && <div className="flex flex-col gap-4 overflow-x-auto rounded-xl border bg-muted/20 px-2 py-4 md:sticky md:top-16">
          <div className="flex flex-wrap items-center justify-between gap-1 px-1">
            <div><h3 className="text-sm font-semibold">{label}</h3>
              <span className="text-muted-foreground">{modeName} · {total.trades} trades</span>
            </div>
            <strong className={"text-xl font-mono tracking-tight "+tone(total.net)}>{money(total.net)}</strong>
          </div>
          <div className="grid grid-cols-[repeat(5,minmax(0,1fr))_minmax(76px,1.85fr)] items-center gap-1 text-center xl:gap-2">
            {["Mon","Tue","Wed","Thu","Fri","Σ P&L"].map(k=>
              <span key={k} className="pb-1 text-[11px] font-medium text-muted-foreground">{k}</span>)}
            {weeks.map((week,i)=>{
              const sum=summarize(calendar.filter(d=>week.includes(d.date)))
              return <div key={i} className="contents">
                {week.map((key,j)=>{
                  if(!key) return <span key={j}/>
                  const r=stats(key)
                  const title=key+": "+(r.trades ? modeName+" "+money(r.net)+" ("+r.trades+"T)" : "No "+modeName+" trades")
                  return <button key={key} title={title} aria-label={title}
                    onMouseEnter={()=>setHover(key)} onMouseLeave={()=>setHover("")}
                    onClick={()=>selectDay(date===key?"":key)}
                    className={"h-10 xl:h-12 rounded-lg text-sm font-semibold border transition-transform hover:scale-110 "+heat(r.net,r.trades)+(date===key?" ring-2 ring-sky-400 ring-offset-1 scale-110":"")}>{Number(key.slice(-2))}</button>
                })}
                <div title={"Week "+week.filter(Boolean).join(" ").slice(0,10)+": "+money(sum.net)+" · "+sum.trades+" trades · "+sum.wins+" wins"}
                  className={"flex h-10 xl:h-12 items-center justify-center rounded-lg border whitespace-nowrap text-sm xl:text-base tracking-tight font-bold "+tone(sum.net)+(sum.net>0?" bg-emerald-500/15":sum.net<0?" bg-rose-500/15":" bg-muted/40")}>
                  {sum.trades ? compactPnl(sum.net) : "—"}
                </div>
              </div>
            })}
          </div>
          <div className="flex flex-wrap items-center justify-between gap-1 border-t pt-1.5 font-mono text-[11px] text-muted-foreground">
            <span>{inspect ? <><b>{inspect}</b> · {modeName} · {info.trades ? <><b className={tone(info.net)}>{money(info.net)}</b> · {info.trades}T · {info.wins}W</> : "No trades"}</> :
              total.trades ? "Hover a day to inspect "+modeName+" P&L" : "No "+modeName+" trades in "+label}</span>
            <span className="flex items-center gap-1 text-[9px]">Loss
              {["bg-rose-500","bg-rose-500/45","bg-muted","bg-emerald-500/45","bg-emerald-500"].map(c=><span key={c} className={"size-2.5 rounded-sm "+c}/>)}Profit
            </span>
          </div>
        </div>}
        <aside id="day-trades-panel" className="min-w-0 overflow-hidden rounded-xl border">
          {!date ? <div className="flex min-h-64 flex-col items-center justify-center gap-2 text-sm text-muted-foreground">
            <CalendarDays className="size-6"/>Select a day to review trades
          </div> : <>
            <div className="flex flex-wrap items-center justify-between gap-3 border-b bg-muted/30 p-3">
              <div>
                <h3 className="text-base font-semibold">{new Date(date+"T00:00:00").toLocaleDateString("en-IN",{weekday:"short",day:"numeric",month:"short",year:"numeric"})}</h3>
                <div className="mt-1 text-muted-foreground">{modeName} · {selected.trades} trades · {selected.wins} wins</div>
              </div>
              <div className="flex items-center gap-1">
                <strong className={"mr-2 text-xl font-mono tracking-tight "+tone(selected.net)}>{money(selected.net)}</strong>
                <button className={nav} disabled={!prev} aria-label="Previous trading day" onClick={()=>prev && selectDay(prev)}><ChevronLeft size={16}/></button>
                <button className={nav} disabled={!next} aria-label="Next trading day" onClick={()=>next && selectDay(next)}><ChevronRight size={16}/></button>
                <button className={nav} title={expanded?"Show calendar":"Expand trades"} aria-label={expanded?"Show calendar":"Expand trades"} onClick={()=>setExpanded(!expanded)}>{expanded?<Minimize2 size={15}/>:<Maximize2 size={15}/>}</button>
                <button className={nav} aria-label="Clear selected date" onClick={()=>selectDay("")}><X size={16}/></button>
              </div>
            </div>
            {detailStatus && <p className="p-5 text-sm text-muted-foreground">{detailStatus}</p>}
            <div key={[date,mode,strategy,symbol].join(":")} role="region" aria-label="Daily trades" tabIndex={0}
              className={"space-y-2 overflow-y-auto overscroll-contain bg-muted/15 p-2 focus-visible:outline-sky-500 "+
                (expanded ? "max-h-[72dvh]" : "max-h-[clamp(280px,52dvh,460px)]")}>
              {trades.map((t,i)=>
              <ClosedTradeCard key={i} ledger trade={{...t, entry:t.entry_time, exit:t.exit_time}}
                setupLabel={names[t.strategy_id] || t.strategy_id}
                isCall={["LONG","BUY","CALL","CE"].includes(t.side)}
                amount={money(t.pnl_rupees)} isProfitable={t.pnl_rupees>=0} pts={t.pnl_points}
                buyPx={t.entry_price} sellPx={t.exit_price}
              />)}</div>
          </>}
        </aside>
      </div>
    </section>
  </div>
}
