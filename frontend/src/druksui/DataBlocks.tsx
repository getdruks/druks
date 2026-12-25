import { PanelRightOpen } from 'lucide-react'
import { useContext, useEffect, useId, useRef, useState, type ReactNode } from 'react'

import type {
  Action,
  ChartSeries,
  Fact,
  ImageBlock,
  Link,
  Menu,
  Metric,
  SubjectStatusValue,
  TableColumn,
  TableRow,
  Value,
} from '../api/types'
import { Markdown } from '../components/Markdown'
import { RelTime } from '../components/RelTime'
import { phaseLine } from '../lib/phase'
import { useFormatters } from '../lib/preferences'
import { workState } from '../lib/states'
import { ActionButton, ActionMenu } from './Form'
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

/** The state of the work on one subject. It shows "Needs you" for an open question.
 * The phase or the app's working word appears above the workflow name and start time.
 * It shows "Failed" with the reason when work stops. Otherwise it shows the default. */
export function SubjectStatus({ value: { status, working, default: fallback }, isInHeader = false }: {
  value: SubjectStatusValue
  isInHeader?: boolean
}) {
  const { timezone } = useFormatters()
  const state = workState(status)
  if (!status || !state || state === 'finished') {
    if (!fallback) return null
    const className = isInHeader ? 'druks-badge druks-badge--tinted' : 'dui-subject-status'
    return <span className={className}>{fallback}</span>
  }

  const { failure, phase, phaseEndsAt, row } = status
  const { label, tone } = {
    waiting: { label: row ? `${row.label} needs you` : 'Needs you', tone: 'warning' },
    stopped: { label: row ? `${row.label} failed` : 'Failed', tone: 'danger' },
    working: { label: working, tone: 'info' },
  }[state]
  if (isInHeader) {
    return <span className={`druks-badge druks-badge--tinted druks-badge--${tone}`}>{label}</span>
  }
  if (state === 'waiting') return <span className="dui-subject-status dui-status-warning">{label}</span>
  if (state === 'stopped') {
    return (
      <span className="dui-value">
        <span className="dui-subject-status dui-status-danger">{label}</span>
        {!row && failure && <span className="dui-value-desc">{failure}</span>}
      </span>
    )
  }
  return (
    <span className="dui-value">
      <span className="dui-subject-status">{phaseLine(phase, phaseEndsAt, timezone) ?? label}</span>
      <WorkflowLine status={status} isInCell />
    </span>
  )
}

