import { useContext, useState, type CSSProperties } from 'react'

import type { Block, ChartSeries } from '../api/types'
import { MissingValues } from './DataBlocks'
import { LinkControl } from './LinkControl'
import { PagesContext } from './pages'
import './Chart.css'

type ChartBlock = Extract<Block, { block: 'chart' }>
type Series = ChartSeries & { colour: number; decimals: boolean; values: string[] }

function number(given: number, decimals = false) {
  // A sum of fractions carries noise after its fifteenth digit, and minus zero is zero.
  const value = Number(given.toPrecision(15)) + 0
  // Keep the significant digits even when the ordinary two places would say zero.
  if (Math.abs(value) >= 1e18 || value && Math.abs(value) < 1e-10) return String(value).replace(/^-/, '−')
  return value.toLocaleString('en-US', {
    minimumFractionDigits: decimals ? 2 : 0, maximumFractionDigits: 20,
  }).replace('-', '−')
}

function scale(points: number[], line: boolean) {
  // Normalize only at the limits of floating point, where a step can underflow or a span overflow.
  const extent = Math.max(...points.map(Math.abs))
  const unitScale = extent && (extent < 1e-290 || extent > 1e290) ? extent : 1
  const high = Math.max(0, ...points) / unitScale
  const min = Math.min(...points) / unitScale
  const low = line && min < high && min > high / 2 ? min : Math.min(0, min)
  // Work in multiples of the step. Tick labels should not accumulate rounding errors.
  const target = (high - low) / 4 || 1
  const unit = 10 ** Math.floor(Math.log10(target))
  const step = [1, 2, 5, 10].find(n => n * unit >= target)! * unit
  const bottom = Math.floor(low / step)
  const top = Math.max(bottom + 1, Math.ceil(high / step))
  const place = (value: number) => (value / unitScale / step - bottom) / (top - bottom)
  const values = Array.from({ length: top - bottom + 1 }, (_, i) =>
    Number(((bottom + i) * step * unitScale).toPrecision(15)))
  // One long number puts the whole axis in powers of ten.
  const crowded = values.some(value => number(value).length > 10)
  const ticks = values.map((value, i) => ({
    at: i / (top - bottom), value,
    label: crowded && value ? value.toExponential().replace(/^-/, '−') : number(value),
  }))
  return { place, ticks, unitScale, left: Math.min(0, min), right: high }
}

function key(colour: number, line = false) {
  if (line) return <svg className="dui-chart-key" data-series={colour} aria-hidden="true">
    <polyline points="0,2 36,2" />
  </svg>
  return <i className="dui-chart-key" data-series={colour} aria-hidden="true" />
}

