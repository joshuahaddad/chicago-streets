import { ChartSpline } from 'lucide-react'
import type { ViewMeta } from '@/app/registry'

export const meta: ViewMeta = {
  id: 'timespace',
  label: 'Time-space',
  question: 'How do buses on a pattern move together?',
  icon: ChartSpline,
  scope: ['day', 'rt', 'pid'],
}
