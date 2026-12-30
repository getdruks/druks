import { File, ImageIcon, PanelRightOpen, Play } from 'lucide-react'
import { useContext, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'

import type {
  Action,
  ChartSeries,
  Fact,
  FileSummary,
  ImageBlock,
  Link,
  Menu,
  Metric,
  SubjectStatusValue,
  TableColumn,
  TableRow,
  TextValue,
  Value,
} from '../api/types'
import { Markdown } from '../components/Markdown'
import { RelTime } from '../components/RelTime'
import { secondsUntil, timeAway } from '../lib/format'
import { phaseLine } from '../lib/phase'
import { useFormatters } from '../lib/preferences'
import { workState } from '../lib/states'
import { useRawLocation } from '../lib/useRawLocation'
import { ActionButton, ActionMenu } from './Form'
import { LinkControl } from './LinkControl'
import { HasExactTimesContext, HasTextFormContext, pageFilterSearch } from './pages'
import { Image, Status } from './RunBlocks'
import './DataBlocks.css'

// The plot's own coordinates. CSS gives it its real size.
const PLOT_WIDTH = 300
const PLOT_HEIGHT = 120
const BAR_GAP = 1
const MARK_RADIUS = 2.5

/** One value: of a fact, a metric, a list item, or a table cell. */
export function Datum({ value }: { value: Value }) {
  const hasTextForm = useContext(HasTextFormContext)
  const { absTime } = useFormatters()
  const hasExactTimes = useContext(HasExactTimesContext)

  switch (value.value) {
    case 'text':
      return <TextDatum {...value} />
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
      if (hasExactTimes) return <ExactTime when={value.when} />
      return (
        <span className="mono dim" title={absTime(value.when)}>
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

/** The day and the hour of a time. A line under it says how far away a near time is. */
export function ExactTime({ when }: { when: string }) {
  const { dayAndTime } = useFormatters()
  const isWithinDay = Math.abs(secondsUntil(when)) < 24 * 60 * 60
  const description = isWithinDay ? timeAway(when) : ''
  return <Datum value={{ value: 'text', text: dayAndTime(when), description, link: null, image: null }} />
}

/** The state of the work on one subject. It shows "Needs you" for an open question.
 * The phase or the app's working word appears above the workflow name and start time.
 * It shows "Failed" when work stops. It gives the reason unless the title of the
 * same row already shows it. Otherwise it shows the default. */
export function SubjectStatus({
  value: { subject, status, working, default: fallback },
  isInHeader = false,
  cells,
}: {
  value: SubjectStatusValue
  isInHeader?: boolean
  cells?: TableRow['cells']
}) {
  const { timezone } = useFormatters()
  const state = workState(status)
  if (!status || !state || state === 'finished') {
    if (fallback) {
      const className = isInHeader ? 'druks-badge druks-badge--tinted' : 'dui-subject-status'
      return <span className={className}>{fallback}</span>
    }
    return null
  }

  const { failure, phase, phaseEndsAt } = status
  const { label, tone } = {
    waiting: { label: 'Needs you', tone: 'warning' },
    stopped: { label: 'Failed', tone: 'danger' },
    working: { label: working, tone: 'info' },
  }[state]
  if (isInHeader) {
    return <span className={`druks-badge druks-badge--tinted druks-badge--${tone}`}>{label}</span>
  }
  if (state === 'waiting') return <span className="dui-subject-status dui-status-warning">{label}</span>
  if (state === 'stopped') {
    const hasFailureLine = cells?.some((cell) =>
      !Array.isArray(cell) && cell.value === 'text' && cell.description === failure &&
      cell.link?.subject?.subjectType === subject.subjectType &&
      cell.link.subject.subjectId === subject.subjectId
    )
    return (
      <span className="dui-value">
        <span className="dui-subject-status dui-status-danger" data-failure-line={hasFailureLine || undefined}>
          {label}
        </span>
        {failure && !hasFailureLine && <span className="dui-value-desc">{failure}</span>}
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

export function WorkflowLine({ status, isInCell = false }: {
  status?: SubjectStatusValue['status']
  isInCell?: boolean
}) {
  const { absDay, absTime, clockTime } = useFormatters()
  const state = workState(status)
  const { label, triggeredAt, finishedAt } = status ?? {}
  let line: ReactNode = null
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

/** The small copy of a picture. A file with no small copy shows the mark of its kind. */
function Thumbnail({ file }: { file: FileSummary }) {
  const [hasFailed, setHasFailed] = useState(false)
  const isImage = file.contentType.startsWith('image/')
  const isVideo = file.contentType.startsWith('video/')
  if (isImage && !hasFailed) {
    return (
      <img className="dui-thumbnail" src={`${file.url}/thumbnail`} alt="" onError={() => setHasFailed(true)} />
    )
  }
  let Mark = File
  if (isImage) Mark = ImageIcon
  if (isVideo) Mark = Play
  return (
    <span className="dui-thumbnail" role="img" aria-label={file.name}>
      <Mark size={16} aria-hidden="true" fill={isVideo ? 'currentColor' : 'none'} />
    </span>
  )
}

function TextDatum({ text, description, descriptionLink, link, image }: TextValue) {
  const name = link ? <LinkControl link={link} label={text} /> : <span>{text}</span>
  if (!description && !image) return name
  const words = (
    <span className="dui-value">
      {name}
      {description && (
        <span className="dui-value-desc dim">
          {descriptionLink ? <LinkControl link={descriptionLink} label={description} /> : description}
        </span>
      )}
    </span>
  )
  if (!image) return words
  return (
    <span className="dui-illustrated">
      <Thumbnail key={image.id} file={image} />
      {words}
    </span>
  )
}

/** One chip for each value of a cell. The cell shows the chips that fit and counts the
 * rest. The count opens them. The first chip always shows. */
function Chips({ values }: { values: TextValue[] }) {
  const list = useRef<HTMLSpanElement>(null)
  const count = useRef<HTMLButtonElement>(null)
  const [visibleCount, setVisibleCount] = useState(values.length)
  const [isOpen, setIsOpen] = useState(false)
  const rest = values.slice(visibleCount)

  useLayoutEffect(() => {
    if (isOpen || !values.length) return
    const row = list.current!
    const more = count.current!
    const chips = Array.from(row.querySelectorAll<HTMLElement>('.dui-chip'))
    function measure() {
      const gap = parseFloat(getComputedStyle(row).columnGap) || 0
      // CSS cuts the name of a chip that stands alone in a cell too narrow for it.
      // The chip still counts with the full width of its name.
      const widths = chips.map((chip) => {
        const name = chip.lastElementChild!
        return chip.offsetWidth + name.scrollWidth - name.clientWidth
      })
      let width = widths.reduce((total, item) => total + item + gap, -gap)
      if (width > row.clientWidth) {
        width += more.offsetWidth + gap
        while (widths.length > 1 && width > row.clientWidth) width -= widths.pop()! + gap
      }
      setVisibleCount(widths.length)
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(row)
    observer.observe(more)
    for (const chip of chips) observer.observe(chip)
    return () => observer.disconnect()
  }, [values, isOpen])

  if (!values.length) return null
  const chips = values.map(({ text, link, image }, index) => (
    <span className="dui-chip" key={index} inert={!isOpen && index >= visibleCount}>
      {image && <Thumbnail key={image.id} file={image} />}
      {link ? <LinkControl link={link} label={text} className="dui-chip-link" /> : <span>{text}</span>}
    </span>
  ))
  chips.splice(visibleCount, 0,
    <button
      key="more"
      type="button"
      className="dui-chip-count druks-action-link"
      ref={count}
      inert={!rest.length}
      aria-hidden={!rest.length}
      aria-expanded={isOpen}
      title={rest.map((chip) => chip.text).join(', ')}
      onClick={() => setIsOpen(!isOpen)}
    >
      {isOpen ? 'Less' : `+${rest.length}`}
    </button>,
  )
  return (
    <span className="dui-chips" ref={list} data-open={isOpen || undefined}>
      {chips}
    </span>
  )
}

export function Controls({ controls, isInHeader = false, isInSectionHead = false }: {
  controls: (Action | Link | Menu)[]
  isInHeader?: boolean
  isInSectionHead?: boolean
}) {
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
            let className = linkClass
            if (control.tone === 'primary') className = `${linkClass} druks-button--primary`
            else if (isInSectionHead) className = 'druks-action-link'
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
          <tr key={index}>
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
            <span key={index} className="dui-chart-key">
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
  const markRoom = kind === 'bar' ? 0 : MARK_RADIUS
  // The bars of more than one series are too narrow for a number each.
  const barValues = kind === 'bar' && series.length === 1 ? series[0]!.points : []
  const barTexts = barValues.map((value) => value.toLocaleString(undefined, { maximumFractionDigits: 20 }))
  const longestText = Math.max(0, ...barTexts.map((text) => text.length))
  return (
    <figure className="dui-chart" data-kind={kind}>
      {caption}
      <div className="dui-chart-plot-box">
        {barValues.length > 0 && (
          <div className="dui-chart-bar-values" aria-hidden="true">
            {barValues.map((value, index) => (
              <span
                key={index}
                style={{
                  left: `${(index / wide) * 100}%`,
                  width: `${100 / wide}%`,
                  // Zero on a chart where the longest number is wider than its bar's share.
                  maxWidth: `calc((${100 / wide}% - ${longestText + 1}ch) * 9999)`,
                  bottom: `${(1 - Math.min(place(value), baseline) / PLOT_HEIGHT) * 100}%`,
                }}
              >
                {barTexts[index]}
              </span>
            ))}
          </div>
        )}
        <svg
          className="dui-chart-plot"
          viewBox={`${-markRoom} ${-markRoom} ${PLOT_WIDTH + 2 * markRoom} ${PLOT_HEIGHT + 2 * markRoom}`}
          preserveAspectRatio="none"
          aria-hidden="true"
        >
          <line x1={-markRoom} x2={PLOT_WIDTH + markRoom} y1={baseline} y2={baseline} className="dui-chart-zero" />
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
                r={MARK_RADIUS}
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
      </div>
      <div className="dui-chart-categories" aria-hidden="true">
        {categories.map((category, index) => (
          <span key={index} className="dui-chart-label mono dim">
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
  const isSelectable = Boolean(select)
  const filters = pageFilterSearch(useRawLocation().search)
  const [asked, setAsked] = useState({ page: 1, filters })
  // Other filters give other rows, so the page number counts only for the filters it
  // was asked with.
  const askedPage = asked.filters === filters ? asked.page : 1
  const lastPage = Math.max(1, Math.ceil(rows.length / TABLE_PAGE_SIZE))
  // A fresh read can hold fewer rows than the page that the person is on.
  const page = Math.min(askedPage, lastPage)
  const start = (page - 1) * TABLE_PAGE_SIZE
  const pageRows = rows.slice(start, start + TABLE_PAGE_SIZE)
  const imageColumns = columns.map((_, index) => rows.some((row) => {
    const cell = row.cells[index]
    return !Array.isArray(cell) && cell?.value === 'text' && cell.image
  }))
  const titleIndex = columns.findIndex((_, index) => rows.some((row) => {
    const cell = row.cells[index]
    return !Array.isArray(cell) && cell?.value === 'text' && cell.isTitle
  }))
  // The title of a row heads it and names it. With no title, its first cell does.
  const headIndex = Math.max(0, titleIndex)
  const groups: { group: TableRow['group']; groupRows: TableRow[]; firstIndex: number }[] = []
  pageRows.forEach((row, index) => {
    const last = groups.at(-1)
    if (last && JSON.stringify(last.group) === JSON.stringify(row.group)) last.groupRows.push(row)
    else groups.push({ group: row.group, groupRows: [row], firstIndex: start + index })
  })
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
        <button type="button" className="druks-action-link" onClick={() => setAsked({ page: page - 1, filters })}>
          Previous
        </button>
      )}
      {page < lastPage && (
        <button type="button" className="druks-action-link" onClick={() => setAsked({ page: page + 1, filters })}>
          Next
        </button>
      )}
    </nav>
  )

  const head =
    title || isSelectable || pager ? (
      <div className="dui-table-head">
        {heading}
        {isSelectable && (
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

  function toggle(key: string, isSelected: boolean) {
    setPicked((current) => {
      if (isSelected) return current.includes(key) ? current : [...current, key]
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
              {isSelectable && (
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
                <th
                  key={index}
                  scope="col"
                  data-align={column.align}
                  data-title={index === titleIndex || undefined}
                >
                  {column.label}
                </th>
              ))}
            </tr>
          </thead>
          {groups.map(({ group, groupRows, firstIndex }) => (
            <tbody key={firstIndex}>
              {group && (
                <tr>
                  <th scope="rowgroup" colSpan={columns.length + Number(isSelectable)}>
                    {typeof group === 'string' ? group : <Datum value={group} />}
                  </th>
                </tr>
              )}
              {groupRows.map((row, index) => (
                <Row
                  key={rowKey(row, firstIndex + index)}
                  row={row}
                  columns={columns}
                  imageColumns={imageColumns}
                  headIndex={headIndex}
                  isSelectable={isSelectable}
                  isSelected={chosen.includes(row.key)}
                  onSelect={toggle}
                  isCurrent={row === currentRow}
                  detailId={detailId}
                  onShowDetail={() => setDetailKey(rowKey(row, firstIndex + index))}
                />
              ))}
            </tbody>
          ))}
        </table>
      </div>
    </div>
  )

  if (!currentRow) return table
  return (
    <div className="dui-table-with-detail">
      {table}
      <aside id={detailId} className="dui-row-detail druks-panel" aria-label={rowName(currentRow, headIndex)} aria-live="polite">
        <Markdown source={currentRow.detail} />
      </aside>
    </div>
  )
}

function rowKey(row: TableRow, index: number): string {
  return row.key ? `key:${row.key}` : `index:${index}`
}

function rowName(row: TableRow, headIndex: number): string {
  const head = row.cells[headIndex]
  if (Array.isArray(head)) return head.map((chip) => chip.text).join(', ')
  if (head?.value === 'text') return head.text
  if (head?.value === 'status') return head.label
  return row.key
}

function Row({
  row,
  columns,
  imageColumns,
  headIndex,
  isSelectable,
  isSelected,
  onSelect,
  isCurrent,
  detailId,
  onShowDetail,
}: {
  row: TableRow
  columns: TableColumn[]
  imageColumns: boolean[]
  headIndex: number
  isSelectable: boolean
  isSelected: boolean
  onSelect: (key: string, isSelected: boolean) => void
  isCurrent: boolean
  detailId: string
  onShowDetail: () => void
}) {
  const name = rowName(row, headIndex)
  return (
    <tr
      data-selected={isSelected ? 'true' : undefined}
      aria-current={isCurrent ? 'true' : undefined}
      onClick={(event) => {
        const target = event.target
        const control = target instanceof Element && target.closest('a, button, input, .dui-links')
        if (row.detail && !control) onShowDetail()
      }}
    >
      {isSelectable && (
        <td className="dui-table-select">
          <input
            className="dui-checkbox"
            type="checkbox"
            checked={isSelected}
            onChange={(event) => onSelect(row.key, event.target.checked)}
            aria-label={`Select ${name}`}
          />
        </td>
      )}
      {row.cells.map((cell, place) => {
        const isHead = place === headIndex
        const Tag = isHead ? 'th' : 'td'
        let content
        if (Array.isArray(cell)) content = <Chips values={cell} />
        else if (cell.value === 'subject_status') content = <SubjectStatus value={cell} cells={row.cells} />
        else content = <Datum value={cell} />
        if (imageColumns[place] && (Array.isArray(cell) || cell.value !== 'text' || !cell.image)) {
          content = (
            <span className="dui-illustrated">
              <span className="dui-thumbnail" aria-hidden="true" />
              {content}
            </span>
          )
        }
        return (
          <Tag key={place} scope={isHead ? 'row' : undefined} data-align={columns[place]?.align}>
            {content}
            {isHead && row.detail && (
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
          </Tag>
        )
      })}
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
