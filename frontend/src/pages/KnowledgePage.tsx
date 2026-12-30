import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router'
import {
  Alert,
  App as AntdApp,
  Button,
  Empty,
  Input,
  Pagination,
  Segmented,
  Select,
  Skeleton,
  Space,
  Splitter,
  Tag,
  Tooltip,
  Typography,
  Upload,
} from 'antd'
import type { UploadFile } from 'antd'
import {
  AlertCircle,
  BookText,
  Clock,
  Download,
  FileText,
  FileUp,
  Layers,
  LoaderCircle,
  Pencil,
  RefreshCw,
  Search,
  Trash2,
} from 'lucide-react'
import { formatFileSize } from '../api/assets'
import { ApiError } from '../api/client'
import {
  ACCEPTED_DOCUMENT_EXTENSIONS,
  CHUNK_EMBEDDING_STATUS_LABELS,
  deleteDocument,
  DOCUMENT_CATEGORY_LABELS,
  DOCUMENT_CATEGORY_LIST,
  DOCUMENT_FORMAT_LABELS,
  DOCUMENT_STATUS_LABELS,
  getDocument,
  isJsonFilename,
  listDocumentChunks,
  listDocuments,
  uploadDocuments,
  type ChunkItem,
  type ChunkListResponse,
  type DocumentCategory,
  type DocumentDetail,
  type DocumentItem,
  type DocumentListResponse,
  type DocumentStatus,
  type DocumentUploadResponse,
} from '../api/documents'
import {
  cancelJob,
  isJobActive,
  listJobs,
  type JobItem,
} from '../api/jobs'
import { DocumentEditModal } from '../components/DocumentEditModal'
import { DocumentJobsBanner } from '../components/DocumentJobsBanner'
import { DocumentUploadModal } from '../components/DocumentUploadModal'
import { useGames } from '../context/gamesContext'
import { useHeaderActions } from '../context/headerActionsContext'

const { Title, Text } = Typography

type CategoryFilter = 'all' | DocumentCategory
type RightViewMode = 'chunks' | 'original'
type JsonOriginalView = 'parsed' | 'raw'

const EMPTY_CATEGORY_COUNTS: Record<DocumentCategory, number> = {
  worldview: 0,
  main_story: 0,
  side_quest: 0,
  dialogue: 0,
  wiki: 0,
  other: 0,
}

const EMPTY_STATUS_COUNTS: Record<DocumentStatus, number> = {
  pending: 0,
  indexing: 0,
  ready: 0,
  error: 0,
}

function jobsSignature(list: JobItem[]): string {
  return list
    .map((j) => `${j.id}:${j.status}:${j.done}:${j.failed}:${j.updatedAt}`)
    .join('|')
}

