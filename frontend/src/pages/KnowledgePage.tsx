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
  TreeSelect,
  Typography,
  Upload,
} from 'antd'
import type { UploadFile } from 'antd'
import {
  AlertCircle,
  BookText,
  Clock,
  DatabaseZap,
  Download,
  FilePlus2,
  FileText,
  FileUp,
  Folder,
  Layers,
  LoaderCircle,
  Pencil,
  Plus,
  RefreshCw,
  RotateCw,
  Search,
  Trash2,
} from 'lucide-react'
import { formatFileSize } from '../api/assets'
import { ApiError } from '../api/client'
import {
  ACCEPTED_DOCUMENT_EXTENSIONS,
  CHUNK_EMBEDDING_STATUS_LABELS,
  deleteChunk,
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
  type ChunkMutationResponse,
  type DocumentCategory,
  type DocumentDetail,
  type DocumentItem,
  type DocumentListResponse,
  type DocumentReparseResponse,
  type DocumentStatus,
  type DocumentUploadResponse,
  type FolderTreeNode,
} from '../api/documents'
import { listEntities, type EntityListItem } from '../api/entities'
import {
  cancelJob,
  isJobActive,
  listJobs,
  type JobItem,
} from '../api/jobs'
import type { LoreSearchHit } from '../api/search'
import { ChunkEditDrawer } from '../components/ChunkEditDrawer'
import { DocumentEditModal } from '../components/DocumentEditModal'
import { DocumentJobsBanner } from '../components/DocumentJobsBanner'
import { DocumentReparseModal } from '../components/DocumentReparseModal'
import { DocumentUploadModal } from '../components/DocumentUploadModal'
import { LoreContentRenderer } from '../components/LoreContentRenderer'
import { LoreSearchDrawer } from '../components/LoreSearchDrawer'
import { useGames } from '../context/gamesContext'
import { useHeaderActions } from '../context/headerActionsContext'
import { useReindex } from '../context/reindexContext'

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

interface FolderTreeSelectNode {
  title: string
  value: string
  key: string
  children?: FolderTreeSelectNode[]
}

function toFolderTreeSelectData(nodes: FolderTreeNode[]): FolderTreeSelectNode[] {
  return nodes.map((node) => ({
    title: `${node.name} (${node.count})`,
    value: node.path,
    key: node.path,
    children: node.children.length > 0 ? toFolderTreeSelectData(node.children) : undefined,
  }))
}

const DOC_LIST_PAGE_SIZE = 30

