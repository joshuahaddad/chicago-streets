import { Grid3x3 } from 'lucide-react'
import type { ViewMeta } from '@/app/registry'

export const meta: ViewMeta = {
  id: 'health',
  label: 'Health',
  question: 'Where is the data weak?',
  icon: Grid3x3,
  scope: ['day', 'rt'],
}
