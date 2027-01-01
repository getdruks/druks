import { File } from 'lucide-react'
import { Fragment, useContext, useState } from 'react'

import type { ActivityLine, FileSummary, ProgressStep, StatusValue, TimelineItem } from '../api/types'
import { Markdown } from '../components/Markdown'
import { pageDay, pageNumber, pageTime, zonedInput } from '../lib/format'
import { MissingValues } from './DataBlocks'
import { PagesContext } from './pages'
import { useFormatters } from '../lib/preferences'
import { LinkControl } from './LinkControl'
import './SubjectActivity.css'

export function Status({ status }: {
  status: { label: string; tone: StatusValue['tone'] | 'stopped'; link?: StatusValue['link'] }
}) {
  const wrap = status.label.length > 24 ? ' dui-status-wrap' : ''
  const className = `dui-status dui-status-${status.tone}${wrap}`
  if (status.link) {
    return <LinkControl link={status.link} label={status.label} className={className} />
  }
  return <span className={className}>{status.label}</span>
}

/** What happened to a subject, newest first, as Druks ordered it. */
export function SubjectActivity({ lines }: { lines?: ActivityLine[] }) {
  const { dayAndTime, timezone } = useFormatters()
  const { manifest, snapshot } = useContext(PagesContext)
  const [requested, setPage] = useState(0)
  // A stored block has no lines. Druks reads them only for a page.
  if (!lines) return null
  const page = Math.min(requested, Math.floor((lines.length - 1) / 20))
  if (!lines.length) return <p className="dui-activity dui-text dim">Nothing happened yet.</p>
  const shown = snapshot?.tabCounts ? lines.slice(page * 20, page * 20 + 20) : lines
  const shared = manifest && shown.every(line => line.workflow === shown[0]!.workflow)
  const times = shown.map(line => manifest ? pageTime(line.when, timezone) : dayAndTime(line.when))
  return (
    <>
      <ol className="dui-activity">
        {shown.map((line, index) => {
          const time = (!manifest || times[index] !== times[index - 1]) && times[index]
          const workflow = !shared && line.workflow
          const [first, ...rest] = manifest && line.mark === 'failure' ? line.text.split(/\n\s*\n/u) : [line.text]
          return (
            <li key={index} data-mark={line.mark}>
              {/* Only a fact that a workflow announced has a workflow, and its text is Markdown. */}
              {line.workflow ? <Markdown source={line.text} /> : first}
              {!!rest.length && <details><summary>Technical details</summary>{rest.map((text, i) => <p key={i}>{text}</p>)}</details>}
              {line.note && <blockquote>{line.note}</blockquote>}
              {(time || workflow || line.row) && <div className="dui-activity-detail">
                {time && <time dateTime={line.when}>{time}</time>}
                {workflow && <>{time && ' · '}{workflow}</>}
                {line.row && <>{(time || workflow) && ' · '}<LinkControl link={line.row} /></>}
              </div>}
            </li>
          )
        })}
      </ol>
      {snapshot?.tabCounts && lines.length > 20 && <nav className="dui-table-pager" aria-label="Activity pages">
        <span>{page * 20 + 1} to {Math.min(lines.length, page * 20 + 20)} of {lines.length}</span>
        {page > 0 && <button className="druks-button" onClick={() => setPage(page - 1)}>Previous</button>}
        {page * 20 + 20 < lines.length && <button className="druks-button" onClick={() => setPage(page + 1)}>Next</button>}
      </nav>}
    </>
  )
}

/** The wire order is stable at microsecond precision, even for equal local minutes. */
export function Timeline({ title, items }: { title: string; items: TimelineItem[] }) {
  const { absTime, timezone, clockTime } = useFormatters()
  const { snapshot } = useContext(PagesContext)
  const [requested, setPage] = useState(0)
  if (!items.length) return snapshot?.missingValues ? <MissingValues /> : <p className="dim">Nothing happened yet.</p>
  const now = new Date()
  const dated = items.map(item => ({
    item, day: zonedInput(item.when, timezone).slice(0, 10), future: new Date(item.when) > now,
  }))
  const grouped = new Set(dated.map(entry => entry.day)).size < items.length
  const mixed = dated[0]!.future !== dated.at(-1)!.future
  const today = zonedInput(now.toISOString(), timezone).slice(0, 10)
  // What is ahead runs soonest first, and what is behind newest first. Two items of one
  // day do not turn the page around: the days keep that order, and the times of a day rise.
  const ordered = grouped ? [
    ...dated.filter(entry => entry.day >= today),
    ...dated.filter(entry => entry.day < today).sort((a, b) => b.day.localeCompare(a.day)),
  ] : [
    ...dated.filter(entry => entry.future),
    ...dated.filter(entry => !entry.future).sort((a, b) => Date.parse(b.item.when) - Date.parse(a.item.when)),
  ]
  const page = Math.min(requested, Math.floor((items.length - 1) / 20))
  const start = page * 20
  const visible = ordered.slice(start, start + 20)
  return (
    <div className="dui-timeline">
      {title && <h2 className="dui-block-title">{title}</h2>}
      <ol className="dui-timeline-items" data-grouped={grouped || undefined}>
        {visible.map(({ item, day, future }, index) => {
          const previous = visible[index - 1]
          const clock = clockTime(item.when)
          const when = pageTime(item.when, timezone)
          const heading = grouped ? previous?.day !== day && pageDay(item.when, timezone) :
            mixed && previous?.future !== future && (future ? 'Coming up' : 'Earlier')
          return <Fragment key={index}>
            {heading && <li className="dui-timeline-day"><h3>{heading}</h3></li>}
            <li className="dui-timeline-item" data-tone={item.status?.tone}>
              <time className="dui-timeline-at dim" dateTime={item.when} title={absTime(item.when)}>
                {grouped ? clock !== '00:00' && clock : when}
              </time>
              <span className="dui-timeline-mark" aria-hidden="true" />
              <div>
                <span className="dui-timeline-title">
                  {item.link ? <LinkControl link={item.link} label={item.title} /> : item.title}
                </span>
                {item.description && <span className="dui-timeline-desc">{item.description}</span>}
                {item.meta && <span className="dui-activity-detail">{item.meta}</span>}
                {item.related?.map((status, i) => <Status status={status} key={i} />)}
              </div>
              {item.status && <Status status={item.stopped ? { ...item.status, tone: 'stopped' } : item.status} />}
            </li>
          </Fragment>
        })}
      </ol>
      {items.length > 20 && <nav className="dui-table-pager" aria-label="Timeline pages">
        <span>{start + 1} to {start + visible.length} of {items.length} {snapshot?.listPlural}</span>
        {page > 0 && <button className="druks-button" onClick={() => setPage(page - 1)}>Previous</button>}
        {start + 20 < items.length && <button className="druks-button" onClick={() => setPage(page + 1)}>Next</button>}
      </nav>}
      {!!snapshot?.datedTotal && <p className="dui-list-note">
        Only {pageNumber(items.length)} of {pageNumber(snapshot.datedTotal)} {snapshot.listPlural} are listed.
      </p>}
      <MissingValues />
    </div>
  )
}

