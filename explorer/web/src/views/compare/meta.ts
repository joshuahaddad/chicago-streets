import { GitCompareArrows } from 'lucide-react'
import type { ViewMeta } from '@/app/registry'

export const meta: ViewMeta = {
  id: 'compare',
  label: 'Compare',
  question: 'How does the same thing behave across days?',
  icon: GitCompareArrows,
  scope: ['rt', 'pid'],
}
