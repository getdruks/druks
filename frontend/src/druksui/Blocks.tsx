import {
  Archive, Banknote, Briefcase, ChartColumn, ClipboardList, File, Image as Picture,
  Mail, Megaphone, Newspaper, Phone, Sprout, Truck, Users, Video as VideoIcon, type LucideIcon,
} from 'lucide-react'
import {
  createContext, useContext, useEffect, useId, useRef, useState,
  useSyncExternalStore, type DragEvent as ReactDragEvent, type ReactNode,
} from 'react'
import { Link as RouteLink } from 'wouter'

import type { Action, Block, CardBlock } from '../api/types'
import { AppGlyph } from '../components/AppGlyph'
import { Markdown } from '../components/Markdown'
import { pageDuration, pageTime } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import { PostFigure } from './PreviewTabs'
import { workState } from '../lib/states'
import { Calendar } from './Calendar'
import { GateControls, WorkflowFailure } from './GateControls'
import { Chart, Controls, Facts, ImageGallery, List, Metrics, PlainText, Table, WorkflowLine } from './DataBlocks'
import { FoldedText } from './FoldedText'
import { ActionButton, Form, useAction } from './Form'
import { LinkControl } from './LinkControl'
import { Files, Image, Progress, Status, SubjectActivity, Timeline, Video } from './RunBlocks'
import {
  HasTextFormContext,
  hrefForLink,
  isServerHref,
  opensInNewTab,
  PagesContext,
  RegionContext,
} from './pages'

const CardsZoneContext = createContext('')

type CardsDrag = {
  source: string
  over: string
  card: CardBlock
  payload: Record<string, unknown>
  accept: (payload: Record<string, unknown>) => void
}

let cardsDrag: CardsDrag | null = null
const cardsDragListeners = new Set<() => void>()

function subscribeCardsDrag(listener: () => void) {
  cardsDragListeners.add(listener)
  return () => {
    cardsDragListeners.delete(listener)
  }
}

function onWindowDragOver(event: DragEvent) {
  if (!cardsDrag) return
  const node = event.target instanceof Element ? event.target.closest('[data-cards-zone]') : null
  if (node || cardsDrag.over === cardsDrag.source) return
  setCardsDrag({ ...cardsDrag, over: cardsDrag.source })
}

function finishCardsDrop(raw: string) {
  const current = cardsDrag
  setCardsDrag(null)
  if (current && raw && current.over !== current.source) {
    current.accept(JSON.parse(raw) as Record<string, unknown>)
  }
}

function setCardsDrag(next: CardsDrag | null) {
  if (
    cardsDrag === next ||
    (cardsDrag &&
      next &&
      cardsDrag.source === next.source &&
      cardsDrag.over === next.over &&
      cardsDrag.card === next.card)
  ) {
    return
  }
  const isStart = !cardsDrag && next
  const isEnd = cardsDrag && !next
  cardsDrag = next
  if (isStart) window.addEventListener('dragover', onWindowDragOver)
  if (isEnd) window.removeEventListener('dragover', onWindowDragOver)
  cardsDragListeners.forEach((listener) => listener())
}

function useCardsDrag() {
  return useSyncExternalStore(subscribeCardsDrag, () => cardsDrag)
}

function isDragged(card: CardBlock, drag: CardsDrag) {
  return JSON.stringify(card.drag ?? {}) === JSON.stringify(drag.payload)
}

export function Blocks({ blocks }: { blocks: Block[] }) {
  // A block of another kind that comes or goes above a form must not change the form's key. A new key loses the typed text.
  const countsByKind: Record<string, number> = {}
  return (
    <>
      {blocks.map((block) => {
        countsByKind[block.block] = (countsByKind[block.block] ?? 0) + 1
        return <BlockContent key={`${block.block}-${countsByKind[block.block]}`} block={block} />
      })}
    </>
  )
}