export function WorkflowLine({ status, description, isInCell = false }: {
  status?: SubjectStatusValue['status']
  description?: string
  isInCell?: boolean
}) {
  const { absDay, absTime, clockTime } = useFormatters()
  const state = workState(status)
  const { label, triggeredAt, finishedAt } = status ?? {}
  let line: ReactNode = description
  if (label && state === 'working' && triggeredAt) {
    line = (
      <>
        {label} · started{' '}
        <time dateTime={triggeredAt} title={absTime(triggeredAt)}>
          <RelTime iso={triggeredAt} isInWords />
        </time>
      </>
    )
  } else if (label && state === 'finished' && finishedAt) {
    line = (
      <>
        {label} · finished{' '}
        <time dateTime={finishedAt}>{absDay(finishedAt)}, {clockTime(finishedAt)}</time>
      </>
    )
  }
  if (!line) return null
  if (isInCell) return <span className="dui-value-desc">{line}</span>
  return <p className="dui-description">{line}</p>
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

export function Controls({ controls, isInHeader = false }: { controls: (Action | Link | Menu)[]; isInHeader?: boolean }) {
  const linkClass = isInHeader ? 'dui-action druks-button druks-button--compact' : 'dui-action druks-button'
  if (controls.length === 0) return null
  return (
    <div className="dui-links">
      {controls.map((control, index) => {
        switch (control.block) {
          case 'menu':
            return <ActionMenu key={index} menu={control} />
          case 'action':
            // A question of one action must not stay under the action that takes its place.
            return (
              <ActionButton
                key={`${control.operation}:${JSON.stringify(control.arguments)}`}
                action={control}
                isInHeader={isInHeader}
              />
            )
          case 'link': {
            const className = control.tone === 'primary' ? `${linkClass} druks-button--primary` : linkClass
            return <LinkControl key={index} link={control} className={className} />
          }
        }
      })}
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

const TABLE_PAGE_SIZE = 10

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
  const detailId = useId()
  const selectable = Boolean(select)
  const [askedPage, setAskedPage] = useState(1)
  const lastPage = Math.max(1, Math.ceil(rows.length / TABLE_PAGE_SIZE))
  // A fresh read can hold fewer rows than the page that the person is on.
  const page = Math.min(askedPage, lastPage)
  const start = (page - 1) * TABLE_PAGE_SIZE
  const pageRows = rows.slice(start, start + TABLE_PAGE_SIZE)
  const keys = rows.map((row) => row.key)
  const pageKeys = pageRows.map((row) => row.key)
  const [picked, setPicked] = useState<string[]>([])
  const chosen = picked.filter((key) => keys.includes(key))
  const chosenOnPage = pageKeys.filter((key) => chosen.includes(key))
  const [detailKey, setDetailKey] = useState<string>()
  const currentRow =
    pageRows.find((row, index) => row.detail && rowKey(row, start + index) === detailKey) ??
    pageRows.find((row) => row.detail)
  const allBox = useRef<HTMLInputElement>(null)
  const heading = title ? (
    <h3 className="dui-block-title">
      <span id={titleId}>{title}</span> <span>{rows.length}</span>
    </h3>
  ) : null

  useEffect(() => {
    if (allBox.current) {
      allBox.current.indeterminate = chosenOnPage.length > 0 && chosenOnPage.length < pageKeys.length
    }
  }, [chosenOnPage.length, pageKeys.length])

  const pager = lastPage > 1 && (
    <nav className="dui-table-pager" aria-label={title ? `Pages of ${title}` : 'Pages of the table'}>
      <span aria-live="polite">
        {start + 1} to {start + pageRows.length} of {rows.length}
      </span>
      {page > 1 && (
        <button type="button" className="druks-action-link" onClick={() => setAskedPage(page - 1)}>
          Previous
        </button>
      )}
      {page < lastPage && (
        <button type="button" className="druks-action-link" onClick={() => setAskedPage(page + 1)}>
          Next
        </button>
      )}
    </nav>
  )

  const head =
    title || selectable || pager ? (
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
        {pager}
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

  const table = (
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
                    checked={chosenOnPage.length === pageKeys.length}
                    onChange={(event) => {
                      const others = chosen.filter((key) => !pageKeys.includes(key))
                      setPicked(event.target.checked ? [...others, ...pageKeys] : others)
                    }}
                    aria-label="Select all rows"
                  />
                </th>
              )}
              {columns.map((column, index) => (
                <th key={index} scope="col" data-align={column.align}>
                  {column.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {pageRows.map((row, index) => (
              <Row
                key={rowKey(row, start + index)}
                row={row}
                columns={columns}
                selectable={selectable}
                selected={chosen.includes(row.key)}
                onSelect={toggle}
                isCurrent={row === currentRow}
                detailId={detailId}
                onShowDetail={() => setDetailKey(rowKey(row, start + index))}
              />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )

  if (!currentRow) return table
  return (
    <div className="dui-table-with-detail">
      {table}
      <aside id={detailId} className="dui-row-detail druks-panel" aria-label={rowName(currentRow)} aria-live="polite">
        <Markdown source={currentRow.detail} />
      </aside>
    </div>
  )
}

function rowKey(row: TableRow, index: number): string {
  return row.key ? `key:${row.key}` : `index:${index}`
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
  isCurrent,
  detailId,
  onShowDetail,
}: {
  row: TableRow
  columns: TableColumn[]
  selectable: boolean
  selected: boolean
  onSelect: (key: string, on: boolean) => void
  isCurrent: boolean
  detailId: string
  onShowDetail: () => void
}) {
  const name = rowName(row)
  return (
    <tr
      data-selected={selected ? 'true' : undefined}
      aria-current={isCurrent ? 'true' : undefined}
      onClick={(event) => {
        const target = event.target
        const control = target instanceof Element && target.closest('a, button, input, .dui-links')
        if (row.detail && !control) onShowDetail()
      }}
    >
      {selectable && (
        <td className="dui-table-select">
          <input
            className="dui-checkbox"
            type="checkbox"
            checked={selected}
            onChange={(event) => onSelect(row.key, event.target.checked)}
            aria-label={`Select ${name}`}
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
                className="dui-show-detail druks-button druks-button--compact druks-button--icon-only"
                aria-label={name ? `Show details for ${name}` : 'Show row details'}
                aria-controls={detailId}
                onClick={onShowDetail}
              >
                <PanelRightOpen aria-hidden="true" />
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
