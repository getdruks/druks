import { useState } from 'react'

import type { ActivityLine, FileSummary, ProgressStep, StatusValue, TimelineItem } from '../api/types'
import { Markdown } from '../components/Markdown'
import { RelTime } from '../components/RelTime'
import { useFormatters } from '../lib/preferences'
import { LinkControl } from './LinkControl'
import './SubjectActivity.css'

// How much of one call a page block reads. A page can hold several.

export function Status({ status }: { status: StatusValue }) {
  const className = `dui-status dui-status-${status.tone}`
  if (status.link) {
    return <LinkControl link={status.link} label={status.label} className={className} />
  }
  return <span className={className}>{status.label}</span>
}

/** What happened to a subject, newest first, as Druks ordered it. */
export function SubjectActivity({ lines }: { lines?: ActivityLine[] }) {
  const { timezone, clockTime } = useFormatters()
  if (!lines?.length) return null
  // en-GB writes "Thu, 17 Dec". The line shows "Thu 17 Dec, 09:03".
  const day = new Intl.DateTimeFormat('en-GB', {
    timeZone: timezone, weekday: 'short', day: 'numeric', month: 'short',
  })
  return (
    <ul className="dui-activity">
      {lines.map((line, index) => (
        <li key={index} data-mark={line.mark}>
          {/* Only a fact that a workflow announced has a workflow, and its text is Markdown. */}
          {line.workflow ? <Markdown source={line.text} /> : line.text}
          {line.note && <blockquote>{line.note}</blockquote>}
          <div className="dui-activity-detail">
            <time dateTime={line.when}>{day.format(new Date(line.when)).replace(',', '')}, {clockTime(line.when)}</time>
            {line.workflow && ` · ${line.workflow}`}
            {line.row && <> · <LinkControl link={line.row} /></>}
          </div>
        </li>
      ))}
    </ul>
  )
}

export function Timeline({ title, items }: { title: string; items: TimelineItem[] }) {
  if (!items.length) return null
  // Already oldest first: Druks orders the items where their stamps keep full
  // precision.
  const ordered = items
  return (
    <div className="dui-timeline">
      {title && <h3 className="dui-block-title">{title}</h3>}
      <ol className="dui-timeline-items">
        {ordered.map((item, index) => (
          <li key={index} className="dui-timeline-item">
            <span className="dui-timeline-at mono dim">
              <RelTime iso={item.when} />
            </span>
            <span className="dui-timeline-title">
              {item.link ? <LinkControl link={item.link} label={item.title} /> : item.title}
            </span>
            {item.status && <Status status={item.status} />}
            {item.description && <span className="dui-timeline-desc dim">{item.description}</span>}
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
        className={`dui-progress-bar ${completed === null ? 'dui-progress-unknown' : ''}`}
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
  if (!files.length) return null
  return (
    <div className="dui-files">
      {title && <h3 className="dui-block-title">{title}</h3>}
      <ul className="dui-file-list">
        {files.map((file) => (
          <li key={file.id} className="dui-file">
            {file.contentType.startsWith('image/') && (
              <img className="dui-file-preview" src={file.url} alt={file.name} loading="lazy" />
            )}
            <a className="dui-link" href={file.url}>
              {file.name}
            </a>
            <span className="mono dim">{file.contentType}</span>
            <span className="mono dim">{fileSize(file.size)}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function fileSize(bytes: number): string {
  const units = ['B', 'kB', 'MB', 'GB']
  let size = bytes
  let unit = 0
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024
    unit += 1
  }
  return `${unit === 0 ? size : size.toFixed(1)} ${units[unit]}`
}
