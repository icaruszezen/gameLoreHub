import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router'
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Checkbox,
  Col,
  Empty,
  Image,
  Input,
  Pagination,
  Row,
  Segmented,
  Select,
  Skeleton,
  Space,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import {
  AlertCircle,
  Clock,
  DatabaseZap,
  Link2,
  LoaderCircle,
  Maximize2,
  RefreshCw,
  RotateCw,
  ScanEye,
  Search,
  Star,
  Tag as TagIcon,
  Trash2,
  Upload as UploadIcon,
  X,
} from 'lucide-react'
import { ApiError } from '../api/client'
import {
  ASSET_ROLE_LIST,
  batchDeleteAssets,
  formatFileSize,
  listAssets,
  UNASSIGNED_ENTITY_FILTER,
  VLM_STATUS_LABELS,
  VLM_STATUS_LIST,
  type AssetItem,
  type AssetUploadResponse,
  type VectorSyncResult,
} from '../api/assets'
import {
  ASSET_ROLE_LABELS,
  ENTITY_TYPE_CONFIG,
  listEntities,
  type AssetRole,
  type EntityListItem,
  type VlmStatus,
} from '../api/entities'
import type { IndexStatus } from '../api/games'
import {
  cancelJob,
  isJobActive,
  listJobs,
  triggerVlmBatch,
  type JobItem,
  type VlmBatchResponse,
} from '../api/jobs'
import {
  searchGame,
  type AssetSearchHit,
  type SearchMeta,
} from '../api/search'
import { AssetBatchBindModal, AssetBatchTagsModal } from '../components/AssetBatchModals'
import { AssetBatchVlmModal } from '../components/AssetBatchVlmModal'
import { AssetDetailDrawer } from '../components/AssetDetailDrawer'
import { AssetJobsBanner } from '../components/AssetJobsBanner'
import { AssetUploadModal } from '../components/AssetUploadModal'
import { useGames } from '../context/gamesContext'
import { useHeaderActions } from '../context/headerActionsContext'
import { useReindex } from '../context/reindexContext'

const { Title, Text } = Typography

type GallerySearchMode = 'keyword' | 'semantic'

const EMPTY_VLM_COUNTS: Record<VlmStatus, number> = {
  none: 0,
  queued: 0,
  running: 0,
  done: 0,
  error: 0,
}

function jobsSignature(list: JobItem[]): string {
  return list
    .map((j) => `${j.id}:${j.status}:${j.done}:${j.failed}:${j.updatedAt}`)
    .join('|')
}

