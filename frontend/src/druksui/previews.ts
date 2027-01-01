import type { ComponentType } from 'react'

import { FacebookPost } from './meta/FacebookPost'
import { InstagramPost } from './meta/InstagramPost'

/** What a drawing takes: the name of the account, and the value of each of its inputs. */
export interface PreviewProps {
  grouped?: boolean
  account: string
  values: Record<string, unknown>
}

/** The drawing and caption for each service the shell can preview. */
export const PREVIEWS: Partial<Record<string, { label: string; Preview: ComponentType<PreviewProps> }>> = {
  facebook_pages: { label: 'Facebook', Preview: FacebookPost },
  instagram: { label: 'Instagram', Preview: InstagramPost },
}