function BlockContent({ block }: { block: Block }) {
  const enclosingRegion = useContext(RegionContext)
  const { target, snapshot, inlineFilters } = useContext(PagesContext)
  const hasTextForm = useContext(HasTextFormContext)

  switch (block.block) {
    case 'text':
      if (snapshot?.tabCounts) return <RecordText block={block} />
      return <p className="dui-text">{block.text}</p>
    case 'markdown':
      if (snapshot?.tabCounts) return <RecordText block={block} />
      return <Markdown source={block.text} className="dui-markdown" />
    case 'quote':
      return <blockquote className="dui-quote">{block.text}</blockquote>
    case 'divider':
      return <hr className="dui-divider" />
    case 'link':
      return <LinkControl link={block} />
    case 'action':
      if (snapshot?.forms?.[block.operation]?.kind === 'remove') return <div className="dui-page-end"><ActionButton action={block} /></div>
      return <ActionButton action={block} />
    case 'form':
      return (
        <Form
          title={block.title}
          description={block.description}
          fields={block.fields}
          action={block.action}
          extraActions={block.extraActions}
          submit={block.submit}
          layout={block.layout}
        />
      )
    case 'gate_controls':
      if (target && target.run !== block.status.run) return null
      if (workState(block.status) === 'stopped') {
        return <WorkflowFailure key={block.status.run} status={block.status} />
      }
      if (snapshot?.tabCounts && workState(block.status) === 'working') return <WorkflowLine status={block.status} />
      if (!block.status.gate || !block.status.run) return null
      return <GateControls key={block.status.run} run={block.status.run} expected={target?.parkedAt} />
    case 'subject_activity':
      return <SubjectActivity lines={block.lines} />
    case 'timeline':
      return <Timeline title={block.title} items={block.items} />
    case 'calendar':
      return <Calendar month={block.month} items={block.items} />
    case 'progress':
      return (
        <Progress
          label={block.label}
          completed={block.completed}
          total={block.total}
          steps={block.steps}
        />
      )
    case 'image':
      return (
        <Image url={block.url} alternativeText={block.alternativeText} caption={block.caption} />
      )
    case 'video':
      return <Video url={block.url} title={block.title} />
    case 'files':
      return <Files title={block.title} files={block.files} />
    case 'chart':
      return (
        <Chart
          kind={block.kind}
          title={block.title}
          categories={block.categories}
          series={block.series}
          categoryLabel={block.categoryLabel}
          valueLabel={block.valueLabel}
        />
      )
    case 'image_gallery':
      return <ImageGallery title={block.title} images={block.images} />
    case 'metrics':
      return <Metrics title={block.title} metrics={block.metrics} />
    case 'facts':
      return <Facts title={block.title} facts={block.facts} missing={block.missing} fill={block.fill} />
    case 'table':
      return (
        <Table
          title={block.title}
          columns={block.columns}
          rows={block.rows}
          empty={block.empty && <BlockContent block={block.empty} />}
          select={block.select}
          actions={block.actions}
        />
      )
    case 'list':
      return <List title={block.title} items={block.items} />
    case 'stack':
      if (!block.blocks.length) return null
      return (
        <div className={`dui-stack dui-stack-${block.gap}`}>
          <Blocks blocks={block.blocks} />
        </div>
      )
    case 'columns': {
      if (!block.blocks.length) return null
      let className = 'dui-columns'
      if (block.layout === 'sidebar') className = 'dui-columns dui-columns-sidebar'
      if (block.layout === 'split') className = 'dui-columns-split'
      return (
        <div className={className}>
          {block.blocks.map((column, index) => (
            block.layout === 'sidebar' && index === 1 ? (
              <aside key={index} className="dui-column"><BlockContent block={column} /></aside>
            ) : <div key={index} className="dui-column"><BlockContent block={column} /></div>
          ))}
        </div>
      )
    }
    case 'callout':
      return (
        <div className={`dui-callout dui-callout-${block.tone}`} role="note">
          {block.title && <h2 className="dui-callout-title">{block.title}</h2>}
          <div className="dui-callout-text">{block.text}</div>
          <Controls controls={block.controls} />
        </div>
      )
    case 'empty_state':
      return (
        <EmptyPanel title={block.title} description={block.description}>
          <Controls controls={block.controls} />
        </EmptyPanel>
      )
    case 'card':
      // A card that is a link opens the whole text, so only a plain card folds.
      if (!block.link && block.blocks.length === 1 && block.blocks[0]!.block === 'markdown') {
        return (
          <CardPanel block={block}>
            <FoldedText><Blocks blocks={block.blocks} /></FoldedText>
          </CardPanel>
        )
      }
      return <CardPanel block={block} />
    case 'cards':
      if (!block.drop) return <CardsStatic block={block} />
      return <CardsDrop block={block} drop={block.drop} />
    case 'section': {
      if (snapshot?.drawings && block.name.startsWith('drawing_')) {
        const drawing = snapshot.drawings[Number(block.name.slice(8))]
        if (drawing) return (
          <section className="dui-section">
            <h2 className="dui-section-title">{drawing.label}</h2>
            <div className="review-preview">
              <PostFigure accounts={drawing.accounts} values={drawing.values} markdown={Boolean(drawing.markdown)} />
            </div>
          </section>
        )
      }
      return (
        <section
          className="dui-section"
          id={snapshot?.tabCounts && block.name.startsWith('list_') ? block.name : undefined}
          data-region={block.name || undefined}
        >
          <RegionContext.Provider value={block.name || enclosingRegion}>
            {block.title || block.controls.length ? (
              <div className="dui-section-head">
                {block.title && <h2 className="dui-section-title">{block.title}
                  {block.count != null && <> <small>{snapshot?.overview && (block.name === 'recent' || block.name.startsWith('next_')) ? '5 of ' : ''}{block.count}</small></>}
                </h2>}
                <Controls controls={block.controls} isInSectionHead />
              </div>
            ) : null}
            {snapshot?.tabCounts && block.name === 'history' && <Finished />}
            {block.name.startsWith('list_') && inlineFilters}
            <Blocks blocks={block.name === 'history' && block.controls.length ? block.blocks.map(child =>
              child.block === 'subject_activity' ? { ...child, lines: child.lines?.slice(0, 5) } : child) : block.blocks} />
          </RegionContext.Provider>
        </section>
      )
    }
    default: {
      const kind = (block as { block: string }).block
      if (hasTextForm) throw new Error(`this dashboard cannot render a ${kind} block`)
      // An app on a newer Druks than this shell. Name the block and keep the
      // rest of the page.
      return (
        <div className="dui-unknown mono" role="alert">
          this dashboard cannot render a {kind} block
        </div>
      )
    }
  }
}

