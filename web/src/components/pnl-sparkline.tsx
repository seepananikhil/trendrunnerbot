type Point = [string, number]

export function PnlSparkline({
  curve,
  height = 38,
}: {
  curve?: Point[] | null
  height?: number
}) {
  if (!Array.isArray(curve) || curve.length < 2) return null
  const vals = curve.map((p) => Number(p[1]) || 0)
  const minV = Math.min(0, ...vals)
  const maxV = Math.max(0, ...vals)
  const span = Math.max(1, maxV - minV)
  const W = 260
  const H = height
  const padY = 4

  const xAt = (i: number) => (i / (curve.length - 1)) * W
  const yAt = (v: number) => padY + ((maxV - v) / span) * (H - padY * 2)
  const zeroY = yAt(0)

  const linePts = curve.map((p, i) => `${xAt(i).toFixed(1)},${yAt(Number(p[1]) || 0).toFixed(1)}`).join(" ")
  const areaPath = `M 0,${zeroY.toFixed(1)} L ${linePts.replace(/ /g, " L ")} L ${W},${zeroY.toFixed(1)} Z`
  const last = vals[vals.length - 1]
  const peak = Math.max(...vals)
  const low = Math.min(...vals)
  const stroke = last >= 0 ? "#10b981" : "#f43f5e"
  const fill = last >= 0 ? "rgba(16,185,129,0.16)" : "rgba(244,63,94,0.16)"

  const fmtShort = (v: number) => {
    const sign = v > 0 ? "+" : v < 0 ? "−" : ""
    const abs = Math.abs(v)
    return abs >= 1000 ? `${sign}₹${(abs / 1000).toFixed(1)}k` : `${sign}₹${Math.round(abs)}`
  }

  return (
    <div className="space-y-0.5 pt-1">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full overflow-visible" style={{ height }}>
        <line x1={0} x2={W} y1={zeroY} y2={zeroY} stroke="currentColor" strokeOpacity={0.18} strokeDasharray="3 3" strokeWidth={1} />
        <path d={areaPath} fill={fill} />
        <polyline points={linePts} fill="none" stroke={stroke} strokeWidth={1.6} strokeLinejoin="round" strokeLinecap="round" />
        <circle cx={xAt(curve.length - 1)} cy={yAt(last)} r={2.4} fill={stroke} />
      </svg>
      <div className="flex items-center justify-between text-[9px] font-mono text-muted-foreground">
        <span>{curve[0][0]}</span>
        <span>
          <span className="text-emerald-500">Pk {fmtShort(peak)}</span>
          <span className="mx-1 opacity-40">·</span>
          <span className={low < 0 ? "text-rose-500" : ""}>Lo {fmtShort(low)}</span>
        </span>
        <span>{curve[curve.length - 1][0]}</span>
      </div>
    </div>
  )
}