export function AssetsPage() {
  const { gameId } = useParams<{ gameId: string }>()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const { message, modal } = AntdApp.useApp()
  const { games, loading: gamesLoading, refreshGames } = useGames()
  const {
    triggeringByGame,
    reindexCompletedNonce,
    triggerGameReindex,
    getVisibleReindexJob,
  } = useReindex()

  const game = useMemo(
    () => (gameId ? games.find((item) => item.id === gameId) ?? null : null),
    [games, gameId],
  )

  const urlAssetId = searchParams.get('assetId')

  // Local filter, search mode, pagination, selection, and modal state.
  const [trackedGameId, setTrackedGameId] = useState<string | undefined>(gameId)
  const [entityFilter, setEntityFilter] = useState<string | null>(null)
  const [roleFilter, setRoleFilter] = useState<AssetRole | null>(null)
  const [vlmFilter, setVlmFilter] = useState<VlmStatus | null>(null)
  const [tagFilter, setTagFilter] = useState<string | null>(null)
  const [searchMode, setSearchMode] = useState<GallerySearchMode>('keyword')
  const [searchInput, setSearchInput] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [semanticQuery, setSemanticQuery] = useState('')
  const [semanticNonce, setSemanticNonce] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(24)

  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [uploadModalOpen, setUploadModalOpen] = useState(false)
  const [batchBindOpen, setBatchBindOpen] = useState(false)
  const [batchTagsOpen, setBatchTagsOpen] = useState(false)
  const [batchVlmOpen, setBatchVlmOpen] = useState(false)
  const [lightboxOpen, setLightboxOpen] = useState(false)
  const [lightboxIndex, setLightboxIndex] = useState(0)
  const [reloadNonce, setReloadNonce] = useState(0)

  // Background jobs state.
  const [jobs, setJobs] = useState<JobItem[]>([])
  const [sessionJobIds, setSessionJobIds] = useState<string[]>([])
  const [dismissedJobId, setDismissedJobId] = useState<string | null>(null)
  const [jobsRefreshNonce, setJobsRefreshNonce] = useState(0)
  const [cancellingJobId, setCancellingJobId] = useState<string | null>(null)
  const [triggeringVlm, setTriggeringVlm] = useState(false)
  const lastJobsSigRef = useRef('')
  const hadActiveJobRef = useRef(false)

  // Semantic search remote state.
  const [semanticHits, setSemanticHits] = useState<AssetSearchHit[]>([])
  const [semanticMeta, setSemanticMeta] = useState<SearchMeta | null>(null)
  const [semanticLoading, setSemanticLoading] = useState(false)
  const [semanticError, setSemanticError] = useState<ApiError | null>(null)

  if (trackedGameId !== gameId) {
    setTrackedGameId(gameId)
    setEntityFilter(null)
    setRoleFilter(null)
    setVlmFilter(null)
    setTagFilter(null)
    setSearchMode('keyword')
    setSearchInput('')
    setDebouncedQuery('')
    setSemanticQuery('')
    setSemanticHits([])
    setSemanticMeta(null)
    setSemanticError(null)
    setSemanticLoading(false)
    setPage(1)
    setSelectedIds([])
    setUploadModalOpen(false)
    setBatchBindOpen(false)
    setBatchTagsOpen(false)
    setBatchVlmOpen(false)
    setLightboxOpen(false)
    setLightboxIndex(0)
    setJobs([])
    setSessionJobIds([])
    setDismissedJobId(null)
  }

  useEffect(() => {
    if (searchMode !== 'keyword') return
    const timer = window.setTimeout(() => {
      const cleaned = searchInput.trim()
      setDebouncedQuery((prev) => {
        if (prev !== cleaned) {
          setPage(1)
        }
        return cleaned
      })
    }, 200)
    return () => window.clearTimeout(timer)
  }, [searchInput, searchMode])

  // Remote gallery list state.
  const [items, setItems] = useState<AssetItem[]>([])
  const [total, setTotal] = useState(0)
  const [totalAll, setTotalAll] = useState(0)
  const [unassignedCount, setUnassignedCount] = useState(0)
  const [vlmStatusCounts, setVlmStatusCounts] =
    useState<Record<VlmStatus, number>>(EMPTY_VLM_COUNTS)
  const [availableTags, setAvailableTags] = useState<string[]>([])
  const [indexedAssetCount, setIndexedAssetCount] = useState(0)
  const [indexableAssetCount, setIndexableAssetCount] = useState(0)
  const [indexStatus, setIndexStatus] = useState<IndexStatus>('uninitialized')
  const [entities, setEntities] = useState<EntityListItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiError | null>(null)

  const isSemanticResultView = searchMode === 'semantic' && semanticQuery.length > 0

  const hasActiveFilter =
    entityFilter !== null ||
    roleFilter !== null ||
    vlmFilter !== null ||
    tagFilter !== null ||
    (searchMode === 'keyword' ? debouncedQuery.length > 0 : semanticQuery.length > 0)

  // Fetch entity directory for filters & binding selectors.
  useEffect(() => {
    if (!gameId || !game) return
    const controller = new AbortController()
    let active = true

    listEntities(gameId, { pageSize: 500 }, controller.signal)
      .then((res) => {
        if (!active) return
        setEntities(res.items)
      })
      .catch(() => {
        // Non-blocking: assets wall still renders cleanly if entity dropdown fetch fails.
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [game, gameId, reloadNonce, reindexCompletedNonce])

  // Fetch paginated assets list (also maintains facet counts and vector index coverage).
  useEffect(() => {
    if (!gameId || !game) return
    const controller = new AbortController()
    let active = true

    listAssets(
      gameId,
      {
        entityId: entityFilter,
        assetRole: roleFilter,
        vlmStatus: vlmFilter,
        tag: tagFilter,
        q: searchMode === 'keyword' ? debouncedQuery || null : null,
        page,
        pageSize,
      },
      controller.signal,
    )
      .then((res) => {
        if (!active) return
        if (res.items.length === 0 && res.total > 0 && page > 1) {
          const maxPage = Math.max(1, Math.ceil(res.total / pageSize))
          setPage(maxPage)
          return
        }
        setItems(res.items)
        setTotal(res.total)
        setTotalAll(res.totalAll)
        setUnassignedCount(res.unassignedCount)
        setVlmStatusCounts(res.vlmStatusCounts)
        setAvailableTags(res.availableTags)
        setIndexedAssetCount(res.indexedAssetCount)
        setIndexableAssetCount(res.indexableAssetCount)
        setIndexStatus(res.indexStatus)
        setError(null)
        setLoading(false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        const apiErr =
          err instanceof ApiError
            ? err
            : new ApiError({
                status: 0,
                code: 'UNKNOWN_ERROR',
                message: err instanceof Error ? err.message : '加载视觉素材失败',
              })
        setError(apiErr)
        setLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [
    debouncedQuery,
    entityFilter,
    game,
    gameId,
    page,
    pageSize,
    reloadNonce,
    reindexCompletedNonce,
    roleFilter,
    searchMode,
    tagFilter,
    vlmFilter,
  ])

  // Run semantic text-to-image search when in semantic mode with a submitted query.
  useEffect(() => {
    if (!gameId || !game || !isSemanticResultView) return
    const controller = new AbortController()
    let active = true

    searchGame(
      gameId,
      {
        query: semanticQuery,
        mode: 'assets',
        topK: 48,
        entityId: entityFilter,
        assetRole: roleFilter,
        tags: tagFilter ? [tagFilter] : [],
        vlmStatus: vlmFilter,
      },
      controller.signal,
    )
      .then((res) => {
        if (!active) return
        setSemanticHits(res.assets)
        setSemanticMeta(res.meta)
        setSemanticError(null)
        setSemanticLoading(false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        const apiErr =
          err instanceof ApiError
            ? err
            : new ApiError({
                status: 0,
                code: 'UNKNOWN_ERROR',
                message: err instanceof Error ? err.message : '以文搜图检索失败',
              })
        setSemanticError(apiErr)
        setSemanticLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [
    entityFilter,
    game,
    gameId,
    isSemanticResultView,
    reloadNonce,
    reindexCompletedNonce,
    roleFilter,
    semanticNonce,
    semanticQuery,
    tagFilter,
    vlmFilter,
  ])

  // Fetch recent VLM background jobs & poll while any VLM job is active.
  useEffect(() => {
    if (!gameId || !game) return
    const controller = new AbortController()
    let active = true

    listJobs(gameId, { type: 'vlm_batch', limit: 10 }, controller.signal)
      .then((res) => {
        if (!active) return
        setJobs(res.items)
        lastJobsSigRef.current = jobsSignature(res.items)
        const activeItems = res.items.filter((j) => isJobActive(j.status))
        hadActiveJobRef.current = activeItems.length > 0
        if (activeItems.length > 0) {
          setSessionJobIds((prev) => {
            const merged = new Set(prev)
            for (const item of activeItems) merged.add(item.id)
            return Array.from(merged)
          })
        }
      })
      .catch(() => {
        // Non-blocking job list fetch.
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [game, gameId, jobsRefreshNonce])

  const hasActiveVlmJob = useMemo(
    () => jobs.some((j) => j.type === 'vlm_batch' && isJobActive(j.status)),
    [jobs],
  )
  const visibleReindexJob = gameId ? getVisibleReindexJob(gameId) : null
  const hasActiveReindexJob = Boolean(
    visibleReindexJob && isJobActive(visibleReindexJob.status),
  )
  const reindexing = Boolean(gameId && triggeringByGame[gameId])

  useEffect(() => {
    if (!gameId || !game || !hasActiveVlmJob) return
    let active = true
    const timer = window.setInterval(() => {
      listJobs(gameId, { type: 'vlm_batch', limit: 10 })
        .then((res) => {
          if (!active) return
          const nextSig = jobsSignature(res.items)
          const stillActive = res.items.some((j) => isJobActive(j.status))
          setJobs(res.items)
          if (nextSig !== lastJobsSigRef.current) {
            lastJobsSigRef.current = nextSig
            setReloadNonce((prev) => prev + 1)
          }
          if (hadActiveJobRef.current && !stillActive) {
            hadActiveJobRef.current = false
            void refreshGames()
          }
        })
        .catch(() => {
          // Transient polling errors will retry on next tick.
        })
    }, 1500)

    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [game, gameId, hasActiveVlmJob, refreshGames])

  const bannerJob = useMemo(() => {
    const activeJob = jobs.find((j) => j.type === 'vlm_batch' && isJobActive(j.status))
    if (activeJob) return activeJob
    const latest = jobs.find(
      (j) =>
        j.type === 'vlm_batch' &&
        j.id !== dismissedJobId &&
        (sessionJobIds.includes(j.id) || j.status === 'error' || j.failed > 0),
    )
    return latest ?? null
  }, [dismissedJobId, jobs, sessionJobIds])

  const trackStartedJob = useCallback((job: JobItem | null | undefined) => {
    if (!job) return
    setSessionJobIds((prev) => (prev.includes(job.id) ? prev : [job.id, ...prev]))
    setDismissedJobId((prev) => (prev === job.id ? null : prev))
    setJobs((prev) => [job, ...prev.filter((item) => item.id !== job.id)])
    hadActiveJobRef.current = isJobActive(job.status)
    setJobsRefreshNonce((prev) => prev + 1)
  }, [])

  const reportBatchVectorSync = useCallback(
    (sync: VectorSyncResult | null | undefined) => {
      if (
        sync &&
        ['unconfigured', 'dim_mismatch', 'error'].includes(sync.status) &&
        sync.message
      ) {
        message.warning(sync.message)
      }
    },
    [message],
  )

  const triggerReload = useCallback(() => {
    if (isSemanticResultView) {
      setSemanticLoading(true)
      setSemanticNonce((prev) => prev + 1)
    } else {
      setLoading(true)
    }
    setReloadNonce((prev) => prev + 1)
    setJobsRefreshNonce((prev) => prev + 1)
  }, [isSemanticResultView])

  const handleSubmitSemanticSearch = useCallback(() => {
    const cleaned = searchInput.trim()
    if (!cleaned) {
      setSemanticQuery('')
      setSemanticHits([])
      setSemanticMeta(null)
      setSemanticError(null)
      return
    }
    setSemanticLoading(true)
    setSemanticError(null)
    setSemanticQuery(cleaned)
    setSemanticNonce((prev) => prev + 1)
  }, [searchInput])

  const handleModeChange = (nextMode: GallerySearchMode) => {
    setSearchMode(nextMode)
    setSemanticError(null)
    if (nextMode === 'semantic') {
      const cleaned = searchInput.trim()
      if (cleaned) {
        setSemanticLoading(true)
        setSemanticQuery(cleaned)
        setSemanticNonce((prev) => prev + 1)
      } else {
        setSemanticQuery('')
        setSemanticHits([])
        setSemanticMeta(null)
      }
    } else {
      setSemanticQuery('')
      setSemanticHits([])
      setSemanticMeta(null)
      setDebouncedQuery(searchInput.trim())
      setPage(1)
    }
  }

  const updateUrlParams = useCallback(
    (mutate: (next: URLSearchParams) => void, replace = false) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          mutate(next)
          return next
        },
        { replace },
      )
    },
    [setSearchParams],
  )

  const openAssetDrawer = useCallback(
    (assetId: string) => {
      updateUrlParams((next) => next.set('assetId', assetId), false)
    },
    [updateUrlParams],
  )

  const closeAssetDrawer = useCallback(() => {
    if (searchParams.has('assetId')) {
      updateUrlParams((next) => next.delete('assetId'), true)
    }
  }, [searchParams, updateUrlParams])

  const displayedItems = useMemo(
    () => (isSemanticResultView ? semanticHits.map((hit) => hit.asset) : items),
    [isSemanticResultView, items, semanticHits],
  )

  const hitByAssetId = useMemo(() => {
    const map = new Map<string, AssetSearchHit>()
    if (isSemanticResultView) {
      for (const hit of semanticHits) {
        map.set(hit.asset.id, hit)
      }
    }
    return map
  }, [isSemanticResultView, semanticHits])

  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds])

  const toggleSelect = useCallback((assetId: string) => {
    setSelectedIds((prev) =>
      prev.includes(assetId) ? prev.filter((id) => id !== assetId) : [...prev, assetId],
    )
  }, [])

  const allOnPageSelected =
    displayedItems.length > 0 && displayedItems.every((item) => selectedSet.has(item.id))
  const someOnPageSelected =
    displayedItems.some((item) => selectedSet.has(item.id)) && !allOnPageSelected

  const handleToggleSelectPage = () => {
    if (allOnPageSelected) {
      const pageIds = new Set(displayedItems.map((item) => item.id))
      setSelectedIds((prev) => prev.filter((id) => !pageIds.has(id)))
    } else {
      setSelectedIds((prev) => {
        const merged = new Set(prev)
        for (const item of displayedItems) {
          merged.add(item.id)
        }
        return Array.from(merged)
      })
    }
  }

  const handleUploaded = useCallback(
    async (result: AssetUploadResponse) => {
      if (result.vlmJob) {
        trackStartedJob(result.vlmJob)
      }
      if (result.createdCount > 0 || result.duplicateCount > 0) {
        setReloadNonce((prev) => prev + 1)
        void refreshGames()
      }
    },
    [refreshGames, trackStartedJob],
  )

  const handleDrawerMutated = useCallback(async () => {
    setReloadNonce((prev) => prev + 1)
    setJobsRefreshNonce((prev) => prev + 1)
    void refreshGames()
  }, [refreshGames])

  const handleDrawerDeleted = useCallback(
    async (deletedId: string) => {
      setSelectedIds((prev) => prev.filter((id) => id !== deletedId))
      closeAssetDrawer()
      setReloadNonce((prev) => prev + 1)
      void refreshGames()
    },
    [closeAssetDrawer, refreshGames],
  )

  const handleVlmQueued = useCallback(
    async (res: VlmBatchResponse) => {
      if (res.job) {
        trackStartedJob(res.job)
        message.success(res.message)
      } else {
        message.info(res.message)
      }
      setSelectedIds([])
      setReloadNonce((prev) => prev + 1)
    },
    [message, trackStartedJob],
  )

  // Compute selection VLM status breakdown for smart batch-VLM confirmation.
  const selectedVlmBreakdown = useMemo(() => {
    const visibleMap = new Map(displayedItems.map((item) => [item.id, item]))
    let doneCount = 0
    let protectedCount = 0
    let pendingOrFailedCount = 0
    let inProgressCount = 0
    let unknownCount = 0
    for (const id of selectedIds) {
      const item = visibleMap.get(id)
      if (!item) {
        unknownCount += 1
      } else {
        const isProtected =
          (item.vlmCaptionSource === 'manual' || item.vlmCaptionSource === 'imported') &&
          item.vlmCaption.trim().length > 0
        if (isProtected) {
          protectedCount += 1
        }
        if (item.vlmStatus === 'done') {
          doneCount += 1
        } else if (item.vlmStatus === 'queued' || item.vlmStatus === 'running') {
          inProgressCount += 1
        } else {
          pendingOrFailedCount += 1
        }
      }
    }
    return { doneCount, protectedCount, pendingOrFailedCount, inProgressCount, unknownCount }
  }, [displayedItems, selectedIds])

  const handleBatchVlmClick = async () => {
    if (!gameId || selectedIds.length === 0) return
    // If any selected item is already done, protected, or off-page, let user choose overwrite options.
    if (
      selectedVlmBreakdown.doneCount > 0 ||
      selectedVlmBreakdown.protectedCount > 0 ||
      selectedVlmBreakdown.unknownCount > 0
    ) {
      setBatchVlmOpen(true)
      return
    }
    setTriggeringVlm(true)
    try {
      const res = await triggerVlmBatch(gameId, {
        assetIds: selectedIds,
        force: false,
      })
      await handleVlmQueued(res)
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '启动批量语义打标失败',
      )
    } finally {
      setTriggeringVlm(false)
    }
  }

  const handleRetryFailedAssets = useCallback(
    async (assetIds?: string[]) => {
      if (!gameId) return
      setTriggeringVlm(true)
      try {
        const res = await triggerVlmBatch(
          gameId,
          assetIds && assetIds.length > 0
            ? { assetIds, force: true }
            : { onlyFailed: true },
        )
        await handleVlmQueued(res)
      } catch (err: unknown) {
        message.error(
          err instanceof ApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : '重试失败素材打标失败',
        )
      } finally {
        setTriggeringVlm(false)
      }
    },
    [gameId, handleVlmQueued, message],
  )

  const handleCancelJob = async (jobId: string) => {
    if (!gameId) return
    setCancellingJobId(jobId)
    try {
      const cancelled = await cancelJob(gameId, jobId)
      setJobs((prev) => prev.map((j) => (j.id === jobId ? cancelled : j)))
      message.info('已取消后台任务')
      setReloadNonce((prev) => prev + 1)
      setJobsRefreshNonce((prev) => prev + 1)
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '取消任务失败',
      )
    } finally {
      setCancellingJobId(null)
    }
  }

  const handleTriggerReindex = async () => {
    if (!gameId) return
    await triggerGameReindex(gameId)
  }

  const handleConfirmBatchDelete = () => {
    if (!gameId || selectedIds.length === 0) return
    const selectedItems = displayedItems.filter((item) => selectedSet.has(item.id))
    const coverHitCount = selectedItems.filter(
      (item) => item.isGameCover || item.coverEntityIds.length > 0,
    ).length
    const bindingCount = selectedItems.reduce(
      (sum, item) => sum + item.entities.length,
      0,
    )

    modal.confirm({
      title: `确认批量删除 ${selectedIds.length} 张素材？`,
      content: (
        <Space orientation="vertical" size={6} style={{ marginTop: 6 }}>
          <Text>
            删除后将永久清除对应原图、WebP 缩略图及向量索引记录，此操作无法撤销。
          </Text>
          {bindingCount > 0 || coverHitCount > 0 ? (
            <div className="glh-meta-box" style={{ padding: '8px 10px' }}>
              <Text type="secondary" style={{ fontSize: 12.5, display: 'block' }}>
                级联清理说明：
              </Text>
              {bindingCount > 0 ? (
                <Text type="secondary" style={{ fontSize: 12.5, display: 'block' }}>
                  · 本页选中项包含 {bindingCount} 条实体关联记录，将同步解除绑定
                </Text>
              ) : null}
              {coverHitCount > 0 ? (
                <Text type="secondary" style={{ fontSize: 12.5, display: 'block' }}>
                  · 本页选中项中有 {coverHitCount} 张正被用作实体或游戏封面，删除后将自动置空回退
                </Text>
              ) : null}
            </div>
          ) : null}
        </Space>
      ),
      okText: `删除 ${selectedIds.length} 张素材`,
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        const res = await batchDeleteAssets(gameId, { assetIds: selectedIds })
        message.success(`已删除 ${res.deletedCount} 张素材`)
        if (urlAssetId && res.deletedIds.includes(urlAssetId)) {
          closeAssetDrawer()
        }
        setSelectedIds([])
        setReloadNonce((prev) => prev + 1)
        void refreshGames()
      },
    })
  }

  const clearAllFilters = () => {
    setEntityFilter(null)
    setRoleFilter(null)
    setVlmFilter(null)
    setTagFilter(null)
    setSearchInput('')
    setDebouncedQuery('')
    setSemanticQuery('')
    setSemanticHits([])
    setSemanticMeta(null)
    setSemanticError(null)
    setPage(1)
  }

  const failedAssetCount = vlmStatusCounts.error ?? 0

  const headerActions = useMemo(
    () => (
      <Space size={8}>
        {failedAssetCount > 0 && !hasActiveVlmJob ? (
          <Button
            loading={triggeringVlm}
            icon={<RotateCw size={14} strokeWidth={1.75} />}
            onClick={() => void handleRetryFailedAssets()}
          >
            重试失败项（{failedAssetCount}）
          </Button>
        ) : null}
        <Tooltip title="刷新素材与任务状态">
          <Button
            aria-label="刷新素材列表"
            icon={<RefreshCw size={15} strokeWidth={1.75} />}
            loading={loading || semanticLoading}
            onClick={triggerReload}
          />
        </Tooltip>
        <Button
          type="primary"
          disabled={!game}
          icon={<UploadIcon size={15} strokeWidth={1.75} />}
          onClick={() => setUploadModalOpen(true)}
        >
          上传素材
        </Button>
      </Space>
    ),
    [
      failedAssetCount,
      game,
      handleRetryFailedAssets,
      hasActiveVlmJob,
      loading,
      semanticLoading,
      triggeringVlm,
      triggerReload,
    ],
  )
  useHeaderActions(headerActions)

  const entityFilterOptions = useMemo(
    () => [
      {
        value: UNASSIGNED_ENTITY_FILTER,
        label: `未关联实体（${unassignedCount}）`,
        searchText: '未关联实体 unassigned',
      },
      ...entities.map((item) => ({
        value: item.id,
        label: `${item.name}（${ENTITY_TYPE_CONFIG[item.type].label}）`,
        searchText: `${item.name} ${item.aliases.join(' ')} ${item.faction}`.toLowerCase(),
      })),
    ],
    [entities, unassignedCount],
  )

  const roleFilterOptions = useMemo(
    () =>
      ASSET_ROLE_LIST.map((role) => ({
        value: role,
        label: ASSET_ROLE_LABELS[role],
      })),
    [],
  )

  const vlmFilterOptions = useMemo(
    () =>
      VLM_STATUS_LIST.map((st) => ({
        value: st,
        label: `${VLM_STATUS_LABELS[st]}（${vlmStatusCounts[st] ?? 0}）`,
      })),
    [vlmStatusCounts],
  )

  const tagFilterOptions = useMemo(
    () => availableTags.map((tag) => ({ value: tag, label: tag })),
    [availableTags],
  )

  const previewItems = useMemo(
    () =>
      displayedItems.map((item) => ({
        src: item.fileUrl,
        alt: item.originalName,
      })),
    [displayedItems],
  )

  if (gamesLoading) {
    return (
      <div className="glh-page-container">
        <Card className="glh-card">
          <Skeleton active paragraph={{ rows: 5 }} />
        </Card>
      </div>
    )
  }

  if (!game || !gameId) {
    return (
      <div className="glh-page-container--narrow">
        <Card className="glh-card">
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Space orientation="vertical" size={4}>
                <Text strong>未找到对应的游戏项目</Text>
                <Text type="secondary">
                  该项目可能已被删除，或当前尚未创建任何游戏知识库。
                </Text>
              </Space>
            }
          >
            <Button type="primary" onClick={() => navigate('/')}>
              前往游戏项目大厅
            </Button>
          </Empty>
        </Card>
      </div>
    )
  }

  const unindexedDelta = Math.max(0, indexableAssetCount - indexedAssetCount)

  return (
    <div className="glh-page-container">
      <div className="glh-page-head">
        <div>
          <Space size={10} align="center" wrap>
            <Title level={3} style={{ margin: 0 }}>
              视觉素材
            </Title>
            <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
              {game.name}
            </Tag>
          </Space>
          <Text type="secondary" style={{ display: 'block', marginTop: 4 }}>
            共 {totalAll} 张素材 · {indexedAssetCount} 张已写入语义向量 · {unassignedCount} 张尚未关联实体
          </Text>
        </div>

        {displayedItems.length > 0 ? (
          <Checkbox
            checked={allOnPageSelected}
            indeterminate={someOnPageSelected}
            onChange={handleToggleSelectPage}
          >
            <Text type="secondary" style={{ fontSize: 13 }}>
              全选当前结果（{displayedItems.length}）
            </Text>
          </Checkbox>
        ) : null}
      </div>

      {/* Filter & search toolbar */}
      <div className="glh-assets-toolbar">
        <div className="glh-assets-filter-group">
          <Select
            aria-label="按关联实体筛选"
            placeholder="关联实体"
            allowClear
            showSearch={{
              filterOption: (input, option) =>
                String(option?.searchText ?? '').includes(input.trim().toLowerCase()),
            }}
            style={{ width: 184 }}
            value={entityFilter ?? undefined}
            options={entityFilterOptions}
            onChange={(val) => {
              if (isSemanticResultView) {
                setSemanticLoading(true)
              } else {
                setLoading(true)
              }
              setEntityFilter(val ?? null)
              setPage(1)
            }}
          />

          <Select
            aria-label="按素材用途筛选"
            placeholder="用途标签"
            allowClear
            style={{ width: 126 }}
            value={roleFilter ?? undefined}
            options={roleFilterOptions}
            onChange={(val) => {
              if (isSemanticResultView) {
                setSemanticLoading(true)
              } else {
                setLoading(true)
              }
              setRoleFilter(val ?? null)
              setPage(1)
            }}
          />

          <Select
            aria-label="按自定义标签筛选"
            placeholder="素材标签"
            allowClear
            showSearch
            disabled={availableTags.length === 0 && !tagFilter}
            style={{ width: 136 }}
            value={tagFilter ?? undefined}
            options={tagFilterOptions}
            onChange={(val) => {
              if (isSemanticResultView) {
                setSemanticLoading(true)
              } else {
                setLoading(true)
              }
              setTagFilter(val ?? null)
              setPage(1)
            }}
          />

          <Select
            aria-label="按 VLM 状态筛选"
            placeholder="打标状态"
            allowClear
            style={{ width: 138 }}
            value={vlmFilter ?? undefined}
            options={vlmFilterOptions}
            onChange={(val) => {
              if (isSemanticResultView) {
                setSemanticLoading(true)
              } else {
                setLoading(true)
              }
              setVlmFilter(val ?? null)
              setPage(1)
            }}
          />
        </div>

        <div className="glh-assets-search-group">
          <Segmented
            value={searchMode}
            options={[
              { value: 'keyword', label: '关键词' },
              { value: 'semantic', label: '以文搜图' },
            ]}
            onChange={(val) => handleModeChange(val as GallerySearchMode)}
          />
          <Input
            value={searchInput}
            onChange={(e) => {
              const nextVal = e.target.value
              setSearchInput(nextVal)
              if (searchMode === 'semantic' && nextVal.trim() === '') {
                setSemanticQuery('')
                setSemanticHits([])
                setSemanticMeta(null)
                setSemanticError(null)
              }
            }}
            onPressEnter={() => {
              if (searchMode === 'semantic') {
                handleSubmitSemanticSearch()
              }
            }}
            placeholder={
              searchMode === 'semantic'
                ? '描述画面内容，如：雨夜古街背影、白发角色持剑...'
                : '搜索文件名、标签、描述或实体...'
            }
            allowClear
            prefix={
              <span
                className="glh-inline-icon"
                style={{ color: 'var(--glh-text-tertiary)' }}
              >
                <Search size={15} strokeWidth={1.75} />
              </span>
            }
            style={{ width: searchMode === 'semantic' ? 300 : 236 }}
          />
          {searchMode === 'semantic' ? (
            <Button
              type="primary"
              loading={semanticLoading}
              disabled={!searchInput.trim()}
              onClick={handleSubmitSemanticSearch}
            >
              检索
            </Button>
          ) : null}
          {hasActiveFilter ? (
            <Button onClick={clearAllFilters}>清空筛选</Button>
          ) : null}
        </div>
      </div>

      {/* Pending vector coverage alert (dim_mismatch is shown globally in AppShell) */}
      {indexStatus !== 'dim_mismatch' &&
      unindexedDelta > 0 &&
      !hasActiveVlmJob &&
      !hasActiveReindexJob &&
      totalAll > 0 ? (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          title={`有 ${unindexedDelta} 张素材尚未写入以文搜图向量索引`}
          description="若此前在未配置 Embedding 模型或切换为多模态向量前上传/编辑过素材，可一键补齐当前游戏全库向量索引。"
          action={
            <Button
              size="small"
              loading={reindexing}
              icon={<DatabaseZap size={13} strokeWidth={1.75} />}
              onClick={() => void handleTriggerReindex()}
            >
              重建全库向量索引
            </Button>
          }
        />
      ) : null}

      {/* Inline background job progress banner */}
      {bannerJob ? (
        <AssetJobsBanner
          job={bannerJob}
          cancelling={cancellingJobId === bannerJob.id}
          retrying={triggeringVlm}
          onCancel={(jid) => void handleCancelJob(jid)}
          onRetryFailed={(ids) => void handleRetryFailedAssets(ids)}
          onOpenAsset={(aid) => openAssetDrawer(aid)}
          onDismiss={() => setDismissedJobId(bannerJob.id)}
        />
      ) : null}

      {/* Semantic search context banner */}
      {searchMode === 'semantic' && !isSemanticResultView ? (
        <div className="glh-semantic-hint-bar">
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            当前处于「以文搜图」语义检索模式：输入画面描述（人物外观、动作、天气光影、构图景别等）后按回车或点击「检索」，支持与左侧实体/用途/标签筛选联动。
          </Text>
        </div>
      ) : null}

      {isSemanticResultView && !semanticError && !semanticLoading ? (
        <div className="glh-semantic-result-bar">
          <Space size={8} wrap>
            <Text strong style={{ fontSize: 13 }}>
              {semanticMeta?.assetsDegradedToLexical
                ? `文本降级检索「${semanticQuery}」`
                : `语义检索「${semanticQuery}」`}
            </Text>
            {semanticMeta?.usedAssetRerank ? (
              <Tag color="processing" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                图文 Rerank
              </Tag>
            ) : null}
            {semanticMeta?.assetsDegradedToLexical ? (
              <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                仅文本降级
              </Tag>
            ) : null}
            <Text type="secondary" style={{ fontSize: 12.5 }}>
              命中 {semanticHits.length} 张素材（
              {semanticMeta?.usedAssetRerank
                ? '已按多模态图文相关性精排'
                : semanticMeta?.assetsDegradedToLexical
                  ? '按描述/标签/实体文本匹配排序'
                  : `按语义相似度排序${semanticMeta?.embeddingDim ? ` · ${semanticMeta.embeddingDim} 维向量` : ''}`}
              ）
            </Text>
          </Space>
          <Button
            size="small"
            type="text"
            onClick={() => {
              setSearchInput('')
              setSemanticQuery('')
              setSemanticHits([])
              setSemanticMeta(null)
            }}
          >
            返回全部素材
          </Button>
        </div>
      ) : null}

      {isSemanticResultView && semanticMeta?.warning ? (
        <Alert
          type={semanticMeta.assetsDegradedToLexical ? 'warning' : 'info'}
          showIcon
          style={{ marginBottom: 16 }}
          title={semanticMeta.warning}
          action={
            semanticMeta.assetsDegradedToLexical ? (
              semanticMeta.warning.includes('尚未配置 Embedding') ? (
                <Button size="small" onClick={() => navigate('/settings')}>
                  前往模型设置
                </Button>
              ) : (
                <Button
                  size="small"
                  loading={reindexing}
                  onClick={() => void handleTriggerReindex()}
                >
                  重建向量索引
                </Button>
              )
            ) : undefined
          }
        />
      ) : null}

      {semanticError ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 16 }}
          title={`以文搜图失败（${semanticError.code}）`}
          description={semanticError.message}
          action={
            semanticError.code === 'EMBEDDING_DIM_MISMATCH' ? (
              <Button
                size="small"
                type="primary"
                loading={reindexing}
                onClick={() => void handleTriggerReindex()}
              >
                重建视觉向量索引
              </Button>
            ) : semanticError.code === 'EMBEDDING_NOT_CONFIGURED' ? (
              <Button size="small" type="primary" onClick={() => navigate('/settings')}>
                前往模型设置
              </Button>
            ) : (
              <Button size="small" onClick={handleSubmitSemanticSearch}>
                重试
              </Button>
            )
          }
        />
      ) : null}

      {/* Bulk action bar */}
      {selectedIds.length > 0 ? (
        <div className="glh-bulk-bar">
          <Space size={10} align="center" wrap>
            <Text strong style={{ fontSize: 13.5 }}>
              已选 {selectedIds.length} 张素材
            </Text>
            <Button
              type="text"
              size="small"
              icon={<X size={13} strokeWidth={1.75} />}
              onClick={() => setSelectedIds([])}
            >
              取消选择
            </Button>
          </Space>

          <Space size={8} wrap>
            <Button
              size="small"
              type="primary"
              loading={triggeringVlm}
              icon={<ScanEye size={13.5} strokeWidth={1.75} />}
              onClick={() => void handleBatchVlmClick()}
            >
              批量语义打标
            </Button>
            <Button
              size="small"
              icon={<Link2 size={13.5} strokeWidth={1.75} />}
              onClick={() => setBatchBindOpen(true)}
            >
              批量绑定实体
            </Button>
            <Button
              size="small"
              icon={<TagIcon size={13.5} strokeWidth={1.75} />}
              onClick={() => setBatchTagsOpen(true)}
            >
              批量管理标签
            </Button>
            <Button
              size="small"
              danger
              icon={<Trash2 size={13.5} strokeWidth={1.75} />}
              onClick={handleConfirmBatchDelete}
            >
              批量删除
            </Button>
          </Space>
        </div>
      ) : null}

      {error && !isSemanticResultView ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 20 }}
          title={`加载视觉素材失败（${error.code}）`}
          description={error.message}
          action={
            <Button size="small" onClick={triggerReload}>
              重试
            </Button>
          }
        />
      ) : null}

      {(isSemanticResultView ? semanticLoading : loading && items.length === 0) ? (
        <Row gutter={[16, 16]}>
          {[1, 2, 3, 4, 5, 6, 7, 8].map((slot) => (
            <Col key={slot} xs={24} sm={12} md={8} lg={6}>
              <Card className="glh-card">
                <Skeleton active paragraph={{ rows: 2 }} />
              </Card>
            </Col>
          ))}
        </Row>
      ) : totalAll === 0 && !hasActiveFilter ? (
        <Card className="glh-card" style={{ paddingBlock: 36 }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Space orientation="vertical" size={4}>
                <Text strong>「{game.name}」还没有上传任何视觉素材</Text>
                <Text type="secondary">
                  上传角色立绘、三视图、场景概念图或多人 CG 截图；系统将自动去重、生成 WebP 缩略图，并支持异步 VLM 语义打标与以文搜图。
                </Text>
              </Space>
            }
          >
            <Button
              type="primary"
              icon={<UploadIcon size={15} strokeWidth={1.75} />}
              onClick={() => setUploadModalOpen(true)}
            >
              上传第一批素材
            </Button>
          </Empty>
        </Card>
      ) : displayedItems.length === 0 ? (
        <Card className="glh-card" style={{ paddingBlock: 28 }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              isSemanticResultView
                ? '没有检索到符合该画面描述与筛选条件的视觉素材'
                : '当前筛选条件下没有匹配的视觉素材'
            }
          >
            <Space size={8}>
              <Button onClick={clearAllFilters}>清空筛选条件</Button>
              <Button
                type="primary"
                icon={<UploadIcon size={15} strokeWidth={1.75} />}
                onClick={() => setUploadModalOpen(true)}
              >
                上传素材
              </Button>
            </Space>
          </Empty>
        </Card>
      ) : (
        <>
          <Row gutter={[16, 16]}>
            {displayedItems.map((asset, index) => {
              const isSelected = selectedSet.has(asset.id)
              const visibleBindings = asset.entities.slice(0, 2)
              const extraBindingsCount = asset.entities.length - visibleBindings.length
              const visibleTags = asset.tags.slice(0, 3)
              const extraTagsCount = asset.tags.length - visibleTags.length
              const matchedHit = hitByAssetId.get(asset.id)
              const matchScore = matchedHit?.score
              const matchRerankScore = matchedHit?.rerankScore
              const matchIsLexical = matchedHit?.matchMode === 'lexical'

              return (
                <Col key={asset.id} xs={24} sm={12} md={8} lg={6}>
                  <div
                    className={`glh-asset-card${isSelected ? ' glh-asset-card--selected' : ''}`}
                    role="button"
                    tabIndex={0}
                    onClick={() => openAssetDrawer(asset.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        openAssetDrawer(asset.id)
                      }
                    }}
                  >
                    <div className="glh-asset-thumb-stage">
                      <img
                        className="glh-asset-thumb-img"
                        src={asset.thumbUrl}
                        alt={asset.originalName}
                        loading="lazy"
                      />

                      <div
                        className={`glh-asset-check-wrap${isSelected ? ' glh-asset-check-wrap--visible' : ''}`}
                        onClick={(e) => e.stopPropagation()}
                      >
                        <Checkbox
                          aria-label={`选择 ${asset.originalName}`}
                          checked={isSelected}
                          onChange={() => toggleSelect(asset.id)}
                        />
                      </div>

                      <div
                        className="glh-asset-hover-actions"
                        onClick={(e) => e.stopPropagation()}
                      >
                        <Tooltip title="灯箱查看原图">
                          <Button
                            size="small"
                            aria-label={`预览 ${asset.originalName} 原图`}
                            icon={<Maximize2 size={13} strokeWidth={1.75} />}
                            onClick={() => {
                              setLightboxIndex(index)
                              setLightboxOpen(true)
                            }}
                          />
                        </Tooltip>
                      </div>

                      {asset.isGameCover || asset.coverEntityIds.length > 0 ? (
                        <div className="glh-asset-cover-badges">
                          {asset.isGameCover ? (
                            <span className="glh-asset-stamp">
                              <Star size={11} strokeWidth={1.75} fill="currentColor" />
                              <span>游戏封面</span>
                            </span>
                          ) : null}
                          {asset.coverEntityIds.length > 0 ? (
                            <span className="glh-asset-stamp">
                              <span>实体封面</span>
                            </span>
                          ) : null}
                        </div>
                      ) : null}

                      {/* Right-bottom restrained status badge (score or queued/running/error) */}
                      {matchScore !== undefined ||
                      asset.vlmStatus === 'queued' ||
                      asset.vlmStatus === 'running' ||
                      asset.vlmStatus === 'error' ? (
                        <div
                          className="glh-asset-status-badges"
                          onClick={(e) => e.stopPropagation()}
                        >
                          {matchScore !== undefined ? (
                            <span className="glh-asset-stamp glh-asset-stamp--score">
                              {matchRerankScore != null
                                ? `Rerank ${matchRerankScore.toFixed(3)}`
                                : `${matchIsLexical ? '文本' : '匹配度'} ${Math.round(matchScore * 100)}%`}
                            </span>
                          ) : null}
                          {asset.vlmStatus === 'queued' ? (
                            <span className="glh-asset-stamp">
                              <Clock size={11} strokeWidth={1.75} />
                              <span>排队中</span>
                            </span>
                          ) : asset.vlmStatus === 'running' ? (
                            <span className="glh-asset-stamp">
                              <LoaderCircle size={11} strokeWidth={1.75} className="glh-spin" />
                              <span>打标中</span>
                            </span>
                          ) : asset.vlmStatus === 'error' ? (
                            <Tooltip
                              title={asset.vlmError || '语义打标失败，点击卡片查看详情并重试'}
                            >
                              <span className="glh-asset-stamp glh-asset-stamp--error">
                                <AlertCircle size={11} strokeWidth={1.75} />
                                <span>打标失败</span>
                              </span>
                            </Tooltip>
                          ) : null}
                        </div>
                      ) : null}
                    </div>

                    <div className="glh-asset-card-body">
                      <Tooltip title={asset.originalName}>
                        <Text strong ellipsis style={{ display: 'block', fontSize: 13.5 }}>
                          {asset.originalName}
                        </Text>
                      </Tooltip>

                      <Text
                        type="secondary"
                        style={{ display: 'block', fontSize: 12, marginTop: 2 }}
                      >
                        {asset.width}×{asset.height} · {formatFileSize(asset.fileSize)}
                      </Text>

                      {isSemanticResultView && asset.vlmCaption ? (
                        <Text
                          type="secondary"
                          className="glh-asset-caption-excerpt"
                          title={asset.vlmCaption}
                        >
                          {asset.vlmCaption}
                        </Text>
                      ) : null}

                      <div className="glh-asset-pills-row">
                        {visibleBindings.length > 0 ? (
                          <>
                            {visibleBindings.map((binding) => (
                              <span
                                key={`${binding.entityId}-${binding.assetRole}`}
                                className="glh-stat-pill"
                                title={`${binding.entity.name} · ${ASSET_ROLE_LABELS[binding.assetRole]}`}
                              >
                                <span className="glh-asset-pill-text">
                                  {binding.entity.name} · {ASSET_ROLE_LABELS[binding.assetRole]}
                                </span>
                              </span>
                            ))}
                            {extraBindingsCount > 0 ? (
                              <span className="glh-stat-pill">+{extraBindingsCount}</span>
                            ) : null}
                          </>
                        ) : (
                          <span className="glh-asset-unassigned-note">未关联实体</span>
                        )}
                      </div>

                      {visibleTags.length > 0 ? (
                        <div className="glh-asset-tags-row">
                          {visibleTags.map((tag) => (
                            <Tag
                              key={tag}
                              variant="outlined"
                              style={{ marginInlineEnd: 0, fontSize: 11 }}
                            >
                              {tag}
                            </Tag>
                          ))}
                          {extraTagsCount > 0 ? (
                            <Tag
                              variant="outlined"
                              style={{ marginInlineEnd: 0, fontSize: 11 }}
                            >
                              +{extraTagsCount}
                            </Tag>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                  </div>
                </Col>
              )
            })}
          </Row>

          {!isSemanticResultView && (total > pageSize || page > 1) ? (
            <div className="glh-pagination-wrap">
              <Pagination
                current={page}
                pageSize={pageSize}
                total={total}
                showSizeChanger
                pageSizeOptions={[24, 48, 96]}
                showTotal={(count) => `共 ${count} 张素材`}
                onChange={(nextPage, nextPageSize) => {
                  setLoading(true)
                  setPage(nextPage)
                  if (nextPageSize !== pageSize) {
                    setPageSize(nextPageSize)
                  }
                }}
              />
            </div>
          ) : null}
        </>
      )}

      {/* Controlled gallery-wide lossless lightbox */}
      <Image.PreviewGroup
        items={previewItems}
        preview={{
          open: lightboxOpen,
          current: lightboxIndex,
          onOpenChange: (visible) => setLightboxOpen(visible),
          onChange: (next) => setLightboxIndex(next),
        }}
      />

      <AssetUploadModal
        gameId={gameId}
        open={uploadModalOpen}
        entities={entities}
        availableTags={availableTags}
        initialEntityId={
          entityFilter && entityFilter !== UNASSIGNED_ENTITY_FILTER
            ? entityFilter
            : null
        }
        onClose={() => setUploadModalOpen(false)}
        onUploaded={handleUploaded}
      />

      <AssetDetailDrawer
        gameId={gameId}
        open={Boolean(urlAssetId)}
        assetId={urlAssetId}
        entities={entities}
        availableTags={availableTags}
        onClose={closeAssetDrawer}
        onMutated={handleDrawerMutated}
        onDeleted={handleDrawerDeleted}
      />

      <AssetBatchBindModal
        gameId={gameId}
        open={batchBindOpen}
        assetIds={selectedIds}
        entities={entities}
        onClose={() => setBatchBindOpen(false)}
        onSuccess={async ({ addedBindingCount, skippedCount, vectorSync }) => {
          message.success(
            skippedCount > 0
              ? `已追加 ${addedBindingCount} 条绑定（跳过 ${skippedCount} 条已存在关联）`
              : `已成功追加 ${addedBindingCount} 条实体绑定`,
          )
          reportBatchVectorSync(vectorSync)
          setSelectedIds([])
          setReloadNonce((prev) => prev + 1)
          void refreshGames()
        }}
      />

      <AssetBatchTagsModal
        gameId={gameId}
        open={batchTagsOpen}
        assetIds={selectedIds}
        availableTags={availableTags}
        onClose={() => setBatchTagsOpen(false)}
        onSuccess={async (updatedCount, vectorSync) => {
          message.success(`已更新 ${updatedCount} 张素材的标签`)
          reportBatchVectorSync(vectorSync)
          setSelectedIds([])
          setReloadNonce((prev) => prev + 1)
        }}
      />

      <AssetBatchVlmModal
        key={
          batchVlmOpen
            ? `vlm-${selectedIds.length}-${selectedVlmBreakdown.doneCount}-${selectedVlmBreakdown.unknownCount}`
            : 'closed'
        }
        gameId={gameId}
        open={batchVlmOpen}
        assetIds={selectedIds}
        doneCount={selectedVlmBreakdown.doneCount}
        protectedCount={selectedVlmBreakdown.protectedCount}
        pendingOrFailedCount={selectedVlmBreakdown.pendingOrFailedCount}
        inProgressCount={selectedVlmBreakdown.inProgressCount}
        unknownCount={selectedVlmBreakdown.unknownCount}
        onClose={() => setBatchVlmOpen(false)}
        onQueued={handleVlmQueued}
      />
    </div>
  )
}