export function KnowledgePage() {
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

  const urlDocId = searchParams.get('docId')
  const urlChunkId = searchParams.get('chunkId')
  const rawUrlSeqIndex = searchParams.get('seqIndex')
  const urlSeqIndex =
    rawUrlSeqIndex !== null && /^\d+$/.test(rawUrlSeqIndex)
      ? Number.parseInt(rawUrlSeqIndex, 10)
      : null

  // Left-pane filters and upload state.
  const [trackedGameId, setTrackedGameId] = useState<string | undefined>(gameId)
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilter>('all')
  const [docFolderFilter, setDocFolderFilter] = useState<string | null>(null)
  const [docPage, setDocPage] = useState(1)
  const [onlyErrors, setOnlyErrors] = useState(false)
  const [docSearchInput, setDocSearchInput] = useState('')
  const [debouncedDocQuery, setDebouncedDocQuery] = useState('')
  const [quickUploadCategory, setQuickUploadCategory] =
    useState<DocumentCategory>('worldview')
  const [quickUploading, setQuickUploading] = useState(false)

  // Modal & drawer state.
  const [uploadModalOpen, setUploadModalOpen] = useState(false)
  const [uploadModalSession, setUploadModalSession] = useState(0)
  const [uploadModalFiles, setUploadModalFiles] = useState<File[]>([])
  const [editModalOpen, setEditModalOpen] = useState(false)
  const [reparseModalOpen, setReparseModalOpen] = useState(false)
  const [reparseModalSession, setReparseModalSession] = useState(0)
  const [chunkDrawerOpen, setChunkDrawerOpen] = useState(false)
  const [chunkDrawerSession, setChunkDrawerSession] = useState(0)
  const [editingChunk, setEditingChunk] = useState<ChunkItem | null>(null)
  const [insertAfterChunk, setInsertAfterChunk] = useState<ChunkItem | null>(null)
  const [loreSearchOpen, setLoreSearchOpen] = useState(false)
  const [loreSearchSeedQuery, setLoreSearchSeedQuery] = useState<string | undefined>(undefined)

  // Highlighted chunk target when jumping from LoreSearchDrawer, Search Playground, or creating a chunk.
  const [highlightedChunkId, setHighlightedChunkId] = useState<string | null>(null)
  const [pendingJump, setPendingJump] = useState<{ docId: string; page: number } | null>(null)
  const [trackedUrlJumpKey, setTrackedUrlJumpKey] = useState<string | null>(null)

  // Same-game entities directory for linked entity display & chunk drawer selector.
  const [entities, setEntities] = useState<EntityListItem[]>([])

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
    setDocFolderFilter(null)
    setDocPage(1)
    setOnlyErrors(false)
    setDocSearchInput('')
    setDebouncedDocQuery('')
    setQuickUploadCategory('worldview')
    setUploadModalOpen(false)
    setUploadModalFiles([])
    setEditModalOpen(false)
    setReparseModalOpen(false)
    setChunkDrawerOpen(false)
    setEditingChunk(null)
    setInsertAfterChunk(null)
    setLoreSearchOpen(false)
    setLoreSearchSeedQuery(undefined)
    setHighlightedChunkId(null)
    setPendingJump(null)
    setEntities([])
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

  // Load current game's entities for chunk linked-entity labels and editor.
  useEffect(() => {
    if (!gameId || !game) return
    const controller = new AbortController()
    let active = true
    listEntities(gameId, { pageSize: 500 }, controller.signal)
      .then((res) => {
        if (active) setEntities(res.items)
      })
      .catch(() => {
        // Non-blocking: chunks still render cleanly if entity directory fails.
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [gameId, game, docsReloadNonce])

  const entityMap = useMemo(() => {
    const map = new Map<string, EntityListItem>()
    for (const entity of entities) {
      map.set(entity.id, entity)
    }
    return map
  }, [entities])

  // Debounce left-pane document search.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedDocQuery(docSearchInput.trim())
      setDocPage(1)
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

  const openUploadModal = useCallback((initialFiles: File[] = []) => {
    setUploadModalFiles(initialFiles)
    setUploadModalSession((n) => n + 1)
    setUploadModalOpen(true)
  }, [])

  const openCreateChunkDrawer = useCallback((afterChunk: ChunkItem | null = null) => {
    setEditingChunk(null)
    setInsertAfterChunk(afterChunk)
    setChunkDrawerSession((n) => n + 1)
    setChunkDrawerOpen(true)
  }, [])

  const openEditChunkDrawer = useCallback((chunk: ChunkItem) => {
    setEditingChunk(chunk)
    setInsertAfterChunk(null)
    setChunkDrawerSession((n) => n + 1)
    setChunkDrawerOpen(true)
  }, [])

  // Register top header action buttons.
  const headerActionsNode = useMemo(() => {
    if (!game) return null
    return (
      <Space size={8}>
        <Button
          icon={<Search size={15} strokeWidth={1.75} />}
          onClick={() => setLoreSearchOpen(true)}
        >
          剧情检索
        </Button>
        <Tooltip title="刷新文档与索引状态">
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
      ? `${gameId}:${categoryFilter}:${docFolderFilter ?? ''}:${onlyErrors}:${debouncedDocQuery}:${docPage}:${docsReloadNonce}:${reindexCompletedNonce}`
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
        folderPath: docFolderFilter,
        recursive: true,
        q: debouncedDocQuery || null,
        page: docPage,
        pageSize: DOC_LIST_PAGE_SIZE,
      },
      controller.signal,
    )
      .then((res) => {
        if (!active) return
        if (res.items.length === 0 && res.total > 0 && docPage > 1) {
          setDocPage(Math.max(1, Math.ceil(res.total / DOC_LIST_PAGE_SIZE)))
          return
        }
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
  }, [
    gameId,
    game,
    docsRequestKey,
    categoryFilter,
    docFolderFilter,
    docPage,
    onlyErrors,
    debouncedDocQuery,
  ])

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
    const nextPage =
      pendingJump && pendingJump.docId === selectedDocId ? pendingJump.page : 1
    if (pendingJump) {
      setPendingJump(null)
    }
    setChunkPage(nextPage)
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
      ? `${gameId}:${selectedDocId}:${detailReloadNonce}:${reindexCompletedNonce}`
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
      ? `${gameId}:${selectedDocId}:${debouncedChunkQuery}:${chunkHeadingFilter ?? ''}:${chunkPage}:${chunkPageSize}:${detailReloadNonce}:${reindexCompletedNonce}`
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
        if (res.items.length === 0 && res.total > 0 && chunkPage > 1) {
          setChunkPage(Math.max(1, Math.ceil(res.total / chunkPageSize)))
          return
        }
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

  // Apply one-time deep-link ?docId=...&chunkId=...&seqIndex=... during render (no setState in effect).
  const urlJumpKey =
    urlDocId && urlChunkId ? `${urlDocId}:${urlChunkId}:${urlSeqIndex ?? ''}` : null
  if (urlJumpKey && urlJumpKey !== trackedUrlJumpKey) {
    setTrackedUrlJumpKey(urlJumpKey)
    setRightViewMode('chunks')
    setChunkSearchInput('')
    setDebouncedChunkQuery('')
    setChunkHeadingFilter(null)
    if (urlSeqIndex !== null) {
      const targetPage = Math.floor(urlSeqIndex / chunkPageSize) + 1
      if (urlDocId === selectedDocId) {
        setChunkPage(targetPage)
      } else {
        setPendingJump({ docId: urlDocId!, page: targetPage })
      }
    }
    setHighlightedChunkId(urlChunkId)
  }

  // Strip one-time chunkId/seqIndex params from URL once applied.
  useEffect(() => {
    if (!urlDocId || !urlChunkId) return
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.delete('chunkId')
        next.delete('seqIndex')
        return next
      },
      { replace: true },
    )
  }, [urlDocId, urlChunkId, setSearchParams])

  // Scroll highlighted chunk into view once rendered.
  useEffect(() => {
    if (!highlightedChunkId || !chunksData) return
    const exists = chunksData.items.some((item) => item.id === highlightedChunkId)
    if (!exists) return
    const el = document.querySelector(`[data-chunk-id="${highlightedChunkId}"]`)
    if (el instanceof HTMLElement) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
    const clearTimer = window.setTimeout(() => {
      setHighlightedChunkId((prev) => (prev === highlightedChunkId ? null : prev))
    }, 3200)
    return () => window.clearTimeout(clearTimer)
  }, [highlightedChunkId, chunksData])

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

  const handleReparsed = useCallback(
    async (res: DocumentReparseResponse) => {
      setSessionJobIds((prev) =>
        prev.includes(res.jobId) ? prev : [res.jobId, ...prev],
      )
      setDismissedJobId(null)
      setJobs((prev) => [res.job, ...prev.filter((item) => item.id !== res.job.id)])
      message.success(
        res.overwroteManualCount > 0
          ? `已启动重新解析任务（将覆盖 ${res.overwroteManualCount} 条手工精修切片）`
          : '已启动重新解析任务，完成后将自动刷新切片与索引',
      )
      setDocsReloadNonce((n) => n + 1)
      setDetailReloadNonce((n) => n + 1)
      setJobsRefreshNonce((n) => n + 1)
    },
    [message],
  )

  const handleChunkSaved = useCallback(
    async (saved: ChunkMutationResponse, isCreate: boolean) => {
      if (isCreate) {
        const targetPage = Math.floor(saved.seqIndex / chunkPageSize) + 1
        setChunkSearchInput('')
        setDebouncedChunkQuery('')
        setChunkHeadingFilter(null)
        setChunkPage(targetPage)
        setHighlightedChunkId(saved.id)
      }
      setDocsReloadNonce((n) => n + 1)
      setDetailReloadNonce((n) => n + 1)
      await refreshGames()
    },
    [chunkPageSize, refreshGames],
  )

  const handleDeleteChunk = useCallback(
    (target: ChunkItem) => {
      if (!gameId) return
      modal.confirm({
        title: `删除切片 #${target.seqIndex + 1}？`,
        content:
          '将永久删除该条切片并同步移除其 FTS5 分词与向量索引，其余切片序号会自动重新连续排列。',
        okText: '确认删除',
        okButtonProps: { danger: true },
        cancelText: '取消',
        onOk: async () => {
          try {
            await deleteChunk(gameId, target.id)
            message.success(`已删除切片 #${target.seqIndex + 1}`)
            if (editingChunk?.id === target.id) {
              setChunkDrawerOpen(false)
              setEditingChunk(null)
            }
            setDocsReloadNonce((n) => n + 1)
            setDetailReloadNonce((n) => n + 1)
            await refreshGames()
          } catch (err) {
            message.error(err instanceof ApiError ? err.message : '删除切片失败')
          }
        },
      })
    },
    [editingChunk, gameId, message, modal, refreshGames],
  )

  const handleLocateSearchHit = useCallback(
    (hit: LoreSearchHit) => {
      setLoreSearchOpen(false)
      setRightViewMode('chunks')
      setChunkSearchInput('')
      setDebouncedChunkQuery('')
      setChunkHeadingFilter(null)
      const targetPage = Math.floor(hit.seqIndex / chunkPageSize) + 1
      if (hit.documentId === selectedDocId) {
        setChunkPage(targetPage)
      } else {
        setPendingJump({ docId: hit.documentId, page: targetPage })
        selectDocument(hit.documentId)
      }
      setHighlightedChunkId(hit.chunkId)
    },
    [chunkPageSize, selectDocument, selectedDocId],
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
        if (res.queuedCount > 0 && res.failedCount === 0 && res.duplicateCount === 0) {
          message.success(
            `已提交 ${res.queuedCount} 份文档至「${DOCUMENT_CATEGORY_LABELS[quickUploadCategory]}」后台解析`,
          )
        } else if (res.queuedCount > 0 || res.duplicateCount > 0) {
          const parts: string[] = []
          if (res.queuedCount > 0) parts.push(`提交解析 ${res.queuedCount} 份`)
          if (res.duplicateCount > 0) parts.push(`SHA-256 去重复用 ${res.duplicateCount} 份`)
          if (res.failedCount > 0) parts.push(`跳过失败 ${res.failedCount} 份`)
          message.info(parts.join('，'), 5)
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
      content: `将永久删除该文档及其全部 ${target.chunkCount} 条切片、索引记录和 rawDocs 原始备份文件，此操作不可撤销。`,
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
    setDocPage(1)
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
        <Empty description="未找到对应的游戏项目" style={{ padding: '56px 0' }}>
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
  const totalChunkCount = docListData?.totalChunkCount ?? 0
  const indexedChunkCount = docListData?.indexedChunkCount ?? 0
  const unindexedChunkCount = Math.max(0, totalChunkCount - indexedChunkCount)
  const docIndexStatus = docListData?.indexStatus ?? game.stats.indexStatus
  const activeReindexJob = getVisibleReindexJob(gameId)
  const hasActiveReindex = Boolean(activeReindexJob && isJobActive(activeReindexJob.status))
  const isTriggeringReindex = Boolean(triggeringByGame[gameId])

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
    const isHighlighted = highlightedChunkId === chunk.id

    return (
      <article
        key={chunk.id}
        data-chunk-id={chunk.id}
        className={`glh-chunk-card${isHighlighted ? ' glh-chunk-card--highlighted' : ''}`}
      >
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
            <Space size={2} className="glh-chunk-card-actions">
              <Tooltip title="精修切片">
                <Button
                  type="text"
                  size="small"
                  aria-label={`精修切片 ${chunk.seqIndex + 1}`}
                  icon={<Pencil size={13} strokeWidth={1.75} />}
                  onClick={() => openEditChunkDrawer(chunk)}
                />
              </Tooltip>
              <Tooltip title="在此切片后方插入新切片">
                <Button
                  type="text"
                  size="small"
                  aria-label={`在切片 ${chunk.seqIndex + 1} 后插入`}
                  icon={<Plus size={13} strokeWidth={1.75} />}
                  onClick={() => openCreateChunkDrawer(chunk)}
                />
              </Tooltip>
              <Tooltip title="删除切片">
                <Button
                  type="text"
                  size="small"
                  danger
                  aria-label={`删除切片 ${chunk.seqIndex + 1}`}
                  icon={<Trash2 size={13} strokeWidth={1.75} />}
                  onClick={() => handleDeleteChunk(chunk)}
                />
              </Tooltip>
            </Space>
          </Space>
        </div>

        <div className="glh-chunk-card-body">
          <LoreContentRenderer
            gameId={gameId}
            content={chunk.content}
            entityNameMap={new Map(entities.map((e) => [e.id, e.name]))}
            onOpenEntity={(eid) =>
              navigate(
                `/games/${encodeURIComponent(gameId)}/entities?entityId=${encodeURIComponent(eid)}`,
              )
            }
            onOpenAsset={(aid) =>
              navigate(
                `/games/${encodeURIComponent(gameId)}/assets?assetId=${encodeURIComponent(aid)}`,
              )
            }
            onOpenDocument={(did) => selectDocument(did)}
          />
        </div>

        {chunk.linkedEntityIds.length > 0 ? (
          <div className="glh-chunk-card-entities">
            <Text type="secondary" style={{ fontSize: 11.5 }}>
              关联实体：
            </Text>
            <Space size={4} wrap>
              {chunk.linkedEntityIds.map((eid) => {
                const entity = entityMap.get(eid)
                return (
                  <Tag
                    key={eid}
                    variant="outlined"
                    style={{
                      marginInlineEnd: 0,
                      fontSize: 11.5,
                      cursor: entity ? 'pointer' : 'default',
                    }}
                    onClick={() => {
                      if (entity) {
                        navigate(
                          `/games/${encodeURIComponent(gameId)}/entities?entityId=${encodeURIComponent(eid)}`,
                        )
                      }
                    }}
                  >
                    {entity ? entity.name : eid.slice(0, 8)}
                  </Tag>
                )
              })}
            </Space>
          </div>
        ) : null}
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
          {/* Left Pane: Category directory, quick batch Upload.Dragger, index coverage, and doc list */}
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

              {totalChunkCount > 0 ? (
                <div className="glh-knowledge-index-strip">
                  <Space size={6} align="center" wrap>
                    <DatabaseZap
                      size={13}
                      strokeWidth={1.75}
                      style={{ color: 'var(--glh-text-secondary)' }}
                    />
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      切片向量：{indexedChunkCount} / {totalChunkCount}
                      {docListData?.embeddingDim ? `（${docListData.embeddingDim} 维）` : ''}
                    </Text>
                    {docIndexStatus === 'dim_mismatch' ? (
                      <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                        维度冲突
                      </Tag>
                    ) : unindexedChunkCount > 0 ? (
                      <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                        待索引 {unindexedChunkCount}
                      </Tag>
                    ) : null}
                  </Space>
                  {(unindexedChunkCount > 0 || docIndexStatus === 'dim_mismatch') &&
                  !hasActiveReindex ? (
                    <Button
                      size="small"
                      type="link"
                      loading={isTriggeringReindex}
                      style={{ paddingInline: 4, height: 'auto', fontSize: 12 }}
                      onClick={() => void triggerGameReindex(gameId)}
                    >
                      重建索引
                    </Button>
                  ) : null}
                </div>
              ) : null}

              <div className="glh-knowledge-left-search">
                <Input
                  allowClear
                  size="middle"
                  value={docSearchInput}
                  prefix={
                    <Search
                      size={14}
                      strokeWidth={1.75}
                      style={{ color: 'var(--glh-text-tertiary)' }}
                    />
                  }
                  placeholder="按标题/文件名/目录筛选（正文检索请用「剧情检索」）"
                  onChange={(e) => setDocSearchInput(e.target.value)}
                />
                {statusCounts.error > 0 || onlyErrors ? (
                  <Button
                    size="small"
                    type={onlyErrors ? 'primary' : 'default'}
                    danger={!onlyErrors}
                    onClick={() => {
                      setOnlyErrors((prev) => !prev)
                      setDocPage(1)
                    }}
                  >
                    失败（{statusCounts.error}）
                  </Button>
                ) : null}
              </div>

              {(docListData?.folders.length ?? 0) > 0 || docFolderFilter !== null ? (
                <div style={{ marginBottom: 8 }}>
                  <TreeSelect
                    allowClear
                    size="small"
                    style={{ width: '100%' }}
                    placeholder="按目录层级筛选（含子目录）"
                    value={docFolderFilter ?? undefined}
                    treeData={toFolderTreeSelectData(docListData?.folders ?? [])}
                    treeDefaultExpandAll
                    prefix={
                      <Folder
                        size={13}
                        strokeWidth={1.75}
                        style={{ color: 'var(--glh-text-tertiary)' }}
                      />
                    }
                    onChange={(val) => {
                      setDocFolderFilter((val as string | undefined) ?? null)
                      setDocPage(1)
                    }}
                  />
                </div>
              ) : null}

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
                        : debouncedDocQuery
                          ? '未按文档标题/文件名命中（左侧筛选不搜索正文切片）'
                          : '当前筛选条件下暂无匹配文档'
                    }
                    style={{ padding: '28px 12px' }}
                  >
                    {debouncedDocQuery ? (
                      <Button
                        size="small"
                        type="primary"
                        icon={<Search size={13} strokeWidth={1.75} />}
                        onClick={() => {
                          setLoreSearchSeedQuery(debouncedDocQuery)
                          setLoreSearchOpen(true)
                        }}
                      >
                        在「剧情检索」中搜索正文
                      </Button>
                    ) : null}
                  </Empty>
                ) : (
                  <>
                    {documents.map((doc) => {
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
                              {doc.folderPath ? (
                                <Text
                                  type="secondary"
                                  ellipsis
                                  style={{ fontSize: 11.5, maxWidth: 140 }}
                                >
                                  · {doc.folderPath}
                                </Text>
                              ) : null}
                              <Text type="secondary" style={{ fontSize: 12 }}>
                                · {doc.chunkCount} 切片
                              </Text>
                              {doc.manualEditedCount > 0 ? (
                                <Text type="warning" style={{ fontSize: 11.5 }}>
                                  · 精修 {doc.manualEditedCount}
                                </Text>
                              ) : null}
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
                    })}

                    {(docListData?.total ?? 0) > DOC_LIST_PAGE_SIZE || docPage > 1 ? (
                      <div
                        style={{
                          display: 'flex',
                          justifyContent: 'center',
                          padding: '10px 4px 4px',
                        }}
                      >
                        <Pagination
                          simple
                          size="small"
                          current={docPage}
                          pageSize={DOC_LIST_PAGE_SIZE}
                          total={docListData?.total ?? 0}
                          onChange={(nextPage) => setDocPage(nextPage)}
                        />
                      </div>
                    ) : null}
                  </>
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
                        ? '导入 Markdown、TXT、PDF、DOCX 或 JSON 剧情设定文档后，可在此查看原文、精修切片并测试混合检索'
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
                          {docDetail.manualEditedCount > 0 ? (
                            <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                              含 {docDetail.manualEditedCount} 条手工精修
                            </Tag>
                          ) : null}
                        </Space>
                        <div className="glh-knowledge-detail-sub">
                          <Text type="secondary" style={{ fontSize: 12.5 }}>
                            原文件：{docDetail.sourceFilename}
                          </Text>
                          {docDetail.folderPath ? (
                            <Text type="secondary" style={{ fontSize: 12.5 }}>
                              · 目录：{docDetail.folderPath}
                            </Text>
                          ) : null}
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
                          disabled={
                            docDetail.status === 'pending' || docDetail.status === 'indexing'
                          }
                          icon={<RotateCw size={13.5} strokeWidth={1.75} />}
                          onClick={() => {
                            setReparseModalSession((n) => n + 1)
                            setReparseModalOpen(true)
                          }}
                        >
                          重新解析
                        </Button>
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
                            ? '后台正在解析切片并建立中文分词与向量索引，完成后将自动刷新...'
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

                      {rightViewMode === 'chunks' ? (
                        <Button
                          size="small"
                          icon={<FilePlus2 size={14} strokeWidth={1.75} />}
                          disabled={
                            docDetail.status === 'pending' || docDetail.status === 'indexing'
                          }
                          onClick={() => openCreateChunkDrawer(null)}
                        >
                          新增切片
                        </Button>
                      ) : docDetail.sourceFormat === 'json' &&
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
                            placeholder="筛选当前文档切片..."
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
                                  ? '当前文档暂无切片，可点击「新增切片」手动补充'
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

      <DocumentReparseModal
        gameId={gameId}
        document={docDetail}
        open={reparseModalOpen}
        sessionKey={reparseModalSession}
        onClose={() => setReparseModalOpen(false)}
        onReparsed={handleReparsed}
      />

      {docDetail ? (
        <ChunkEditDrawer
          gameId={gameId}
          documentId={docDetail.id}
          documentTitle={docDetail.title}
          open={chunkDrawerOpen}
          sessionKey={chunkDrawerSession}
          editingChunk={editingChunk}
          insertAfterChunk={insertAfterChunk}
          availableHeadingPaths={
            chunksData?.availableHeadingPaths ?? docDetail.headingPaths ?? []
          }
          entities={entities}
          onClose={() => {
            setChunkDrawerOpen(false)
            setEditingChunk(null)
            setInsertAfterChunk(null)
          }}
          onSaved={handleChunkSaved}
          onRequestDelete={handleDeleteChunk}
        />
      ) : null}

      <LoreSearchDrawer
        gameId={gameId}
        gameName={game.name}
        open={loreSearchOpen}
        initialQuery={loreSearchSeedQuery}
        currentDocumentId={docDetail?.id ?? null}
        currentDocumentTitle={docDetail?.title ?? null}
        entities={entities}
        reindexing={isTriggeringReindex || hasActiveReindex}
        onTriggerReindex={() => void triggerGameReindex(gameId)}
        onLocateChunk={handleLocateSearchHit}
        onClose={() => {
          setLoreSearchOpen(false)
          setLoreSearchSeedQuery(undefined)
        }}
      />
    </div>
  )
}
