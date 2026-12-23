import { Route } from 'lucide-react'
import type { ViewMeta } from '@/app/registry'

export const meta: ViewMeta = {
  id: 'run',
  label: 'Run',
  question: 'Is this run’s label right?',
  icon: Route,
  scope: ['day', 'rt', 'pid'],
}
