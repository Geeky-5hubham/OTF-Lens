import * as React from 'react'
import { BarChart3, Table2 } from 'lucide-react'
import { echarts, type EChartsCoreOption } from '@/lib/echarts'
import { useUiStore } from '@/stores'
import { Button } from '@/components/ui/button'
import { Card, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { formatNumber } from '@/lib/utils'

export interface ChartTheme { fg: string; muted: string; border: string; bg: string; palette: string[] }

function cssColor(name: string, fallback: string): string {
  if (typeof document === 'undefined') return fallback
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  const m = /^(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)%\s+(\d+(?:\.\d+)?)%$/.exec(raw)
  return m ? `hsl(${m[1]}, ${m[2]}%, ${m[3]}%)` : fallback
}

export function useChartTheme(): ChartTheme {
  const theme = useUiStore((s) => s.theme)
  return React.useMemo(() => {
    const dark = theme !== 'light'
    return {
      fg: cssColor('--foreground', dark ? '#e5e7eb' : '#111827'),
      muted: cssColor('--muted-foreground', '#6b7280'),
      border: cssColor('--border', '#d1d5db'),
      bg: cssColor('--card', dark ? '#111827' : '#ffffff'),
      palette: theme === 'contrast'
        ? ['#ffff55', '#55ffff', '#ff77ff', '#77ff77', '#ffaa44', '#ff6666', '#aaaaff']
        : ['#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6', '#06b6d4', '#ec4899', '#84cc16'],
    }
  }, [theme])
}

export function Chart({ option, height = 280, ariaLabel, onEvents }: { option: EChartsCoreOption; height?: number; ariaLabel: string; onEvents?: Record<string, (p: unknown) => void> }) {
  const ref = React.useRef<HTMLDivElement>(null)
  const chart = React.useRef<ReturnType<typeof echarts.init> | null>(null)
  const t = useChartTheme()
  const eventsRef = React.useRef(onEvents)
  eventsRef.current = onEvents

  React.useEffect(() => {
    if (!ref.current) return
    const c = echarts.init(ref.current, undefined, { renderer: 'canvas' })
    chart.current = c
    c.on('click', (p: unknown) => eventsRef.current?.click?.(p))
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => c.resize()) : null
    ro?.observe(ref.current)
    return () => {
      ro?.disconnect()
      c.dispose()
      chart.current = null
    }
  }, [])

  React.useEffect(() => {
    chart.current?.setOption({
      color: t.palette,
      backgroundColor: 'transparent',
      textStyle: { color: t.fg },
      animation: !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches,
      ...option,
    }, true)
  }, [option, t])

  return <div ref={ref} role="img" aria-label={ariaLabel} style={{ height, width: '100%' }} />
}

export interface ChartTable { headers: string[]; rows: (string | number | null)[][] }

/** A chart with a mandatory text summary and a data-table alternative (accessible fallback). */
export function ChartCard({ title, description, option, table, summary, height = 280, onEvents, actions, empty }: {
  title: string
  description?: string
  option: EChartsCoreOption
  table: ChartTable
  summary: string
  height?: number
  onEvents?: Record<string, (p: unknown) => void>
  actions?: React.ReactNode
  empty?: boolean
}) {
  const [asTable, setAsTable] = React.useState(false)
  const id = React.useId()
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>{title}</CardTitle>
          {description && <CardDescription>{description}</CardDescription>}
        </div>
        <div className="flex items-center gap-1">
          {actions}
          <Button size="sm" variant="outline" aria-pressed={asTable} aria-controls={id} onClick={() => setAsTable((v) => !v)}>
            {asTable ? <BarChart3 className="h-3.5 w-3.5" /> : <Table2 className="h-3.5 w-3.5" />}
            {asTable ? 'Show chart' : 'Show data table'}
          </Button>
        </div>
      </CardHeader>
      <div id={id} className="p-3">
        {empty ? (
          <p className="py-10 text-center text-sm text-muted-foreground">No data for the current filters.</p>
        ) : asTable ? (
          <div className="max-h-[320px] overflow-auto">
            <table className="w-full text-xs" aria-label={`${title} data`}>
              <thead className="sticky top-0 bg-muted"><tr>{table.headers.map((h) => <th key={h} scope="col" className="px-2 py-1.5 text-left font-semibold">{h}</th>)}</tr></thead>
              <tbody>
                {table.rows.map((r, i) => (
                  <tr key={i} className="border-b last:border-0">
                    {r.map((c, j) => <td key={j} className="px-2 py-1 tabular-nums">{typeof c === 'number' ? formatNumber(c) : (c ?? '—')}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Chart option={option} height={height} ariaLabel={`${title}: ${summary}`} onEvents={onEvents} />
        )}
        <p className="mt-2 text-[11px] text-muted-foreground" data-testid="chart-summary">{summary}</p>
      </div>
    </Card>
  )
}
