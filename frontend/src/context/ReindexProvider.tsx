import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { App as AntdApp } from 'antd'
import { ApiError } from '../api/client'
import {
  cancelJob,
  getJob,
  isJobActive,
  listJobs,
  triggerReindex,
  type JobItem,
} from '../api/jobs'
import { useGames } from './gamesContext'
import { ReindexContext, type ReindexContextValue } from './reindexContext'

interface ReindexProviderProps {
  children: ReactNode
}

export function ReindexProvider({ children }: ReindexProviderProps) {
  const { message } = AntdApp.useApp()
  const { refreshGames } = useGames()

  const [jobsByGame, setJobsByGame] = useState<Record<string, JobItem | null>>({})
  const [sessionJobIdsByGame, setSessionJobIdsByGame] = useState<Record<string, string[]>>({})
  const [dismissedByGame, setDismissedByGame] = useState<Record<string, string | null>>({})
  const [triggeringByGame, setTriggeringByGame] = useState<Record<string, boolean>>({})
  const [cancellingByJob, setCancellingByJob] = useState<Record<string, boolean>>({})
  const [reindexCompletedNonce, setReindexCompletedNonce] = useState(0)

  const timersRef = useRef<Map<string, number>>(new Map())
  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    const timers = timersRef.current
    return () => {
      mountedRef.current = false
      for (const timerId of timers.values()) {
        window.clearTimeout(timerId)
      }
      timers.clear()
    }
  }, [])

  const clearPollTimer = useCallback((gameId: string) => {
    const existing = timersRef.current.get(gameId)
    if (existing !== undefined) {
      window.clearTimeout(existing)
      timersRef.current.delete(gameId)
    }
  }, [])

  const pollJobUntilDone = useCallback(
    (gameId: string, jobId: string) => {
      clearPollTimer(gameId)
      const tick = async () => {
        try {
          const latest = await getJob(gameId, jobId)
          if (!mountedRef.current) return
          setJobsByGame((prev) => ({ ...prev, [gameId]: latest }))
          if (isJobActive(latest.status)) {
            const timerId = window.setTimeout(() => {
              void tick()
            }, 900)
            timersRef.current.set(gameId, timerId)
          } else {
            timersRef.current.delete(gameId)
            setReindexCompletedNonce((n) => n + 1)
            void refreshGames()
          }
        } catch {
          timersRef.current.delete(gameId)
        }
      }
      const timerId = window.setTimeout(() => {
        void tick()
      }, 750)
      timersRef.current.set(gameId, timerId)
    },
    [clearPollTimer, refreshGames],
  )

  const syncGameReindexJobs = useCallback(
    async (gameId: string) => {
      try {
        const res = await listJobs(gameId, { type: 'rebuild_vectors', limit: 3 })
        if (!mountedRef.current) return
        const active = res.items.find((item) => isJobActive(item.status)) ?? null
        if (active) {
          setJobsByGame((prev) => ({ ...prev, [gameId]: active }))
          setSessionJobIdsByGame((prev) => {
            const existing = prev[gameId] ?? []
            return existing.includes(active.id)
              ? prev
              : { ...prev, [gameId]: [active.id, ...existing] }
          })
          setDismissedByGame((prev) => ({ ...prev, [gameId]: null }))
          pollJobUntilDone(gameId, active.id)
        }
      } catch {
        // Ignore transient errors while checking background jobs.
      }
    },
    [pollJobUntilDone],
  )

  const triggerGameReindex = useCallback(
    async (gameId: string): Promise<JobItem | null> => {
      setTriggeringByGame((prev) => ({ ...prev, [gameId]: true }))
      try {
        const res = await triggerReindex(gameId)
        if (!mountedRef.current) return res.job
        setJobsByGame((prev) => ({ ...prev, [gameId]: res.job }))
        setSessionJobIdsByGame((prev) => {
          const existing = prev[gameId] ?? []
          return existing.includes(res.job.id)
            ? prev
            : { ...prev, [gameId]: [res.job.id, ...existing] }
        })
        setDismissedByGame((prev) => ({ ...prev, [gameId]: null }))
        message.success('已启动全库向量索引重建任务（包含剧情切片与视觉素材）')
        pollJobUntilDone(gameId, res.job.id)
        return res.job
      } catch (err) {
        const msg = err instanceof ApiError ? err.message : '启动全库向量索引重建失败'
        message.error(msg)
        return null
      } finally {
        if (mountedRef.current) {
          setTriggeringByGame((prev) => ({ ...prev, [gameId]: false }))
        }
      }
    },
    [message, pollJobUntilDone],
  )

  const cancelGameReindex = useCallback(
    async (gameId: string, jobId: string) => {
      setCancellingByJob((prev) => ({ ...prev, [jobId]: true }))
      try {
        const cancelled = await cancelJob(gameId, jobId)
        if (!mountedRef.current) return
        clearPollTimer(gameId)
        setJobsByGame((prev) => ({ ...prev, [gameId]: cancelled }))
        setReindexCompletedNonce((n) => n + 1)
        message.info('已取消全库向量索引重建任务')
        void refreshGames()
      } catch (err) {
        message.error(err instanceof ApiError ? err.message : '取消重建任务失败')
      } finally {
        if (mountedRef.current) {
          setCancellingByJob((prev) => ({ ...prev, [jobId]: false }))
        }
      }
    },
    [clearPollTimer, message, refreshGames],
  )

  const dismissReindexJob = useCallback((gameId: string, jobId: string) => {
    setDismissedByGame((prev) => ({ ...prev, [gameId]: jobId }))
  }, [])

  const getVisibleReindexJob = useCallback(
    (gameId: string): JobItem | null => {
      const job = jobsByGame[gameId]
      if (!job) return null
      if (isJobActive(job.status)) return job
      const sessionIds = sessionJobIdsByGame[gameId] ?? []
      if (sessionIds.includes(job.id) && dismissedByGame[gameId] !== job.id) {
        return job
      }
      return null
    },
    [jobsByGame, sessionJobIdsByGame, dismissedByGame],
  )

  const value = useMemo<ReindexContextValue>(
    () => ({
      jobsByGame,
      dismissedByGame,
      triggeringByGame,
      cancellingByJob,
      reindexCompletedNonce,
      syncGameReindexJobs,
      triggerGameReindex,
      cancelGameReindex,
      dismissReindexJob,
      getVisibleReindexJob,
    }),
    [
      jobsByGame,
      dismissedByGame,
      triggeringByGame,
      cancellingByJob,
      reindexCompletedNonce,
      syncGameReindexJobs,
      triggerGameReindex,
      cancelGameReindex,
      dismissReindexJob,
      getVisibleReindexJob,
    ],
  )

  return <ReindexContext.Provider value={value}>{children}</ReindexContext.Provider>
}
