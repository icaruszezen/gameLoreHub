import { createContext, useContext } from 'react'
import type { JobItem } from '../api/jobs'

export interface ReindexContextValue {
  jobsByGame: Record<string, JobItem | null>
  dismissedByGame: Record<string, string | null>
  triggeringByGame: Record<string, boolean>
  cancellingByJob: Record<string, boolean>
  reindexCompletedNonce: number
  syncGameReindexJobs: (gameId: string) => Promise<void>
  triggerGameReindex: (gameId: string) => Promise<JobItem | null>
  cancelGameReindex: (gameId: string, jobId: string) => Promise<void>
  dismissReindexJob: (gameId: string, jobId: string) => void
  getVisibleReindexJob: (gameId: string) => JobItem | null
}

export const ReindexContext = createContext<ReindexContextValue | null>(null)

export function useReindex(): ReindexContextValue {
  const ctx = useContext(ReindexContext)
  if (!ctx) {
    throw new Error('useReindex must be used within ReindexProvider')
  }
  return ctx
}
