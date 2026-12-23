import { createContext } from 'react'
import { getAppUI, type SubjectTarget } from '../apps/registry'

import type { Block, Field, Follows, Link, Operation, PageEntry, PageSnapshot } from '../api/types'

// Which app's pages a block tree belongs to. A Link carries a page name. Only
// this table turns that name into a URL. The renderer reads the table here. No
// nested block passes it on.
export const PagesContext = createContext<{
  app: string
  target?: SubjectTarget
  pages: PageEntry[]
  operations: Operation[]
  formActionsElement?: HTMLDivElement | null
  question?: {
    position: number
    total: number
    previous?: string
    next?: string
    onAnswer: () => Promise<void>
  }
  /** The path of the page, when the browser's address is not the page's own. */
  path?: string
}>({
  app: '',
  pages: [],
  operations: [],
})

export interface Tab {
  href: string
  label: string
}

// The tab of the app that the person last opened. A detail page links back to it.
// Empty when there is none, as after a direct open.
export const OpenedTabContext = createContext<Tab | undefined>(undefined)

// The named region a block sits in, if any. An action that refreshes its region
// reads this to know which one.
export const RegionContext = createContext('')

// Whether the surface around a block shows the block's text form when the page
// cannot draw the block, or a value inside it.
export const HasTextFormContext = createContext(false)

/** Empty when an argument is missing, which reads as a broken link. */
export function fillPath(path: string, args: Record<string, string>): string {
  let missing = false
  const query = new URLSearchParams(args)
  const filled = path.replace(/\{([a-zA-Z_][a-zA-Z0-9_]*)(:path)?\}/g, (_whole, name: string) => {
    const value = args[name]
    if (value === undefined) {
      missing = true
      return ''
    }
    query.delete(name)
    return encodeURIComponent(value).replace(/[!'()*]/g, (mark) =>
      '%' + mark.charCodeAt(0).toString(16).toUpperCase(),
    )
  })
  if (missing) return ''
  return query.size ? `${filled}?${query}` : filled
}

/** Empty when the page name or an argument is missing. A subject opens the
 * page its app gives it. */
export function hrefForLink(link: Link, app: string, pages: PageEntry[]): string {
  if (link.url) return link.url
  if (link.subject) {
    if (!app) return ''
    const subject = { type: link.subject.subjectType, id: link.subject.subjectId }
    return getAppUI(app)?.subjectPath?.(subject) ?? `/${app}/${subject.type}/${encodeURIComponent(subject.id)}`
  }
  const target = pages.find((entry) => entry.name === link.page)
  return target ? fillPath(target.path, link.arguments) : ''
}

export function isOutbound(url: string): boolean {
  return /^https?:\/\//i.test(url)
}

export function isServerHref(href: string): boolean {
  return href.startsWith('/api/')
}

/** Whether a link opens in a new tab: an absolute URL does, and so does a server route in
 * a page that a message shows, because this tab holds the chat. ``path`` is set only for
 * such a page. */
export function opensInNewTab(link: Link, href: string, path: string | undefined): boolean {
  return isOutbound(link.url) || (isServerHref(href) && path !== undefined)
}

/** The tab strip a page belongs to: its family root first, then the root's
 * static children in declaration order. A child is static when the path it
 * adds to its parent carries no route parameter. No family, no tabs. */
export function tabsFor(pages: PageEntry[], root: PageEntry): PageEntry[] {
  const children = pages
    .filter(
      (entry) => entry.parent === root.name && !entry.path.slice(root.path.length).includes('{'),
    )
    .sort((first, second) => first.order - second.order)
  if (children.length === 0) return []
  return [root, ...children]
}

/** The tab at ``path``: an entry of the app's navigation, or a page of a tab strip.
 * ``/notes/new`` is static, but it is no tab. */
export function tabAt(
  navigation: readonly (readonly [url: string, label: string, ...rest: unknown[]])[],
  pages: PageEntry[],
  path: string,
): Tab | undefined {
  const entry = navigation.find(([url]) => url === path)
  if (entry) return { href: path, label: entry[1] }
  const page = pages.find((candidate) => candidate.path === path)
  if (!page) return undefined
  const root = pages.find((candidate) => candidate.name === page.parent) ?? page
  return tabsFor(pages, root).length ? { href: path, label: page.label } : undefined
}

/** A detail page has a route parameter in the path that it adds to its parent.
 * With no parent, the parameter is in its whole path. Every other child is a tab. */
export function isDetail(pages: PageEntry[], current: PageEntry): boolean {
  const parent = pages.find((entry) => entry.name === current.parent)
  const own = parent ? current.path.slice(parent.path.length) : current.path
  return own.includes('{')
}

/** Where a detail page links back to: the parent that its entry names. Else it is
 * the declared page whose path is the longest proper prefix of its own. */
export function parentOf(pages: PageEntry[], current: PageEntry): PageEntry | undefined {
  const declared = pages.find((entry) => entry.name === current.parent)
  if (declared) return declared
  return pages
    .filter((entry) => current.path.startsWith(`${entry.path}/`))
    .sort((first, second) => second.path.length - first.path.length)[0]
}

/** The live URL of an ancestor page: the current location cut to that page's
 * depth. The parameters already in the URL come along. */
export function hrefUnder(location: string, ancestor: PageEntry): string {
  return location.split('/').slice(0, ancestor.path.split('/').length).join('/')
}

const DECISION_QUERY = new Set(['run', 'parkedAt'])

/** Query string a page read carries: filters, not the decision the shell parked. */
export function pageFilterSearch(search: string): string {
  const query = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search)
  for (const name of DECISION_QUERY) query.delete(name)
  const names: string[] = []
  query.forEach((_value, key) => names.push(key))
  const next = new URLSearchParams()
  for (const key of names.sort()) {
    const value = query.get(key)
    if (value) next.set(key, value)
  }
  return next.toString()
}

