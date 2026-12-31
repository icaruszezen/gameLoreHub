import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router'
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Col,
  Empty,
  Input,
  Pagination,
  Row,
  Segmented,
  Select,
  Skeleton,
  Space,
  Table,
  Tag,
  Tooltip,
  TreeSelect,
  Typography,
} from 'antd'
import type { TableColumnsType } from 'antd'
import {
  Folder,
  GitBranch,
  Image as ImageIcon,
  LayoutGrid,
  List as ListIcon,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Trash2,
} from 'lucide-react'
import { ApiError } from '../api/client'
import type { FolderTreeNode } from '../api/documents'
import {
  deleteEntity,
  ENTITY_TYPE_CONFIG,
  ENTITY_TYPE_LIST,
  isEntityType,
  listEntities,
  type EntityDetail,
  type EntityListItem,
  type EntityType,
} from '../api/entities'
import { EntityAvatarThumb, EntityCover, EntityTypeIcon } from '../components/EntityCover'
import { EntityDeleteModal } from '../components/EntityDeleteModal'
import { EntityDrawer } from '../components/EntityDrawer'
import { useGames } from '../context/gamesContext'
import { useHeaderActions } from '../context/headerActionsContext'
import { buildCharacterDetailPath } from '../navigation/gameModules'

const { Title, Text } = Typography

type EntityFilterType = 'all' | EntityType
type ViewMode = 'gallery' | 'table'

const VIEW_MODE_STORAGE_KEY = 'glh.entitiesViewMode'

const EMPTY_TYPE_COUNTS: Record<EntityType, number> = {
  character: 0,
  scene: 0,
  prop: 0,
  faction: 0,
  concept: 0,
}

function readStoredViewMode(): ViewMode {
  try {
    return window.localStorage.getItem(VIEW_MODE_STORAGE_KEY) === 'table'
      ? 'table'
      : 'gallery'
  } catch {
    return 'gallery'
  }
}

