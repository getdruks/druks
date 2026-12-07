import { useContext, useEffect, useId, useRef, useState, type ReactNode } from 'react'

import type {
  Action,
  ChartSeries,
  Fact,
  ImageBlock,
  Link,
  Metric,
  StatusValue,
  SubjectStatusValue,
  TableColumn,
  TableRow,
  Value,
} from '../api/types'
import { RelTime } from '../components/RelTime'
import { phaseLine } from '../lib/phase'
import { useFormatters } from '../lib/preferences'
import { ActionButton } from './Form'
import { LinkControl } from './LinkControl'
import { HasTextFormContext } from './pages'
import { Image, Status } from './RunBlocks'

// The plot's own coordinates. CSS gives it its real size.
const PLOT_WIDTH = 300
const PLOT_HEIGHT = 120
const BAR_GAP = 1

/** One value: of a fact, a metric, a list item, or a table cell. */
export function Datum({ value }: { value: Value }) {
  const hasTextForm = useContext(HasTextFormContext)

  switch (value.value) {
    case 'text':
      return <TextDatum text={value.text} description={value.description} link={value.link} />
    case 'number':
      return (
        <span className={`dui-number mono dui-number-${value.tone}`}>
          {/* Grouped for reading, but never rounded. The operator sees the
              app's exact number. */}
          {value.number.toLocaleString(undefined, { maximumFractionDigits: 20 })}
          {value.unit && <span className="dui-unit dim"> {value.unit}</span>}
        </span>
      )
    case 'status':
      return <Status status={value} />
    case 'subject_status':
      return <SubjectStatus value={value} />
    case 'time':
      if (!value.when) return <span className="dim">{value.empty}</span>
      return (
        <span className="mono dim" title={value.when}>
          <RelTime iso={value.when} />
        </span>
      )
    case 'controls':
      return <Controls controls={value.controls} />
    default: {
      const kind = (value as { value: string }).value
      if (hasTextForm) throw new Error(`this dashboard cannot render a ${kind} value`)
      return (
        <span className="dui-unknown mono" role="alert">
          this dashboard cannot render a {kind} value
        </span>
      )
    }
  }
}

const STOPPED = ['failed', 'cancelled', 'orphaned']
const WORKING = ['scheduled', 'running']

function subjectStatusWord(
  { state, gate, phase, phaseEndsAt }: NonNullable<SubjectStatusValue['status']>,
  working: string,
  timezone: string,
): [string, StatusValue['tone']] {
  if (gate) return ['needs you', 'warning']
  if (state && STOPPED.includes(state)) return [state, 'danger']
  if (state && WORKING.includes(state)) {
    return [phaseLine(phase, phaseEndsAt, timezone) ?? working, 'active']
  }
  return ['idle', 'neutral']
}

/** The state of the work on one subject. It shows the shell's word for the run,
 * the phase of a run that starts or waits, the app's verb while the agent works,
 * when that run started, and the message of a run that stopped. */
function SubjectStatus({ value: { status, working } }: { value: SubjectStatusValue }) {
  const { timezone, absTime } = useFormatters()
  if (!status) return null
  const [label, tone] = subjectStatusWord(status, working, timezone)
  const word = <span className={`dui-status dui-status-${tone}`}>{label}</span>
  if (!status.triggeredAt && !status.failure) return word
  return (
    <span className="dui-value">
      {word}
      {status.triggeredAt && (
        <span className="dui-value-desc dim">
          Started{' '}
          <time dateTime={status.triggeredAt} title={absTime(status.triggeredAt)}>
            <RelTime iso={status.triggeredAt} />
          </time>
        </span>
      )}
      {status.failure && <span className="dui-value-desc dim">{status.failure}</span>}
    </span>
  )
}

function TextDatum({
  text,
  description,
  link,
}: {
  text: string
  description: string
  link: Link | null
}) {
  const name = link ? <LinkControl link={link} label={text} /> : <span>{text}</span>
  if (description) {
    return (
      <span className="dui-value">
        {name}
        <span className="dui-value-desc dim">{description}</span>
      </span>
    )
  }
  return name
}