function Plot({ kind, series, categories, axis, aligned, timed }: {
  kind: ChartBlock['kind']
  series: Series[]
  categories: string[]
  axis: ReturnType<typeof scale>
  aligned: boolean
  timed: boolean
}) {
  const { place, ticks } = axis
  const n = categories.length
  const columns = kind === 'bar'
  const long = categories.some(name => name.length > 7)
  const stride = Math.ceil(n / (long ? 6 : 12))
  const dense = n > 12
  const [first] = series
  const points = series.flatMap(one => one.points.flatMap((value, i) =>
    value == null ? [] : [{ value, i, one }]))
  const max = Math.max(...points.map(p => p.value))
  const peaks = points.filter(p => p.value === max)
  const peak = peaks[0]
  const last = points.filter(p => p.i === n - 1)
  const describe = ({ one, i }: typeof points[number]) =>
    <><b>{one.values[i]}</b>{series.length > 1 && ', ' + one.label} {timed ? 'on' : 'for'} {categories[i]}</>
  const showValues = series.length === 1 && !dense
  const gutter = Math.max(56, ...ticks.map(tick => tick.label.length * 8 + 10))
  return (
    <div className="dui-chart-graph" data-aligned={aligned || undefined} style={{ '--dui-axis': gutter + 'px' } as CSSProperties}>
      {dense && peak && <p className="dui-chart-summary">
        <span>Highest: {peaks.length > 3 ? <><b>{peak.one.values[peak.i]}</b>, reached {peaks.length} times</> : describe(peak)}</span>
        {timed && last.map(point => <span key={point.one.colour}>Latest: {describe(point)}</span>)}
      </p>}
      <div className="dui-chart-plot" aria-hidden="true">
        {ticks.map(({ value, at, label }) => (
          <div className="dui-chart-grid" key={at} data-zero={value === 0 || undefined} style={{ bottom: at * 100 + '%' }}>
            <span>{label}</span>
          </div>
        ))}
        {columns ? categories.map((_, i) => (
          <div className="dui-chart-group" key={i}>
            {series.map(one => {
              const value = one.points[i]
              const bottom = place(Math.min(0, value ?? 0))
              const top = place(Math.max(0, value ?? 0))
              const marked = dense && (peak?.one === one && peak.i === i || i === n - 1 && one === first)
              return <div key={one.colour} data-series={one.colour} className="dui-chart-column">
                {!!value && <i className="dui-chart-bar" style={{ bottom: bottom * 100 + '%', height: (top - bottom) * 100 + '%' }} />}
                {(showValues || marked) && <b data-under={(value ?? 0) < 0 || undefined}
                  style={(value ?? 0) < 0 ? { top: (1 - bottom) * 100 + '%' } : { bottom: top * 100 + '%' }}>{one.values[i]}</b>}
              </div>
            })}
          </div>
        )) : series.map(one => {
          const segments: { x: number; y: number }[][] = []
          const dots = one.points.map((value, i) => {
            if (value == null) return null
            const x = (i + 0.5) * 100 / n
            const y = 100 * place(value)
            const before = one.points[i - 1]
            const after = one.points[i + 1]
            if (before == null) segments.push([])
            segments.at(-1)!.push({ x, y: 100 - y })
            if (n > 14 && (before != null || after != null)) return null
            const under = y >= 20 && (before == null || before > value) && (after == null || after > value)
            return <span key={i} className="dui-chart-dot" style={{ left: x + '%', bottom: y + '%' }}>
              {showValues && <b data-under={under || undefined}>{one.values[i]}</b>}
            </span>
          })
          const baseline = 100 * (1 - place(0))
          const paths = segments.map(segment => {
            const points = segment.map(p => p.x + ',' + p.y).join(' ')
            const area = [segment[0]!.x + ',' + baseline, points, segment.at(-1)!.x + ',' + baseline].join(' ')
            return { points, area }
          })
          return <div key={one.colour} data-series={one.colour}>
            <svg viewBox="0 0 100 100" preserveAspectRatio="none">
              {kind === 'area' && paths.map((path, i) => <polygon key={i} points={path.area} />)}
              {paths.map((path, i) => <polyline key={i} points={path.points} />)}
            </svg>
            {dots}
          </div>
        })}
      </div>
      <div className="dui-chart-categories" aria-hidden="true"
        style={{ '--dui-stride': stride, '--dui-phone-stride': stride * (long ? 3 : 2) } as CSSProperties}>
        {categories.map((name, i) => {
          const offset = (n - 1 - i) / stride
          return <span key={i} data-skip={!!(offset % (long ? 3 : 2)) || undefined}>{Number.isInteger(offset) && <span>{name}</span>}</span>
        })}
      </div>
    </div>
  )
}

