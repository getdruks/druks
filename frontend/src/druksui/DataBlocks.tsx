import { File, ImageIcon, PanelRightOpen, Play } from 'lucide-react'
import { Fragment, useContext, useEffect, useId, useRef, useState, type ReactNode } from 'react'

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
import { Button } from '../components/Control'
import { RelTime } from '../components/RelTime'
import { pageNumber, pageTime } from '../lib/format'
import { phaseLine } from '../lib/phase'
import { useFormatters } from '../lib/preferences'
import { finishedWord, questionWord, workState } from '../lib/states'
import { useRawLocation } from '../lib/useRawLocation'
import { timetable } from '../lib/cron'
import { GateControls, RetryWorkflow } from './GateControls'
import { ActionButton, ActionMenu } from './Form'
import { LinkControl } from './LinkControl'
import { HasExactTimesContext, HasTextFormContext, pageFilterSearch, PagesContext, subjectIdentity } from './pages'
import { Image, Status } from './RunBlocks'
import './DataBlocks.css'

// The plot's own coordinates. CSS gives it its real size.
const PLOT_WIDTH = 300
const PLOT_HEIGHT = 120
const BAR_GAP = 1
const MARK_RADIUS = 2.5

/** One value: of a fact, a metric, a list item, or a table cell. */
export function Datum({ value, decimals }: { value: Value; decimals?: boolean }) {
  const { manifest } = useContext(PagesContext)
  const hasTextForm = useContext(HasTextFormContext)
  const { absTime } = useFormatters()
  const hasExactTimes = useContext(HasExactTimesContext)

  switch (value.value) {
    case 'text':
      if (value.entries?.length) return (
        <span className={`dui-entries dui-entries-${value.layout}`}>
          {value.entries.map((entry, index) => <span key={index}><PlainText text={entry} /></span>)}
        </span>
      )
      if (manifest && !value.text && !value.description) return <span className="dim">Not set</span>
      return <TextDatum {...value} />
    case 'number':
      return (
        <span className={`dui-number dui-number-${value.tone}`}>
          {manifest ? pageNumber(value.number, decimals) : value.number.toLocaleString(undefined, { maximumFractionDigits: 20 })}
          {value.unit && <span className="dui-unit dim"> {value.unit}</span>}
        </span>
      )
    case 'status':
      if (!value.label && manifest) return <span className="dim">Not set</span>
      return <Status status={value} />
    case 'subject_status':
      return <SubjectStatus value={value} />
    case 'time':
      if (!value.when) return <span className="dim">{value.empty}</span>
      if (manifest || hasExactTimes) return <ExactTime when={value.when} />
      return (
        <span title={absTime(value.when)}>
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

export function ExactTime({ when }: { when: string }) {
  const { timezone } = useFormatters()
  return <time dateTime={when}>{pageTime(when, timezone)}</time>
}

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
  const { manifest } = useContext(PagesContext)
  if (manifest && state === 'finished' && (status?.approved != null || !fallback)) {
    const label = finishedWord(status?.approved)
    return <Status status={{ label, tone: status?.approved === false ? 'stopped' : 'success' }} />
  }
  if (!status || !state || state === 'finished') {
    if (manifest && cells && !fallback) return <span className="dim">Not set</span>
    return fallback ? <Status status={{ label: fallback, tone: 'neutral' }} /> : null
  }

  const { failure, phase, phaseEndsAt } = status
  if (state === 'waiting') {
    const label = questionWord(status.isApproval, status.waitingFor)
    return <Status status={{ label, tone: 'warning' }} />
  }
  if (state === 'stopped') {
    const tone = status.state === 'failed' ? 'danger' : 'stopped'
    const mark = <Status status={{ label: tone === 'danger' ? 'Failed' : 'Stopped', tone }} />
    if (isInHeader) return mark
    const hasFailureLine = cells?.some((cell) =>
      !Array.isArray(cell) && cell.value === 'text' && cell.description === failure &&
      !!cell.link?.subject && subjectIdentity(cell.link.subject) === subjectIdentity(subject)
    )
    return (
      <span className="dui-value" data-failure-line={hasFailureLine || undefined}>
        {mark}
        {failure && !hasFailureLine && <span className="dui-value-desc">{failure}</span>}
      </span>
    )
  }
  if (isInHeader) return <Status status={{ label: working, tone: 'active' }} />
  return (
    <span className="dui-value">
      <Status status={{ label: manifest ? working : phaseLine(phase, phaseEndsAt, timezone) ?? working, tone: 'active' }} />
      <WorkflowLine status={status} isInCell />
    </span>
  )
}

export function WorkflowLine({ status, isInCell = false }: {
  status?: SubjectStatusValue['status']
  isInCell?: boolean
}) {
  const { absDay, absTime, clockTime, timezone } = useFormatters()
  const { manifest } = useContext(PagesContext)
  const state = workState(status)
  const { label, triggeredAt, finishedAt } = status ?? {}
  if (manifest && label) {
    if (state === 'working' && !isInCell) return <div className="dui-busy">
      “{label}” is working. This page updates by itself.
      {triggeredAt && <p className="dim">Started {pageTime(triggeredAt, timezone, true)}{status?.accountUsername && ` by ${status.accountUsername.split('@')[0]}`}</p>}
    </div>
    const when = state === 'working' ? triggeredAt : state === 'finished' ? finishedAt : null
    if (!when) return null
    const words = <>“{label}” {state === 'working' ? 'started' : 'finished'} <time dateTime={when}>{pageTime(when, timezone, true)}</time>.</>
    return isInCell ? <span className="dui-value-desc">{words}</span> : <p className="dui-description">{words}</p>
  }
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
  return <p className={state === 'working' ? 'dui-busy' : 'dui-description'}>{line}</p>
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

const email = /^[^\s@]+@[^\s@]+\.[^\s@]+$/u
const address = /^(?:https?:\/\/|www\.)\S+$/iu

export function TitleText({ text }: { text: string }) {
  if (!email.test(text) && !address.test(text)) return text
  const label = text.replace(/^https:\/\/(www\.)?|^www\./iu, '')
  return label.split(/(?=[@.])|(?<=\/)/u).map((part, index) => <span key={index}>{index > 0 && <wbr />}{part}</span>)
}

export function PlainText({ text }: { text: string }) {
  if (!text.trim()) return <span className="dim">Not set</span>
  if (text.includes(', ')) {
    const parts = text.split(', ')
    if (parts.some((part) => email.test(part) || address.test(part) || /^\+?[\d(). -]{7,}$/u.test(part))) {
      return parts.map((part, index) => <Fragment key={index}>{index > 0 && ', '}<PlainText text={part} /></Fragment>)
    }
  }
  if (address.test(text)) {
    const url = /^www\./iu.test(text) ? `https://${text}` : text
    if (URL.canParse(url)) {
      return <LinkControl link={{ block: 'link', url, label: text.replace(/^https:\/\/(www\.)?|^www\./iu, ''), arguments: {}, page: '', subject: null }} />
    }
  }
  if (email.test(text)) return <a className="dui-link" href={`mailto:${text}`}>{text}</a>
  const digits = text.replace(/[(). -]/gu, '')
  if (/^(?:\+\d+|\d{7,})$/u.test(digits)) return <a className="dui-link" href={`tel:${digits}`}>{text}</a>
  return <span>{text}</span>
}

function TextDatum({ text, description, link, image }: TextValue) {
  const { manifest } = useContext(PagesContext)
  const label = manifest && address.test(text) ? text.replace(/^https:\/\/(www\.)?|^www\./iu, '') : text
  const name = link ? <LinkControl link={link} label={label} /> : manifest ? <PlainText text={text} /> : <span>{text}</span>
  if (!description && !image) return name
  const words = (
    <span className="dui-value">
      {name}
      {description && (
        <span className="dui-value-desc dim">
          {manifest ? <PlainText text={description} /> : description}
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

function Chips({ values }: { values: TextValue[] }) {
  const [isOpen, setIsOpen] = useState(false)
  const rest = values.slice(3)
  const { manifest } = useContext(PagesContext)
  if (!values.length) return manifest ? <span className="dim">None</span> : null
  const chips = (isOpen ? values : values.slice(0, 3)).map(({ text, link, image }, index) => (
    <span className="dui-chip" key={index}>
      {image && <Thumbnail key={image.id} file={image} />}
      {link ? <LinkControl link={link} label={text} className="dui-chip-link" /> : <span>{text}</span>}
    </span>
  ))
  // The next Tab reaches the first newly opened link.
  if (rest.length) {
    chips.splice(3, 0,
      <button
        key="more"
        type="button"
        className="dui-chip-count druks-action-link"
        aria-expanded={isOpen}
        title={rest.map((chip) => chip.text).join(', ')}
        onClick={() => setIsOpen(!isOpen)}
      >
        {isOpen ? manifest ? 'Show less' : 'Less' : manifest ? `and ${rest.length} more` : `+${rest.length}`}
      </button>,
    )
  }
  return <span className="dui-chips">{chips}</span>
}

export function Controls({ controls, isInHeader = false, isInSectionHead = false }: {
  controls: (Action | Link | Menu)[]
  isInHeader?: boolean
  isInSectionHead?: boolean
}) {
  const linkClass = 'dui-action druks-button'
  if (controls.length === 0) return null
  return (
    <div className={isInHeader ? 'dui-head-links' : 'dui-links'}>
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
  const { manifest } = useContext(PagesContext)
  function point(value: number, values: number[]) {
    return manifest ? pageNumber(value, values.some((n) => !Number.isInteger(n))) :
      value.toLocaleString(undefined, { maximumFractionDigits: 20 })
  }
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
              <td key={one.label}>{one.points[index] == null ? 'Not set' : point(one.points[index], one.points)}</td>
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
                {point(shares[index]!, shares)}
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
  const barTexts = barValues.map((value) => point(value, barValues))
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
      {title && <h2 className="dui-block-title">{title}</h2>}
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
  const { snapshot } = useContext(PagesContext)
  if (!metrics.length) return null
  if (snapshot?.overview && title) return (
    <section className="dui-section">
      <h2 className="dui-section-title">{title}</h2>
      <dl className="dui-fact-list">
        {metrics.map((metric) => (
          <FactEntry key={metric.label} label={metric.label} text="">
            <Datum value={metric.value} />
            {metric.description && <span className="dui-value-desc">{metric.description}</span>}
          </FactEntry>
        ))}
      </dl>
    </section>
  )
  return (
    <div className="dui-metrics">
      {title && <h2 className="dui-block-title">{title}</h2>}
      <dl className="dui-metric-row">
        {metrics.map((metric) => (
          <div key={metric.label} className="dui-metric">
            <dt className="dui-metric-label dim">{metric.label}</dt>
            <dd>
              <span className="dui-metric-value"><Datum value={metric.value} /></span>
              {metric.description && <span className="dui-metric-desc dim">{metric.description}</span>}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

export function Facts({ title, facts, missing = [], fill }: {
  title: string; facts: Fact[]; missing?: string[]; fill?: Link
}) {
  if (!facts.length && !missing.length) return null
  const names = new Intl.ListFormat('en-GB').format(missing)
  const link = fill && <> · <LinkControl link={fill} /></>
  return (
    <div className="dui-facts">
      {title && <h2 className="dui-block-title">{title}</h2>}
      {facts.length > 0 && <dl className="dui-fact-list" data-many={facts.length >= 7 || undefined}>
        {facts.map((fact) => (
          <FactRow key={fact.label} fact={fact} />
        ))}
      </dl>}
      {missing.length > 6 ? (
        <details className="dui-missing">
          <summary>{missing.length} fields are not filled in</summary>
          {names}{link}
        </details>
      ) : missing.length > 0 && <p className="dui-missing">Not filled in: {names}{link}</p>}
    </div>
  )
}

export function FactRow({ fact }: { fact: Fact }) {
  const { value } = fact
  const text = value.value === 'text' ? value.text : value.value === 'status' ? value.label : ''
  return (
    <FactEntry label={fact.label} text={text}>
      <Datum value={value} />
    </FactEntry>
  )
}

export function FactEntry({ label, text, children }: { label: string; text: string; children: ReactNode }) {
  const long = text.length > 40 || text.includes('\n')
  return (
    <div className={long ? 'dui-fact dui-fact-block' : 'dui-fact'}>
      <dt className="dui-fact-label dim">{label}</dt>
      <dd className="dui-fact-value">{children}</dd>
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
  const { listPlural, snapshot } = useContext(PagesContext)
  const layout = snapshot?.listLayout
  const buttons = rows.some((row) => firstCell(row)?.button)
  const total = snapshot?.listTotal ?? rows.length
  const longColumns = columns.map((_, place) => layout === 'sheet' && rows.some((row) => {
    const cell = row.cells[place]
    return !Array.isArray(cell) && cell?.value === 'text' && cell.text.length > 40
  }))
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
  const decimals = columns.map((_, index) => rows.some((row) => {
    const cell = row.cells[index]
    return !Array.isArray(cell) && cell?.value === 'number' && !Number.isInteger(cell.number)
  }))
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
  const actionIndex = columns.findIndex((column, index) =>
    index !== headIndex && index === columns.length - 1 && !column.label && column.align === 'end',
  )
  const valueColumns = columns.filter((_, index) => {
    if (index === headIndex || index === actionIndex) return false
    return rows.some(({ cells }) => {
      const cell = cells[index]
      return Array.isArray(cell) || (cell && !['status', 'subject_status', 'controls'].includes(cell.value))
    })
  })
  const groups: { group: TableRow['group']; groupRows: TableRow[]; firstIndex: number }[] = []
  pageRows.forEach((row, index) => {
    const last = groups.at(-1)
    if (last && groupKey(last.groupRows[0]) === groupKey(row)) last.groupRows.push(row)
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
    <h2 className="dui-block-title">
      <span id={titleId}>{title}</span> <span>{rows.length}</span>
    </h2>
  ) : null

  useEffect(() => {
    if (allBox.current) {
      allBox.current.indeterminate = chosenOnPage.length > 0 && chosenOnPage.length < pageKeys.length
    }
  }, [chosenOnPage.length, pageKeys.length])

  const pager = lastPage > 1 && (
    <nav className="dui-table-pager" aria-label={title ? `Pages of ${title}` : 'Pages of the table'}>
      <span aria-live="polite">
        {pageNumber(start + 1)} to {pageNumber(start + pageRows.length)} of {pageNumber(rows.length)}{listPlural && ` ${listPlural}`}
      </span>
      {page > 1 && (
        <Button size="compact" onClick={() => setAsked({ page: page - 1, filters })}>
          Previous
        </Button>
      )}
      {page < lastPage && (
        <Button size="compact" onClick={() => setAsked({ page: page + 1, filters })}>
          Next
        </Button>
      )}
    </nav>
  )

  const head =
    title || isSelectable ? (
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
      <table className="dui-table" data-layout={layout} data-wide={layout === 'sheet' || valueColumns.length >= 6 || undefined} aria-labelledby={title ? titleId : undefined}>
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
                aria-sort={snapshot?.listSort?.[index]}
                data-align={column.align}
                data-title={index === headIndex || undefined}
              >
                {column.label}
                {snapshot?.listSort?.[index] && <span aria-hidden="true">{snapshot.listSort[index] === 'descending' ? ' ↓' : ' ↑'}</span>}
              </th>
            ))}
            {buttons && <th scope="col" aria-label="Actions" />}
          </tr>
        </thead>
        {groups.map(({ group, groupRows, firstIndex }) => (
          <tbody key={firstIndex}>
            {group && (
              <tr>
                <th scope="rowgroup" colSpan={columns.length + Number(isSelectable) + Number(buttons)}>
                  {firstCell(groupRows[0])?.groupState ? <Status status={firstCell(groupRows[0])!.groupState!} /> :
                    typeof group === 'string' ? group : <Datum value={group} />}
                  {firstCell(groupRows[0])?.groupNote && <> {firstCell(groupRows[0])?.groupNote}</>}
                  {groupKey(rows[firstIndex - 1]) === groupKey(groupRows[0]) && ', continued'}
                  {groupKey(rows[firstIndex + groupRows.length]) === groupKey(groupRows[0]) && ', continued on the next page'}
                </th>
              </tr>
            )}
            {groupRows.map((row, index) => (
              <Row
                key={rowKey(row, firstIndex + index)}
                row={row}
                columns={columns}
                imageColumns={imageColumns}
                longColumns={longColumns}
                buttons={buttons}
                decimals={decimals}
                headIndex={headIndex}
                actionIndex={actionIndex}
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
      {total > rows.length && <p className="dui-list-note">Only {pageNumber(rows.length)} of {pageNumber(total)} {listPlural} are listed.</p>}
      {pager}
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
  longColumns,
  buttons,
  decimals,
  headIndex,
  actionIndex,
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
  longColumns: boolean[]
  buttons: boolean
  decimals: boolean[]
  headIndex: number
  actionIndex: number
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
        const column = columns[place]
        const Tag = isHead ? 'th' : 'td'
        let content
        if (Array.isArray(cell)) content = <Chips values={cell} />
        else if (cell.value === 'text' && cell.isTitle) content = <RowName cell={cell} />
        else if (cell.value === 'text' && cell.entries?.length) content = <PlainText text={cell.text} />
        else if (cell.value === 'subject_status') content = <SubjectStatus value={cell} cells={row.cells} />
        else if (place === actionIndex && cell.value === 'text' && cell.link && !cell.image && !cell.description) {
          content = (
            <div className="dui-links">
              <LinkControl link={cell.link} label={cell.text} className="druks-button druks-button--compact" />
            </div>
          )
        } else content = <Datum value={cell} decimals={decimals[place]} />
        if (imageColumns[place] && !(isHead && firstCell(row)?.isTitle) && (Array.isArray(cell) || cell.value !== 'text' || !cell.image)) {
          content = (
            <span className="dui-illustrated">
              <span className="dui-thumbnail" aria-hidden="true" />
              {content}
            </span>
          )
        }
        return (
          <Tag
            key={place}
            scope={isHead ? 'row' : undefined}
            data-align={column?.align}
            data-long={(!isHead && (longColumns[place] || !Array.isArray(cell) && cell.value === 'text' && cell.text.length > 40)) || undefined}
            data-clamp={(!isHead && firstCell(row)?.link && !Array.isArray(cell) && cell.value === 'text' && (cell.text.length > 120 || cell.text.includes('\n'))) ? true : undefined}
            data-linked={(isHead && !Array.isArray(cell) && cell.value === 'text' && !!cell.link?.subject) || undefined}
            data-label={isHead || (!Array.isArray(cell) && (cell.value === 'subject_status' || cell.value === 'status' && cell.label && firstCell(row)?.isTitle)) ? undefined : column?.label || undefined}
          >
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
      {buttons && <td>{firstCell(row)?.button && <div className="dui-links"><RowButton cell={firstCell(row)!} /></div>}</td>}
    </tr>
  )
}

function RowName({ cell }: { cell: TextValue }) {
  const { timezone } = useFormatters()
  const { work, groupState } = cell
  const state = workState(work)
  const failed = work?.state === 'failed'
  const word = state === 'waiting' ? questionWord(work?.isApproval, work?.waitingFor)
    : state === 'working' ? 'Working' : failed ? 'Failed' : 'Stopped'
  const tone = state === 'waiting' ? 'warning' : state === 'working' ? 'active' : failed ? 'danger' : 'stopped'
  const when = state === 'working' ? work?.triggeredAt : work?.finishedAt
  const line = state === 'working' ? phaseLine(work?.phase ?? null, work?.phaseEndsAt ?? null, timezone) : work?.failure || work?.reason
  const initials = cell.text.split(/\s+/u).slice(0, 2).map((part) => part[0]).join('').toUpperCase()
  return (
    <span className="dui-illustrated">
      {cell.image ? <Thumbnail file={cell.image} /> : cell.thumbnail && <span className="dui-thumbnail" aria-hidden="true">{initials}</span>}
      <span className="dui-value">
        <TextDatum {...cell} image={null} />
        {work && (
          <span className="dui-row-flow">
            {groupState?.label !== word && <Status status={{ label: word, tone }} />}
            {work.label}{when && <span>{state === 'working' ? ', since ' : ', '}{pageTime(when, timezone, true)}</span>}
          </span>
        )}
        {line && line !== 'Stopped' && <span className={failed ? 'dui-row-bad' : 'dui-row-flow'}>{line}</span>}
        {cell.related?.map((status, index) => <Status key={index} status={status} />)}
      </span>
    </span>
  )
}

function RowButton({ cell }: { cell: TextValue }) {
  const { snapshot } = useContext(PagesContext)
  if (cell.work?.run && cell.button === 'Try again') {
    return <RetryWorkflow run={cell.work.run} label="Try again" primary={false} />
  }
  if (!cell.button || !cell.link || cell.question) return null
  const primary = cell.button !== 'Open' && (cell.primary || snapshot?.questionCount === 1)
  return <LinkControl link={cell.link} label={cell.button} className={`druks-button druks-button--compact${primary ? ' druks-button--primary' : ''}`} />
}

function firstCell(row?: TableRow) {
  const cell = row?.cells[0]
  return !Array.isArray(cell) && cell?.value === 'text' ? cell : undefined
}

function groupKey(row?: TableRow) {
  return JSON.stringify([row?.group, firstCell(row)?.groupNote])
}

function WorkLine({ item }: { item: TextValue }) {
  const { timezone } = useFormatters()
  const { refresh } = useContext(PagesContext)
  const waiting = item.button === 'Answer' || item.button === 'Review'
  const time = item.askedAt && pageTime(item.askedAt, timezone, true)
  const meta = [item.meta, time && (waiting ? `asked ${time}` : time)].filter(Boolean).join(' · ')
  const title = item.link ? <LinkControl link={item.link} label={item.text} /> : <span>{item.text}</span>
  if (item.question) {
    return (
      <li className="dui-short">
        <div className="dui-work-meta">
          {item.state && <Status status={item.state} />} {item.meta && <>{item.meta} · </>}{title}{time && <> · asked {time}</>}
        </div>
        {item.detail && <h3 className="dui-section-title">{item.detail}</h3>}
        {item.image && <Thumbnail file={item.image} />}
        <div className="dui-inline-answer">
          <GateControls run={item.question} expected={item.askedAt} short onAnswer={refresh} />
        </div>
      </li>
    )
  }
  return (
    <li>
      {item.image && <Thumbnail file={item.image} />}
      <div className="dui-work-copy">
        {title}
        {item.schedule && <span className="dui-value-desc">{timetable(item.schedule, item.zone)}{item.nextAt && <> · Next <ExactTime when={item.nextAt} /></>}</span>}
        {item.description && <span className="dui-value-desc">{item.description}</span>}
        {(item.state || meta) && <div className="dui-work-meta">
          {item.state && <Status status={item.state} />} {meta}
        </div>}
      </div>
      {(item.retry || item.button) && <div className="dui-links">
        {item.retry && <RetryWorkflow run={item.retry} label="Try again" primary={false} />}
        <RowButton cell={item} />
      </div>}
      {item.detail && <div className="dui-work-detail"><PlainText text={item.detail} /></div>}
    </li>
  )
}

export function List({ title, items }: { title: string; items: Value[] }) {
  const [expanded, setExpanded] = useState(false)
  const { snapshot } = useContext(PagesContext)
  if (!items.length) return null
  const work = items.filter((item): item is TextValue => item.value === 'text' && item.meta !== undefined)
  if (work.length) {
    const related = snapshot?.tabCounts
    const more = snapshot?.relatedMore
    const fold = work.length > 3 && (related || work.some((item) => item.button))
    return (
      <div className="dui-work" data-related={related ? true : undefined}>
        <ul className="dui-list" aria-label={related ? 'Rows that wait or failed' : undefined}>
          {(fold && !expanded ? work.slice(0, 3) : work).map((item, index) =>
            <WorkLine key={item.question || index} item={item} />)}
        </ul>
        {more?.url ? <a className="dui-link" href={more.url}>{more.label}</a>
          : more ? <LinkControl link={more} />
          : fold && <button className="druks-action-link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? 'Show less' : `Show ${work.length - 3} more`}
        </button>}
      </div>
    )
  }
  return (
    <div className="dui-list-block">
      {title && <h2 className="dui-block-title">{title}</h2>}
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