// A manifest may name a mark for the empty page that the dock does not carry.
const EMPTY_MARKS: Record<string, LucideIcon> = {
  archive: Archive, banknote: Banknote, briefcase: Briefcase, 'chart-column': ChartColumn,
  'clipboard-list': ClipboardList, file: File, image: Picture, mail: Mail, megaphone: Megaphone,
  newspaper: Newspaper, phone: Phone, sprout: Sprout, truck: Truck, users: Users, video: VideoIcon,
}

export function EmptyPanel({ title, description, mark, failed, children }: {
  title: string
  description?: string
  mark?: ReactNode
  failed?: boolean
  children?: ReactNode
}) {
  const { icon = 'box' } = useContext(PagesContext)
  const Icon = EMPTY_MARKS[icon]
  return (
    <div className="dui-empty">
      <span className="dui-empty-mark" aria-hidden="true" data-failed={failed || undefined}>
        {mark ?? (Icon ? <Icon size={28} /> : <AppGlyph name={icon} size={28} />)}
      </span>
      <h2 className="dui-empty-title">{title}</h2>
      {description && <p className="dui-empty-desc">{description}</p>}
      {children}
    </div>
  )
}

function CardPanel({ block, children }: { block: CardBlock; children?: ReactNode }) {
  const { app, pages, path } = useContext(PagesContext)
  const wrapHref = block.link && !block.controls.length ? hrefForLink(block.link, app, pages) : ''
  const title = block.title && (
    <h2 className="dui-card-title">
      {block.link && !wrapHref ? <LinkControl link={block.link} label={block.title} /> : block.title}
    </h2>
  )
  const inner = (
    <>
      {title}
      {block.description && <div className="dui-card-desc dim">{block.description}</div>}
      {children ?? <Blocks blocks={block.blocks} />}
      <Controls controls={block.controls} />
    </>
  )
  if (wrapHref && block.link) {
    if (opensInNewTab(block.link, wrapHref, path)) {
      return (
        <a className="dui-card" href={wrapHref} target="_blank" rel="noreferrer" draggable={false}>
          {inner}
        </a>
      )
    }
    if (isServerHref(wrapHref)) {
      return (
        <a className="dui-card" href={wrapHref} draggable={false}>
          {inner}
        </a>
      )
    }
    return (
      <RouteLink href={wrapHref} className="dui-card" draggable={false}>
        {inner}
      </RouteLink>
    )
  }
  return <div className="dui-card">{inner}</div>
}