export function Progress({
  label,
  completed,
  total,
  steps,
}: {
  label: string
  completed: number | null
  total: number
  steps: ProgressStep[]
}) {
  if (steps.length > 0) {
    // Staged work has no measurable value — a tone is presentation, not a count
    // — so each step announces its own state inside a named group.
    return (
      <div className="dui-progress" role="group" aria-label={label}>
        <div className="dui-progress-head">
          <span>{label}</span>
          <span className="mono dim">{steps.length} steps</span>
        </div>
        <ol className="dui-progress-steps">
          {steps.map((step) => (
            <li key={step.label} className="dui-progress-step">
              <Status status={step.status} />
              <span>{step.label}</span>
            </li>
          ))}
        </ol>
      </div>
    )
  }
  // Unknown progress still reads as a state, in text and to a screen reader.
  const reading = completed === null ? 'still running' : `${completed} of ${total}`
  const share = completed === null ? 0 : Math.min(1, Math.max(0, completed / (total || 1)))
  return (
    <div className="dui-progress">
      <div className="dui-progress-head">
        <span>{label}</span>
        <span className="mono dim">{reading}</span>
      </div>
      <div
        className={completed === null ? 'dui-progress-bar dui-progress-unknown' : 'dui-progress-bar'}
        role="progressbar"
        aria-label={label}
        aria-valuetext={reading}
        aria-valuenow={completed ?? undefined}
        aria-valuemin={0}
        aria-valuemax={total}
      >
        <span className="dui-progress-fill" style={{ width: `${share * 100}%` }} />
      </div>
    </div>
  )
}

export function Image({
  url,
  alternativeText,
  caption,
}: {
  url: string
  alternativeText: string
  caption: string
}) {
  // Which url failed, not whether one did: a followed snapshot that brings a new
  // url gets a fresh try rather than the last one's fallback.
  const [failed, setFailed] = useState('')
  return (
    <figure className="dui-image">
      {failed === url ? (
        <div className="dui-image-missing dim">{alternativeText}</div>
      ) : (
        <img src={url} alt={alternativeText} onError={() => setFailed(url)} loading="lazy" />
      )}
      {caption && <figcaption className="dui-image-caption dim">{caption}</figcaption>}
    </figure>
  )
}

export function Video({ url, title }: { url: string; title: string }) {
  return (
    <figure className="dui-video">
      <video src={url} controls preload="metadata" aria-label={title}>
        <a className="dui-link" href={url}>
          {title}
        </a>
      </video>
    </figure>
  )
}

export function Files({ title, files }: { title: string; files: FileSummary[] }) {
  const { snapshot } = useContext(PagesContext)
  const row = snapshot?.tabCounts
  if (!files.length) return null
  return (
    <div className="dui-files">
      {title && (row ? <h3 className="dui-block-title">{title}</h3> : <h2 className="dui-block-title">{title}</h2>)}
      <ul className="dui-file-list">
        {files.map((file) => (
          <li key={file.id} className="dui-file">
            <span className="dui-file-kind">
              {file.contentType.startsWith('image/')
                ? <img src={file.url} alt={file.name} loading="lazy" />
                : <File size={16} aria-hidden="true" />}
            </span>
            <span>
              {row ? file.name : <FileLink file={file} />}
              <small>{!row && <span>{file.contentType}</span>} <span>{fileSize(file.size)}</span></small>
            </span>
            {row && <a className="dui-link" href={file.url} target="_blank" rel="noreferrer">Open</a>}
          </li>
        ))}
      </ul>
    </div>
  )
}

export function FileLink({ file }: { file: FileSummary }) {
  return <LinkControl link={{ block: 'link', url: file.url, label: file.name, arguments: {}, page: '', subject: null }} />
}

// eslint-disable-next-line react-refresh/only-export-components -- Uploads and file lists show the same units.
export function fileSize(bytes: number): string {
  const units = ['B', 'KB', 'MB']
  let size = bytes
  let unit = 0
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024
    unit += 1
  }
  return `${Math.round(size)} ${units[unit]}`
}
