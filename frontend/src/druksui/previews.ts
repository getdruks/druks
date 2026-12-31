import { useState, type ComponentType } from 'react'

import type { AccountPreview } from '../api/types'
import { FacebookPost } from './meta/FacebookPost'
import { InstagramPost } from './meta/InstagramPost'

/** What a drawing takes: the name of the account, and the value of each of its inputs. */
export interface PreviewProps {
  account: string
  values: Record<string, unknown>
}

/** The drawing of an account of each service, and the name of the service on a tab. The
 * shell draws no account of another service. */
export const PREVIEWS: Partial<Record<string, { label: string; Preview: ComponentType<PreviewProps> }>> = {
  facebook_pages: { label: 'Facebook', Preview: FacebookPost },
  instagram: { label: 'Instagram', Preview: InstagramPost },
}

/** What tells each of ``previews`` from the others. Two accounts can have one name, so a
 * key also counts the accounts of its service and name that come before it. */
export function listKeys(previews: AccountPreview[]) {
  const counts = new Map<string, number>()
  return previews.map(({ service, account }) => {
    const name = `${service}:${account}`
    const count = counts.get(name) ?? 0
    counts.set(name, count + 1)
    return `${name}:${count}`
  })
}

/** The one of ``previews`` that is open: the first one until the person opens another. */
export function useOpenPreview(previews: AccountPreview[]) {
  const [openKey, setOpenKey] = useState<string>()
  const keys = listKeys(previews)
  return {
    current: previews[Math.max(keys.indexOf(openKey ?? ''), 0)],
    open: (preview: AccountPreview) => setOpenKey(keys[previews.indexOf(preview)]),
  }
}