function cardsClass(layout: 'wrap' | 'stack' | 'tiles' | undefined) {
  if (layout === 'stack') return 'dui-cards dui-cards-stack'
  if (layout === 'tiles') return 'dui-cards dui-cards-tiles'
  return 'dui-cards'
}

function CardsStatic({
  block,
}: {
  block: Extract<Block, { block: 'cards' }>
}) {
  const inside = block.cards.length ? (
    <ul className={cardsClass(block.layout)}>
      {block.cards.map((card, index) => (
        <li key={index}>
          <BlockContent block={card} />
        </li>
      ))}
    </ul>
  ) : (
    block.empty && <BlockContent block={block.empty} />
  )
  if (!inside) return null
  return (
    <div className="dui-cards-block">
      {block.title && <h2 className="dui-block-title">{block.title}</h2>}
      {inside}
    </div>
  )
}

function CardItem({ card }: { card: CardBlock }) {
  const zone = useContext(CardsZoneContext)
  const drag = useCardsDrag()
  // A drag sets it. Then the click that the browser fires after the drag does not
  // navigate. A real click clears it with its own pointerdown.
  const skipClick = useRef(false)
  const payload = card.drag ?? {}
  const isMovable = Boolean(zone && Object.keys(payload).length)
  const isPickedUp = Boolean(drag && drag.source === zone && isDragged(card, drag))
  const isAway = Boolean(isPickedUp && drag && drag.over !== zone)
  let className
  if (isPickedUp) className = 'dui-cards-item-dim'
  if (isAway) className = 'dui-cards-item-away'

  function startDrag(event: ReactDragEvent) {
    skipClick.current = true
    event.dataTransfer.setData('application/json', JSON.stringify(payload))
    event.dataTransfer.setData('text/x-druks-zone', zone)
    setCardsDrag({
      source: zone,
      over: zone,
      card,
      payload,
      accept: () => {},
    })
  }

  return (
    <li
      className={className}
      draggable={isMovable}
      aria-hidden={isAway || undefined}
      onDragStart={isMovable ? startDrag : undefined}
      onDragEnd={() => setCardsDrag(null)}
      onPointerDown={() => {
        skipClick.current = false
      }}
      onClickCapture={(event) => {
        if (isMovable && skipClick.current) {
          event.preventDefault()
          event.stopPropagation()
          skipClick.current = false
        }
      }}
    >
      <BlockContent block={card} />
    </li>
  )
}