export function Controls({ controls }: { controls: (Action | Link)[] }) {
  if (controls.length === 0) return null
  return (
    <div className="dui-links">
      {controls.map((control, index) =>
        control.block === 'action' ? (
          <ActionButton key={index} action={control} />
        ) : (
          <LinkControl key={index} link={control} className="dui-action druks-button" />
        ),
      )}
    </div>
  )
}

export function Chart({
  kind,
  title,
  categories,
  series,
  categoryLabel,
  valueLabel,
}: {
  kind: 'line' | 'bar' | 'area' | 'pie'
  title: string
  categories: string[]
  series: ChartSeries[]
  categoryLabel: string
  valueLabel: string
}) {
  const caption = title && <figcaption className="dui-block-title">{title}</figcaption>
  // The same numbers, for a reader who gets no picture.
  const data = (
    <table className="dui-chart-data">
      <caption>{[title, valueLabel].filter(Boolean).join(' — ') || 'chart data'}</caption>
      <thead>
        <tr>
          <th scope="col">{categoryLabel || 'category'}</th>
          {series.map((one) => (
            <th key={one.label} scope="col">
              {one.label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {categories.map((category, index) => (
          <tr key={category}>
            <th scope="row">{category}</th>
            {series.map((one) => (
              <td key={one.label}>{one.points[index] ?? ''}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  )
  if (kind === 'pie') {
    const shares = series[0]?.points ?? []
    const total = shares.reduce((sum, share) => sum + share, 0)
    // Where a part of the whole ends on the unit circle, clockwise from twelve o'clock.
    const edge = (part: number) => {
      const angle = (2 * Math.PI * part) / total
      return `${Math.sin(angle)} ${-Math.cos(angle)}`
    }
    return (
      <figure className="dui-chart" data-kind={kind}>
        {caption}
        <svg className="dui-chart-pie" viewBox="-1 -1 2 2" aria-hidden="true">
          {shares.length === 1 ? (
            <circle className="dui-chart-slice dui-chart-bar-0" r={1} />
          ) : (
            shares.map((share, index) => {
              const start = shares.slice(0, index).reduce((sum, earlier) => sum + earlier, 0)
              const largeArc = share * 2 > total ? 1 : 0
              return (
                <path
                  key={index}
                  className={`dui-chart-slice dui-chart-bar-${index % 4}`}
                  d={`M0 0L${edge(start)}A1 1 0 ${largeArc} 1 ${edge(start + share)}Z`}
                />
              )
            })
          )}
        </svg>
        <div className="dui-chart-legend" aria-hidden="true">
          {categories.map((category, index) => (
            <span key={category} className="dui-chart-key">
              <span className={`dui-chart-swatch dui-chart-bar-${index % 4}`} />
              {category}
              <span className="dui-chart-value">
                {shares[index]?.toLocaleString(undefined, { maximumFractionDigits: 20 })}
              </span>
            </span>
          ))}
        </div>
        {data}
      </figure>
    )
  }
  // One scale for every series, and always through zero. A negative point then
  // reads below the line, not as a shorter bar.
  const points = series.flatMap((one) => one.points)
  const lowest = Math.min(0, ...points)
  const highest = Math.max(0, ...points)
  const span = highest - lowest || 1
  const wide = Math.max(1, categories.length)
  const place = (value: number) => ((highest - value) / span) * PLOT_HEIGHT
  const across = (index: number) => ((index + 0.5) / wide) * PLOT_WIDTH
  const baseline = place(0)
  return (
    <figure className="dui-chart" data-kind={kind}>
      {caption}
      <svg
        className="dui-chart-plot"
        viewBox={`0 0 ${PLOT_WIDTH} ${PLOT_HEIGHT}`}
        preserveAspectRatio="none"
        aria-hidden="true"
      >
        <line x1={0} x2={PLOT_WIDTH} y1={baseline} y2={baseline} className="dui-chart-zero" />
        {series.map((one, rank) => {
          const shape = `dui-chart-bar-${rank % 4}`
          if (kind === 'bar') {
            const width = PLOT_WIDTH / wide / (series.length || 1) - BAR_GAP
            return one.points.map((value, index) => (
              <rect
                key={`${one.label}:${index}`}
                className={`dui-chart-bar ${shape}`}
                x={across(index) - (series.length * (width + BAR_GAP)) / 2 + rank * (width + BAR_GAP)}
                y={Math.min(place(value), baseline)}
                width={Math.max(1, width)}
                height={Math.max(1, Math.abs(baseline - place(value)))}
              />
            ))
          }
          const line = one.points.map((value, index) => `${across(index)},${place(value)}`).join(' ')
          // Markers as well as the line. A line of one point draws no segment
          // and shows nothing.
          const marks = one.points.map((value, index) => (
            <circle
              key={`${one.label}:${index}`}
              className={`dui-chart-mark ${shape}`}
              cx={across(index)}
              cy={place(value)}
              r={2.5}
            />
          ))
          if (kind === 'area') {
            return (
              <g key={one.label}>
                <polygon
                  className={`dui-chart-area ${shape}`}
                  points={`${across(0)},${baseline} ${line} ${across(one.points.length - 1)},${baseline}`}
                />
                {marks}
              </g>
            )
          }
          return (
            <g key={one.label}>
              <polyline className={`dui-chart-line ${shape}`} points={line} />
              {marks}
            </g>
          )
        })}
      </svg>
      <div className="dui-chart-categories" aria-hidden="true">
        {categories.map((category) => (
          <span key={category} className="dui-chart-label mono dim">
            {category}
          </span>
        ))}
      </div>
      {series.length > 1 && (
        <div className="dui-chart-legend" aria-hidden="true">
          {series.map((one, rank) => (
            <span key={one.label} className="dui-chart-key">
              <span className={`dui-chart-swatch dui-chart-bar-${rank % 4}`} />
              {one.label}
            </span>
          ))}
        </div>
      )}
      {data}
    </figure>
  )
}

export function ImageGallery({ title, images }: { title: string; images: ImageBlock[] }) {
  if (!images.length) return null
  return (
    <div className="dui-gallery">
      {title && <h3 className="dui-block-title">{title}</h3>}
      <ul className="dui-gallery-grid">
        {images.map((image) => (
          <li key={image.url}>
            {/* A plain link opens the image in its own tab. The gallery needs no
                focus trap. The keyboard reaches every image. */}
            <a href={image.url} target="_blank" rel="noreferrer" className="dui-gallery-item">
              <Image
                url={image.url}
                alternativeText={image.alternativeText}
                caption={image.caption}
              />
            </a>
          </li>
        ))}
      </ul>
    </div>
  )
}

export function Metrics({ title, metrics }: { title: string; metrics: Metric[] }) {
  if (!metrics.length) return null
  return (
    <div className="dui-metrics">
      {title && <h3 className="dui-block-title">{title}</h3>}
      <dl className="dui-metric-row">
        {metrics.map((metric) => (
          <div key={metric.label} className="dui-metric">
            <dt className="dui-metric-label dim">{metric.label}</dt>
            <dd className="dui-metric-value">
              <Datum value={metric.value} />
            </dd>
            {metric.description && <dd className="dui-metric-desc dim">{metric.description}</dd>}
          </div>
        ))}
      </dl>
    </div>
  )
}

export function Facts({ title, facts }: { title: string; facts: Fact[] }) {
  if (!facts.length) return null
  return (
    <div className="dui-facts">
      {title && <h3 className="dui-block-title">{title}</h3>}
      <dl className="dui-fact-list">
        {facts.map((fact) => (
          <div key={fact.label} className="dui-fact">
            <dt className="dui-fact-label dim">{fact.label}</dt>
            <dd className="dui-fact-value">
              <Datum value={fact.value} />
            </dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

export function Table({
  title,
  columns,
  rows,
  empty,
  select,
  actions,
}: {
  title: string
  columns: TableColumn[]
  rows: TableRow[]
  empty: ReactNode
  select: string
  actions: Action[]
}) {
  const titleId = useId()
  const selectable = Boolean(select)
  const keys = rows.map((row) => row.key)
  const [picked, setPicked] = useState<string[]>([])
  const chosen = picked.filter((key) => keys.includes(key))
  const allBox = useRef<HTMLInputElement>(null)
  const heading = title ? (
    <h3 id={titleId} className="dui-block-title">
      {title}
    </h3>
  ) : null

  useEffect(() => {
    if (!allBox.current) return
    allBox.current.indeterminate = chosen.length > 0 && chosen.length < keys.length
  }, [chosen.length, keys.length])

  const head =
    title || selectable ? (
      <div className="dui-table-head">
        {heading}
        {selectable && (
          <div className="dui-links">
            {actions.map((action, index) => (
              <ActionButton
                key={index}
                action={action}
                values={{ [select]: chosen }}
                disabled={chosen.length === 0}
              />
            ))}
          </div>
        )}
      </div>
    ) : null

  if (rows.length === 0) {
    // Nothing to show and nothing to say about it. A heading over an empty box
    // is worse than no block at all.
    if (!empty) return null
    return (
      <div className="dui-table-block">
        {title ? <div className="dui-table-head">{heading}</div> : null}
        {empty}
      </div>
    )
  }

  function toggle(key: string, on: boolean) {
    setPicked((current) => {
      if (on) return current.includes(key) ? current : [...current, key]
      return current.filter((one) => one !== key)
    })
  }

  return (
    <div className="dui-table-block">
      {head}
      <div className="dui-table-scroll">
        <table className="dui-table" aria-labelledby={title ? titleId : undefined}>
          <thead>
            <tr>
              {selectable && (
                <th className="dui-table-select" scope="col">
                  <input
                    ref={allBox}
                    className="dui-checkbox"
                    type="checkbox"
                    checked={keys.length > 0 && chosen.length === keys.length}
                    onChange={(event) => setPicked(event.target.checked ? keys : [])}
                    aria-label="Select all rows"
                  />
                </th>
              )}
              {columns.map((column) => (
                <th key={column.label} scope="col" data-align={column.align}>
                  {column.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <Row
                key={row.key || index}
                row={row}
                columns={columns}
                selectable={selectable}
                selected={chosen.includes(row.key)}
                onSelect={toggle}
              />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function rowName(row: TableRow): string {
  const first = row.cells[0]
  if (first?.value === 'text') return first.text
  if (first?.value === 'status') return first.label
  return row.key
}

function Row({
  row,
  columns,
  selectable,
  selected,
  onSelect,
}: {
  row: TableRow
  columns: TableColumn[]
  selectable: boolean
  selected: boolean
  onSelect: (key: string, on: boolean) => void
}) {
  const [open, setOpen] = useState(false)
  const span = columns.length + (selectable ? 1 : 0)
  return (
    <>
      <tr data-selected={selected ? 'true' : undefined}>
        {selectable && (
          <td className="dui-table-select">
            <input
              className="dui-checkbox"
              type="checkbox"
              checked={selected}
              onChange={(event) => onSelect(row.key, event.target.checked)}
              aria-label={`Select ${rowName(row)}`}
            />
          </td>
        )}
        {row.cells.map((cell, place) =>
          // The first cell names its row, the way a column header names its column.
          place === 0 ? (
            <th key={place} scope="row" data-align={columns[place]?.align}>
              <Datum value={cell} />
              {row.detail && (
                <button
                  type="button"
                  className="dui-row-more druks-button druks-button--quiet druks-button--compact"
                  aria-expanded={open}
                  onClick={() => setOpen(!open)}
                >
                  {open ? 'Less' : 'More'}
                </button>
              )}
            </th>
          ) : (
            <td key={place} data-align={columns[place]?.align}>
              <Datum value={cell} />
            </td>
          ),
        )}
      </tr>
      {row.detail && open && (
        <tr className="dui-row-detail">
          <td colSpan={span}>{row.detail}</td>
        </tr>
      )}
    </>
  )
}

export function List({ title, items }: { title: string; items: Value[] }) {
  if (!items.length) return null
  return (
    <div className="dui-list-block">
      {title && <h3 className="dui-block-title">{title}</h3>}
      <ul className="dui-list">
        {items.map((item, index) => (
          <li key={index}>
            <Datum value={item} />
          </li>
        ))}
      </ul>
    </div>
  )
}
