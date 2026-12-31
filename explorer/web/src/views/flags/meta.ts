import { Flag } from 'lucide-react'
import type { ViewMeta } from '@/app/registry'

export const meta: ViewMeta = {
  id: 'flags',
  label: 'Flags',
  question: 'What have I marked?',
  icon: Flag,
  scope: [],
}
