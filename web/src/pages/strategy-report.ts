export type Daily = {
  date: string
  mode: string
  strategy_id?: string
  symbol?: string
  pnl_rs: number
  trades: number
  wins: number
}

export function summarize(days: Daily[]) {
  const trades = days.reduce((sum, d) => sum + d.trades, 0)
  const wins = days.reduce((sum, d) => sum + d.wins, 0)
  const net = days.reduce((sum, d) => sum + Math.round(d.pnl_rs * 100), 0) / 100
  return { trades, wins, net, winRate: trades ? Math.round(wins / trades * 1000) / 10 : 0 }
}


export function compactPnl(value: number) {
  const n = Math.abs(value)
  const [scale, suffix] = n >= 9995000 ? [10000000, "Cr"] :
    n >= 99950 ? [100000, "L"] : n >= 1000 ? [1000, "K"] : [1, ""]
  const amount = Number((n / scale).toFixed(scale === 1 ? 0 : 1))
  return (value < 0 ? "−" : value > 0 ? "+" : "") + "₹" + amount + suffix
}
