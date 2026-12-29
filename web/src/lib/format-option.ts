const EXP_MONTHS: Record<string, string> = {
  "1": "Jan", "2": "Feb", "3": "Mar", "4": "Apr", "5": "May", "6": "Jun",
  "7": "Jul", "8": "Aug", "9": "Sep", "O": "Oct", "N": "Nov", "D": "Dec",
}

/** Parse exchange option symbol into readable name + expiry pill. */
export function formatOptionParts(raw: string): { name: string; expiry: string } {
  const s = (raw || "").trim().toUpperCase()
  const w = s.match(/^(NIFTY|BANKNIFTY|FINNIFTY|MIDCPNIFTY|SENSEX|BANKEX)(\d{2})([1-9OND])(\d{2})(\d{4,6})(CE|PE)$/)
  if (w) {
    return { name: `${w[1]} ${w[5]} ${w[6]}`, expiry: `${w[4]} ${EXP_MONTHS[w[3]] || w[3]}` }
  }
  const m = s.match(/^(NIFTY|BANKNIFTY|FINNIFTY|MIDCPNIFTY|SENSEX|BANKEX)(\d{2})([A-Z]{3})(\d{4,6})(CE|PE)$/)
  if (m) {
    const mon = m[3][0] + m[3].slice(1).toLowerCase()
    return { name: `${m[1]} ${m[4]} ${m[5]}`, expiry: `${mon} '${m[2]}` }
  }
  return { name: raw || "", expiry: "" }
}

/** Short strategy label for card badge clarity. */
export function formatStrategyLabel(raw?: string | null, fallback = "Trend Runner"): string {
  const s = String(raw || "").trim()
  if (!s) return fallback
  const u = s.toUpperCase()
  if (u === "KOTAK_LIVE" || u.includes("KOTAK")) return "Trend Runner"
  if (u.includes("EXPIRY")) return "TR Expiry"
  if (u.includes("MIDPOINT") || u.includes("MID_WICK")) return "50% Midpoint"
  if (u.includes("SWING5")) return "5-Bar Swing"
  if (u.includes("TRAP")) return "VIX Trap"
  if (u.includes("REENTRY")) return "Re-Entry"
  if (u.includes("MANUAL") || u.includes("SCALP")) return "Manual Scalp"
  if (u.includes("TREND_RUNNER") || u.includes("TREND RUNNER") || u.includes("STAGE1")) return "Trend Runner"
  return s.replace(/_/g, " ")
}
