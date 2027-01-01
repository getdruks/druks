import { File } from 'lucide-react'
import { useContext, useState } from 'react'

import type { ActivityLine, FileSummary, ProgressStep, StatusValue, TimelineItem } from '../api/types'
import { Markdown } from '../components/Markdown'
import { pageTime } from '../lib/format'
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
  return (
    <>
      <ol className="dui-activity">
        {(snapshot?.tabCounts ? lines.slice(page * 20, page * 20 + 20) : lines).map((line, index) => (
          <li key={index} data-mark={line.mark}>
            {/* Only a fact that a workflow announced has a workflow, and its text is Markdown. */}
            {line.workflow ? <Markdown source={line.text} /> : line.text}
            {line.note && <blockquote>{line.note}</blockquote>}
            <div className="dui-activity-detail">
              <time dateTime={line.when}>{manifest ? pageTime(line.when, timezone) : dayAndTime(line.when)}</time>
              {line.workflow && ` · ${line.workflow}`}
              {line.row && <> · <LinkControl link={line.row} /></>}
            </div>
          </li>
        ))}
      </ol>
      {snapshot?.tabCounts && lines.length > 20 && <nav className="dui-table-pager" aria-label="Activity pages">
        <span>{page * 20 + 1} to {Math.min(lines.length, page * 20 + 20)} of {lines.length}</span>
        {page > 0 && <button className="druks-button" onClick={() => setPage(page - 1)}>Previous</button>}
        {page * 20 + 20 < lines.length && <button className="druks-button" onClick={() => setPage(page + 1)}>Next</button>}
      </nav>}
    </>
  )
}

/** The items, oldest first, as Druks ordered them. */
export function Timeline({ title, items }: { title: string; items: TimelineItem[] }) {
  const { absTime, dayAndTime, timezone } = useFormatters()
  const { manifest } = useContext(PagesContext)
  if (!items.length) return null
  return (
    <div className="dui-timeline">
      {title && <h2 className="dui-block-title">{title}</h2>}
      <ol className="dui-timeline-items">
        {items.map((item, index) => (
          <li key={index} className="dui-timeline-item">
            <time className="dui-timeline-at dim" dateTime={item.when} title={absTime(item.when)}>
              {manifest ? pageTime(item.when, timezone) : dayAndTime(item.when)}
            </time>
            <span className="dui-timeline-title">
              {item.link ? <LinkControl link={item.link} label={item.title} /> : item.title}
            </span>
            {item.status && <Status status={item.status} />}
            {item.description && (
              <span className="dui-timeline-desc dim">
                {item.descriptionLink ? (
                  <LinkControl link={item.descriptionLink} label={item.description} />
                ) : item.description}
              </span>
            )}
          </li>
        ))}
      </ol>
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