function CardGhost({ card }: { card: CardBlock }) {
  return (
    <li aria-hidden="true">
      <div className="dui-card dui-card-ghost">
        {card.title && <div className="dui-card-title">{card.title}</div>}
        {card.description && <div className="dui-card-desc dim">{card.description}</div>}
      </div>
    </li>
  )
}

function CardsDrop({
  block,
  drop,
}: {
  block: Extract<Block, { block: 'cards' }>
  drop: Action
}) {
  const run = useAction()
  const zone = useId()
  const drag = useCardsDrag()
  const isUnderDrag = drag?.over === zone
  const isReceiving = Boolean(drag && isUnderDrag && drag.source !== zone)
  const classes = ['dui-cards-drop']
  if (drag) classes.push('dui-cards-drop-live')
  if (isUnderDrag) classes.push('dui-cards-drop-over')
  const inside = (
    <>
      {block.cards.length || isReceiving ? (
        <ul className={cardsClass(block.layout)}>
          {block.cards.map((card, index) => (
            <CardItem key={index} card={card} />
          ))}
          {isReceiving && drag ? <CardGhost card={drag.card} /> : null}
        </ul>
      ) : null}
      {block.empty && !block.cards.length ? (
        <div hidden={isReceiving || undefined}>
          <BlockContent block={block.empty} />
        </div>
      ) : null}
    </>
  )
  useEffect(() => {
    return () => {
      if (cardsDrag?.source === zone) setCardsDrag(null)
    }
  }, [zone])
  return (
    <CardsZoneContext.Provider value={zone}>
      <div
        className={classes.join(' ')}
        data-cards-zone={zone}
        onDragEnter={(event) => event.preventDefault()}
        onDragOver={(event) => {
          event.preventDefault()
          if (cardsDrag && cardsDrag.over !== zone) {
            setCardsDrag({
              ...cardsDrag,
              over: zone,
              accept: (payload) => {
                void run.call(drop, payload)
              },
            })
          }
        }}
        onDrop={(event) => {
          event.preventDefault()
          event.stopPropagation()
          finishCardsDrop(event.dataTransfer.getData('application/json'))
        }}
      >
        <div className="dui-cards-block">
          {block.title && <h2 className="dui-block-title">{block.title}</h2>}
          {inside}
        </div>
      </div>
    </CardsZoneContext.Provider>
  )
}

function Finished() {
  const { snapshot } = useContext(PagesContext)
  const { timezone } = useFormatters()
  const status = snapshot?.status?.status
  if (status?.state !== 'finished') return null
  const { label, triggeredAt, finishedAt, accountUsername } = status
  const duration = finishedAt && triggeredAt && (Date.parse(finishedAt) - Date.parse(triggeredAt)) / 1000
  return <p className="dui-finished">
    <Status status={{ label: 'Finished', tone: 'success' }} /> {label}
    {finishedAt && <> · {pageTime(finishedAt, timezone, true)}</>}
    {accountUsername && <> · by {accountUsername.split('@')[0]}</>}
    {duration && duration > 0 ? <> · {pageDuration(duration)}</> : null}
    {snapshot?.cost ? <> · ${snapshot.cost.toFixed(2)}</> : null}
  </p>
}

function RecordText({ block }: { block: Extract<Block, { block: 'text' | 'markdown' }> }) {
  const [expanded, setExpanded] = useState(false)
  const { cancelHref } = useContext(PagesContext)
  const cut = cancelHref && block.text.length > 300 ? 300 : block.text.length > 1200 ? block.text.lastIndexOf('\n\n', 1200) : -1
  const text = cut > 0 && !expanded ? block.text.slice(0, cut) : block.text
  return <div className="dui-record-text" data-folded={!!cancelHref && cut > 0 && !expanded || undefined}>
    {block.block === 'markdown' ? <Markdown source={text} className="dui-markdown" /> : <p className="dui-text"><PlainText text={text} /></p>}
    {cut > 0 && <button className="druks-action-link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      {expanded ? 'Show less' : 'Show all'}
    </button>}
  </div>
}
