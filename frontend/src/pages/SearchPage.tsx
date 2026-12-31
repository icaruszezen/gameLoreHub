import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router'
import {
  Alert,
  App as AntdApp,
  Button,
  Empty,
  Input,
  Segmented,
  Select,
  Skeleton,
  Space,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import {
  ChevronDown,
  ChevronUp,
  Clock,
  DatabaseZap,
  RefreshCw,
  RotateCcw,
  Search,
  SlidersHorizontal,
  X,
} from 'lucide-react'
import { ASSET_ROLE_LIST, listAssets } from '../api/assets'
import { ApiError } from '../api/client'
import {
  deleteChunk,
  DOCUMENT_CATEGORY_LABELS,
  DOCUMENT_CATEGORY_LIST,
  type ChunkItem,
  type DocumentCategory,
} from '../api/documents'
import {
  ASSET_ROLE_LABELS,
  deleteEntity,
  ENTITY_TYPE_CONFIG,
  ENTITY_TYPE_LIST,
  listEntities,
  type AssetRole,
  type EntityListItem,
  type EntityType,
} from '../api/entities'
import {
  SEARCH_MODE_LABELS,
  searchGame,
  type LoreSearchHit,
  type SearchMode,
  type SearchResponse,
} from '../api/search'
import { AssetDetailDrawer } from '../components/AssetDetailDrawer'
import { ChunkEditDrawer } from '../components/ChunkEditDrawer'
import { EntityDeleteModal } from '../components/EntityDeleteModal'
import { EntityDrawer } from '../components/EntityDrawer'
import {
  AssetHitsColumn,
  AssetHitsLightbox,
  EntityHitsColumn,
  LoreHitsColumn,
} from '../components/SearchResultColumns'
import { useGames } from '../context/gamesContext'
import { useHeaderActions } from '../context/headerActionsContext'
import { useReindex } from '../context/reindexContext'

const { Title, Text } = Typography

type RerankOverride = 'global' | 'on' | 'off'

const HISTORY_STORAGE_PREFIX = 'glh.searchHistory.'
const MAX_HISTORY_ITEMS = 6

function readSearchHistory(gameId: string | undefined): string[] {
  if (!gameId) return []
  try {
    const raw = window.localStorage.getItem(`${HISTORY_STORAGE_PREFIX}${gameId}`)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed
      .filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
      .slice(0, MAX_HISTORY_ITEMS)
  } catch {
    return []
  }
}

function writeSearchHistory(gameId: string, items: string[]): void {
  try {
    window.localStorage.setItem(
      `${HISTORY_STORAGE_PREFIX}${gameId}`,
      JSON.stringify(items.slice(0, MAX_HISTORY_ITEMS)),
    )
  } catch {
    // Ignore storage quota/privacy errors.
  }
}

function loreHitToChunkItem(hit: LoreSearchHit): ChunkItem {
  return {
    id: hit.chunkId,
    documentId: hit.documentId,
    seqIndex: hit.seqIndex,
    headingPath: hit.headingPath,
    content: hit.content,
    charCount: hit.charCount,
    tokenEstimate: hit.tokenEstimate,
    linkedEntityIds: hit.linkedEntityIds,
    referencedAssetIds: hit.referencedAssetIds,
    isManualEdited: hit.isManualEdited,
    embeddingStatus: hit.embeddingStatus,
    updatedAt: hit.updatedAt,
  }
}

export function SearchPage() {
  const { gameId } = useParams<{ gameId: string }>()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const { message, modal } = AntdApp.useApp()
  const { games, loading: gamesLoading, refreshGames } = useGames()
  const {
    triggeringByGame,
    reindexCompletedNonce,
    triggerGameReindex,
  } = useReindex()

  const game = useMemo(
    () => (gameId ? games.find((item) => item.id === gameId) ?? null : null),
    [games, gameId],
  )

  const urlQueryParam = searchParams.get('q')?.trim() ?? ''

  // Search query & parameters (queryInput is intentionally preserved across game switches!).
  const [trackedGameId, setTrackedGameId] = useState<string | undefined>(gameId)
  const [queryInput, setQueryInput] = useState(() => urlQueryParam)
  const consumedUrlQueryRef = useRef<string | null>(null)
  const [mode, setMode] = useState<SearchMode>('all')
  const [topK, setTopK] = useState<number>(8)
  const [rerankMode, setRerankMode] = useState<RerankOverride>('global')
  const [category, setCategory] = useState<DocumentCategory | null>(null)
  const [entityType, setEntityType] = useState<EntityType | null>(null)
  const [entityId, setEntityId] = useState<string | null>(null)
  const [assetRole, setAssetRole] = useState<AssetRole | null>(null)
  const [selectedTags, setSelectedTags] = useState<string[]>([])
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [switchedWithQuery, setSwitchedWithQuery] = useState(false)

  // Per-game history & directory metadata.
  const [history, setHistory] = useState<string[]>(() => readSearchHistory(gameId))
  const [entities, setEntities] = useState<EntityListItem[]>([])
  const [factionSuggestions, setFactionSuggestions] = useState<string[]>([])
  const [availableTags, setAvailableTags] = useState<string[]>([])
  const [directoryReloadNonce, setDirectoryReloadNonce] = useState(0)

  // Search response state.
  const [loading, setLoading] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [response, setResponse] = useState<SearchResponse | null>(null)
  const [lastSearchedQuery, setLastSearchedQuery] = useState<string | null>(null)
  const abortRef = useRef<AbortController | null>(null)

  // Drill-down drawers & lightbox state.
  const [activeEntityId, setActiveEntityId] = useState<string | null>(null)
  const [entityNavHistory, setEntityNavHistory] = useState<string[]>([])
  const [deletingEntity, setDeletingEntity] = useState<EntityListItem | null>(null)

  const [activeAssetId, setActiveAssetId] = useState<string | null>(null)
  const [lightboxOpen, setLightboxOpen] = useState(false)
  const [lightboxIndex, setLightboxIndex] = useState(0)

  const [editingLoreHit, setEditingLoreHit] = useState<LoreSearchHit | null>(null)
  const [chunkDrawerSession, setChunkDrawerSession] = useState(0)

  // On game switch: preserve queryInput, immediately clear previous game's results & game-specific filters.
  if (trackedGameId !== gameId) {
    setTrackedGameId(gameId)
    setEntityId(null)
    setSelectedTags([])
    setLoading(false)
    setErrorMsg(null)
    setResponse(null)
    setLastSearchedQuery(null)
    setEntities([])
    setFactionSuggestions([])
    setAvailableTags([])
    setHistory(readSearchHistory(gameId))
    setActiveEntityId(null)
    setEntityNavHistory([])
    setDeletingEntity(null)
    setActiveAssetId(null)
    setLightboxOpen(false)
    setLightboxIndex(0)
    setEditingLoreHit(null)
    setSwitchedWithQuery(queryInput.trim().length > 0)
  }

  // Abort any in-flight search request when gameId changes or component unmounts.
  useEffect(() => {
    return () => {
      abortRef.current?.abort()
    }
  }, [gameId])

  // Load current game's entity directory & available asset tags for selectors & quick prompts.
  useEffect(() => {
    if (!gameId || !game) return
    const controller = new AbortController()
    let active = true

    Promise.all([
      listEntities(gameId, { pageSize: 500 }, controller.signal),
      listAssets(gameId, { page: 1, pageSize: 1 }, controller.signal),
    ])
      .then(([entityRes, assetRes]) => {
        if (!active) return
        setEntities(entityRes.items)
        setFactionSuggestions(entityRes.factionSuggestions)
        setAvailableTags(assetRes.availableTags)
      })
      .catch(() => {
        // Non-blocking: search input and results work even if filter metadata fails.
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [gameId, game, directoryReloadNonce, reindexCompletedNonce])

  const entityNameMap = useMemo(() => {
    const map = new Map<string, string>()
    for (const item of entities) {
      map.set(item.id, item.name)
    }
    return map
  }, [entities])

  const quickSuggestions = useMemo(() => {
    const prompts: string[] = []
    const seen = new Set<string>()
    const pushUnique = (text: string) => {
      const cleaned = text.trim()
      if (!cleaned || seen.has(cleaned.toLowerCase())) return
      seen.add(cleaned.toLowerCase())
      prompts.push(cleaned)
    }

    const characters = entities.filter((e) => e.type === 'character')
    const scenes = entities.filter((e) => e.type === 'scene')
    const props = entities.filter((e) => e.type === 'prop')
    const factions = entities.filter((e) => e.type === 'faction')

    if (characters[0] && factions[0]) {
      pushUnique(`${characters[0].name} ${factions[0].name}`)
    }
    if (characters[0]) {
      pushUnique(characters[0].name)
    }
    if (scenes[0]) {
      pushUnique(scenes[0].name)
    }
    if (props[0]) {
      pushUnique(props[0].name)
    }
    for (const item of entities) {
      if (prompts.length >= 4) break
      pushUnique(item.name)
    }
    return prompts.slice(0, 4)
  }, [entities])

  const activeFilterCount = useMemo(() => {
    let count = 0
    if (mode !== 'all') count += 1
    if (topK !== 8) count += 1
    if (rerankMode !== 'global') count += 1
    if (category !== null) count += 1
    if (entityType !== null) count += 1
    if (entityId !== null) count += 1
    if (assetRole !== null) count += 1
    if (selectedTags.length > 0) count += 1
    return count
  }, [assetRole, category, entityId, entityType, mode, rerankMode, selectedTags.length, topK])

  const pushHistoryItem = useCallback(
    (term: string) => {
      if (!gameId) return
      setHistory((prev) => {
        const next = [term, ...prev.filter((item) => item !== term)].slice(
          0,
          MAX_HISTORY_ITEMS,
        )
        writeSearchHistory(gameId, next)
        return next
      })
    },
    [gameId],
  )

  const runSearch = useCallback(
    async (options?: {
      queryOverride?: string
      modeOverride?: SearchMode
      silentHistory?: boolean
    }) => {
      if (!gameId || !game) return
      const cleaned = (options?.queryOverride ?? queryInput).trim()
      if (!cleaned) return

      const effectiveMode = options?.modeOverride ?? mode
      abortRef.current?.abort()
      const controller = new AbortController()
      abortRef.current = controller

      setSwitchedWithQuery(false)
      setLoading(true)
      setErrorMsg(null)
      setLastSearchedQuery(cleaned)
      if (!options?.silentHistory) {
        pushHistoryItem(cleaned)
      }

      try {
        const res = await searchGame(
          gameId,
          {
            query: cleaned,
            mode: effectiveMode,
            topK,
            category,
            entityType,
            entityId,
            assetRole,
            tags: selectedTags,
            useRerank: rerankMode === 'global' ? null : rerankMode === 'on',
          },
          controller.signal,
        )
        setResponse(res)
      } catch (err: unknown) {
        if (controller.signal.aborted) return
        setErrorMsg(
          err instanceof ApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : '综合检索执行失败，请稍后重试',
        )
        setResponse(null)
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false)
        }
      }
    },
    [
      assetRole,
      category,
      entityId,
      entityType,
      game,
      gameId,
      mode,
      pushHistoryItem,
      queryInput,
      rerankMode,
      selectedTags,
      topK,
    ],
  )

  // Auto-run search when navigated with `?q=...` (e.g. from Character Detail Page).
  useEffect(() => {
    if (!gameId || !game || !urlQueryParam) return
    const key = `${gameId}:${urlQueryParam}`
    if (consumedUrlQueryRef.current === key) return
    consumedUrlQueryRef.current = key
    setQueryInput(urlQueryParam)
    void runSearch({ queryOverride: urlQueryParam })
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.delete('q')
        return next
      },
      { replace: true },
    )
  }, [game, gameId, runSearch, setSearchParams, urlQueryParam])

  // Auto-refresh active search results when a full-DB reindex completes (async only, no sync setState).
  const prevReindexNonceRef = useRef(reindexCompletedNonce)
  useEffect(() => {
    if (reindexCompletedNonce === prevReindexNonceRef.current) return
    prevReindexNonceRef.current = reindexCompletedNonce
    if (!gameId || !game || !lastSearchedQuery) return

    const controller = new AbortController()
    searchGame(
      gameId,
      {
        query: lastSearchedQuery,
        mode,
        topK,
        category,
        entityType,
        entityId,
        assetRole,
        tags: selectedTags,
        useRerank: rerankMode === 'global' ? null : rerankMode === 'on',
      },
      controller.signal,
    )
      .then((res) => {
        if (!controller.signal.aborted) {
          setResponse(res)
          setErrorMsg(null)
        }
      })
      .catch(() => {
        // Non-fatal background refresh error after reindex; user can manually click 检索.
      })

    return () => {
      controller.abort()
    }
  }, [
    assetRole,
    category,
    entityId,
    entityType,
    game,
    gameId,
    lastSearchedQuery,
    mode,
    reindexCompletedNonce,
    rerankMode,
    selectedTags,
    topK,
  ])

  const handleResetFilters = () => {
    setMode('all')
    setTopK(8)
    setRerankMode('global')
    setCategory(null)
    setEntityType(null)
    setEntityId(null)
    setAssetRole(null)
    setSelectedTags([])
  }

  const handleModeChange = (nextMode: SearchMode) => {
    setMode(nextMode)
    if (lastSearchedQuery) {
      void runSearch({
        queryOverride: lastSearchedQuery,
        modeOverride: nextMode,
        silentHistory: true,
      })
    }
  }

  const handleQuickPromptClick = (promptText: string) => {
    setQueryInput(promptText)
    void runSearch({ queryOverride: promptText })
  }

  const handleClearHistory = () => {
    if (!gameId) return
    setHistory([])
    writeSearchHistory(gameId, [])
  }

  const handleRefreshAll = useCallback(() => {
    setDirectoryReloadNonce((n) => n + 1)
    if (lastSearchedQuery) {
      void runSearch({ queryOverride: lastSearchedQuery, silentHistory: true })
    }
  }, [lastSearchedQuery, runSearch])

  const headerActionsNode = useMemo(() => {
    if (!game) return null
    return (
      <Space size={8}>
        <Tooltip title="刷新目录与当前检索结果">
          <Button
            icon={<RefreshCw size={15} strokeWidth={1.75} />}
            onClick={handleRefreshAll}
          >
            刷新
          </Button>
        </Tooltip>
      </Space>
    )
  }, [game, handleRefreshAll])

  useHeaderActions(headerActionsNode)

  // Drill-down handlers.
  const handleOpenEntity = useCallback((targetEntityId: string) => {
    setEntityNavHistory([])
    setActiveEntityId(targetEntityId)
  }, [])

  const handleNavigateEntity = useCallback(
    (nextEntityId: string) => {
      if (!activeEntityId || activeEntityId === nextEntityId) return
      setEntityNavHistory((prev) => [...prev, activeEntityId])
      setActiveEntityId(nextEntityId)
    },
    [activeEntityId],
  )

  const handleNavigateBackEntity = useCallback(() => {
    setEntityNavHistory((prev) => {
      if (prev.length === 0) return prev
      const nextStack = prev.slice(0, -1)
      const previousId = prev[prev.length - 1]
      setActiveEntityId(previousId)
      return nextStack
    })
  }, [])

  const handleAfterMutation = useCallback(async () => {
    setDirectoryReloadNonce((n) => n + 1)
    await refreshGames()
    if (lastSearchedQuery) {
      await runSearch({ queryOverride: lastSearchedQuery, silentHistory: true })
    }
  }, [lastSearchedQuery, refreshGames, runSearch])

  const handleConfirmDeleteEntity = useCallback(
    async (targetId: string) => {
      if (!gameId) return
      await deleteEntity(gameId, targetId)
      message.success('已删除实体卡片')
      if (activeEntityId === targetId) {
        setActiveEntityId(null)
        setEntityNavHistory([])
      }
      if (entityId === targetId) {
        setEntityId(null)
      }
      await handleAfterMutation()
    },
    [activeEntityId, entityId, gameId, handleAfterMutation, message],
  )

  const handleLocateChunk = useCallback(
    (hit: LoreSearchHit) => {
      if (!gameId) return
      const params = new URLSearchParams({
        docId: hit.documentId,
        chunkId: hit.chunkId,
        seqIndex: String(hit.seqIndex),
      })
      navigate(`/games/${encodeURIComponent(gameId)}/knowledge?${params.toString()}`)
    },
    [gameId, navigate],
  )

  const handleEditChunk = useCallback((hit: LoreSearchHit) => {
    setEditingLoreHit(hit)
    setChunkDrawerSession((n) => n + 1)
  }, [])

  const handleDeleteChunk = useCallback(
    (chunk: ChunkItem) => {
      if (!gameId) return
      modal.confirm({
        title: `删除切片 #${chunk.seqIndex + 1}？`,
        content: '删除后将同步移除该切片的 FTS5 分词与语义向量索引，此操作不可撤销。',
        okText: '确认删除',
        okButtonProps: { danger: true },
        cancelText: '取消',
        onOk: async () => {
          try {
            await deleteChunk(gameId, chunk.id)
            message.success(`已删除切片 #${chunk.seqIndex + 1}`)
            setEditingLoreHit(null)
            await handleAfterMutation()
          } catch (err: unknown) {
            message.error(err instanceof ApiError ? err.message : '删除切片失败')
          }
        },
      })
    },
    [gameId, handleAfterMutation, message, modal],
  )

  const handleTriggerReindex = useCallback(() => {
    if (!gameId) return
    void triggerGameReindex(gameId)
  }, [gameId, triggerGameReindex])

  // Render guards for missing / loading game context.
  if (gamesLoading && !game) {
    return (
      <div className="glh-page-container">
        <Skeleton active paragraph={{ rows: 6 }} />
      </div>
    )
  }

  if (!gameId || !game) {
    return (
      <div className="glh-page-container">
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="未找到对应的游戏项目，请从游戏大厅重新进入。"
          style={{ padding: '64px 0' }}
        >
          <Button type="primary" onClick={() => navigate('/')}>
            返回游戏大厅
          </Button>
        </Empty>
      </div>
    )
  }

  const reindexing = Boolean(triggeringByGame[gameId])
  const entitySelectOptions = entities.map((item) => ({
    value: item.id,
    label: `${item.name}（${ENTITY_TYPE_CONFIG[item.type].label}）`,
    searchText: `${item.name} ${item.aliases.join(' ')} ${item.faction}`.toLowerCase(),
  }))
  const tagSelectOptions = availableTags.map((t) => ({ value: t, label: t }))

  const activeResultMode: SearchMode = response?.mode ?? mode
  const isSingleChannel = activeResultMode !== 'all'
  const showResultsArea = loading || response !== null || errorMsg !== null
  const totalHits =
    (response?.lore.length ?? 0) +
    (response?.entities.length ?? 0) +
    (response?.assets.length ?? 0)

  const selectedEntityName = entityId ? (entityNameMap.get(entityId) ?? entityId.slice(0, 8)) : null

  return (
    <div className="glh-page-container">
      {/* Compact Editorial Page Header */}
      <div className="glh-sp-page-header">
        <div>
          <Title level={4} style={{ margin: 0, fontWeight: 600 }}>
            综合检索测试台
          </Title>
          <Text type="secondary" style={{ fontSize: 13 }}>
            当前隔离库：{game.name} · 实体 {game.stats.entityCount} · 切片{' '}
            {game.stats.chunkCount} · 视觉素材 {game.stats.assetCount}
          </Text>
        </div>

        <Segmented<SearchMode>
          value={mode}
          onChange={handleModeChange}
          options={[
            { value: 'all', label: '综合三栏' },
            { value: 'lore', label: '仅剧情' },
            { value: 'entities', label: '仅实体' },
            { value: 'assets', label: '仅素材' },
          ]}
        />
      </div>

      {/* Top Search Bar + Collapsible Advanced Parameters */}
      <section className="glh-sp-search-card" aria-label="检索输入与参数设置">
        <div className="glh-sp-search-row">
          <Space.Compact style={{ flex: 1, minWidth: 0 }}>
            <Input
              size="large"
              allowClear
              value={queryInput}
              placeholder="输入二创构思问句或专有名词，例如：角色为何与议会决裂、黑发高马尾风衣立绘..."
              prefix={
                <Search
                  size={16}
                  strokeWidth={1.75}
                  style={{ color: 'var(--glh-text-tertiary)' }}
                />
              }
              onChange={(e) => {
                setQueryInput(e.target.value)
                if (switchedWithQuery && !e.target.value.trim()) {
                  setSwitchedWithQuery(false)
                }
              }}
              onPressEnter={() => void runSearch()}
            />
            <Button
              size="large"
              type="primary"
              loading={loading}
              disabled={!queryInput.trim()}
              onClick={() => void runSearch()}
            >
              检索
            </Button>
          </Space.Compact>

          <Button
            size="large"
            icon={<SlidersHorizontal size={15} strokeWidth={1.75} />}
            onClick={() => setAdvancedOpen((prev) => !prev)}
          >
            <Space size={5} align="center">
              <span>高级参数</span>
              {activeFilterCount > 0 ? (
                <span className="glh-sp-filter-count glh-mono">{activeFilterCount}</span>
              ) : null}
              {advancedOpen ? (
                <ChevronUp size={14} strokeWidth={1.75} />
              ) : (
                <ChevronDown size={14} strokeWidth={1.75} />
              )}
            </Space>
          </Button>
        </div>

        {/* Active filter summary tags when advanced panel is collapsed */}
        {!advancedOpen && activeFilterCount > 0 ? (
          <div className="glh-sp-active-filters">
            {mode !== 'all' ? (
              <Tag closable variant="outlined" onClose={() => handleModeChange('all')}>
                范围：{SEARCH_MODE_LABELS[mode]}
              </Tag>
            ) : null}
            {topK !== 8 ? (
              <Tag closable variant="outlined" onClose={() => setTopK(8)}>
                TopK：{topK}
              </Tag>
            ) : null}
            {rerankMode !== 'global' ? (
              <Tag closable variant="outlined" onClose={() => setRerankMode('global')}>
                Rerank：{rerankMode === 'on' ? '强制开启' : '本次关闭'}
              </Tag>
            ) : null}
            {selectedEntityName ? (
              <Tag closable variant="outlined" onClose={() => setEntityId(null)}>
                聚焦实体：{selectedEntityName}
              </Tag>
            ) : null}
            {category ? (
              <Tag closable variant="outlined" onClose={() => setCategory(null)}>
                文档分类：{DOCUMENT_CATEGORY_LABELS[category]}
              </Tag>
            ) : null}
            {entityType ? (
              <Tag closable variant="outlined" onClose={() => setEntityType(null)}>
                实体类型：{ENTITY_TYPE_CONFIG[entityType].label}
              </Tag>
            ) : null}
            {assetRole ? (
              <Tag closable variant="outlined" onClose={() => setAssetRole(null)}>
                素材用途：{ASSET_ROLE_LABELS[assetRole]}
              </Tag>
            ) : null}
            {selectedTags.length > 0 ? (
              <Tag closable variant="outlined" onClose={() => setSelectedTags([])}>
                标签：{selectedTags.join(' / ')}
              </Tag>
            ) : null}
            <Button
              size="small"
              type="link"
              style={{ paddingInline: 4, fontSize: 12 }}
              onClick={handleResetFilters}
            >
              重置参数
            </Button>
          </div>
        ) : null}

        {/* Collapsible Advanced Parameters Drawer/Panel */}
        {advancedOpen ? (
          <div className="glh-sp-advanced-panel">
            <div className="glh-sp-advanced-grid">
              <div className="glh-sp-param-item">
                <Text type="secondary" className="glh-sp-param-label">
                  每栏返回数量（TopK）
                </Text>
                <Select
                  value={topK}
                  style={{ width: '100%' }}
                  options={[
                    { value: 5, label: 'Top 5' },
                    { value: 8, label: 'Top 8（默认）' },
                    { value: 12, label: 'Top 12' },
                    { value: 20, label: 'Top 20' },
                  ]}
                  onChange={setTopK}
                />
              </div>

              <div className="glh-sp-param-item">
                <Text type="secondary" className="glh-sp-param-label">
                  Rerank 精排开关（剧情 / 多模态视觉）
                </Text>
                <Select<RerankOverride>
                  value={rerankMode}
                  style={{ width: '100%' }}
                  options={[
                    { value: 'global', label: '跟随全局模型设置' },
                    { value: 'on', label: '本次强制开启 Rerank' },
                    { value: 'off', label: '本次关闭 Rerank' },
                  ]}
                  onChange={setRerankMode}
                />
              </div>

              <div className="glh-sp-param-item">
                <Text type="secondary" className="glh-sp-param-label">
                  聚焦实体（全栏联动过滤）
                </Text>
                <Select
                  allowClear
                  showSearch={{
                    filterOption: (input, option) =>
                      String(option?.searchText ?? '').includes(input.trim().toLowerCase()),
                  }}
                  style={{ width: '100%' }}
                  placeholder="不限实体"
                  value={entityId ?? undefined}
                  options={entitySelectOptions}
                  onChange={(val) => setEntityId(val ?? null)}
                  notFoundContent="当前游戏暂无实体"
                />
              </div>

              <div className="glh-sp-param-item">
                <Text type="secondary" className="glh-sp-param-label">
                  文档分类（剧情栏）
                </Text>
                <Select
                  allowClear
                  style={{ width: '100%' }}
                  placeholder="全部分类"
                  value={category ?? undefined}
                  options={DOCUMENT_CATEGORY_LIST.map((cat) => ({
                    value: cat,
                    label: DOCUMENT_CATEGORY_LABELS[cat],
                  }))}
                  onChange={(val) => setCategory(val ?? null)}
                />
              </div>

              <div className="glh-sp-param-item">
                <Text type="secondary" className="glh-sp-param-label">
                  实体类型（实体栏）
                </Text>
                <Select
                  allowClear
                  style={{ width: '100%' }}
                  placeholder="全部实体类型"
                  value={entityType ?? undefined}
                  options={ENTITY_TYPE_LIST.map((t) => ({
                    value: t,
                    label: ENTITY_TYPE_CONFIG[t].label,
                  }))}
                  onChange={(val) => setEntityType(val ?? null)}
                />
              </div>

              <div className="glh-sp-param-item">
                <Text type="secondary" className="glh-sp-param-label">
                  素材用途（视觉素材栏）
                </Text>
                <Select
                  allowClear
                  style={{ width: '100%' }}
                  placeholder="全部用途"
                  value={assetRole ?? undefined}
                  options={ASSET_ROLE_LIST.map((role) => ({
                    value: role,
                    label: ASSET_ROLE_LABELS[role],
                  }))}
                  onChange={(val) => setAssetRole(val ?? null)}
                />
              </div>

              <div className="glh-sp-param-item glh-sp-param-item--span2">
                <Text type="secondary" className="glh-sp-param-label">
                  素材标签（视觉素材栏）
                </Text>
                <Select
                  mode="multiple"
                  allowClear
                  maxTagCount="responsive"
                  style={{ width: '100%' }}
                  placeholder={
                    tagSelectOptions.length > 0 ? '按视觉标签筛选...' : '当前游戏暂无标签'
                  }
                  value={selectedTags}
                  options={tagSelectOptions}
                  onChange={setSelectedTags}
                />
              </div>
            </div>

            <div className="glh-sp-advanced-footer">
              <Text type="secondary" style={{ fontSize: 12 }}>
                选定「聚焦实体」后，剧情栏按提及或绑定过滤，实体栏聚焦该实体及一跳关系，素材栏限定该实体绑定参考图。
              </Text>
              <Space size={8}>
                <Button
                  size="small"
                  icon={<RotateCcw size={13} strokeWidth={1.75} />}
                  disabled={activeFilterCount === 0}
                  onClick={handleResetFilters}
                >
                  重置参数
                </Button>
                <Button
                  size="small"
                  type="primary"
                  disabled={!queryInput.trim()}
                  loading={loading}
                  onClick={() => void runSearch()}
                >
                  应用并检索
                </Button>
              </Space>
            </div>
          </div>
        ) : null}
      </section>

      {/* Cross-game switch reminder (query preserved, previous results cleared) */}
      {switchedWithQuery && !showResultsArea ? (
        <Alert
          type="info"
          showIcon
          style={{ marginTop: 14 }}
          title={`已切换至「${game.name}」，已清空上一游戏结果并保留当前问句`}
          description={`点击右侧按钮或按回车即可在「${game.name}」的独立库中验证同一问句的召回结果（零跨游戏串台）。`}
          action={
            <Button
              size="small"
              type="primary"
              onClick={() => void runSearch()}
            >
              在「{game.name}」检索
            </Button>
          }
        />
      ) : null}

      {/* Request-level Error Alert */}
      {errorMsg ? (
        <Alert
          type="error"
          showIcon
          style={{ marginTop: 14 }}
          title="检索请求失败"
          description={errorMsg}
          action={
            <Button size="small" onClick={() => void runSearch({ silentHistory: true })}>
              重试
            </Button>
          }
        />
      ) : null}

      {/* Initial Empty Workspace (before running a search on this game) */}
      {!showResultsArea ? (
        <section className="glh-sp-empty-card" aria-label="检索测试台引导">
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Space orientation="vertical" size={4}>
                <Text strong style={{ fontSize: 14.5 }}>
                  在「{game.name}」中一站式验证剧情、实体与视觉素材召回
                </Text>
                <Text type="secondary" style={{ fontSize: 13 }}>
                  输入剧情问题、角色别名、服饰视觉特征或画面场景描述，三栏同步展示对应隔离库中的命中依据。
                </Text>
              </Space>
            }
            style={{ margin: '10px 0 18px' }}
          />

          {quickSuggestions.length > 0 ? (
            <div className="glh-sp-hint-group">
              <Text type="secondary" className="glh-sp-hint-label">
                当前游戏快捷试搜
              </Text>
              <div className="glh-sp-hint-chips">
                {quickSuggestions.map((prompt) => (
                  <Button
                    key={prompt}
                    size="small"
                    icon={<Search size={12.5} strokeWidth={1.75} />}
                    onClick={() => handleQuickPromptClick(prompt)}
                  >
                    {prompt}
                  </Button>
                ))}
              </div>
            </div>
          ) : null}

          {history.length > 0 ? (
            <div className="glh-sp-hint-group" style={{ marginTop: 14 }}>
              <div className="glh-sp-hint-head">
                <Space size={5} align="center">
                  <Clock size={12.5} strokeWidth={1.75} style={{ color: 'var(--glh-text-tertiary)' }} />
                  <Text type="secondary" className="glh-sp-hint-label" style={{ marginBottom: 0 }}>
                    当前游戏最近检索
                  </Text>
                </Space>
                <Button
                  type="text"
                  size="small"
                  icon={<X size={12.5} strokeWidth={1.75} />}
                  onClick={handleClearHistory}
                >
                  清空
                </Button>
              </div>
              <div className="glh-sp-hint-chips">
                {history.map((item) => (
                  <Button
                    key={item}
                    size="small"
                    type="dashed"
                    onClick={() => handleQuickPromptClick(item)}
                  >
                    {item}
                  </Button>
                ))}
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      {/* Unified Diagnostics Strip */}
      {response ? (
        <div className="glh-sp-diag-bar" role="status" aria-live="polite">
          <Space size={8} align="center" wrap>
            <Text style={{ fontSize: 13 }}>
              问句「<Text strong>{response.query}</Text>」共命中{' '}
              <Text strong className="glh-mono">
                {totalHits}
              </Text>{' '}
              条结果
            </Text>
            {response.meta.usedFts ? (
              <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                中文 FTS5
              </Tag>
            ) : null}
            {response.meta.usedVector ? (
              <Tag color="success" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                剧情向量（{response.meta.embeddingDim ?? '?'} 维）
              </Tag>
            ) : null}
            {response.meta.usedRerank ? (
              <Tag color="processing" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                {response.mode === 'assets' ? '图文精排 Rerank' : '剧情精排 Rerank'}
              </Tag>
            ) : null}
            {response.meta.usedAssetRerank && response.mode !== 'assets' ? (
              <Tag color="processing" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                视觉多模态精排
              </Tag>
            ) : null}
            {response.meta.usedAssetVector ? (
              <Tag color="success" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                视觉向量搜图
              </Tag>
            ) : null}
            {response.meta.degradedToFts ? (
              <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                剧情已降级 FTS5
              </Tag>
            ) : null}
            {response.meta.assetsDegradedToLexical ? (
              <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                素材已降级文本
              </Tag>
            ) : null}
          </Space>

          <Space size={10} align="center" wrap>
            <Text type="secondary" style={{ fontSize: 12 }}>
              切片向量 {response.meta.indexedChunkCount}/{response.meta.totalChunkCount} · 素材向量{' '}
              {response.meta.indexedAssetCount}/{response.meta.totalAssetCount}
            </Text>
            {response.meta.embeddingMismatch ? (
              <Button
                size="small"
                type="primary"
                loading={reindexing}
                icon={<DatabaseZap size={12.5} strokeWidth={1.75} />}
                onClick={handleTriggerReindex}
              >
                重建向量索引
              </Button>
            ) : null}
          </Space>
        </div>
      ) : null}

      {/* Three-Column / Single-Channel Results Workspace */}
      {showResultsArea && !errorMsg ? (
        <div
          className={
            isSingleChannel
              ? 'glh-sp-results-single'
              : 'glh-sp-results-grid'
          }
        >
          {activeResultMode === 'all' || activeResultMode === 'lore' ? (
            <LoreHitsColumn
              gameId={gameId}
              hits={response?.lore ?? []}
              meta={response?.meta ?? null}
              loading={loading}
              expandedLayout={activeResultMode === 'lore'}
              entityNameMap={entityNameMap}
              reindexing={reindexing}
              onTriggerReindex={handleTriggerReindex}
              onEditChunk={handleEditChunk}
              onLocateChunk={handleLocateChunk}
              onOpenEntity={handleOpenEntity}
              onOpenAsset={(aid) => setActiveAssetId(aid)}
            />
          ) : null}

          {activeResultMode === 'all' || activeResultMode === 'entities' ? (
            <EntityHitsColumn
              hits={response?.entities ?? []}
              meta={response?.meta ?? null}
              loading={loading}
              expandedLayout={activeResultMode === 'entities'}
              onOpenEntity={handleOpenEntity}
              onOpenAsset={(aid) => setActiveAssetId(aid)}
            />
          ) : null}

          {activeResultMode === 'all' || activeResultMode === 'assets' ? (
            <AssetHitsColumn
              hits={response?.assets ?? []}
              meta={response?.meta ?? null}
              loading={loading}
              expandedLayout={activeResultMode === 'assets'}
              reindexing={reindexing}
              onTriggerReindex={handleTriggerReindex}
              onOpenAsset={(aid) => setActiveAssetId(aid)}
              onOpenEntity={handleOpenEntity}
              onOpenLightbox={(idx) => {
                setLightboxIndex(idx)
                setLightboxOpen(true)
              }}
            />
          ) : null}
        </div>
      ) : null}

      {/* High-res Lightbox Group for Matched Reference Assets */}
      <AssetHitsLightbox
        hits={response?.assets ?? []}
        open={lightboxOpen}
        currentIndex={lightboxIndex}
        onChangeIndex={setLightboxIndex}
        onClose={() => setLightboxOpen(false)}
      />

      {/* In-place Entity Wide Drawer */}
      <EntityDrawer
        gameId={gameId}
        open={activeEntityId !== null}
        mode="edit"
        entityId={activeEntityId}
        initialCreateType="character"
        prefetchedDetail={null}
        allEntities={entities}
        factionSuggestions={factionSuggestions}
        navHistory={entityNavHistory}
        onClose={() => {
          setActiveEntityId(null)
          setEntityNavHistory([])
        }}
        onCreated={async () => {
          await handleAfterMutation()
        }}
        onUpdated={async () => {
          await handleAfterMutation()
        }}
        onRelationsMutated={async () => {
          await handleAfterMutation()
        }}
        onNavigateEntity={handleNavigateEntity}
        onNavigateBack={handleNavigateBackEntity}
        onRequestDelete={(entity) => setDeletingEntity(entity)}
      />

      <EntityDeleteModal
        entity={deletingEntity}
        onCancel={() => setDeletingEntity(null)}
        onConfirmDelete={handleConfirmDeleteEntity}
      />

      {/* In-place Visual Asset Detail Drawer */}
      <AssetDetailDrawer
        gameId={gameId}
        open={activeAssetId !== null}
        assetId={activeAssetId}
        entities={entities}
        availableTags={availableTags}
        onClose={() => setActiveAssetId(null)}
        onMutated={handleAfterMutation}
        onDeleted={async () => {
          setActiveAssetId(null)
          await handleAfterMutation()
        }}
      />

      {/* In-place Lore Chunk Edit Drawer */}
      {editingLoreHit ? (
        <ChunkEditDrawer
          gameId={gameId}
          documentId={editingLoreHit.documentId}
          documentTitle={editingLoreHit.documentTitle}
          open={true}
          sessionKey={chunkDrawerSession}
          editingChunk={loreHitToChunkItem(editingLoreHit)}
          insertAfterChunk={null}
          availableHeadingPaths={editingLoreHit.headingPath ? [editingLoreHit.headingPath] : []}
          entities={entities}
          onClose={() => setEditingLoreHit(null)}
          onSaved={async () => {
            await handleAfterMutation()
          }}
          onRequestDelete={handleDeleteChunk}
        />
      ) : null}
    </div>
  )
}