export function Chart({ kind, title, categories, series, categoryLabel, valueLabel }: ChartBlock) {
  const { snapshot } = useContext(PagesContext)
  const options = snapshot?.chartOptions
  const [expanded, setExpanded] = useState(false)
  const n = categories.length
  if (!n || !series.length) return <><p className="dim">No values yet.</p><MissingValues /></>
  const lines = series.map((one, index) => {
    const decimals = one.points.some(value => value != null && !Number.isInteger(value))
    return { ...one, colour: index % 7 + 1, decimals,
      values: one.points.map(value => value == null ? 'Not set' : number(value, decimals)) }
  })
  const points = lines.flatMap(one => one.points).filter(value => value != null)
  const single = n === 1 && points.length > 0
  const line = kind === 'line' || kind === 'area'
  const pie = kind === 'pie'
  const sumOfPoints = points.reduce((sum, value) => sum + value, 0)
  const total = Number.isInteger(sumOfPoints) ? sumOfPoints : Number(sumOfPoints.toPrecision(15))
  const shares = pie && total > 0 && points.every(value => value >= 0)
  const ring = shares && n <= 6 && !single
  const multiple = series.length > 6 && !single && !!points.length
  const prefix = categories[0]!.match(/^(.{0,5}?)\d+$/)?.[1]
  const ordered = options ? options.axis !== 'name' : categories.every(name => /^\d\d:\d\d$/.test(name)) ||
    prefix != null && categories.every(name => name.match(/^(.{0,5}?)\d+$/)?.[1] === prefix)
  const long = lines.some(one => one.values.some(value => value.length > 9))
  const horizontal = !single && !ring && (!points.length || !multiple && (pie ||
    kind === 'bar' && (!ordered && (series.length === 1 || n > 12) || n <= 12 && long)))
  const plot = !horizontal && !ring && !single
  const aligned = plot && !multiple && series.length > 1 && n <= 12
  const compact = plot && kind === 'bar' && n <= 12 && !multiple
  const folded = n > 12 && !expanded
  const axis = scale(points.length ? points : [0], kind === 'line')
  const span = axis.right - axis.left || 1
  const caption = [title || options?.label, valueLabel].filter(Boolean).join(' — ') || 'Chart data'
  const name = (i: number) => {
    const link = options?.links[i]
    return link ? <LinkControl link={link} label={categories[i]} /> : categories[i]
  }
  const track = (i: number) => <span className="dui-chart-track" aria-hidden="true">
    {lines.map(one => {
      const value = (one.points[i] ?? 0) / axis.unitScale
      return <span key={one.colour} data-series={one.colour}>
        {!!value && <i className="dui-chart-bar" style={{
          left: (Math.min(0, value) - axis.left) / span * 100 + '%', width: Math.abs(value) / span * 100 + '%',
        }} />}
      </span>
    })}
    {axis.left < 0 && <i className="dui-chart-origin" style={{ left: -axis.left / span * 100 + '%' }} />}
  </span>
  const stops: Record<string, string> = {}
  let sum = 0
  if (ring) lines[0]!.points.slice(0, -1).forEach((value, i) => {
    sum += value ?? 0
    stops['--dui-share' + (i + 1)] = sum / total * 100 + '%'
  })
  return (
    <figure className="dui-chart" aria-label={title ? undefined : caption}>
      {title && <figcaption><h2 className="dui-section-title">{title}</h2></figcaption>}
      {!points.length && <p className="dui-chart-summary">{options?.empty || 'No values are set.'}</p>}
      {single && <p className="dui-chart-summary">
        <span>Only one {options?.noun || 'category'} so far: {name(0)}. A chart needs two.</span>
      </p>}
      {pie && !single && !ring && points.length > 0 && <p className="dui-chart-summary">Total: {number(total, lines[0]!.decimals)}</p>}
      {plot && !multiple && series.length > 1 && n > 12 && <ul className="dui-chart-legend">
        {lines.map(one => <li key={one.colour}>{key(one.colour, line)}{one.label}</li>)}
      </ul>}
      {plot && (multiple ? <div className="dui-chart-multiple">
        {lines.map((one, i) => <section key={i}>
          <h3>{one.label}</h3>
          <Plot {...{ kind, categories, axis }} series={[one]} aligned={false} timed={options?.axis === 'time'} />
        </section>)}
      </div> : <Plot {...{ kind, categories, axis, aligned }} series={lines} timed={options?.axis === 'time'} />)}
      <div className={ring ? 'dui-chart-pie' : undefined}>
        {ring && <div className="dui-chart-ring" style={stops as CSSProperties}>
          <span><b>{number(total, lines[0]!.decimals)}</b>total</span>
        </div>}
        <table className="dui-chart-data" style={{ '--dui-chart-rows': series.length + 1 } as CSSProperties} data-axis={aligned || undefined} data-bars={horizontal || undefined}
          data-compact={compact || undefined} data-single={single || undefined} data-many={multiple || undefined}>
          <caption>{caption}</caption>
          <thead><tr>
            <th scope="col">{categoryLabel || 'Category'}</th>
            {(horizontal || compact) && <th className="dui-track-cell" aria-hidden="true" />}
            {lines.map((one, j) => <th key={j} scope="col">{!pie && !single && series.length > 1 && key(one.colour, line)}{one.label}</th>)}
            {shares && !single && <th scope="col">Share</th>}
          </tr></thead>
          <tbody>
            {categories.slice(0, folded ? 12 : n).map((_, i) => (
              <tr key={i}>
                <th scope="row">{ring && key(i + 1)}{single ? categories[i] : name(i)}</th>
                {(horizontal || compact) && <td className="dui-track-cell" aria-hidden="true">{track(i)}</td>}
                {lines.map((one, j) => <td key={j} className={one.points[i] == null ? 'dim' : ''}>
                  <span className="dui-chart-series" aria-hidden="true" data-label={one.label}>{!pie && !single && series.length > 1 && key(one.colour, line)}</span>
                  <span>{one.values[i]}</span>
                </td>)}
                {shares && !single && <td><span className="dui-chart-series" aria-hidden="true" data-label="Share" />
                  {lines[0]!.points[i] == null ? 'Not set' : share(lines[0]!.points[i], total)}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {n > 12 && <button className="druks-action-link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? 'Show less' : 'Show ' + (n - 12) + ' more'}
      </button>}
      <MissingValues />
    </figure>
  )
}

function share(value: number, total: number) {
  const percent = value / total * 100
  if (percent > 0 && percent < 1) return '<1%'
  // A slice beside another slice is not the whole.
  return percent > 99 && percent < 100 ? '>99%' : Math.round(percent) + '%'
}