export function pageQueryKey(
  app: string,
  path: string,
  search: string,
): ['page', string, string, string] {
  return ['page', app, path, search]
}

export function startingValue(field: Field): [string, unknown] {
  if (field.field === 'multi_upload') return [field.name, []]
  // An upload starts empty. No value the server sends could put a file back
  // into a file input, and the browser would refuse it if it tried.
  if (field.field === 'upload') return [field.name, null]
  if (field.field === 'secret') return [field.name, '']
  // A field of one row holds that row, or null, as the operation takes it.
  if (field.field === 'rows') return [field.name, field.isMany ? field.value : (field.value[0] ?? null)]
  if (field.field === 'text_area' && field.isList) {
    const lines = field.value.split('\n').map((line) => line.trim())
    return [field.name, lines.filter(Boolean)]
  }
  if (field.field === 'select' || field.field === 'radio') {
    if (field.options.some((option) => option.value === field.value)) {
      return [field.name, field.value]
    }
    // A door wants a required select's option id, not its empty declared value.
    if (field.isRequired) {
      const first = field.options[0]
      if (first) return [field.name, first.value]
    }
  }
  return [field.name, field.value]
}

export function formsNeedFreshValues(blocks: Block[]): boolean {
  return blocks.some((block) => {
    const children = block.block === 'cards' ? block.cards : inside(block)
    if (children) return formsNeedFreshValues(children)
    if (block.block !== 'form') return false
    if (block.layout === 'inplace') return true
    return block.fields.some((field) => {
      const [, value] = startingValue(field)
      // A form sends zero and false even when the person makes no change.
      if (Array.isArray(value)) return value.length > 0
      return value != null && value !== ''
    })
  })
}

/** Every subject this snapshot watches: the page's own, and each named
 * region's. One entry per subject. A page that follows the same subject
 * twice opens one stream. */
export function followedSubjects(snapshot: PageSnapshot): Follows[] {
  const found = new Map<string, Follows>()
  const take = (follows: Follows | null) => {
    if (follows) found.set(`${follows.subjectType}/${follows.subjectId}`, follows)
  }
  take(snapshot.follows)
  take(snapshot.status?.subject ?? null)
  for (const region of regionsIn(snapshot.blocks)) take(region.follows)

  return [...found.values()]
}

