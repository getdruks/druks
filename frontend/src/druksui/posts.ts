import { useContext, useEffect, useRef, useState, type ComponentType } from 'react'

import { api } from '../api/client'
import type { AccountCall, AccountCalls, FileSummary } from '../api/types'
import { FacebookPost } from './meta/FacebookPost'
import { InstagramPost } from './meta/InstagramPost'
import { address, PagesContext } from './pages'

/** A file that Druks holds, or one that the person picked and did not send yet. */
export type PostFile = Pick<FileSummary, 'url' | 'contentType' | 'name'> | File

/** What a call that publishes a post sends, by the name of its argument. */
export interface PostProps {
  account: string
  text: string
  file: PostFile | null
  cover: PostFile | null
}

/** The drawing of the post that each call publishes. The shell shows no preview of another call. */
export const POSTS: Partial<Record<string, { network: string; Post: ComponentType<PostProps> }>> = {
  'facebook_pages.publish_post': { network: 'Facebook', Post: FacebookPost },
  'instagram.publish_post': { network: 'Instagram', Post: InstagramPost },
}

const TYPING_PAUSE_MS = 300

/** What tells each post of ``posts`` from the others. Two accounts can have one name, and
 * two rows can be for one account, so a key also counts the posts of its call and account
 * that come before it. */
export function listKeys(posts: AccountCall[]) {
  const counts = new Map<string, number>()
  return posts.map(({ call, account }) => {
    const name = `${call}:${account}`
    const count = counts.get(name) ?? 0
    counts.set(name, count + 1)
    return `${name}:${count}`
  })
}

/** The posts that the calls of ``source`` publish for ``values``, the values of a form by
 * the name of their field, and the post that is open. Druks fills each post, so the shell
 * asks again when the person stops typing. ``posts`` is undefined before the first answer,
 * and empty when Druks gives none. */
export function usePosts(source: AccountCalls | undefined, values: Record<string, unknown>) {
  const { operations } = useContext(PagesContext)
  const [posts, setPosts] = useState<AccountCall[]>()
  const [openKey, setOpenKey] = useState<string>()
  const hasAsked = useRef(false)
  const target = source && operations.find((one) => one.id === source.operation)
  // A picked file has no id before the form sends it, so Druks cannot read it.
  const sent = JSON.stringify(
    { ...source?.arguments, ...values },
    (_name, value: unknown) => (value instanceof File ? undefined : value),
  )
  useEffect(() => {
    if (!target) return
    let isCurrent = true
    const timer = setTimeout(async () => {
      const { path, body } = address(target, JSON.parse(sent))
      try {
        const answer = (await api.callOperation(target.method, path, body)) as AccountCall[]
        if (isCurrent) setPosts(answer.filter(({ call }) => POSTS[call]))
      } catch {
        // Druks refuses a value that is half typed, such as a time. The last posts stay.
        if (isCurrent) setPosts((last) => last ?? [])
      }
    }, hasAsked.current ? TYPING_PAUSE_MS : 0)
    hasAsked.current = true
    return () => {
      isCurrent = false
      clearTimeout(timer)
    }
  }, [target, sent])
  const answered = target ? posts : []
  const keys = listKeys(answered ?? [])
  // The first post is open before the person opens one, and after the open one goes.
  const current = answered?.[Math.max(keys.indexOf(openKey ?? ''), 0)]
  return {
    posts: answered,
    current,
    open: (post: AccountCall) => setOpenKey(keys[(answered ?? []).indexOf(post)]),
  }
}