function formatShortDate(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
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

export function EntitiesPage() {
  const { gameId } = useParams<{ gameId: string }>()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const { message } = AntdApp.useApp()
  const { games, loading: gamesLoading, refreshGames } = useGames()

  const game = useMemo(
    () => (gameId ? games.find((item) => item.id === gameId) ?? null : null),
    [games, gameId],
  )

  // URL-synced type filter & active edit entityId.
  const rawTypeParam = searchParams.get('type')
  const activeType: EntityFilterType = isEntityType(rawTypeParam) ? rawTypeParam : 'all'
  const urlEntityId = searchParams.get('entityId')

  // Local filter & view states (keyed to current gameId via state reset on game change).
  const [trackedGameId, setTrackedGameId] = useState<string | undefined>(gameId)
  const [viewMode, setViewMode] = useState<ViewMode>(() => readStoredViewMode())
  const [searchInput, setSearchInput] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [selectedFaction, setSelectedFaction] = useState<string | null>(null)
  const [selectedFolder, setSelectedFolder] = useState<string | null>(null)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(24)
  const [createDrawerOpen, setCreateDrawerOpen] = useState(false)
  const [prefetchedDetail, setPrefetchedDetail] = useState<EntityDetail | null>(null)
  const [navHistory, setNavHistory] = useState<string[]>([])
  const [deletingEntity, setDeletingEntity] = useState<EntityListItem | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)

  // Reset per-game local filters cleanly during render when switching games.
  if (trackedGameId !== gameId) {
    setTrackedGameId(gameId)
    setSearchInput('')
    setDebouncedQuery('')
    setSelectedFaction(null)
    setSelectedFolder(null)
    setPage(1)
    setCreateDrawerOpen(false)
    setPrefetchedDetail(null)
    setNavHistory([])
    setDeletingEntity(null)
  }

  // Debounce search input.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(searchInput.trim())
      setPage(1)
    }, 200)
    return () => window.clearTimeout(timer)
  }, [searchInput])

  // Remote data state.
  const [items, setItems] = useState<EntityListItem[]>([])
  const [total, setTotal] = useState(0)
  const [allEntities, setAllEntities] = useState<EntityListItem[]>([])
  const [folders, setFolders] = useState<FolderTreeNode[]>([])
  const [typeCounts, setTypeCounts] =
    useState<Record<EntityType, number>>(EMPTY_TYPE_COUNTS)
  const [factions, setFactions] = useState<string[]>([])
  const [factionSuggestions, setFactionSuggestions] = useState<string[]>([])
  const [loading, setLoading] = useState<boolean>(true)
  const [error, setError] = useState<ApiError | null>(null)

  const hasActiveFilter =
    activeType !== 'all' ||
    debouncedQuery.length > 0 ||
    selectedFaction !== null ||
    selectedFolder !== null

  useEffect(() => {
    if (!gameId || !game) {
      return
    }
    const controller = new AbortController()
    let active = true

    const filteredPromise = listEntities(
      gameId,
      {
        type: activeType === 'all' ? null : activeType,
        q: debouncedQuery || null,
        faction: selectedFaction,
        folderPath: selectedFolder,
        recursive: true,
        page,
        pageSize,
      },
      controller.signal,
    )

    const directoryPromise = listEntities(
      gameId,
      { pageSize: 500 },
      controller.signal,
    )

    Promise.all([filteredPromise, directoryPromise])
      .then(([filteredRes, fullRes]) => {
        if (!active) return
        if (filteredRes.items.length === 0 && filteredRes.total > 0 && page > 1) {
          setPage(Math.max(1, Math.ceil(filteredRes.total / pageSize)))
          return
        }
        setItems(filteredRes.items)
        setTotal(filteredRes.total)
        setAllEntities(fullRes.items)
        setFolders(filteredRes.folders)
        setTypeCounts(filteredRes.typeCounts)
        setFactions(filteredRes.factions)
        setFactionSuggestions(filteredRes.factionSuggestions)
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
                message: err instanceof Error ? err.message : '加载实体列表失败',
              })
        setError(apiErr)
        setLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [
    activeType,
    debouncedQuery,
    game,
    gameId,
    page,
    pageSize,
    reloadNonce,
    selectedFaction,
    selectedFolder,
  ])

  const triggerReload = useCallback(() => {
    setLoading(true)
    setReloadNonce((prev) => prev + 1)
  }, [])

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

  const handleTypeFilterChange = (nextType: EntityFilterType) => {
    setLoading(true)
    setPage(1)
    updateUrlParams(
      (next) => {
        if (nextType === 'all') {
          next.delete('type')
        } else {
          next.set('type', nextType)
        }
      },
      true,
    )
  }

  const handleViewModeChange = (nextMode: ViewMode) => {
    setViewMode(nextMode)
    try {
      window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, nextMode)
    } catch {
      // Ignore storage errors.
    }
  }

  const openCreateDrawer = useCallback(() => {
    setPrefetchedDetail(null)
    setNavHistory([])
    updateUrlParams((next) => next.delete('entityId'), true)
    setCreateDrawerOpen(true)
  }, [updateUrlParams])

  const openEditDrawer = useCallback(
    (entityId: string) => {
      setCreateDrawerOpen(false)
      setPrefetchedDetail(null)
      setNavHistory([])
      updateUrlParams((next) => next.set('entityId', entityId), false)
    },
    [updateUrlParams],
  )

  const openEntityTarget = useCallback(
    (entity: Pick<EntityListItem, 'id' | 'type'>) => {
      if (entity.type === 'character' && gameId) {
        navigate(buildCharacterDetailPath(gameId, entity.id))
        return
      }
      openEditDrawer(entity.id)
    },
    [gameId, navigate, openEditDrawer],
  )

  const handleCloseDrawer = useCallback(() => {
    setCreateDrawerOpen(false)
    setPrefetchedDetail(null)
    setNavHistory([])
    if (searchParams.has('entityId')) {
      updateUrlParams((next) => next.delete('entityId'), true)
    }
  }, [searchParams, updateUrlParams])

  const handleNavigateRelationEntity = useCallback(
    (nextEntityId: string) => {
      const target = allEntities.find((item) => item.id === nextEntityId)
      if (target?.type === 'character' && gameId) {
        navigate(buildCharacterDetailPath(gameId, nextEntityId))
        return
      }
      if (urlEntityId && urlEntityId !== nextEntityId) {
        setNavHistory((prev) => [...prev, urlEntityId])
      }
      setPrefetchedDetail(null)
      setCreateDrawerOpen(false)
      updateUrlParams((next) => next.set('entityId', nextEntityId), false)
    },
    [allEntities, gameId, navigate, updateUrlParams, urlEntityId],
  )

  const handleNavigateBack = useCallback(() => {
    setNavHistory((prev) => {
      if (prev.length === 0) return prev
      const previousId = prev[prev.length - 1]
      setPrefetchedDetail(null)
      updateUrlParams((next) => next.set('entityId', previousId), true)
      return prev.slice(0, -1)
    })
  }, [updateUrlParams])

  const handleCreated = useCallback(
    async (created: EntityDetail, keepEditing: boolean) => {
      message.success(`已创建实体「${created.name}」`)
      setReloadNonce((prev) => prev + 1)
      void refreshGames()
      if (keepEditing) {
        setPrefetchedDetail(created)
        setCreateDrawerOpen(false)
        setNavHistory([])
        updateUrlParams((next) => next.set('entityId', created.id), true)
      } else {
        setCreateDrawerOpen(false)
        setPrefetchedDetail(null)
      }
    },
    [message, refreshGames, updateUrlParams],
  )

  const handleUpdated = useCallback(async () => {
    setReloadNonce((prev) => prev + 1)
  }, [])

  const handleRelationsMutated = useCallback(async () => {
    setReloadNonce((prev) => prev + 1)
    void refreshGames()
  }, [refreshGames])

  const handleConfirmDelete = useCallback(
    async (targetId: string) => {
      if (!gameId) return
      const targetName = deletingEntity?.name ?? ''
      await deleteEntity(gameId, targetId)
      message.success(`已删除实体「${targetName}」`)
      if (urlEntityId === targetId) {
        handleCloseDrawer()
      } else {
        setNavHistory((prev) => prev.filter((id) => id !== targetId))
      }
      setReloadNonce((prev) => prev + 1)
      void refreshGames()
    },
    [deletingEntity, gameId, handleCloseDrawer, message, refreshGames, urlEntityId],
  )

  const headerActions = useMemo(
    () => (
      <Space size={8}>
        <Tooltip title="刷新实体列表">
          <Button
            aria-label="刷新实体列表"
            icon={<RefreshCw size={15} strokeWidth={1.75} />}
            loading={loading}
            onClick={triggerReload}
          />
        </Tooltip>
        <Button
          type="primary"
          disabled={!game}
          icon={<Plus size={16} strokeWidth={1.75} />}
          onClick={openCreateDrawer}
        >
          新建实体
        </Button>
      </Space>
    ),
    [game, loading, openCreateDrawer, triggerReload],
  )
  useHeaderActions(headerActions)

  const totalAllEntities = useMemo(
    () => Object.values(typeCounts).reduce((sum, count) => sum + count, 0),
    [typeCounts],
  )

  const typeSegmentedOptions = useMemo(
    () => [
      { value: 'all' as const, label: `全部 ${totalAllEntities}` },
      ...ENTITY_TYPE_LIST.map((typeKey) => ({
        value: typeKey,
        label: `${ENTITY_TYPE_CONFIG[typeKey].label} ${typeCounts[typeKey] ?? 0}`,
      })),
    ],
    [totalAllEntities, typeCounts],
  )

  const tableColumns = useMemo<TableColumnsType<EntityListItem>>(
    () => [
      {
        title: '实体',
        dataIndex: 'name',
        key: 'name',
        width: 240,
        render: (_value, record) => (
          <div className="glh-table-entity-cell">
            <EntityAvatarThumb
              name={record.name}
              type={record.type}
              coverThumbUrl={record.coverThumbUrl}
              size={36}
            />
            <div style={{ minWidth: 0 }}>
              <Text strong ellipsis style={{ display: 'block', maxWidth: 180 }}>
                {record.name}
              </Text>
              {record.aliases.length > 0 ? (
                <Text
                  type="secondary"
                  ellipsis
                  style={{ display: 'block', fontSize: 12, maxWidth: 180 }}
                >
                  {record.aliases.join(' / ')}
                </Text>
              ) : null}
            </div>
          </div>
        ),
      },
      {
        title: '类型',
        dataIndex: 'type',
        key: 'type',
        width: 96,
        render: (typeVal: EntityType) => (
          <Tag
            variant="outlined"
            icon={
              <span className="glh-inline-icon" style={{ marginInlineEnd: 4 }}>
                <EntityTypeIcon type={typeVal} size={12} />
              </span>
            }
            style={{ marginInlineEnd: 0 }}
          >
            {ENTITY_TYPE_CONFIG[typeVal].label}
          </Tag>
        ),
      },
      {
        title: '所属势力',
        dataIndex: 'faction',
        key: 'faction',
        width: 136,
        render: (factionVal: string) =>
          factionVal ? (
            <Text ellipsis style={{ maxWidth: 120, display: 'inline-block' }}>
              {factionVal}
            </Text>
          ) : (
            <Text type="secondary">-</Text>
          ),
      },
      {
        title: '设定摘要 / 视觉锚点',
        key: 'preview',
        render: (_value, record) => {
          const previewText = record.summary || record.visualAnchor
          return previewText ? (
            <Text
              type="secondary"
              ellipsis={{ tooltip: previewText }}
              style={{ maxWidth: 360, display: 'block' }}
            >
              {previewText}
            </Text>
          ) : (
            <Text type="secondary">暂未填写</Text>
          )
        },
      },
      {
        title: '关系 / 素材',
        key: 'counts',
        width: 132,
        render: (_value, record) => (
          <Space size={6}>
            <span className="glh-stat-pill">关系 {record.relationCount}</span>
            <span className="glh-stat-pill">素材 {record.assetCount}</span>
          </Space>
        ),
      },
      {
        title: '更新时间',
        dataIndex: 'updatedAt',
        key: 'updatedAt',
        width: 130,
        render: (iso: string) => (
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            {formatShortDate(iso)}
          </Text>
        ),
      },
      {
        title: '操作',
        key: 'actions',
        width: 88,
        align: 'right',
        render: (_value, record) => (
          <Space size={2} onClick={(e) => e.stopPropagation()}>
            <Tooltip title="编辑实体">
              <Button
                type="text"
                size="small"
                aria-label={`编辑 ${record.name}`}
                icon={<Pencil size={14} strokeWidth={1.75} />}
                onClick={() => openEditDrawer(record.id)}
              />
            </Tooltip>
            <Tooltip title="删除实体">
              <Button
                type="text"
                size="small"
                danger
                aria-label={`删除 ${record.name}`}
                icon={<Trash2 size={14} strokeWidth={1.75} />}
                onClick={() => setDeletingEntity(record)}
              />
            </Tooltip>
          </Space>
        ),
      },
    ],
    [openEditDrawer],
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

  const drawerOpen = createDrawerOpen || Boolean(urlEntityId)
  const drawerMode: 'create' | 'edit' = createDrawerOpen ? 'create' : 'edit'
  const initialCreateType: EntityType = activeType === 'all' ? 'character' : activeType

  const clearAllFilters = () => {
    setSearchInput('')
    setDebouncedQuery('')
    setSelectedFaction(null)
    setSelectedFolder(null)
    setPage(1)
    if (activeType !== 'all') {
      handleTypeFilterChange('all')
    }
  }

  return (
    <div className="glh-page-container">
      <div className="glh-page-head">
        <div>
          <Space size={10} align="center" wrap>
            <Title level={3} style={{ margin: 0 }}>
              实体库
            </Title>
            <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
              {game.name}
            </Tag>
          </Space>
          <Text type="secondary" style={{ display: 'block', marginTop: 4 }}>
            共 {totalAllEntities} 个结构化实体 · 角色、场景、道具、势力与概念均与当前游戏物理隔离
          </Text>
        </div>

        <Segmented<ViewMode>
          value={viewMode}
          onChange={handleViewModeChange}
          options={[
            {
              value: 'gallery',
              label: (
                <Space size={5} align="center">
                  <LayoutGrid size={14} strokeWidth={1.75} />
                  <span>画廊</span>
                </Space>
              ),
            },
            {
              value: 'table',
              label: (
                <Space size={5} align="center">
                  <ListIcon size={14} strokeWidth={1.75} />
                  <span>列表</span>
                </Space>
              ),
            },
          ]}
        />
      </div>

      <div className="glh-entities-toolbar">
        <div className="glh-entities-segmented-wrap">
          <Segmented<EntityFilterType>
            value={activeType}
            options={typeSegmentedOptions}
            onChange={handleTypeFilterChange}
          />
        </div>

        <div className="glh-entities-filter-controls">
          {folders.length > 0 || selectedFolder !== null ? (
            <TreeSelect
              aria-label="按目录层级筛选"
              placeholder="按目录筛选"
              allowClear
              treeDefaultExpandAll
              style={{ width: 176 }}
              value={selectedFolder ?? undefined}
              treeData={toFolderTreeSelectData(folders)}
              prefix={
                <Folder
                  size={13.5}
                  strokeWidth={1.75}
                  style={{ color: 'var(--glh-text-tertiary)' }}
                />
              }
              onChange={(val) => {
                setLoading(true)
                setSelectedFolder((val as string | undefined) ?? null)
                setPage(1)
              }}
            />
          ) : null}

          <Select
            aria-label="按所属势力筛选"
            placeholder="按势力筛选"
            allowClear
            style={{ width: 168 }}
            value={selectedFaction ?? undefined}
            disabled={factions.length === 0 && !selectedFaction}
            options={factions.map((fac) => ({ value: fac, label: fac }))}
            onChange={(val) => {
              setLoading(true)
              setSelectedFaction(val ?? null)
              setPage(1)
            }}
          />

          <Input
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="搜索名称、别名、势力或视觉锚点..."
            allowClear
            prefix={
              <span
                className="glh-inline-icon"
                style={{ color: 'var(--glh-text-tertiary)' }}
              >
                <Search size={15} strokeWidth={1.75} />
              </span>
            }
            style={{ width: 268 }}
          />
        </div>
      </div>

      {error ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 20 }}
          title={`加载实体列表失败（${error.code}）`}
          description={error.message}
          action={
            <Button size="small" onClick={triggerReload}>
              重试
            </Button>
          }
        />
      ) : null}

      {loading && items.length === 0 ? (
        <Row gutter={[20, 20]}>
          {[1, 2, 3, 4].map((placeholder) => (
            <Col key={placeholder} xs={24} sm={12} lg={8} xxl={6}>
              <Card className="glh-card">
                <Skeleton active paragraph={{ rows: 3 }} />
              </Card>
            </Col>
          ))}
        </Row>
      ) : totalAllEntities === 0 && !hasActiveFilter ? (
        <Card className="glh-card" style={{ paddingBlock: 32 }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Space orientation="vertical" size={4}>
                <Text strong>「{game.name}」还没有录入任何实体</Text>
                <Text type="secondary">
                  从核心角色、主舞台场景、关键道具或阵营势力开始，逐步搭建该游戏的设定档案与关系网。
                </Text>
              </Space>
            }
          >
            <Button
              type="primary"
              icon={<Plus size={16} strokeWidth={1.75} />}
              onClick={openCreateDrawer}
            >
              新建第一个实体
            </Button>
          </Empty>
        </Card>
      ) : items.length === 0 ? (
        <Card className="glh-card" style={{ paddingBlock: 28 }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="当前筛选条件下没有匹配的实体"
          >
            <Space size={8}>
              <Button onClick={clearAllFilters}>清空筛选条件</Button>
              <Button
                type="primary"
                icon={<Plus size={15} strokeWidth={1.75} />}
                onClick={openCreateDrawer}
              >
                新建{activeType === 'all' ? '实体' : ENTITY_TYPE_CONFIG[activeType].label}
              </Button>
            </Space>
          </Empty>
        </Card>
      ) : viewMode === 'gallery' ? (
        <>
          <Row gutter={[20, 20]}>
            {items.map((entity) => {
            const snippet =
              entity.summary ||
              entity.visualAnchor ||
              entity.personalitySpeech ||
              '暂未填写简介或视觉锚点'
            const isFallback =
              !entity.summary && !entity.visualAnchor && !entity.personalitySpeech

            return (
              <Col key={entity.id} xs={24} sm={12} lg={8} xxl={6}>
                <Card
                  className="glh-game-card"
                  variant="outlined"
                  cover={
                    <div
                      className="glh-game-card-clickable"
                      role="button"
                      tabIndex={0}
                      onClick={() => openEntityTarget(entity)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault()
                          openEntityTarget(entity)
                        }
                      }}
                    >
                      <EntityCover
                        name={entity.name}
                        type={entity.type}
                        coverThumbUrl={entity.coverThumbUrl}
                        faction={entity.faction}
                      />
                    </div>
                  }
                  styles={{ body: { padding: 0 } }}
                >
                  <div
                    className="glh-game-card-clickable"
                    style={{
                      padding: '14px 16px 12px',
                      display: 'flex',
                      flexDirection: 'column',
                      flex: 1,
                    }}
                    onClick={() => openEntityTarget(entity)}
                  >
                    <Tooltip title={entity.name}>
                      <Title level={5} ellipsis style={{ margin: 0 }}>
                        {entity.name}
                      </Title>
                    </Tooltip>

                    {entity.aliases.length > 0 ? (
                      <Text
                        type="secondary"
                        ellipsis
                        style={{ fontSize: 12, marginTop: 3 }}
                      >
                        别名：{entity.aliases.join(' / ')}
                      </Text>
                    ) : null}

                    {entity.folderPath ? (
                      <Text
                        type="secondary"
                        ellipsis
                        style={{ fontSize: 11.5, marginTop: 2 }}
                      >
                        目录：{entity.folderPath}
                      </Text>
                    ) : null}

                    <div
                      className="glh-game-summary"
                      style={{
                        color: isFallback
                          ? 'var(--glh-text-tertiary)'
                          : 'var(--glh-text-secondary)',
                      }}
                    >
                      {snippet}
                    </div>
                  </div>

                  <div className="glh-game-card-footer">
                    <Space size={6}>
                      <span className="glh-stat-pill">
                        <GitBranch size={11.5} strokeWidth={1.75} />
                        <span>关系 {entity.relationCount}</span>
                      </span>
                      <span className="glh-stat-pill">
                        <ImageIcon size={11.5} strokeWidth={1.75} />
                        <span>素材 {entity.assetCount}</span>
                      </span>
                    </Space>

                    <Space size={2}>
                      <Tooltip title="编辑实体">
                        <Button
                          type="text"
                          size="small"
                          aria-label={`编辑 ${entity.name}`}
                          icon={<Pencil size={14} strokeWidth={1.75} />}
                          onClick={(e) => {
                            e.stopPropagation()
                            openEditDrawer(entity.id)
                          }}
                        />
                      </Tooltip>
                      <Tooltip title="删除实体">
                        <Button
                          type="text"
                          size="small"
                          danger
                          aria-label={`删除 ${entity.name}`}
                          icon={<Trash2 size={14} strokeWidth={1.75} />}
                          onClick={(e) => {
                            e.stopPropagation()
                            setDeletingEntity(entity)
                          }}
                        />
                      </Tooltip>
                    </Space>
                  </div>
                </Card>
              </Col>
            )
          })}
          </Row>

          {total > pageSize || page > 1 ? (
            <div className="glh-pagination-wrap">
              <Pagination
                current={page}
                pageSize={pageSize}
                total={total}
                showSizeChanger
                pageSizeOptions={[24, 48, 96]}
                showTotal={(count) => `共 ${count} 个实体`}
                onChange={(nextPage, nextSize) => {
                  setLoading(true)
                  setPage(nextPage)
                  if (nextSize !== pageSize) {
                    setPageSize(nextSize)
                  }
                }}
              />
            </div>
          ) : null}
        </>
      ) : (
        <Card className="glh-card" styles={{ body: { padding: 0 } }}>
          <Table<EntityListItem>
            rowKey="id"
            columns={tableColumns}
            dataSource={items}
            loading={loading}
            pagination={{
              current: page,
              pageSize,
              total,
              showSizeChanger: true,
              pageSizeOptions: [24, 48, 96],
              hideOnSinglePage: true,
              showTotal: (count) => `共 ${count} 条`,
              onChange: (nextPage, nextSize) => {
                setLoading(true)
                setPage(nextPage)
                if (nextSize !== pageSize) {
                  setPageSize(nextSize)
                }
              },
            }}
            onRow={(record) => ({
              onClick: () => openEntityTarget(record),
              style: { cursor: 'pointer' },
            })}
          />
        </Card>
      )}

      <EntityDrawer
        gameId={gameId}
        open={drawerOpen}
        mode={drawerMode}
        entityId={urlEntityId}
        initialCreateType={initialCreateType}
        prefetchedDetail={prefetchedDetail}
        allEntities={allEntities}
        factionSuggestions={factionSuggestions}
        navHistory={navHistory}
        onClose={handleCloseDrawer}
        onCreated={handleCreated}
        onUpdated={handleUpdated}
        onRelationsMutated={handleRelationsMutated}
        onNavigateEntity={handleNavigateRelationEntity}
        onNavigateBack={handleNavigateBack}
        onRequestDelete={(target) => setDeletingEntity(target)}
      />

      <EntityDeleteModal
        entity={deletingEntity}
        onCancel={() => setDeletingEntity(null)}
        onConfirmDelete={handleConfirmDelete}
      />
    </div>
  )
}