export function pageWatches(page: PageSnapshot, subject: Follows): boolean {
  return watches(page.follows, subject) || watches(page.status?.subject ?? null, subject)
}

/** Take the regions that watch ``subject`` from ``fresh`` and put them in place
 * of the ones ``previous`` holds. The same read gives the tab counts and
 * whether the list still needs updates from the dock.
 * Nothing else re-renders. The fresh snapshot replaces a page that watches
 * ``subject`` itself. */
export function mergeRegions(
  previous: PageSnapshot,
  fresh: PageSnapshot,
  subject: Follows,
): PageSnapshot {
  if (pageWatches(previous, subject)) return fresh
  const standing = regionsIn(previous.blocks).filter((region) => watches(region.follows, subject))
  if (standing.length === 0) return previous
  const replacements = new Map(
    regionsIn(fresh.blocks)
      .filter((region) => watches(region.follows, subject))
      .map((region) => [region.name, region]),
  )
  // A page that dropped or renamed one of these regions is a different page.
  // Nothing is left to merge into. Take the new one whole.
  if (standing.length !== replacements.size) return fresh
  if (standing.some((region) => !replacements.has(region.name))) return fresh
  return {
    ...previous,
    isRefreshedWithDock: fresh.isRefreshedWithDock,
    tabCounts: fresh.tabCounts,
    blocks: replaceRegions(previous.blocks, replacements),
  }
}

function watches(follows: Follows | null, subject: Follows): boolean {
  return (
    !!follows &&
    follows.subjectType === subject.subjectType &&
    follows.subjectId === subject.subjectId
  )
}

/** Take one named region from ``fresh`` and put it in place of the one
 * ``previous`` holds. What an action refreshes is the region it sits in. Nothing
 * else on the page moves. */
export function mergeRegion(
  previous: PageSnapshot,
  fresh: PageSnapshot,
  name: string,
): PageSnapshot {
  const replacement = regionsIn(fresh.blocks).find((region) => region.name === name)
  if (!replacement) return fresh
  return { ...previous, blocks: replaceRegions(previous.blocks, new Map([[name, replacement]])) }
}

type Region = Extract<Block, { block: 'section' }>

// Every block that holds other blocks. A region can sit inside any of them.
function inside(block: Block): Block[] | undefined {
  if (block.block === 'section' || block.block === 'card') return block.blocks
  if (block.block === 'stack' || block.block === 'columns') return block.blocks
  return undefined
}

// A page snapshot is data that an app produced. This code runs in the component
// body, where no error boundary catches a throw. A shape that is not a block
// list holds no regions. The renderer tells the app about it.
function regionsIn(blocks: Block[]): Region[] {
  if (!Array.isArray(blocks)) return []
  const found: Region[] = []
  for (const block of blocks) {
    if (block.block === 'section' && block.name) found.push(block)
    const nested = inside(block)
    if (nested) found.push(...regionsIn(nested))
  }
  return found
}

function replaceRegions(blocks: Block[], replacements: Map<string, Region>): Block[] {
  if (!Array.isArray(blocks)) return blocks
  let changed = false
  const next = blocks.map((block): Block => {
    if (block.block === 'section') {
      const fresh = replacements.get(block.name)
      if (fresh) {
        changed = true
        return fresh
      }
    }
    // Only a block that holds blocks can hold a region.
    if (
      block.block !== 'section' &&
      block.block !== 'card' &&
      block.block !== 'stack' &&
      block.block !== 'columns'
    ) {
      return block
    }
    const inner = replaceRegions(block.blocks, replacements)
    // Nothing under this block moved. Hand back the block itself. React
    // sees the same object and renders none of it again.
    if (inner === block.blocks) return block
    changed = true
    return { ...block, blocks: inner }
  })
  if (changed) return next
  return blocks
}

/** Runs with a decision control in this page, including nested cards and regions. */
export function gateRuns(blocks: Block[]): string[] {
  return blocks.flatMap((block) => {
    if (block.block === 'gate_controls') {
      return block.status.gate && block.status.run ? [block.status.run] : []
    }
    if (block.block === 'cards') return gateRuns(block.cards)
    const nested = inside(block)
    return nested ? gateRuns(nested) : []
  })
}