function formatShortTime(iso: string): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export function KnowledgePage() {
  const { gameId } = useParams<{ gameId: string }>()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const { message, modal } = AntdApp.useApp()
  const { games, loading: gamesLoading, refreshGames } = useGames()

  const game = useMemo(
    () => (gameId ? games.find((item) => item.id === gameId) ?? null : null),
    [games, gameId],
  )

  const urlDocId = searchParams.get('docId')

  // Left-pane filters and upload state.
  const [trackedGameId, setTrackedGameId] = useState<string | undefined>(gameId)
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilter>('all')
  const [onlyErrors, setOnlyErrors] = useState(false)
  const [docSearchInput, setDocSearchInput] = useState('')
  const [debouncedDocQuery, setDebouncedDocQuery] = useState('')
  const [quickUploadCategory, setQuickUploadCategory] =
    useState<DocumentCategory>('worldview')
  const [quickUploading, setQuickUploading] = useState(false)

  // Modal state.
  const [uploadModalOpen, setUploadModalOpen] = useState(false)
  const [uploadModalSession, setUploadModalSession] = useState(0)
  const [uploadModalFiles, setUploadModalFiles] = useState<File[]>([])
  const [editModalOpen, setEditModalOpen] = useState(false)

  // Document list remote state.
  const [docsReloadNonce, setDocsReloadNonce] = useState(0)
  const [docListData, setDocListData] = useState<DocumentListResponse | null>(null)
  const [docsLoadedKey, setDocsLoadedKey] = useState<string | null>(null)
  const [docsError, setDocsError] = useState<string | null>(null)

  // Selected document detail & chunks state.
  const [rightViewMode, setRightViewMode] = useState<RightViewMode>('chunks')
  const [jsonOriginalView, setJsonOriginalView] = useState<JsonOriginalView>('parsed')
  const [detailReloadNonce, setDetailReloadNonce] = useState(0)
  const [docDetail, setDocDetail] = useState<DocumentDetail | null>(null)
  const [detailLoadedKey, setDetailLoadedKey] = useState<string | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)

  // Chunks filter & pagination state.
  const [trackedDocId, setTrackedDocId] = useState<string | null>(urlDocId)
  const [chunkSearchInput, setChunkSearchInput] = useState('')
  const [debouncedChunkQuery, setDebouncedChunkQuery] = useState('')
  const [chunkHeadingFilter, setChunkHeadingFilter] = useState<string | null>(null)
  const [chunkPage, setChunkPage] = useState(1)
  const [chunkPageSize, setChunkPageSize] = useState(30)
  const [chunksData, setChunksData] = useState<ChunkListResponse | null>(null)
  const [chunksLoadedKey, setChunksLoadedKey] = useState<string | null>(null)
  const [chunksError, setChunksError] = useState<string | null>(null)

  // Background doc_ingest jobs state.
  const [jobs, setJobs] = useState<JobItem[]>([])
  const [sessionJobIds, setSessionJobIds] = useState<string[]>([])
  const [dismissedJobId, setDismissedJobId] = useState<string | null>(null)
  const [jobsRefreshNonce, setJobsRefreshNonce] = useState(0)
  const [cancellingJobId, setCancellingJobId] = useState<string | null>(null)
  const lastJobsSigRef = useRef('')
  const hadActiveJobRef = useRef(false)

  // Batch collector for left-pane Upload.Dragger (Ant Design invokes beforeUpload per file).
  const pendingDropFilesRef = useRef<File[]>([])
  const pendingDropTimerRef = useRef<number | null>(null)

  if (trackedGameId !== gameId) {
    setTrackedGameId(gameId)
    setCategoryFilter('all')
    setOnlyErrors(false)
    setDocSearchInput('')
    setDebouncedDocQuery('')
    setQuickUploadCategory('worldview')
    setUploadModalOpen(false)
    setUploadModalFiles([])
    setEditModalOpen(false)
    setDocListData(null)
    setDocsLoadedKey(null)
    setDocsError(null)
    setDocDetail(null)
    setDetailLoadedKey(null)
    setDetailError(null)
    setRightViewMode('chunks')
    setJsonOriginalView('parsed')
    setChunkSearchInput('')
    setDebouncedChunkQuery('')
    setChunkHeadingFilter(null)
    setChunkPage(1)
    setChunksData(null)
    setChunksLoadedKey(null)
    setChunksError(null)
    setJobs([])
    setSessionJobIds([])
    setDismissedJobId(null)
  }

  // Cleanup drop batch timer on unmount.
  useEffect(() => {
    return () => {
      if (pendingDropTimerRef.current !== null) {
        window.clearTimeout(pendingDropTimerRef.current)
      }
    }
  }, [])

  // Debounce left-pane document search.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedDocQuery(docSearchInput.trim())
    }, 220)
    return () => window.clearTimeout(timer)
  }, [docSearchInput])

  // Debounce right-pane chunk search.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedChunkQuery(chunkSearchInput.trim())
      setChunkPage(1)
    }, 220)
    return () => window.clearTimeout(timer)
  }, [chunkSearchInput])

  const selectDocument = useCallback(
    (docId: string | null) => {
      const next = new URLSearchParams(searchParams)
      if (docId) {
        next.set('docId', docId)
      } else {
        next.delete('docId')
      }
      setSearchParams(next, { replace: true })
    },
    [searchParams, setSearchParams],
  )

  const openUploadModal = useCallback(
    (initialFiles: File[] = []) => {
      setUploadModalFiles(initialFiles)
      setUploadModalSession((n) => n + 1)
      setUploadModalOpen(true)
    },
    [],
  )

  // Register top header action button.
  const headerActionsNode = useMemo(() => {
    if (!game) return null
    return (
      <Space size={8}>
        <Tooltip title="刷新文档列表">
          <Button
            icon={<RefreshCw size={15} strokeWidth={1.75} />}
            onClick={() => {
              setDocsReloadNonce((n) => n + 1)
              setDetailReloadNonce((n) => n + 1)
              setJobsRefreshNonce((n) => n + 1)
            }}
          />
        </Tooltip>
        <Button
          type="primary"
          icon={<FileUp size={15} strokeWidth={1.75} />}
          onClick={() => openUploadModal([])}
        >
          导入文档
        </Button>
      </Space>
    )
  }, [game, openUploadModal])

  useHeaderActions(headerActionsNode)

  // Fetch document list.
  const docsRequestKey =
    gameId && game
      ? `${gameId}:${categoryFilter}:${onlyErrors}:${debouncedDocQuery}:${docsReloadNonce}`
      : null
  const docsLoading = Boolean(docsRequestKey && docsLoadedKey !== docsRequestKey)

  useEffect(() => {
    if (!gameId || !game || !docsRequestKey) return
    const controller = new AbortController()
    let active = true

    listDocuments(
      gameId,
      {
        category: categoryFilter === 'all' ? null : categoryFilter,
        status: onlyErrors ? 'error' : null,
        q: debouncedDocQuery || null,
      },
      controller.signal,
    )
      .then((res) => {
        if (!active) return
        setDocListData(res)
        setDocsError(null)
        setDocsLoadedKey(docsRequestKey)
      })
      .catch((err) => {
        if (!active || controller.signal.aborted) return
        setDocsError(err instanceof ApiError ? err.message : '加载文档列表失败')
        setDocsLoadedKey(docsRequestKey)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [gameId, game, docsRequestKey, categoryFilter, onlyErrors, debouncedDocQuery])

  // Resolve effective selected document ID (URL param or auto-select first document).
  const documents = useMemo(() => docListData?.items ?? [], [docListData])
  const selectedDocId = useMemo(() => {
    if (urlDocId) return urlDocId
    return documents[0]?.id ?? null
  }, [urlDocId, documents])

  if (trackedDocId !== selectedDocId) {
    setTrackedDocId(selectedDocId)
    setChunkSearchInput('')
    setDebouncedChunkQuery('')
    setChunkHeadingFilter(null)
    setChunkPage(1)
    setJsonOriginalView('parsed')
    setDocDetail(null)
    setDetailLoadedKey(null)
    setDetailError(null)
    setChunksData(null)
    setChunksLoadedKey(null)
    setChunksError(null)
  }

  // Fetch selected document detail.
  const detailRequestKey =
    gameId && game && selectedDocId
      ? `${gameId}:${selectedDocId}:${detailReloadNonce}`
      : null
  const detailLoading = Boolean(detailRequestKey && detailLoadedKey !== detailRequestKey)

  useEffect(() => {
    if (!gameId || !game || !selectedDocId || !detailRequestKey) return
    const controller = new AbortController()
    let active = true

    getDocument(gameId, selectedDocId, controller.signal)
      .then((detail) => {
        if (!active) return
        setDocDetail(detail)
        setDetailError(null)
        setDetailLoadedKey(detailRequestKey)
      })
      .catch((err) => {
        if (!active || controller.signal.aborted) return
        if (err instanceof ApiError && err.status === 404) {
          setDocDetail(null)
          setDetailLoadedKey(detailRequestKey)
          selectDocument(null)
          return
        }
        setDetailError(err instanceof ApiError ? err.message : '加载文档详情失败')
        setDetailLoadedKey(detailRequestKey)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [gameId, game, selectedDocId, detailRequestKey, selectDocument])

  // Fetch paginated chunks for the selected document.
  const chunksRequestKey =
    gameId && game && selectedDocId
      ? `${gameId}:${selectedDocId}:${debouncedChunkQuery}:${chunkHeadingFilter ?? ''}:${chunkPage}:${chunkPageSize}:${detailReloadNonce}`
      : null
  const chunksLoading = Boolean(chunksRequestKey && chunksLoadedKey !== chunksRequestKey)

  useEffect(() => {
    if (!gameId || !game || !selectedDocId || !chunksRequestKey) return
    const controller = new AbortController()
    let active = true

    listDocumentChunks(
      gameId,
      selectedDocId,
      {
        q: debouncedChunkQuery || null,
        headingPath: chunkHeadingFilter,
        page: chunkPage,
        pageSize: chunkPageSize,
      },
      controller.signal,
    )
      .then((res) => {
        if (!active) return
        setChunksData(res)
        setChunksError(null)
        setChunksLoadedKey(chunksRequestKey)
      })
      .catch((err) => {
        if (!active || controller.signal.aborted) return
        if (err instanceof ApiError && err.status === 404) {
          setChunksData(null)
          setChunksLoadedKey(chunksRequestKey)
          return
        }
        setChunksError(err instanceof ApiError ? err.message : '加载切片列表失败')
        setChunksLoadedKey(chunksRequestKey)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [
    gameId,
    game,
    selectedDocId,
    chunksRequestKey,
    debouncedChunkQuery,
    chunkHeadingFilter,
    chunkPage,
    chunkPageSize,
  ])

  // Poll per-game doc_ingest background jobs.
  useEffect(() => {
    if (!gameId || !game) return
    let cancelled = false
    let timerId: number | null = null
    const activeControllers = new Set<AbortController>()

    const poll = async () => {
      const controller = new AbortController()
      activeControllers.add(controller)
      try {
        const res = await listJobs(
          gameId,
          { type: 'doc_ingest', limit: 10 },
          controller.signal,
        )
        if (cancelled) return
        const sig = jobsSignature(res.items)
        const hasActive = res.items.some((item) => isJobActive(item.status))
        if (sig !== lastJobsSigRef.current) {
          const prevHadActive = hadActiveJobRef.current
          lastJobsSigRef.current = sig
          setJobs(res.items)
          if (prevHadActive || hasActive) {
            setDocsReloadNonce((n) => n + 1)
            setDetailReloadNonce((n) => n + 1)
          }
          if (prevHadActive && !hasActive) {
            void refreshGames()
          }
        }
        hadActiveJobRef.current = hasActive
        if (hasActive && !cancelled) {
          timerId = window.setTimeout(() => {
            void poll()
          }, 1100)
        }
      } catch {
        // Ignore transient polling abort/network noise.
      } finally {
        activeControllers.delete(controller)
      }
    }

    void poll()

    return () => {
      cancelled = true
      if (timerId !== null) window.clearTimeout(timerId)
      for (const ctrl of activeControllers) {
        ctrl.abort()
      }
    }
  }, [gameId, game, jobsRefreshNonce, refreshGames])

  const visibleJob = useMemo(() => {
    const activeJob = jobs.find((item) => isJobActive(item.status))
    if (activeJob) return activeJob
    const sessionLatest = jobs.find((item) => sessionJobIds.includes(item.id))
    if (sessionLatest && sessionLatest.id !== dismissedJobId) {
      return sessionLatest
    }
    return null
  }, [jobs, sessionJobIds, dismissedJobId])

  const handleUploaded = useCallback(
    async (res: DocumentUploadResponse) => {
      if (res.jobId) {
        setSessionJobIds((prev) =>
          prev.includes(res.jobId!) ? prev : [res.jobId!, ...prev],
        )
        setDismissedJobId(null)
      }
      if (res.job) {
        setJobs((prev) => [res.job!, ...prev.filter((item) => item.id !== res.job!.id)])
      }
      const firstQueued = res.items.find((item) => item.status === 'queued' && item.documentId)
      if (firstQueued?.documentId) {
        selectDocument(firstQueued.documentId)
      }
      setDocsReloadNonce((n) => n + 1)
      setDetailReloadNonce((n) => n + 1)
      setJobsRefreshNonce((n) => n + 1)
      await refreshGames()
    },
    [refreshGames, selectDocument],
  )

  const handleFlushDroppedBatch = useCallback(
    async (droppedFiles: File[]) => {
      if (!gameId || droppedFiles.length === 0) return

      // If any dropped file is JSON, open the import modal so user can verify field mapping.
      if (droppedFiles.some((file) => isJsonFilename(file.name))) {
        openUploadModal(droppedFiles)
        return
      }

      setQuickUploading(true)
      try {
        const res = await uploadDocuments(gameId, {
          files: droppedFiles,
          category: quickUploadCategory,
        })
        await handleUploaded(res)
        if (res.queuedCount > 0 && res.failedCount === 0) {
          message.success(
            `已提交 ${res.queuedCount} 份文档至「${DOCUMENT_CATEGORY_LABELS[quickUploadCategory]}」后台解析`,
          )
        } else if (res.queuedCount > 0 && res.failedCount > 0) {
          const failedSummary = res.items
            .filter((item) => item.status === 'failed')
            .map((item) => `${item.filename}（${item.message}）`)
            .join('；')
          message.warning(
            `已提交 ${res.queuedCount} 份文档，${res.failedCount} 份被跳过：${failedSummary}`,
            6,
          )
        } else {
          const firstErr = res.items[0]?.message ?? '所选文件不支持或为空'
          message.error(`上传未通过校验：${firstErr}`, 5)
        }
      } catch (err) {
        message.error(err instanceof ApiError ? err.message : '文档上传失败')
      } finally {
        setQuickUploading(false)
      }
    },
    [gameId, quickUploadCategory, openUploadModal, handleUploaded, message],
  )

  const handleLeftDraggerBeforeUpload = (file: UploadFile & File) => {
    pendingDropFilesRef.current.push(file)
    if (pendingDropTimerRef.current !== null) {
      window.clearTimeout(pendingDropTimerRef.current)
    }
    pendingDropTimerRef.current = window.setTimeout(() => {
      const batch = [...pendingDropFilesRef.current]
      pendingDropFilesRef.current = []
      pendingDropTimerRef.current = null
      void handleFlushDroppedBatch(batch)
    }, 30)
    return false
  }

  const handleCancelJob = async (jobId: string) => {
    if (!gameId) return
    setCancellingJobId(jobId)
    try {
      await cancelJob(gameId, jobId)
      message.info('已取消文档解析任务')
      setJobsRefreshNonce((n) => n + 1)
      setDocsReloadNonce((n) => n + 1)
      setDetailReloadNonce((n) => n + 1)
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : '取消任务失败')
    } finally {
      setCancellingJobId(null)
    }
  }

  const handleDeleteDocument = (target: DocumentItem) => {
    if (!gameId) return
    modal.confirm({
      title: `删除文档「${target.title}」？`,
      content: `将永久删除该文档及其全部 ${target.chunkCount} 条切片和 rawDocs 原始备份文件，此操作不可撤销。`,
      okText: '确认删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await deleteDocument(gameId, target.id)
          message.success(`已删除文档「${target.title}」`)
          if (selectedDocId === target.id) {
            selectDocument(null)
            setDocDetail(null)
            setChunksData(null)
          }
          setDocsReloadNonce((n) => n + 1)
          await refreshGames()
        } catch (err) {
          message.error(err instanceof ApiError ? err.message : '删除文档失败')
        }
      },
    })
  }

  const handleCategoryClick = (nextCat: CategoryFilter) => {
    setCategoryFilter(nextCat)
    if (nextCat !== 'all') {
      setQuickUploadCategory(nextCat)
    }
  }

  if (gamesLoading && !game) {
    return (
      <div className="glh-page">
        <Skeleton active paragraph={{ rows: 8 }} />
      </div>
    )
  }

  if (!gameId || !game) {
    return (
      <div className="glh-page">
        <Empty
          description="未找到对应的游戏项目"
          style={{ padding: '56px 0' }}
        >
          <Button type="primary" onClick={() => navigate('/')}>
            返回游戏项目大厅
          </Button>
        </Empty>
      </div>
    )
  }

  const categoryCounts = docListData?.categoryCounts ?? EMPTY_CATEGORY_COUNTS
  const statusCounts = docListData?.statusCounts ?? EMPTY_STATUS_COUNTS
  const totalAllDocs = docListData?.totalAll ?? 0

  const renderStatusBadge = (status: DocumentStatus) => {
    if (status === 'ready') {
      return (
        <Tag color="success" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
          {DOCUMENT_STATUS_LABELS.ready}
        </Tag>
      )
    }
    if (status === 'indexing') {
      return (
        <Tag
          color="processing"
          variant="outlined"
          icon={<LoaderCircle size={11} strokeWidth={2} className="glh-spin" />}
          style={{ marginInlineEnd: 0, fontSize: 11 }}
        >
          {DOCUMENT_STATUS_LABELS.indexing}
        </Tag>
      )
    }
    if (status === 'pending') {
      return (
        <Tag
          variant="outlined"
          icon={<Clock size={11} strokeWidth={2} />}
          style={{ marginInlineEnd: 0, fontSize: 11 }}
        >
          {DOCUMENT_STATUS_LABELS.pending}
        </Tag>
      )
    }
    return (
      <Tag
        color="error"
        variant="outlined"
        icon={<AlertCircle size={11} strokeWidth={2} />}
        style={{ marginInlineEnd: 0, fontSize: 11 }}
      >
        {DOCUMENT_STATUS_LABELS.error}
      </Tag>
    )
  }

  const renderChunkCard = (chunk: ChunkItem) => {
    const embTagColor =
      chunk.embeddingStatus === 'ready'
        ? 'success'
        : chunk.embeddingStatus === 'error'
          ? 'error'
          : 'default'

    return (
      <article key={chunk.id} className="glh-chunk-card">
        <div className="glh-chunk-card-header">
          <div className="glh-chunk-card-heading">
            <span className="glh-chunk-seq glh-mono">#{chunk.seqIndex + 1}</span>
            {chunk.headingPath ? (
              <Text strong style={{ fontSize: 13 }} ellipsis={{ tooltip: chunk.headingPath }}>
                {chunk.headingPath}
              </Text>
            ) : (
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                无章节路径
              </Text>
            )}
          </div>

          <Space size={6} wrap className="glh-chunk-card-meta">
            <Text type="secondary" style={{ fontSize: 12 }}>
              {chunk.charCount} 字 · 约 {chunk.tokenEstimate} tokens
            </Text>
            {chunk.isManualEdited ? (
              <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                手工精修
              </Tag>
            ) : null}
            <Tag color={embTagColor} variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
              {CHUNK_EMBEDDING_STATUS_LABELS[chunk.embeddingStatus]}
            </Tag>
          </Space>
        </div>

        <div className="glh-chunk-card-body">{chunk.content}</div>
      </article>
    )
  }

  const activeOriginalText =
    docDetail?.sourceFormat === 'json' &&
    jsonOriginalView === 'raw' &&
    docDetail.rawJsonText !== null
      ? docDetail.rawJsonText
      : docDetail?.originalText ?? ''

  const headingOptions = (chunksData?.availableHeadingPaths ?? docDetail?.headingPaths ?? []).map(
    (hp) => ({
      value: hp,
      label: hp,
    }),
  )

  return (
    <div className="glh-page glh-page--knowledge">
      {visibleJob ? (
        <DocumentJobsBanner
          job={visibleJob}
          cancelling={cancellingJobId === visibleJob.id}
          onCancel={(jobId) => void handleCancelJob(jobId)}
          onOpenDocument={(docId) => selectDocument(docId)}
          onDismiss={() => setDismissedJobId(visibleJob.id)}
        />
      ) : null}

      <div className="glh-knowledge-shell">
        <Splitter className="glh-knowledge-splitter">
          {/* Left Pane: Category directory, quick batch Upload.Dragger, and document list */}
          <Splitter.Panel defaultSize="33%" min="270px" max="48%">
            <div className="glh-knowledge-left">
              <div className="glh-knowledge-categories">
                <button
                  type="button"
                  className={`glh-category-chip${categoryFilter === 'all' ? ' glh-category-chip--active' : ''}`}
                  onClick={() => handleCategoryClick('all')}
                >
                  <span>全部文档</span>
                  <span className="glh-category-count glh-mono">{totalAllDocs}</span>
                </button>
                {DOCUMENT_CATEGORY_LIST.map((cat) => (
                  <button
                    key={cat}
                    type="button"
                    className={`glh-category-chip${categoryFilter === cat ? ' glh-category-chip--active' : ''}`}
                    onClick={() => handleCategoryClick(cat)}
                  >
                    <span>{DOCUMENT_CATEGORY_LABELS[cat]}</span>
                    <span className="glh-category-count glh-mono">
                      {categoryCounts[cat] ?? 0}
                    </span>
                  </button>
                ))}
              </div>

              <div className="glh-knowledge-left-search">
                <Input
                  allowClear
                  size="middle"
                  value={docSearchInput}
                  prefix={<Search size={14} strokeWidth={1.75} style={{ color: 'var(--glh-text-tertiary)' }} />}
                  placeholder="筛选文档标题或文件名..."
                  onChange={(e) => setDocSearchInput(e.target.value)}
                />
                {statusCounts.error > 0 || onlyErrors ? (
                  <Button
                    size="small"
                    type={onlyErrors ? 'primary' : 'default'}
                    danger={!onlyErrors}
                    onClick={() => setOnlyErrors((prev) => !prev)}
                  >
                    失败（{statusCounts.error}）
                  </Button>
                ) : null}
              </div>

              <div className="glh-knowledge-quick-upload">
                <div className="glh-knowledge-quick-upload-bar">
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    拖拽导入至
                  </Text>
                  <Select
                    size="small"
                    style={{ width: 122 }}
                    value={quickUploadCategory}
                    disabled={quickUploading}
                    options={DOCUMENT_CATEGORY_LIST.map((cat) => ({
                      value: cat,
                      label: DOCUMENT_CATEGORY_LABELS[cat],
                    }))}
                    onChange={(val) => setQuickUploadCategory(val)}
                  />
                </div>
                <Upload.Dragger
                  multiple
                  accept={ACCEPTED_DOCUMENT_EXTENSIONS}
                  showUploadList={false}
                  disabled={quickUploading}
                  beforeUpload={handleLeftDraggerBeforeUpload}
                  className="glh-knowledge-dragger"
                >
                  <div className="glh-knowledge-dragger-inner">
                    {quickUploading ? (
                      <LoaderCircle size={16} strokeWidth={1.75} className="glh-spin" />
                    ) : (
                      <FileUp
                        size={16}
                        strokeWidth={1.75}
                        style={{ color: 'var(--glh-text-secondary)' }}
                      />
                    )}
                    <div className="glh-knowledge-dragger-copy">
                      <Text strong style={{ fontSize: 12.5 }}>
                        {quickUploading ? '正在提交文档...' : '拖拽或点击批量导入'}
                      </Text>
                      <Text type="secondary" style={{ fontSize: 11.5 }}>
                        MD / TXT / PDF / DOCX / JSON（JSON 自动弹出映射）
                      </Text>
                    </div>
                  </div>
                </Upload.Dragger>
              </div>

              <div className="glh-knowledge-doc-list">
                {docsError ? (
                  <Alert
                    type="error"
                    showIcon
                    title={docsError}
                    style={{ margin: '8px 0' }}
                  />
                ) : null}

                {docsLoading && !docListData ? (
                  <div style={{ padding: '12px 4px' }}>
                    <Skeleton active paragraph={{ rows: 5 }} />
                  </div>
                ) : documents.length === 0 ? (
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description={
                      totalAllDocs === 0
                        ? '当前游戏尚未导入知识文档'
                        : '当前筛选条件下暂无匹配文档'
                    }
                    style={{ padding: '32px 12px' }}
                  />
                ) : (
                  documents.map((doc) => {
                    const isSelected = doc.id === selectedDocId
                    return (
                      <button
                        key={doc.id}
                        type="button"
                        className={`glh-doc-list-item${isSelected ? ' glh-doc-list-item--selected' : ''}`}
                        onClick={() => selectDocument(doc.id)}
                      >
                        <div className="glh-doc-list-item-top">
                          <Text
                            strong
                            ellipsis
                            style={{ fontSize: 13.5, flex: 1, textAlign: 'left' }}
                          >
                            {doc.title}
                          </Text>
                          <span className="glh-doc-format-stamp glh-mono">
                            {DOCUMENT_FORMAT_LABELS[doc.sourceFormat]}
                          </span>
                        </div>

                        <div className="glh-doc-list-item-meta">
                          <Space size={6} wrap>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              {DOCUMENT_CATEGORY_LABELS[doc.category]}
                            </Text>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              · {doc.chunkCount} 切片
                            </Text>
                          </Space>
                          {renderStatusBadge(doc.status)}
                        </div>

                        {doc.status === 'error' && doc.errorMessage ? (
                          <Text
                            type="danger"
                            ellipsis
                            style={{ fontSize: 11.5, display: 'block', marginTop: 4 }}
                          >
                            {doc.errorMessage}
                          </Text>
                        ) : null}
                      </button>
                    )
                  })
                )}
              </div>
            </div>
          </Splitter.Panel>

          {/* Right Pane: Document header, Segmented (Original Text vs Chunks), reading surface */}
          <Splitter.Panel min="420px">
            <div className="glh-knowledge-right">
              {!selectedDocId ? (
                <div className="glh-knowledge-empty-right">
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description={
                      totalAllDocs === 0
                        ? '导入 Markdown、TXT、PDF、DOCX 或 JSON 剧情设定文档后，可在此查看原文与结构化切片'
                        : '请在左侧选择一篇文档查看原文与切片'
                    }
                  >
                    <Button
                      type="primary"
                      icon={<FileUp size={15} strokeWidth={1.75} />}
                      onClick={() => openUploadModal([])}
                    >
                      导入文档
                    </Button>
                  </Empty>
                </div>
              ) : detailLoading && !docDetail ? (
                <div style={{ padding: 24 }}>
                  <Skeleton active paragraph={{ rows: 10 }} />
                </div>
              ) : detailError && !docDetail ? (
                <div style={{ padding: 24 }}>
                  <Alert type="error" showIcon title={detailError} />
                </div>
              ) : docDetail ? (
                <>
                  <div className="glh-knowledge-detail-header">
                    <div className="glh-knowledge-detail-title-row">
                      <div style={{ minWidth: 0, flex: 1 }}>
                        <Space size={8} align="center" wrap>
                          <Title
                            level={4}
                            style={{ margin: 0, fontSize: 17, lineHeight: 1.35 }}
                            ellipsis={{ tooltip: docDetail.title }}
                          >
                            {docDetail.title}
                          </Title>
                          <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
                            {DOCUMENT_CATEGORY_LABELS[docDetail.category]}
                          </Tag>
                          <span className="glh-doc-format-stamp glh-mono">
                            {DOCUMENT_FORMAT_LABELS[docDetail.sourceFormat]}
                          </span>
                          {renderStatusBadge(docDetail.status)}
                        </Space>
                        <div className="glh-knowledge-detail-sub">
                          <Text type="secondary" style={{ fontSize: 12.5 }}>
                            原文件：{docDetail.sourceFilename}
                          </Text>
                          <Text type="secondary" style={{ fontSize: 12.5 }}>
                            · {formatFileSize(docDetail.fileSize)}
                          </Text>
                          <Text type="secondary" style={{ fontSize: 12.5 }}>
                            · {docDetail.chunkCount} 条切片
                          </Text>
                          {docDetail.updatedAt ? (
                            <Text type="secondary" style={{ fontSize: 12.5 }}>
                              · 更新于 {formatShortTime(docDetail.updatedAt)}
                            </Text>
                          ) : null}
                        </div>
                      </div>

                      <Space size={6} wrap>
                        <Button
                          size="small"
                          icon={<Pencil size={13.5} strokeWidth={1.75} />}
                          onClick={() => setEditModalOpen(true)}
                        >
                          编辑信息
                        </Button>
                        <Button
                          size="small"
                          icon={<Download size={13.5} strokeWidth={1.75} />}
                          href={docDetail.rawUrl}
                          download={docDetail.sourceFilename}
                        >
                          下载原文件
                        </Button>
                        <Button
                          size="small"
                          danger
                          icon={<Trash2 size={13.5} strokeWidth={1.75} />}
                          onClick={() => handleDeleteDocument(docDetail)}
                        >
                          删除
                        </Button>
                      </Space>
                    </div>

                    {docDetail.status === 'error' && docDetail.errorMessage ? (
                      <Alert
                        type="error"
                        showIcon
                        style={{ marginTop: 12 }}
                        title="文档解析失败"
                        description={docDetail.errorMessage}
                      />
                    ) : null}

                    {docDetail.status === 'pending' || docDetail.status === 'indexing' ? (
                      <Alert
                        type="info"
                        showIcon
                        style={{ marginTop: 12 }}
                        title={
                          docDetail.status === 'indexing'
                            ? '后台正在解析并生成知识切片，完成后将自动刷新...'
                            : '该文档正在排队等待后台解析...'
                        }
                      />
                    ) : null}

                    <div className="glh-knowledge-mode-bar">
                      <Segmented<RightViewMode>
                        value={rightViewMode}
                        onChange={(val) => setRightViewMode(val)}
                        options={[
                          {
                            value: 'chunks',
                            label: (
                              <Space size={6} align="center">
                                <Layers size={14} strokeWidth={1.75} />
                                <span>切片列表（{docDetail.chunkCount}）</span>
                              </Space>
                            ),
                          },
                          {
                            value: 'original',
                            label: (
                              <Space size={6} align="center">
                                <BookText size={14} strokeWidth={1.75} />
                                <span>文档原文</span>
                              </Space>
                            ),
                          },
                        ]}
                      />

                      {rightViewMode === 'original' &&
                      docDetail.sourceFormat === 'json' &&
                      docDetail.rawJsonText !== null ? (
                        <Segmented<JsonOriginalView>
                          size="small"
                          value={jsonOriginalView}
                          onChange={(val) => setJsonOriginalView(val)}
                          options={[
                            { value: 'parsed', label: '解析文本' },
                            { value: 'raw', label: '原始 JSON' },
                          ]}
                        />
                      ) : null}
                    </div>
                  </div>

                  <div className="glh-knowledge-detail-body">
                    {rightViewMode === 'original' ? (
                      <div className="glh-original-pane">
                        {docDetail.originalTextTruncated ? (
                          <Alert
                            type="info"
                            showIcon
                            style={{ marginBottom: 12 }}
                            title={`文档原文共 ${docDetail.originalTextTotalLength.toLocaleString()} 字，预览区仅展示前 500,000 字，完整内容请点击右上角「下载原文件」。`}
                          />
                        ) : null}

                        {activeOriginalText ? (
                          <pre
                            className={`glh-original-reading${
                              docDetail.sourceFormat === 'json' && jsonOriginalView === 'raw'
                                ? ' glh-original-reading--mono'
                                : ''
                            }`}
                          >
                            {activeOriginalText}
                          </pre>
                        ) : (
                          <Empty
                            image={Empty.PRESENTED_IMAGE_SIMPLE}
                            description={
                              docDetail.status === 'error'
                                ? '该文档未能成功提取文本内容'
                                : '暂无可预览的原文内容'
                            }
                            style={{ padding: '48px 0' }}
                          />
                        )}
                      </div>
                    ) : (
                      <div className="glh-chunks-pane">
                        <div className="glh-chunks-toolbar">
                          <Input
                            allowClear
                            value={chunkSearchInput}
                            style={{ maxWidth: 280 }}
                            prefix={
                              <Search
                                size={14}
                                strokeWidth={1.75}
                                style={{ color: 'var(--glh-text-tertiary)' }}
                              />
                            }
                            placeholder="筛选切片内容或标题路径..."
                            onChange={(e) => setChunkSearchInput(e.target.value)}
                          />

                          {headingOptions.length > 0 ? (
                            <Select
                              allowClear
                              showSearch
                              style={{ minWidth: 210, maxWidth: 340, flex: '1 1 210px' }}
                              placeholder="按章节标题路径筛选"
                              value={chunkHeadingFilter ?? undefined}
                              options={headingOptions}
                              onChange={(val) => {
                                setChunkHeadingFilter(val ?? null)
                                setChunkPage(1)
                              }}
                            />
                          ) : null}

                          <Text type="secondary" style={{ fontSize: 12.5, marginLeft: 'auto' }}>
                            {chunksData
                              ? chunksData.total === chunksData.totalAll
                                ? `共 ${chunksData.totalAll} 条切片`
                                : `命中 ${chunksData.total} / ${chunksData.totalAll} 条切片`
                              : null}
                          </Text>
                        </div>

                        {chunksError ? (
                          <Alert
                            type="error"
                            showIcon
                            title={chunksError}
                            style={{ marginBottom: 12 }}
                          />
                        ) : null}

                        {chunksLoading && !chunksData ? (
                          <Skeleton active paragraph={{ rows: 8 }} />
                        ) : !chunksData || chunksData.items.length === 0 ? (
                          <Empty
                            image={Empty.PRESENTED_IMAGE_SIMPLE}
                            description={
                              docDetail.status === 'pending' || docDetail.status === 'indexing'
                                ? '文档正在解析切片中，请稍候...'
                                : docDetail.chunkCount === 0
                                  ? '当前文档暂无切片'
                                  : '当前筛选条件下未找到匹配切片'
                            }
                            style={{ padding: '48px 0' }}
                          />
                        ) : (
                          <>
                            <div className="glh-chunk-list">
                              {chunksData.items.map(renderChunkCard)}
                            </div>

                            {chunksData.total > chunkPageSize || chunkPage > 1 ? (
                              <div className="glh-chunks-pagination">
                                <Pagination
                                  current={chunkPage}
                                  pageSize={chunkPageSize}
                                  total={chunksData.total}
                                  showSizeChanger
                                  pageSizeOptions={['20', '30', '50']}
                                  showTotal={(total) => `共 ${total} 条切片`}
                                  onChange={(nextPage, nextSize) => {
                                    setChunkPage(nextPage)
                                    if (nextSize !== chunkPageSize) {
                                      setChunkPageSize(nextSize)
                                      setChunkPage(1)
                                    }
                                  }}
                                />
                              </div>
                            ) : null}
                          </>
                        )}
                      </div>
                    )}
                  </div>
                </>
              ) : (
                <div className="glh-knowledge-empty-right">
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description={
                      <Space size={6} align="center">
                        <FileText size={15} strokeWidth={1.75} />
                        <span>请选择左侧文档开始阅读</span>
                      </Space>
                    }
                  />
                </div>
              )}
            </div>
          </Splitter.Panel>
        </Splitter>
      </div>

      <DocumentUploadModal
        gameId={gameId}
        open={uploadModalOpen}
        sessionKey={uploadModalSession}
        initialCategory={quickUploadCategory}
        initialFiles={uploadModalFiles}
        onClose={() => {
          setUploadModalOpen(false)
          setUploadModalFiles([])
        }}
        onUploaded={handleUploaded}
      />

      <DocumentEditModal
        gameId={gameId}
        document={docDetail}
        open={editModalOpen}
        onClose={() => setEditModalOpen(false)}
        onSaved={async (updated) => {
          setDocDetail(updated)
          setDocsReloadNonce((n) => n + 1)
          message.success('文档信息已更新')
        }}
      />
    </div>
  )
}
