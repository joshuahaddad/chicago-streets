import type { LucideIcon } from 'lucide-react'
import { type ComponentType, type LazyExoticComponent, lazy } from 'react'
import { meta as compare } from '@/views/compare/meta'
import { meta as flags } from '@/views/flags/meta'
import { meta as health } from '@/views/health/meta'
import { meta as kit } from '@/views/kit/meta'
import { meta as live } from '@/views/live/meta'
import { meta as replay } from '@/views/replay/meta'
import { meta as run } from '@/views/run/meta'
import { meta as timespace } from '@/views/timespace/meta'

/** What a view tells the shell. It lives in the view's own folder, in meta.ts. */
export type ViewMeta = {
  /** The first part of its path. */
  id: string
  label: string
  question: string
  icon: LucideIcon
  /** The pickers the context bar shows. With `day`, the view is only rendered once a day is known. */
  scope: ('day' | 'rt' | 'pid')[]
}

export type RegisteredView = ViewMeta & { Component: LazyExoticComponent<ComponentType> }

export const views: RegisteredView[] = [
  { ...replay, Component: lazy(() => import('@/views/replay')) },
  { ...run, Component: lazy(() => import('@/views/run')) },
  { ...timespace, Component: lazy(() => import('@/views/timespace')) },
  { ...compare, Component: lazy(() => import('@/views/compare')) },
  { ...health, Component: lazy(() => import('@/views/health')) },
  { ...live, Component: lazy(() => import('@/views/live')) },
  { ...flags, Component: lazy(() => import('@/views/flags')) },
]

export const kitView: RegisteredView = { ...kit, Component: lazy(() => import('@/views/kit')) }

export const findView = (path: string): RegisteredView | undefined => {
  const id = path.split('/')[1]
  return [...views, kitView].find((view) => view.id === id)
}
