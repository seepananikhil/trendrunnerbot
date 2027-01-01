import { useCallback, useEffect, useState } from "react"
import { Activity, AlertTriangle, CheckCircle2, KeyRound, RotateCcw, Save, ShieldAlert, Sliders, XCircle } from "lucide-react"
import { toast } from "sonner"
import { cn } from "@/lib/utils"
import { getJSON } from "@/lib/api"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"

interface HealthCheck {
  name: string
  status: string
  detail: string
}

type SettingsTab = "strategies" | "risk" | "broker" | "system"
type StrategySubTab = "trend_runner" | "trend_runner_expiry" | "midpoint" | "vwap_cvd_b1m" | "morning_fno" | "ss3_swing"

export function SettingsPage() {
  const [tab, setTab] = useState<SettingsTab>("strategies")
  const [strategySubTab, setStrategySubTab] = useState<StrategySubTab>("trend_runner")
  const [env, setEnv] = useState<Record<string, string>>({
    TRADING_MODE: "paper",
    SENSEX_STRIKE_MODE: "otm300",
    NIFTY_STRIKE_MODE: "otm100",
    EXPIRY_MODE: "WEEKLY",
    ROLLOVER_DTE: "2",
    TRADING_LOTS: "1",
    MIDPOINT_LOTS: "1",
    MIDPOINT_SENSEX_LOTS: "1",
    SIZING_MODE: "fixed",
    MAX_DAILY_LOSS: "0",
    PER_TRADE_AUTO_CUT: "false",
    PER_TRADE_LOSS_LIMIT: "1000",
    PER_TRADE_LOSS_PCT: "0",
    PER_TRADE_TARGET_AUTO: "false",
    PER_TRADE_TARGET_LIMIT: "1350",
    PER_TRADE_TARGET_PCT: "16",
    ACCOUNT_CAPITAL: "25000",
    ENABLE_EMA200_RETEST_ADDON: "true",
    EMA200_RETEST_WICK_SL: "false",
    EMA200_RETEST_SIDE: "PUT",
    EMA200_RETEST_CUTOFF: "14:30",
    EXPIRY_LOTS: "1",
    EXPIRY_INSTRUMENTS: "BOTH",
    EXPIRY_STRIKE_MODE: "atm",
    EXPIRY_NIFTY_TARGET_PTS: "150",
    EXPIRY_SIDE_FILTER: "PUT",
    EXPIRY_MAX_ENTRY_PREMIUM: "70",
    EXPIRY_SENSEX_TARGET_PTS: "500",
  })
  const [maxTradesPerDay, setMaxTradesPerDay] = useState<number>(2)
  const [requireDualActivation, setRequireDualActivation] = useState<boolean>(true)
  const [niftyTrailingMode, setNiftyTrailingMode] = useState<string>("ema200_1m")
  const [sensexTrailingMode, setSensexTrailingMode] = useState<string>("ema200_1m")
  const [setups, setSetups] = useState<Record<string, boolean>>({
    trend_runner: true,
    trend_runner_sensex: true,
    trend_runner_expiry: true,
    trend_runner_expiry_sensex: true,
    midpoint: true,
    midpoint_sensex: true,
    vwap_cvd_b1m: true,
    morning_fno: true,
  })
  const [modes, setModes] = useState<Record<string, string>>({
    trend_runner: "paper",
    trend_runner_sensex: "paper",
    trend_runner_expiry: "paper",
    trend_runner_expiry_sensex: "paper",
    midpoint: "paper",
    midpoint_sensex: "paper",
    vwap_cvd_b1m: "paper",
    morning_fno: "paper",
  })
  const [strategyCatalog, setStrategyCatalog] = useState<Array<{ id: string; name: string; description: string; instruments: string[]; enabled: boolean; mode?: string; effective_mode?: string; live?: boolean }>>([
    { id: "trend_runner", name: "Trend Runner (NIFTY)", description: "NIFTY 15m ORB + VIX Dual Confluence", instruments: ["NIFTY"], enabled: true, mode: "paper" },
    { id: "trend_runner_sensex", name: "Trend Runner (SENSEX)", description: "SENSEX 15m ORB + VIX Dual Confluence", instruments: ["SENSEX"], enabled: true, mode: "paper" },
    { id: "trend_runner_expiry", name: "Trend Runner Expiry (NIFTY)", description: "NIFTY expiry-day W1 ATM sidecar (Tue)", instruments: ["NIFTY"], enabled: true, mode: "paper" },
    { id: "trend_runner_expiry_sensex", name: "Trend Runner Expiry (SENSEX)", description: "SENSEX expiry-day W1 ATM sidecar (Thu)", instruments: ["SENSEX"], enabled: true, mode: "paper" },
    { id: "midpoint", name: "50% Midpoint (NIFTY)", description: "NIFTY ATM 1m midpoint scalper", instruments: ["NIFTY"], enabled: true, mode: "paper" },
    { id: "midpoint_sensex", name: "50% Midpoint (SENSEX)", description: "SENSEX ATM 1m midpoint scalper", instruments: ["SENSEX"], enabled: true, mode: "paper" },
    { id: "vwap_cvd_b1m", name: "VWAP+CVD B_1m E1 (NIFTY)", description: "Frozen ±1 SD Breakout + POLARITY CVD (shadows E3/E4 exits)", instruments: ["NIFTY"], enabled: true, mode: "paper" },
    { id: "morning_fno", name: "Morning F&O Momentum (9:30 AM)", description: "Symmetric 15m PDH/PDL Chartink {33489} ignition (paper-only, SL 0.8% / BE 0.8% / TGT 1.6%)", instruments: ["F&O"], enabled: true, mode: "paper" },
  ])
  const [swingMode, setSwingMode] = useState<"paper" | "live">("paper")
  const [swingSaving, setSwingSaving] = useState(false)
  const [swingCfg, setSwingCfg] = useState({
    capital_allocated: "300000",
    base_position_size: "25000",
    option_reserve_cash: "50000",
    max_open_positions: "12",
  })
  useEffect(() => {
    fetch("/api/swing/state", { cache: "no-store", credentials: "include" })
      .then((r) => r.json())
      .then((j) => {
        if (j?.ok && j.config) {
          if (j.config.mode === "live" || j.config.mode === "paper") {
            setSwingMode(j.config.mode)
          }
          setSwingCfg({
            capital_allocated: String(j.config.capital_allocated ?? 300000),
            base_position_size: String(j.config.base_position_size ?? 25000),
            option_reserve_cash: String(j.config.option_reserve_cash ?? 50000),
            max_open_positions: String(j.config.max_open_positions ?? 12),
          })
        }
      })
      .catch(() => {})
  }, [])
  const saveSwingConfig = async (override?: Record<string, any>) => {
    setSwingSaving(true)
    try {
      const payload = override ?? {
        mode: swingMode,
        capital_allocated: Number(swingCfg.capital_allocated) || 300000,
        base_position_size: Number(swingCfg.base_position_size) || 25000,
        option_reserve_cash: Number(swingCfg.option_reserve_cash) || 0,
        max_open_positions: Number(swingCfg.max_open_positions) || 12,
      }
      const res = await fetch("/api/swing/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify(payload),
      })
      const j = await res.json()
      if (j?.ok) {
        if (payload.mode === "live" || payload.mode === "paper") setSwingMode(payload.mode)
        toast.success(
          override?.mode
            ? `SS3 Swing set to ${String(override.mode).toUpperCase()} mode`
            : "SS3 Swing settings saved"
        )
      } else {
        toast.error(j?.error || "Failed to update SS3 Swing settings")
      }
    } catch {
      toast.error("Failed to update SS3 Swing settings")
    } finally {
      setSwingSaving(false)
    }
  }
  const updateSwingMode = async (next: "paper" | "live") => saveSwingConfig({ mode: next })
  const getStrategyState = (id: string): "off" | "paper" | "live" => {
    if (!setups[id]) return "off"
    return modes[id] === "live" ? "live" : "paper"
  }
  const setStrategyState = (id: string, next: "off" | "paper" | "live") => {
    if (next === "off") {
      setSetups((prev) => ({ ...prev, [id]: false }))
    } else {
      setSetups((prev) => ({ ...prev, [id]: true }))
      setModes((prev) => ({ ...prev, [id]: next }))
    }
  }
  const renderStrategyPill = (id: string, prefix?: string) => {
    const state = getStrategyState(id)
    return (
      <div className="inline-flex items-center gap-1.5">
        {prefix && <span className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">{prefix}</span>}
        <div className="inline-flex rounded-lg border border-border/70 bg-muted/40 p-0.5 text-[11px] font-bold">
          {(["off", "paper", "live"] as const).map((opt) => (
            <button
              key={opt}
              type="button"
              onClick={() => setStrategyState(id, opt)}
              className={cn(
                "px-2 py-0.5 rounded-md transition-colors cursor-pointer uppercase",
                state === opt
                  ? opt === "off"
                    ? "bg-muted text-foreground"
                    : opt === "paper"
                      ? "bg-amber-500 text-slate-950"
                      : "bg-emerald-500 text-slate-950"
                  : "text-muted-foreground hover:text-foreground"
              )}
            >
              {opt}
            </button>
          ))}
        </div>
      </div>
    )
  }
  const [checks, setChecks] = useState<HealthCheck[]>([])
  const [saving, setSaving] = useState(false)
  const [confirmSaveOpen, setConfirmSaveOpen] = useState(false)
  const [creds, setCreds] = useState({
    NEO_CONSUMER_KEY: "",
    NEO_UCC: "",
    NEO_MOBILE_NUMBER: "",
    NEO_MPIN: "",
    NEO_TOTP_SECRET: "",
    TELEGRAM_BOT_TOKEN: "",
    TELEGRAM_CHAT_ID: "",
  })
  const [savingCreds, setSavingCreds] = useState(false)
  const [confirmClientId, setConfirmClientId] = useState("")
  const [detectedChats, setDetectedChats] = useState<Array<{ id: string; label: string; type?: string }>>([])
  const [noManualUnlock, setNoManualUnlock] = useState("")
  const [replayDate, setReplayDate] = useState(() => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" }))

  const load = useCallback(async () => {
    try {
      const d = await getJSON<{
        ok?: boolean
        env?: Record<string, string>
        portfolio?: {
          trading_instruments?: string
          max_trades_per_day?: number
          require_dual_activation?: boolean
          require_dual_ema20_cross?: boolean
          trailing_mode?: string
          nifty_trailing_mode?: string
          sensex_trailing_mode?: string
          setups?: Record<string, boolean>
          modes?: Record<string, string>
        }
        strategy_catalog?: Array<{ id: string; name: string; description: string; instruments: string[]; enabled: boolean; mode?: string; effective_mode?: string; live?: boolean }>
        strategy_modes?: Record<string, string>
        checks?: HealthCheck[]
      }>("/api/settings")
      if (d?.env) setEnv((prev) => ({ ...prev, ...d.env }))
      if (typeof d?.portfolio?.max_trades_per_day === "number" && d.portfolio.max_trades_per_day >= 1) {
        setMaxTradesPerDay(d.portfolio.max_trades_per_day)
      }
      if (typeof d?.portfolio?.require_dual_activation === "boolean") {
        setRequireDualActivation(d.portfolio.require_dual_activation)
      }
      if (d?.portfolio?.nifty_trailing_mode || d?.portfolio?.trailing_mode) {
        setNiftyTrailingMode(String(d.portfolio.nifty_trailing_mode || d.portfolio.trailing_mode))
      }
      if (d?.portfolio?.sensex_trailing_mode || d?.portfolio?.trailing_mode) {
        setSensexTrailingMode(String(d.portfolio.sensex_trailing_mode || d.portfolio.trailing_mode))
      }
      if (Array.isArray(d?.strategy_catalog) && d.strategy_catalog.length > 0) {
        setStrategyCatalog(d.strategy_catalog)
        const nextSetups: Record<string, boolean> = {}
        const nextModes: Record<string, string> = {}
        for (const s of d.strategy_catalog) {
          nextSetups[s.id] = Boolean(s.enabled)
          const rawMode = String(s.mode || d.strategy_modes?.[s.id] || "paper").toLowerCase()
          nextModes[s.id] = rawMode === "live" || rawMode === "paper" ? rawMode : (s.effective_mode === "live" ? "live" : "paper")
        }
        setSetups(nextSetups)
        setModes(nextModes)
      } else if (d?.portfolio?.setups) {
        setSetups((prev) => ({ ...prev, ...d.portfolio!.setups }))
      }
      if (Array.isArray(d?.checks)) setChecks(d.checks)
    } catch {
      toast.error("Failed to load engine settings")
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const resetToDefaults = async () => {
    const defaultEnv: Record<string, string> = {
      ...env,
      TRADING_MODE: "paper",
      SENSEX_STRIKE_MODE: "otm300",
      NIFTY_STRIKE_MODE: "otm150",
      EXPIRY_MODE: "WEEKLY",
      ROLLOVER_DTE: "0",
      TRADING_LOTS: "1",
      MIDPOINT_LOTS: "1",
      MIDPOINT_SENSEX_LOTS: "1",
      SIZING_MODE: "fixed",
      CAPITAL_PER_LOT: "25000",
      MAX_LOTS_CAP: "100",
      MAX_DAILY_LOSS: "10000",
      PER_TRADE_AUTO_CUT: "false",
      PER_TRADE_LOSS_LIMIT: "750",
      PER_TRADE_LOSS_PCT: "10",
      PER_TRADE_TARGET_AUTO: "false",
      PER_TRADE_TARGET_LIMIT: "0",
      PER_TRADE_TARGET_PCT: "0",
      RISK_GUARDIAN_ENABLED: "true",
      RISK_GUARDIAN_AUTO_CLOSE: "true",
      ACCOUNT_CAPITAL: "25000",
      ENABLE_EMA200_RETEST_ADDON: "true",
      EMA200_RETEST_WICK_SL: "false",
    EMA200_RETEST_SIDE: "PUT",
    EMA200_RETEST_CUTOFF: "14:30",
      EXPIRY_LOTS: "1",
      EXPIRY_INSTRUMENTS: "BOTH",
      EXPIRY_STRIKE_MODE: "atm",
      EXPIRY_NIFTY_TARGET_PTS: "150",
      EXPIRY_SIDE_FILTER: "PUT",
      EXPIRY_MAX_ENTRY_PREMIUM: "70",
      EXPIRY_SENSEX_TARGET_PTS: "500",
    }
    const defaultSetups: Record<string, boolean> = {
      trend_runner: true,
      trend_runner_sensex: true,
      trend_runner_expiry: true,
      trend_runner_expiry_sensex: true,
      midpoint: true,
      midpoint_sensex: true,
    }
    const defaultModes: Record<string, string> = {
      trend_runner: "paper",
      trend_runner_sensex: "paper",
      trend_runner_expiry: "paper",
      trend_runner_expiry_sensex: "paper",
      midpoint: "paper",
      midpoint_sensex: "paper",
    }
    setEnv(defaultEnv)
    setMaxTradesPerDay(2)
    setRequireDualActivation(true)
    setNiftyTrailingMode("ema200_1m")
    setSensexTrailingMode("ema200_1m")
    setSetups(defaultSetups)
    setModes(defaultModes)
    setConfirmSaveOpen(false)
    setSaving(true)
    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          env: { ...defaultEnv, STRIKE_MODE: defaultEnv.SENSEX_STRIKE_MODE },
          portfolio: {
            trading_instruments: "BOTH",
            max_trades_per_day: 2,
            reentry: true,
            require_dual_activation: true,
            require_dual_ema20_cross: true,
            trailing_mode: "ema200_1m",
            nifty_trailing_mode: "ema200_1m",
            sensex_trailing_mode: "ema200_1m",
            setups: defaultSetups,
            modes: defaultModes,
          },
          no_manual_unlock: noManualUnlock,
        }),
      })
      const d = await res.json()
      if (d.ok) {
        toast.success("All settings reset to recommended defaults")
        void load()
      } else {
        toast.error(d.message || "Reset failed")
      }
    } catch (e: any) {
      toast.error(String(e?.message || e))
    } finally {
      setSaving(false)
    }
  }

  const save = async () => {
    setConfirmSaveOpen(false)
    setSaving(true)
    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          env: { ...env, STRIKE_MODE: env.SENSEX_STRIKE_MODE },
          portfolio: {
            trading_instruments: "BOTH",
            max_trades_per_day: maxTradesPerDay,
            reentry: maxTradesPerDay > 1,
            require_dual_activation: requireDualActivation,
            require_dual_ema20_cross: requireDualActivation,
            trailing_mode: niftyTrailingMode,
            nifty_trailing_mode: niftyTrailingMode,
            sensex_trailing_mode: sensexTrailingMode,
            setups,
            modes,
          },
          no_manual_unlock: noManualUnlock,
        }),
      })
      const d = await res.json()
      if (d.ok) {
        toast.success(d.message || "Engine settings saved")
        void load()
      } else {
        toast.error(d.message || "Save failed")
      }
    } catch (e: any) {
      toast.error(String(e?.message || e))
    } finally {
      setSaving(false)
    }
  }

  const saveCreds = async () => {
    const envPayload: Record<string, string> = {}
    for (const [k, v] of Object.entries(creds)) {
      if (v.trim()) envPayload[k] = v.trim()
    }
    if (Object.keys(envPayload).length === 0) {
      toast.info("Enter at least one credential field to update")
      return
    }
    setSavingCreds(true)
    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ env: envPayload }),
      })
      const d = await res.json()
      if (d.ok) {
        toast.success(d.message || "Broker & Telegram credentials saved")
        setCreds({
          NEO_CONSUMER_KEY: "",
          NEO_UCC: "",
          NEO_MOBILE_NUMBER: "",
          NEO_MPIN: "",
          NEO_TOTP_SECRET: "",
          TELEGRAM_BOT_TOKEN: "",
          TELEGRAM_CHAT_ID: "",
        })
        void load()
      } else {
        toast.error(d.message || "Failed to save credentials")
      }
    } catch (e: any) {
      toast.error(String(e?.message || e))
    } finally {
      setSavingCreds(false)
    }
  }

  const fullReset = async () => {
    const cid = confirmClientId.trim()
    if (!cid) {
      toast.error("Enter your Kotak Client ID (UCC) — or type RESET if none is configured.")
      return
    }
    try {
      const res = await fetch("/api/auth/factory_reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirm_client_id: cid }),
      })
      const d = await res.json()
      if (d.ok) {
        setConfirmClientId("")
        toast.success(d.message || "Full reset complete.")
        void load()
      } else {
        toast.error(d.message || "Reset failed")
      }
    } catch (e: any) {
      toast.error(String(e?.message || e))
    }
  }

  const runAction = async (action: string, extra?: Record<string, unknown>) => {
    try {
      const res = await fetch("/api/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, ...(extra || {}) }),
      })
      const d = await res.json()
      if (d.ok) {
        toast.success(d.message || "Done")
        if (action === "detect_chat_id") {
          if (Array.isArray(d.chats)) {
            setDetectedChats(d.chats)
          }
          if (d.chat_id) {
            setCreds((prev) => ({ ...prev, TELEGRAM_CHAT_ID: String(d.chat_id) }))
          }
        }
      } else {
        toast.error(d.message || "Action failed")
      }
      void load()
    } catch (e: any) {
      toast.error(String(e?.message || e))
    }
  }

  const tabBtn = (id: SettingsTab, label: string, Icon: typeof Sliders) => (
    <button
      type="button"
      onClick={() => setTab(id)}
      className={cn(
        "flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-bold transition-all cursor-pointer",
        tab === id
          ? "bg-primary text-primary-foreground shadow-xs"
          : "text-muted-foreground hover:text-foreground hover:bg-muted/60"
      )}
    >
      <Icon className="size-3" />
      <span>{label}</span>
    </button>
  )

  return (
    <div className="w-full space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="inline-flex flex-wrap items-center gap-1 p-0.5 rounded-lg border border-border/60 bg-card">
          {tabBtn("strategies", "Strategies", Sliders)}
          {tabBtn("risk", "Risk & Targets", ShieldAlert)}
          {tabBtn("broker", "Broker & Telegram", KeyRound)}
          {tabBtn("system", "System & Reset", Activity)}
        </div>
        {(tab === "strategies" || tab === "risk") && (
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              variant="outline"
              onClick={() => void resetToDefaults()}
              disabled={saving}
              className="h-8 gap-1.5 text-[11px] font-bold px-3"
            >
              <RotateCcw className="size-3" />
              Reset Defaults
            </Button>
            <Button size="sm" onClick={() => setConfirmSaveOpen(true)} disabled={saving} className="h-8 gap-1.5 text-[11px] font-bold px-3">
              <Save className="size-3" />
              {saving ? "Saving..." : "Save Settings"}
            </Button>
          </div>
        )}
      </div>

      {confirmSaveOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <div className="w-full max-w-md rounded-xl border border-border bg-card p-4 shadow-xl space-y-3">
            <div className="flex items-start gap-2.5">
              <AlertTriangle className="size-5 text-amber-500 shrink-0 mt-0.5" />
              <div className="space-y-1">
                <h3 className="text-sm font-bold text-foreground">Confirm Custom Settings?</h3>
                <p className="text-xs text-muted-foreground leading-relaxed">
                  You are applying your own custom settings. Recommended default settings are backtested and tuned for steadier risk-adjusted returns — do you want to proceed with these changes?
                </p>
              </div>
            </div>
            <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
              <Button size="sm" variant="ghost" onClick={() => setConfirmSaveOpen(false)} className="h-8 text-xs">
                Cancel
              </Button>
              <Button size="sm" variant="outline" onClick={() => void resetToDefaults()} className="h-8 text-xs">
                Reset to Defaults
              </Button>
              <Button size="sm" onClick={() => void save()} disabled={saving} className="h-8 text-xs font-bold">
                Confirm &amp; Save
              </Button>
            </div>
          </div>
        </div>
      )}

      {tab === "strategies" && (
        <div className="space-y-4">
          <div className="inline-flex flex-wrap items-center gap-1 p-0.5 rounded-lg border border-border/60 bg-card">
            {([
              ["trend_runner", "Trend Runner"],
              ["trend_runner_expiry", "Trend Runner Expiry"],
              ["midpoint", "50% Midpoint"],
              ["vwap_cvd_b1m", "Order Flow"],
              ["morning_fno", "Morning F&O"],
              ["ss3_swing", "SS3 Swing"],
            ] as const).map(([sid, label]) => (
              <button
                key={sid}
                type="button"
                onClick={() => setStrategySubTab(sid)}
                className={cn(
                  "px-2.5 py-1 rounded-md text-[11px] font-bold transition-all cursor-pointer",
                  strategySubTab === sid
                    ? "bg-primary text-primary-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground hover:bg-muted/60"
                )}
              >
                {label}
              </button>
            ))}
          </div>

          {strategySubTab === "trend_runner" && (
            <Card>
              <CardHeader className="py-2.5 px-3 border-b border-border/60 flex flex-row items-center justify-between gap-4">
                <div className="min-w-0 flex-1">
                  <CardTitle className="text-sm font-bold">Trend Runner</CardTitle>
                  <p className="text-[11px] text-muted-foreground">15m ORB + VIX Dual Confluence (NIFTY / SENSEX)</p>
                </div>
                <div className="flex flex-wrap items-center justify-end gap-2.5 shrink-0 ml-auto">
                  {renderStrategyPill("trend_runner", "NIFTY")}
                  {renderStrategyPill("trend_runner_sensex", "SENSEX")}
                </div>
              </CardHeader>
              <CardContent className="p-3 space-y-3 text-[11px]">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <div className="space-y-1.5">
                    <Label>Lots</Label>
                    <Input
                      type="number"
                      min={1}
                      value={env.TRADING_LOTS || "1"}
                      onChange={(e) => setEnv({ ...env, TRADING_LOTS: e.target.value })}
                      className="h-8 text-[11px]"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label>NIFTY Strike</Label>
                    <select
                      value={env.NIFTY_STRIKE_MODE || "otm100"}
                      onChange={(e) => setEnv({ ...env, NIFTY_STRIKE_MODE: e.target.value })}
                      className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                    >
                      <option value="otm100">OTM +100</option>
                      <option value="otm150">OTM +150</option>
                      <option value="atm">ATM</option>
                      <option value="itm100">ITM -100</option>
                      <option value="itm150">ITM -150</option>
                    </select>
                  </div>
                  <div className="space-y-1.5">
                    <Label>SENSEX Strike</Label>
                    <select
                      value={env.SENSEX_STRIKE_MODE || "otm300"}
                      onChange={(e) => setEnv({ ...env, SENSEX_STRIKE_MODE: e.target.value })}
                      className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                    >
                      <option value="otm300">OTM +300</option>
                      <option value="otm200">OTM +200</option>
                      <option value="atm">ATM</option>
                      <option value="itm200">ITM -200</option>
                      <option value="itm300">ITM -300</option>
                    </select>
                  </div>
                  <div className="space-y-1.5">
                    <Label>Expiry Mode</Label>
                    <select
                      value={(env.EXPIRY_MODE || "WEEKLY").toUpperCase()}
                      onChange={(e) => setEnv({ ...env, EXPIRY_MODE: e.target.value })}
                      className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                    >
                      <option value="WEEKLY">Weekly</option>
                      <option value="MONTHLY">Monthly</option>
                    </select>
                  </div>
                  <div className="space-y-1.5">
                    <Label>Rollover (DTE ≤)</Label>
                    <Input
                      type="number"
                      min={0}
                      max={7}
                      value={env.ROLLOVER_DTE || "0"}
                      onChange={(e) => setEnv({ ...env, ROLLOVER_DTE: e.target.value })}
                      className="h-8 text-[11px]"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label>Trailing SL Mode</Label>
                    <div className="w-full h-8 rounded-md border border-input bg-muted/40 px-2.5 flex items-center text-[11px] font-semibold text-muted-foreground">
                      1m 200-EMA only (10p / 30p buffer) — Locked
                    </div>
                  </div>
                  <div className="space-y-1.5">
                    <Label>Add-On (Lot #2)</Label>
                    <select
                      value={String(env.ENABLE_EMA200_RETEST_ADDON || "true")}
                      onChange={(e) => setEnv({ ...env, ENABLE_EMA200_RETEST_ADDON: e.target.value })}
                      className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                    >
                      <option value="false">Disabled</option>
                      <option value="true">Enabled (200-EMA Touch + Reversal)</option>
                    </select>
                  </div>
                </div>

                {String(env.ENABLE_EMA200_RETEST_ADDON || "true") === "true" && (
                  <div className="rounded-lg border border-border/60 bg-muted/20 p-2.5 space-y-2">
                    <p className="text-[11px] text-muted-foreground">
                      Adds 1 extra lot when price tests the 1m 200-EMA (after +20p NIFTY / +60p SENSEX), respects it, and closes back in trend direction within 5 bars.
                    </p>
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                      <div className="space-y-1">
                        <Label>Add-On Side</Label>
                        <select
                          value={String(env.EMA200_RETEST_SIDE || "PUT")}
                          onChange={(e) => setEnv({ ...env, EMA200_RETEST_SIDE: e.target.value })}
                          className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                        >
                          <option value="PUT">PUT Only</option>
                          <option value="BOTH">Both (PUT + CALL)</option>
                          <option value="CALL">CALL Only</option>
                        </select>
                      </div>
                      <div className="space-y-1">
                        <Label>Add-On Cutoff</Label>
                        <select
                          value={String(env.EMA200_RETEST_CUTOFF || "14:30")}
                          onChange={(e) => setEnv({ ...env, EMA200_RETEST_CUTOFF: e.target.value })}
                          className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                        >
                          <option value="13:30">13:30 IST</option>
                          <option value="14:15">14:15 IST</option>
                          <option value="14:30">14:30 IST</option>
                        </select>
                      </div>
                      <div className="space-y-1">
                        <Label>Add-On Exit</Label>
                        <select
                          value={String(env.EMA200_RETEST_WICK_SL || "false")}
                          onChange={(e) => setEnv({ ...env, EMA200_RETEST_WICK_SL: e.target.value })}
                          className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                        >
                          <option value="false">Ride with Lot #1 (200-EMA)</option>
                          <option value="true">Tight Wick SL (+2p / +6p)</option>
                        </select>
                      </div>
                    </div>
                  </div>
                )}

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-2 border-t border-border/60">
                  <div className="space-y-1.5">
                    <Label>Dual Activation (Entry &amp; Exit Sync)</Label>
                    <select
                      value={requireDualActivation ? "true" : "false"}
                      onChange={(e) => setRequireDualActivation(e.target.value === "true")}
                      className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                    >
                      <option value="true">Enabled</option>
                      <option value="false">Disabled</option>
                    </select>
                  </div>
                  <div className="space-y-1.5">
                    <Label>Max Trades / Day</Label>
                    <select
                      value={String(maxTradesPerDay)}
                      onChange={(e) => setMaxTradesPerDay(Number(e.target.value) === 1 ? 1 : 2)}
                      className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                    >
                      <option value="2">2 Trades / Day</option>
                      <option value="1">1 Trade / Day</option>
                    </select>
                  </div>
                </div>
              </CardContent>
            </Card>
          )}

          {strategySubTab === "trend_runner_expiry" && (
            <Card>
              <CardHeader className="py-2.5 px-3 border-b border-border/60 flex flex-row items-center justify-between gap-4">
                <div className="min-w-0 flex-1">
                  <CardTitle className="text-sm font-bold">Trend Runner Expiry (W1 Sidecar)</CardTitle>
                  <p className="text-[11px] text-muted-foreground">Runs in parallel on expiry days only (NIFTY Tue / SENSEX Thu) using current-expiry W1 options &amp; strict spot target.</p>
                </div>
                <div className="flex flex-wrap items-center justify-end gap-2.5 shrink-0 ml-auto">
                  {renderStrategyPill("trend_runner_expiry", "NIFTY")}
                  {renderStrategyPill("trend_runner_expiry_sensex", "SENSEX")}
                </div>
              </CardHeader>
              <CardContent className="p-4 grid grid-cols-1 sm:grid-cols-2 gap-4 text-xs">
                <div className="space-y-1.5">
                  <Label>Expiry Instruments</Label>
                  <select
                    value={env.EXPIRY_INSTRUMENTS || "BOTH"}
                    onChange={(e) => setEnv({ ...env, EXPIRY_INSTRUMENTS: e.target.value })}
                    className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                  >
                    <option value="BOTH">NIFTY + SENSEX</option>
                    <option value="NIFTY">NIFTY Only</option>
                    <option value="SENSEX">SENSEX Only</option>
                  </select>
                </div>
                <div className="space-y-1.5">
                  <Label>Sidecar Lots</Label>
                  <Input
                    type="number"
                    min={1}
                    value={env.EXPIRY_LOTS || "1"}
                    onChange={(e) => setEnv({ ...env, EXPIRY_LOTS: e.target.value })}
                    className="h-8 text-[11px]"
                  />
                </div>
                <div className="space-y-1.5">
                  <Label>Sidecar Strike (W1 Current Expiry)</Label>
                  <select
                    value={env.EXPIRY_STRIKE_MODE || "atm"}
                    onChange={(e) => setEnv({ ...env, EXPIRY_STRIKE_MODE: e.target.value })}
                    className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                  >
                    <option value="atm">ATM</option>
                    <option value="otm50">OTM +50 / +100</option>
                    <option value="otm100">OTM +100 / +200</option>
                  </select>
                </div>
                <div className="space-y-1.5">
                  <Label>NIFTY Strict Spot Target (pts, 0 = Hold)</Label>
                  <Input
                    type="number"
                    min={0}
                    step={10}
                    value={env.EXPIRY_NIFTY_TARGET_PTS || "150"}
                    onChange={(e) => setEnv({ ...env, EXPIRY_NIFTY_TARGET_PTS: e.target.value })}
                    className="h-8 text-[11px]"
                  />
                </div>
                <div className="space-y-1.5">
                  <Label>NIFTY Expiry Side Filter</Label>
                  <select
                    value={env.EXPIRY_SIDE_FILTER || "PUT"}
                    onChange={(e) => setEnv({ ...env, EXPIRY_SIDE_FILTER: e.target.value })}
                    className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                  >
                    <option value="PUT">PUT Only</option>
                    <option value="BOTH">Both (CALL &amp; PUT)</option>
                    <option value="CALL">CALL Only</option>
                  </select>
                </div>
                <div className="space-y-1.5">
                  <Label>NIFTY Max ATM Premium (₹, 0 = Any)</Label>
                  <Input
                    type="number"
                    min={0}
                    step={5}
                    value={env.EXPIRY_MAX_ENTRY_PREMIUM || "70"}
                    onChange={(e) => setEnv({ ...env, EXPIRY_MAX_ENTRY_PREMIUM: e.target.value })}
                    className="h-8 text-[11px]"
                  />
                </div>
                <div className="space-y-1.5">
                  <Label>SENSEX Strict Spot Target (pts, 0 = Hold)</Label>
                  <Input
                    type="number"
                    min={0}
                    step={25}
                    value={env.EXPIRY_SENSEX_TARGET_PTS || "500"}
                    onChange={(e) => setEnv({ ...env, EXPIRY_SENSEX_TARGET_PTS: e.target.value })}
                    className="h-8 text-[11px]"
                  />
                </div>
              </CardContent>
            </Card>
          )}

          {strategySubTab === "midpoint" && (
            <div className="space-y-4">
              {strategyCatalog
                .filter((item) => item.id === "midpoint" || item.id === "midpoint_sensex")
                .map((item) => (
                  <Card key={item.id}>
                    <CardHeader className="py-2.5 px-3 border-b border-border/60 flex flex-row items-center justify-between gap-4">
                      <div className="min-w-0 flex-1">
                        <CardTitle className="text-sm font-bold">{item.name}</CardTitle>
                        <p className="text-[11px] text-muted-foreground">{item.description}</p>
                      </div>
                      <div className="flex flex-wrap items-center justify-end gap-2.5 shrink-0 ml-auto">
                        {renderStrategyPill(item.id, item.id === "midpoint_sensex" ? "SENSEX" : "NIFTY")}
                      </div>
                    </CardHeader>
                    {(item.id === "midpoint" || item.id === "midpoint_sensex") && (
                      <CardContent className="p-3 text-[11px]">
                        <div className="max-w-xs space-y-1.5">
                          <Label>{item.id === "midpoint_sensex" ? "50% Midpoint Lots (SENSEX)" : "50% Midpoint Lots (NIFTY)"}</Label>
                          <Input
                            type="number"
                            min={1}
                            value={item.id === "midpoint_sensex" ? (env.MIDPOINT_SENSEX_LOTS || env.MIDPOINT_LOTS || "1") : (env.MIDPOINT_LOTS || env.TRADING_LOTS || "1")}
                            onChange={(e) => setEnv({ ...env, [item.id === "midpoint_sensex" ? "MIDPOINT_SENSEX_LOTS" : "MIDPOINT_LOTS"]: e.target.value })}
                            className="h-8 text-[11px]"
                          />
                        </div>
                      </CardContent>
                    )}
                  </Card>
                ))}
            </div>
          )}

          {strategySubTab === "vwap_cvd_b1m" && (
            <div className="space-y-4">
              <Card>
                <CardHeader className="py-2.5 px-3 border-b border-border/60">
                  <CardTitle className="text-sm font-bold">Order Flow (NIFTY27JANFUT · 54749)</CardTitle>
                  <p className="text-[11px] text-muted-foreground">
                    All strategies use original rule caps (e.g. Max 2/day on B_1m E1) and log every closed trade to the unified Performance ledger (<code>strategy_trades.csv</code>).
                  </p>
                </CardHeader>
                <CardContent className="p-3 space-y-2.5 text-[11px]">
                  {[
                    {
                      id: "vwap_cvd_b1m",
                      title: "VWAP+CVD B_1m E1",
                      desc: "Frozen 1m ±1 SD Breakout + POLARITY CVD · buy_atm · 09:35–14:30 · Exit 15:15 · Max 2/day · P2 ≥ 30p · Shadows E3/E4 · Live-ready",
                    },
                    {
                      id: "futures_1m_sustained_vwap_cvd",
                      title: "Fut 1m Sust VWAP + CVD",
                      desc: "1m 5-bar sustained < VWAP + bearish CVD slope (10:15–11:15 · SL 25p / TP 50p · Paper)",
                    },
                    {
                      id: "futures_1m_sust_vwap_cvd_runner",
                      title: "Fut 1m Sust VWAP + CVD (Runner)",
                      desc: "1m 5-bar sustained < VWAP + bearish CVD slope (+50p arm → lock +25p + 1m close > VWAP · Paper)",
                    },
                    {
                      id: "futures_box_cvd_bo",
                      title: "Fut 6b Box + CVD (Vol≥1.2x)",
                      desc: "5m 6-bar tight box (≤40p) + CVD shift + Vol ≥ 1.2× (1.5R TP · Paper)",
                    },
                    {
                      id: "futures_vwap_1sd_cvd",
                      title: "Fut 5m VWAP 1SD + CVD",
                      desc: "5m 2 consec closes > VWAP±1SD + CVD + OI buildup (DUAL_LOST exit · Paper)",
                    },
                    {
                      id: "futures_pdh_pdl_absorption",
                      title: "Fut PDH/PDL Trap (Vol≥1.5x)",
                      desc: "5m PDH/PDL trap wick + Vol ≥ 1.5× absorption (2.0R TP · Paper)",
                    },
                  ].map((item) => (
                    <div
                      key={item.id}
                      className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-border/60 bg-muted/20 p-2.5"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="font-bold text-foreground">{item.title}</div>
                        <div className="text-[10px] text-muted-foreground">{item.desc}</div>
                      </div>
                      <div className="shrink-0">
                        {renderStrategyPill(item.id, "NIFTY")}
                      </div>
                    </div>
                  ))}
                </CardContent>
              </Card>
            </div>
          )}

          {strategySubTab === "morning_fno" && (
            <div className="space-y-4">
              <Card>
                <CardHeader className="py-2.5 px-3 border-b border-border/60 flex flex-row items-center justify-between gap-4">
                  <div className="min-w-0 flex-1">
                    <CardTitle className="text-sm font-bold">Morning F&amp;O Momentum (9:30 AM)</CardTitle>
                    <p className="text-[11px] text-muted-foreground">
                      Symmetric 15m PDH / PDL Ignition · Chartink F&amp;O segment <code>&#123;33489&#125;</code> · Paper-Only
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center justify-end gap-2.5 shrink-0 ml-auto">
                    {renderStrategyPill("morning_fno", "F&O")}
                  </div>
                </CardHeader>
                <CardContent className="p-3 text-[11px] space-y-2 text-muted-foreground">
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                    <div className="rounded-md border border-border/60 bg-muted/20 p-2">
                      <div className="font-bold text-foreground">Scan Window</div>
                      <div>09:30–09:45 IST · Once/day · Top 5/side</div>
                    </div>
                    <div className="rounded-md border border-border/60 bg-muted/20 p-2">
                      <div className="font-bold text-foreground">Entry Filters (15m [=1])</div>
                      <div>PDH/PDL + VWAP + Vol ≥ 2× + RSI + ADX &gt; 20 + ±1.2%</div>
                    </div>
                    <div className="rounded-md border border-border/60 bg-muted/20 p-2">
                      <div className="font-bold text-foreground">Exit &amp; Risk Rules</div>
                      <div>SL 0.8% · BE @+0.8% · TGT 1.6% · EOD 15:15 IST</div>
                    </div>
                  </div>
                  <p className="text-[10px]">
                    Logs daily paper trades to <code>execution_engine/paper/morning_fno/YYYY/MM/morning_fno_paper_YYYY-MM-DD.csv</code>. Tune capital, stops, and targets via <code>morning_fno_settings</code> in <code>portfolio_config.json</code>.
                  </p>
                </CardContent>
              </Card>
            </div>
          )}

          {strategySubTab === "ss3_swing" && (
            <Card>
              <CardHeader className="py-2.5 px-3 border-b border-border/60 flex flex-row items-center justify-between gap-4">
                <div>
                  <CardTitle className="text-sm font-bold">SS3 Swing (Chartink · Equity CNC)</CardTitle>
                  <p className="text-[11px] text-muted-foreground mt-0.5">
                    MCap &gt; ₹1,000 Cr · ₹100–₹3,000 · Vol ≥ 6× · Wick ≥ 0.80 · Turn ₹10–1,000 Cr · DD500 ≤ -10% · 09:16 IST Limit Buy
                  </p>
                </div>
                <div className="inline-flex rounded-lg border border-border/70 bg-muted/40 p-0.5 text-[11px] font-bold shrink-0">
                  {(["paper", "live"] as const).map((opt) => (
                    <button
                      key={opt}
                      type="button"
                      disabled={swingSaving}
                      onClick={() => void updateSwingMode(opt)}
                      className={cn(
                        "rounded-md px-2.5 py-0.5 uppercase tracking-wider transition",
                        swingMode === opt
                          ? opt === "live"
                            ? "bg-rose-600 text-white"
                            : "bg-emerald-600 text-white"
                          : "text-muted-foreground hover:text-foreground"
                      )}
                    >
                      {opt}
                    </button>
                  ))}
                </div>
              </CardHeader>
              <CardContent className="p-3 space-y-3 text-[11px]">
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                  <div className="space-y-1">
                    <Label className="text-[11px]">Capital Pool (₹)</Label>
                    <Input
                      type="number"
                      min={25000}
                      step={25000}
                      value={swingCfg.capital_allocated}
                      onChange={(e) => setSwingCfg({ ...swingCfg, capital_allocated: e.target.value })}
                      className="h-8 text-[11px]"
                    />
                  </div>
                  <div className="space-y-1">
                    <Label className="text-[11px]">Lot Size (₹)</Label>
                    <Input
                      type="number"
                      min={5000}
                      step={5000}
                      value={swingCfg.base_position_size}
                      onChange={(e) => setSwingCfg({ ...swingCfg, base_position_size: e.target.value })}
                      className="h-8 text-[11px]"
                    />
                  </div>
                  <div className="space-y-1">
                    <Label className="text-[11px]">Option Reserve (₹)</Label>
                    <Input
                      type="number"
                      min={0}
                      step={5000}
                      value={swingCfg.option_reserve_cash}
                      onChange={(e) => setSwingCfg({ ...swingCfg, option_reserve_cash: e.target.value })}
                      className="h-8 text-[11px]"
                    />
                  </div>
                  <div className="space-y-1">
                    <Label className="text-[11px]">Max Open Slots</Label>
                    <Input
                      type="number"
                      min={1}
                      max={60}
                      step={1}
                      value={swingCfg.max_open_positions}
                      onChange={(e) => setSwingCfg({ ...swingCfg, max_open_positions: e.target.value })}
                      className="h-8 text-[11px]"
                    />
                  </div>
                </div>
                <div className="flex items-center justify-between pt-1">
                  <span className="text-[11px] text-muted-foreground font-mono">
                    Auto: 09:16 (Live Limit) · 15:25 &amp; 15:40 IST (Mon–Fri) · SL −1% below signal low · BE +0.5% @ +20%
                  </span>
                  <Button size="sm" disabled={swingSaving} onClick={() => void saveSwingConfig()}>
                    {swingSaving ? "Saving..." : "Save SS3 Settings"}
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}
        </div>
      )}

      {tab === "risk" && (
        <div className="space-y-4">
          <Card className="border-rose-500/25">
            <CardHeader className="py-3 px-4 border-b border-rose-500/15 bg-rose-500/5">
              <CardTitle className="text-sm font-bold text-rose-500">Risk Guardian &amp; Stop Loss Guard</CardTitle>
            </CardHeader>
            <CardContent className="p-3 space-y-3 text-[11px]">
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                <div className="space-y-1.5">
                  <Label>Risk Guardian Master</Label>
                  <select
                    value={String(env.RISK_GUARDIAN_ENABLED || "true").toLowerCase() === "false" ? "false" : "true"}
                    onChange={(e) => setEnv({ ...env, RISK_GUARDIAN_ENABLED: e.target.value })}
                    className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                  >
                    <option value="true">Enabled (Active)</option>
                    <option value="false">Disabled (Off)</option>
                  </select>
                </div>
                <div className="space-y-1.5">
                  <Label>Daily Loss Auto-Close</Label>
                  <select
                    value={String(env.RISK_GUARDIAN_AUTO_CLOSE || "true").toLowerCase() === "false" ? "false" : "true"}
                    onChange={(e) => setEnv({ ...env, RISK_GUARDIAN_AUTO_CLOSE: e.target.value })}
                    className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                  >
                    <option value="true">Auto Square-Off (On)</option>
                    <option value="false">Alert Only (Off)</option>
                  </select>
                </div>
                <div className="space-y-1.5">
                  <Label>Daily Loss Limit (₹, 0 = Auto 10%)</Label>
                  <Input
                    type="number"
                    min={0}
                    step={500}
                    value={env.MAX_DAILY_LOSS ?? "0"}
                    onChange={(e) => setEnv({ ...env, MAX_DAILY_LOSS: e.target.value })}
                  />
                </div>
                <div className="space-y-1.5 sm:col-span-2">
                  <div className="flex items-center justify-between gap-2">
                    <Label className="flex items-center gap-1.5">
                      <span>Manual Trade Setup (No Manual Trades)</span>
                      <span className={cn(
                        "text-[10px] px-1.5 py-0.5 rounded-md border font-semibold",
                        String(env.NO_MANUAL_TRADES || "true").toLowerCase() === "false"
                          ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-500"
                          : "border-amber-500/40 bg-amber-500/10 text-amber-500"
                      )}>
                        {String(env.NO_MANUAL_TRADES || "true").toLowerCase() === "false" ? "Allowed" : "Protected"}
                      </span>
                    </Label>
                  </div>
                  <select
                    value={String(env.NO_MANUAL_TRADES || "true").toLowerCase() === "false" ? "false" : "true"}
                    onChange={(e) => {
                      const next = e.target.value
                      if (next === "false") {
                        const istNow = new Date(new Date().toLocaleString("en-US", { timeZone: "Asia/Kolkata" }))
                        const day = istNow.getDay()
                        const mins = istNow.getHours() * 60 + istNow.getMinutes()
                        if (day >= 1 && day <= 5 && mins >= 9 * 60 + 14 && mins <= 15 * 60 + 35) {
                          toast.error("Locked during live market hours (09:14–15:35 IST) — cannot disable while market is open.")
                          return
                        }
                        const typed = window.prompt("Disabling No Manual Trades removes auto square-off protection.\nType exact phrase to confirm: ALLOW MANUAL TRADES")
                        if ((typed || "").trim() !== "ALLOW MANUAL TRADES") {
                          toast.error("Confirmation mismatch — No Manual Trades remains active.")
                          return
                        }
                        setNoManualUnlock("ALLOW MANUAL TRADES")
                      } else {
                        setNoManualUnlock("")
                      }
                      setEnv({ ...env, NO_MANUAL_TRADES: next })
                    }}
                    className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                  >
                    <option value="true">Block &amp; Auto Square-Off (Recommended Default)</option>
                    <option value="false">Allowed (Manual Scalp Terminal Enabled)</option>
                  </select>
                  <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-[11px] text-muted-foreground space-y-1">
                    <p className="font-semibold text-amber-500">Why this guardrail exists (New User Caution):</p>
                    <p>
                      Enabled by default to prevent impulse/revenge trades or accidental Kotak Neo app orders from consuming your algo&apos;s daily loss budget.
                      When <strong>On</strong>, orders on <code>/manual</code> are blocked and any non-algo position opened on Kotak is <strong>auto squared-off</strong> within seconds.
                    </p>
                    <p>
                      <strong>To unlock Manual Trading:</strong> Switch to <em>Allowed</em> outside live market hours (before <code>09:14</code> or after <code>15:35 IST</code>) and type <code>ALLOW MANUAL TRADES</code>, then click <strong>Save</strong>.
                    </p>
                  </div>
                </div>
              </div>

              <div className="border-t border-border/50 pt-4 grid grid-cols-1 sm:grid-cols-3 gap-4">
                <div className="space-y-1.5">
                  <Label>Per-Lot SL Auto-Cut</Label>
                  <select
                    value={String(env.PER_TRADE_AUTO_CUT || "true").toLowerCase() === "false" ? "false" : "true"}
                    onChange={(e) => setEnv({ ...env, PER_TRADE_AUTO_CUT: e.target.value })}
                    className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                  >
                    <option value="true">Enabled</option>
                    <option value="false">Disabled (Off)</option>
                  </select>
                </div>
                <div className="space-y-1.5">
                  <Label>Per-Lot SL (₹, 0 = Off)</Label>
                  <Input
                    type="number"
                    min={0}
                    step={50}
                    disabled={String(env.PER_TRADE_AUTO_CUT || "true").toLowerCase() === "false"}
                    value={env.PER_TRADE_LOSS_LIMIT ?? "750"}
                    onChange={(e) => setEnv({ ...env, PER_TRADE_LOSS_LIMIT: e.target.value })}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label>Per-Lot SL (%, 0 = Off)</Label>
                  <Input
                    type="number"
                    min={0}
                    step={1}
                    disabled={String(env.PER_TRADE_AUTO_CUT || "true").toLowerCase() === "false"}
                    value={env.PER_TRADE_LOSS_PCT ?? "0"}
                    onChange={(e) => setEnv({ ...env, PER_TRADE_LOSS_PCT: e.target.value })}
                  />
                </div>
              </div>

              <div className="border-t border-border/50 pt-4 space-y-2.5">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <div className="space-y-1.5">
                    <Label>Capital Per 1 Lot (₹, 0 = Off)</Label>
                    <Input
                      type="number"
                      min={0}
                      step={1000}
                      value={env.CAPITAL_PER_LOT ?? "25000"}
                      onChange={(e) => setEnv({ ...env, CAPITAL_PER_LOT: e.target.value })}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label>Hard Max Lots (0 = By Capital)</Label>
                    <Input
                      type="number"
                      min={0}
                      step={1}
                      value={env.MAX_LOTS_CAP ?? "0"}
                      onChange={(e) => setEnv({ ...env, MAX_LOTS_CAP: e.target.value })}
                    />
                  </div>
                </div>
                <p className="text-[11px] text-muted-foreground">
                  {Number(env.CAPITAL_PER_LOT ?? 25000) <= 0 && Number(env.MAX_LOTS_CAP ?? 0) <= 0
                    ? "Lot Cap Auto-Trim is Off (0) — no excess lots will be squared off."
                    : (
                      <>
                        {Number(env.CAPITAL_PER_LOT ?? 25000) > 0
                          ? <>Allows <strong>1 lot per ₹{Number(env.CAPITAL_PER_LOT ?? 25000).toLocaleString("en-IN")}</strong> capital (min 1 lot).</>
                          : <>Hard lot cap active.</>}
                        {Number(env.MAX_LOTS_CAP ?? 0) > 0
                          ? ` Capped at ${env.MAX_LOTS_CAP} lot(s) max.`
                          : " Example: ₹15k–₹49k = 1 lot max, ₹50k = 2 lots max."}
                        {" "}Excess open lots are squared off automatically. Set both to <strong>0</strong> to disable.
                      </>
                    )}
                </p>
              </div>
            </CardContent>
          </Card>

          <Card className="border-emerald-500/25">
            <CardHeader className="py-3 px-4 border-b border-emerald-500/15 bg-emerald-500/5">
              <CardTitle className="text-sm font-bold text-emerald-500">Target / Profit Booking</CardTitle>
            </CardHeader>
            <CardContent className="p-4 grid grid-cols-1 sm:grid-cols-3 gap-4 items-end text-xs">
              <div className="space-y-1.5">
                <Label>Target Mode</Label>
                <select
                  value={String(env.PER_TRADE_TARGET_AUTO || "false").toLowerCase() === "true" ? "true" : "false"}
                  onChange={(e) => setEnv({ ...env, PER_TRADE_TARGET_AUTO: e.target.value })}
                  className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                >
                  <option value="false">Open (Trail Runner · Off)</option>
                  <option value="true">Fixed Per-Lot Target</option>
                </select>
              </div>
              {String(env.PER_TRADE_TARGET_AUTO || "false").toLowerCase() === "true" ? (
                <>
                  <div className="space-y-1.5">
                    <Label>Per-Lot Target (₹, 0 = Off)</Label>
                    <Input
                      type="number"
                      min={0}
                      step={50}
                      value={env.PER_TRADE_TARGET_LIMIT ?? "1350"}
                      onChange={(e) => setEnv({ ...env, PER_TRADE_TARGET_LIMIT: e.target.value })}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label>Per-Lot Target (%, 0 = Off)</Label>
                    <Input
                      type="number"
                      min={0}
                      step={1}
                      value={env.PER_TRADE_TARGET_PCT ?? "16"}
                      onChange={(e) => setEnv({ ...env, PER_TRADE_TARGET_PCT: e.target.value })}
                    />
                  </div>
                </>
              ) : (
                <div className="sm:col-span-2 h-9 flex items-center px-3 rounded-md border border-emerald-500/20 bg-background/60 text-xs font-mono text-emerald-500 font-semibold">
                  Target Open — Winners trail freely with 1m 200-EMA
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "broker" && (
        <div className="space-y-4">
        <Card>
          <CardHeader className="py-3 px-4 border-b border-border/60 flex flex-row items-center justify-between">
            <CardTitle className="text-sm font-bold">Broker &amp; Telegram Credentials</CardTitle>
            <Button size="sm" onClick={() => void saveCreds()} disabled={savingCreds} className="h-8 text-xs font-bold">
              {savingCreds ? "Saving..." : "Save Credentials"}
            </Button>
          </CardHeader>
          <CardContent className="p-4 space-y-3 text-xs">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div className="space-y-1">
                <Label>Kotak UCC</Label>
                <Input placeholder="Keep current" value={creds.NEO_UCC} onChange={(e) => setCreds({ ...creds, NEO_UCC: e.target.value })} />
              </div>
              <div className="space-y-1">
                <Label>Mobile Number</Label>
                <Input placeholder="+91..." value={creds.NEO_MOBILE_NUMBER} onChange={(e) => setCreds({ ...creds, NEO_MOBILE_NUMBER: e.target.value })} />
              </div>
              <div className="sm:col-span-2 space-y-1">
                <Label>Kotak Consumer Key</Label>
                <Input type="password" placeholder="Keep current or paste new" value={creds.NEO_CONSUMER_KEY} onChange={(e) => setCreds({ ...creds, NEO_CONSUMER_KEY: e.target.value })} />
              </div>
              <div className="space-y-1">
                <Label>Kotak MPIN</Label>
                <Input type="password" placeholder="Keep current" value={creds.NEO_MPIN} onChange={(e) => setCreds({ ...creds, NEO_MPIN: e.target.value })} />
              </div>
              <div className="space-y-1">
                <Label>TOTP Secret</Label>
                <Input type="password" placeholder="Keep current" value={creds.NEO_TOTP_SECRET} onChange={(e) => setCreds({ ...creds, NEO_TOTP_SECRET: e.target.value })} />
              </div>
            </div>
            <div className="pt-3 border-t border-border/50 grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div className="space-y-1">
                <Label>Telegram Bot Token</Label>
                <Input type="password" placeholder="Keep current or paste token" value={creds.TELEGRAM_BOT_TOKEN} onChange={(e) => setCreds({ ...creds, TELEGRAM_BOT_TOKEN: e.target.value })} />
              </div>
              <div className="space-y-1">
                <div className="flex items-center justify-between">
                  <Label>Telegram Chat ID</Label>
                  <button
                    type="button"
                    onClick={() => void runAction("detect_chat_id", { bot_token: creds.TELEGRAM_BOT_TOKEN })}
                    className="text-[11px] font-semibold text-primary hover:underline cursor-pointer"
                  >
                    Detect Chat ID
                  </button>
                </div>
                <Input placeholder="Keep current" value={creds.TELEGRAM_CHAT_ID} onChange={(e) => setCreds({ ...creds, TELEGRAM_CHAT_ID: e.target.value })} />
                {detectedChats.length > 0 && (
                  <div className="pt-1 space-y-1">
                    <div className="text-[10px] font-semibold text-muted-foreground">Select detected chat:</div>
                    <div className="flex flex-wrap gap-1.5">
                      {detectedChats.map((ch) => (
                        <button
                          key={ch.id}
                          type="button"
                          onClick={() => setCreds((c) => ({ ...c, TELEGRAM_CHAT_ID: ch.id }))}
                          className={cn(
                            "px-2 py-1 rounded-md border text-[11px] font-medium cursor-pointer transition-colors",
                            creds.TELEGRAM_CHAT_ID === ch.id
                              ? "bg-primary/15 border-primary text-primary font-bold"
                              : "bg-muted/40 border-border hover:bg-muted text-foreground"
                          )}
                        >
                          {ch.label} · {ch.id}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </div>
          </CardContent>
        </Card>

        <Card className="border-amber-500/30">
          <CardHeader className="py-3 px-4 border-b border-border/60 flex flex-row items-center justify-between gap-2">
            <div>
              <CardTitle className="text-sm font-bold">New User Onboarding — Essential Settings &amp; Cautions</CardTitle>
              <p className="text-[11px] text-muted-foreground mt-0.5">
                Confirm your safety limits, active strategies, and manual-trade protection right after adding Broker &amp; Telegram.
              </p>
            </div>
            <Button size="sm" onClick={() => void save()} disabled={saving} className="h-8 text-xs font-bold shrink-0">
              {saving ? "Saving..." : "Save Onboarding Settings"}
            </Button>
          </CardHeader>
          <CardContent className="p-3 space-y-3 text-[11px]">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
              <div className="space-y-1.5">
                <Label>Trading Mode</Label>
                <select
                  value={env.TRADING_MODE || "paper"}
                  onChange={(e) => setEnv({ ...env, TRADING_MODE: e.target.value })}
                  className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                >
                  <option value="paper">Paper (Recommended First)</option>
                  <option value="live">Live (Real Money)</option>
                </select>
              </div>
              <div className="space-y-1.5">
                <Label>Per-Lot SL Auto-Cut</Label>
                <select
                  value={String(env.PER_TRADE_AUTO_CUT || "true").toLowerCase() === "false" ? "false" : "true"}
                  onChange={(e) => setEnv({ ...env, PER_TRADE_AUTO_CUT: e.target.value })}
                  className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
                >
                  <option value="true">Enabled (Recommended)</option>
                  <option value="false">Disabled (Off)</option>
                </select>
              </div>
              <div className="space-y-1.5">
                <Label>Max Daily Loss (₹)</Label>
                <Input
                  type="number"
                  min={0}
                  step={500}
                  value={env.MAX_DAILY_LOSS ?? "0"}
                  onChange={(e) => setEnv({ ...env, MAX_DAILY_LOSS: e.target.value })}
                />
              </div>
              <div className="space-y-1.5">
                <Label>Capital Per Lot (₹)</Label>
                <Input
                  type="number"
                  min={0}
                  step={5000}
                  value={env.CAPITAL_PER_LOT ?? "50000"}
                  onChange={(e) => setEnv({ ...env, CAPITAL_PER_LOT: e.target.value })}
                />
              </div>
              <div className="space-y-1.5">
                <Label>Active Strategies (Per-Index · Paper by default)</Label>
                <div className="grid grid-cols-1 gap-1.5 pt-1">
                  {strategyCatalog.map((item) => (
                    <div key={item.id} className="flex items-center justify-between gap-2 rounded-md border border-border/60 bg-muted/20 px-2.5 py-1.5">
                      <span className="text-xs font-semibold">{item.name}</span>
                      {renderStrategyPill(item.id)}
                    </div>
                  ))}
                  <div className="flex items-center justify-between gap-2 rounded-md border border-border/60 bg-muted/20 px-2.5 py-1.5">
                    <span className="text-xs font-semibold">SS3 Swing (Chartink · Equity)</span>
                    <div className="inline-flex rounded-lg border border-border/70 bg-muted/40 p-0.5 text-[11px] font-bold">
                      {(["paper", "live"] as const).map((opt) => (
                        <button
                          key={opt}
                          type="button"
                          disabled={swingSaving}
                          onClick={() => void updateSwingMode(opt)}
                          className={cn(
                            "rounded-md px-2.5 py-0.5 uppercase tracking-wider transition",
                            swingMode === opt
                              ? opt === "live"
                                ? "bg-rose-600 text-white"
                                : "bg-emerald-600 text-white"
                              : "text-muted-foreground hover:text-foreground"
                          )}
                        >
                          {opt}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <div className="border-t border-border/50 pt-3 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <Label className="flex items-center gap-1.5">
                  <span>Manual Trade Setup (No Manual Trades)</span>
                  <span className={cn(
                    "text-[10px] px-1.5 py-0.5 rounded-md border font-semibold",
                    String(env.NO_MANUAL_TRADES || "true").toLowerCase() === "false"
                      ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-500"
                      : "border-amber-500/40 bg-amber-500/10 text-amber-500"
                  )}>
                    {String(env.NO_MANUAL_TRADES || "true").toLowerCase() === "false" ? "Allowed" : "Protected"}
                  </span>
                </Label>
              </div>
              <select
                value={String(env.NO_MANUAL_TRADES || "true").toLowerCase() === "false" ? "false" : "true"}
                onChange={(e) => {
                  const next = e.target.value
                  if (next === "false") {
                    const istNow = new Date(new Date().toLocaleString("en-US", { timeZone: "Asia/Kolkata" }))
                    const day = istNow.getDay()
                    const mins = istNow.getHours() * 60 + istNow.getMinutes()
                    if (day >= 1 && day <= 5 && mins >= 9 * 60 + 14 && mins <= 15 * 60 + 35) {
                      toast.error("Locked during live market hours (09:14–15:35 IST) — cannot disable while market is open.")
                      return
                    }
                    const typed = window.prompt("Disabling No Manual Trades removes auto square-off protection.\nType exact phrase to confirm: ALLOW MANUAL TRADES")
                    if ((typed || "").trim() !== "ALLOW MANUAL TRADES") {
                      toast.error("Confirmation mismatch — No Manual Trades remains active.")
                      return
                    }
                    setNoManualUnlock("ALLOW MANUAL TRADES")
                  } else {
                    setNoManualUnlock("")
                  }
                  setEnv({ ...env, NO_MANUAL_TRADES: next })
                }}
                className="w-full h-8 rounded-md border border-input bg-background px-2.5 py-0 text-[11px] font-semibold"
              >
                <option value="true">Block &amp; Auto Square-Off (Recommended Default)</option>
                <option value="false">Allowed (Manual Scalp Terminal Enabled)</option>
              </select>
              <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-[11px] text-muted-foreground space-y-1">
                <p className="font-semibold text-amber-500">Caution &amp; Why This Exists:</p>
                <p>
                  <strong>No Manual Trades</strong> is ON by default so impulse/revenge trades or accidental Kotak Neo app orders cannot drain your algo&apos;s daily loss budget — any non-algo position on Kotak is <strong>auto squared-off</strong> within seconds.
                  It locks during market hours (<code>09:14–15:35 IST</code>) and requires typing <code>ALLOW MANUAL TRADES</code> to disable.
                </p>
              </div>
            </div>
          </CardContent>
        </Card>
        </div>
      )}

      {tab === "system" && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <Card>
            <CardHeader className="py-3 px-4 border-b border-border/60">
              <CardTitle className="text-sm font-bold flex items-center gap-2">
                <Activity className="size-4 text-emerald-500" />
                System Health
              </CardTitle>
            </CardHeader>
            <CardContent className="p-4 space-y-2">
              {checks.map((c, i) => (
                <div key={i} className="flex items-start gap-2 p-2.5 rounded-lg border border-border/60 bg-muted/20 text-xs">
                  {c.status === "ok" ? (
                    <CheckCircle2 className="size-4 text-emerald-500 shrink-0 mt-0.5" />
                  ) : (
                    <XCircle className="size-4 text-amber-500 shrink-0 mt-0.5" />
                  )}
                  <div>
                    <div className="font-bold">{c.name}</div>
                    <div className="text-[11px] text-muted-foreground">{c.detail}</div>
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="py-3 px-4 border-b border-border/60">
              <CardTitle className="text-sm font-bold">Diagnostics &amp; Reset</CardTitle>
            </CardHeader>
            <CardContent className="p-4 space-y-4">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                <Button variant="outline" size="sm" className="text-xs" onClick={() => void runAction("login")}>
                  Test Kotak
                </Button>
                <Button variant="outline" size="sm" className="text-xs" onClick={() => void runAction("test_telegram")}>
                  Test Telegram
                </Button>
                <Button variant="outline" size="sm" className="text-xs" onClick={() => void runAction("test_order_roundtrip")}>
                  Test Buy &amp; Sell (Mock)
                </Button>
                <div className="flex items-center gap-1.5">
                  <Input
                    type="date"
                    value={replayDate}
                    onChange={(e) => setReplayDate(e.target.value)}
                    className="h-8 text-xs font-mono w-[135px]"
                  />
                  <Button
                    variant="outline"
                    size="sm"
                    className="text-xs flex-1"
                    onClick={() => void runAction("replay_today_midpoint", { date: replayDate, interval_sec: 5, hit_broker: true })}
                  >
                    Replay Day (5s/bar)
                  </Button>
                </div>
                <Button variant="outline" size="sm" className="text-xs" onClick={() => void runAction("reset_risk")}>
                  Reset Risk Lock
                </Button>
              </div>
              <div className="pt-3 border-t border-border/60 space-y-2">
                <div className="text-xs font-bold text-destructive">Factory Reset</div>
                <p className="text-[11px] text-muted-foreground">
                  Clears Kotak &amp; Telegram credentials, PIN, daily account balances, trade history, orders, logs, and cached broker state for a completely clean slate.
                </p>
                <div className="flex flex-col sm:flex-row gap-2 pt-1">
                  <Input
                    value={confirmClientId}
                    onChange={(e) => setConfirmClientId(e.target.value)}
                    placeholder="Enter Kotak Client ID (UCC) to confirm (or RESET)"
                    className="h-8 text-xs sm:max-w-xs"
                  />
                  <Button
                    variant="destructive"
                    size="sm"
                    className="text-xs h-8 shrink-0"
                    disabled={!confirmClientId.trim()}
                    onClick={() => void fullReset()}
                  >
                    Full Reset (Clean Slate)
                  </Button>
                </div>
              </div>
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  )
}
