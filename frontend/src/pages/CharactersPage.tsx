import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router'
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Empty,
  Input,
  Pagination,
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
  ArrowUpDown,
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
  listEntities,
  type EntityDetail,
  type EntityListItem,
  type EntitySortBy,
} from '../api/entities'
import { CharacterFormDrawer } from '../components/CharacterFormDrawer'
import { EntityAvatarThumb } from '../components/EntityCover'
import { EntityDeleteModal } from '../components/EntityDeleteModal'
import { useGames } from '../context/gamesContext'
import { useHeaderActions } from '../context/headerActionsContext'
import { buildCharacterDetailPath } from '../navigation/gameModules'

const { Title, Text } = Typography

type ViewMode = 'gallery' | 'table'

const VIEW_MODE_STORAGE_KEY = 'glh.charactersViewMode'

function readStoredViewMode(): ViewMode {
  try {
    return window.localStorage.getItem(VIEW_MODE_STORAGE_KEY) === 'table'
      ? 'table'
      : 'gallery'
  } catch {
    return 'gallery'
  }
}

function buildCharacterMonogram(name: string): string {
  const cleaned = name.trim()
  if (!cleaned) return 'CH'
  const chars = Array.from(cleaned)
  if (chars.length === 1) return chars[0].toUpperCase()
  const first = chars[0]
  const second = chars[1]
  if (/^[a-zA-Z0-9]$/.test(first)) {
    const words = cleaned.split(/\s+/).filter(Boolean)
    if (words.length >= 2) {
      return `${words[0][0]}${words[1][0]}`.toUpperCase()
    }
    return `${first}${second}`.toUpperCase()
  }
  return `${first}${second}`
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

function buildCharacterFolderTree(characters: EntityListItem[]): FolderTreeSelectNode[] {
  const directCounts = new Map<string, number>()
  const totalCounts = new Map<string, number>()

  for (const item of characters) {
    const fp = item.folderPath.trim()
    if (!fp) continue
    directCounts.set(fp, (directCounts.get(fp) ?? 0) + 1)
    const parts = fp.split('/').filter(Boolean)
    let acc = ''
    for (const part of parts) {
      acc = acc ? `${acc}/${part}` : part
      totalCounts.set(acc, (totalCounts.get(acc) ?? 0) + 1)
    }
  }

  if (totalCounts.size === 0) return []

  const nodeMap = new Map<string, FolderTreeNode>()
  for (const [path, count] of totalCounts.entries()) {
    const parts = path.split('/')
    nodeMap.set(path, {
      name: parts[parts.length - 1],
      path,
      count,
      directCount: directCounts.get(path) ?? 0,
      children: [],
    })
  }

  const roots: FolderTreeNode[] = []
  for (const [path, node] of nodeMap.entries()) {
    const idx = path.lastIndexOf('/')
    if (idx === -1) {
      roots.push(node)
    } else {
      const parent = nodeMap.get(path.slice(0, idx))
      if (parent) parent.children.push(node)
      else roots.push(node)
    }
  }

  const convert = (nodes: FolderTreeNode[]): FolderTreeSelectNode[] =>
    nodes
      .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'))
      .map((node) => ({
        title: `${node.name} (${node.count})`,
        value: node.path,
        key: node.path,
        children: node.children.length > 0 ? convert(node.children) : undefined,
      }))

  return convert(roots)
}

function CharacterOverlayCard({
  character,
  onOpenDetail,
  onEdit,
  onDelete,
}: {
  character: EntityListItem
  onOpenDetail: (id: string) => void
  onEdit: (item: EntityListItem) => void
  onDelete: (item: EntityListItem) => void
}) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  const canShowImage =
    Boolean(character.coverThumbUrl) && failedUrl !== character.coverThumbUrl
  const snippet =
    character.summary ||
    character.visualAnchor ||
    character.personalitySpeech ||
    ''

  return (
    <article
      className="glh-char-card glh-game-card-clickable"
      role="button"
      tabIndex={0}
      aria-label={`查看角色 ${character.name} 详情`}
      onClick={() => onOpenDetail(character.id)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault()
          onOpenDetail(character.id)
        }
      }}
    >
      <div className="glh-char-card-stage">
        {canShowImage && character.coverThumbUrl ? (
          <img
            className="glh-char-card-cover-img"
            src={character.coverThumbUrl}
            alt={`${character.name} 立绘`}
            loading="lazy"
            onError={() => setFailedUrl(character.coverThumbUrl)}
          />
        ) : (
          <span className="glh-char-card-monogram" aria-hidden="true">
            {buildCharacterMonogram(character.name)}
          </span>
        )}

        <div className="glh-char-card-top-bar">
          <div className="glh-char-card-top-left">
            {character.faction ? (
              <span className="glh-char-card-faction-pill" title={character.faction}>
                {character.faction}
              </span>
            ) : null}
          </div>

          <div
            className="glh-char-card-quick-actions"
            onClick={(e) => e.stopPropagation()}
          >
            <Tooltip title="编辑资料">
              <button
                type="button"
                className="glh-char-card-action-btn"
                aria-label={`编辑 ${character.name}`}
                onClick={() => onEdit(character)}
              >
                <Pencil size={13} strokeWidth={1.75} />
              </button>
            </Tooltip>
            <Tooltip title="删除角色">
              <button
                type="button"
                className="glh-char-card-action-btn glh-char-card-action-btn--danger"
                aria-label={`删除 ${character.name}`}
                onClick={() => onDelete(character)}
              >
                <Trash2 size={13} strokeWidth={1.75} />
              </button>
            </Tooltip>
          </div>
        </div>

        <div className="glh-char-card-overlay">
          <Tooltip title={character.name}>
            <h5 className="glh-char-card-name">{character.name}</h5>
          </Tooltip>

          {character.aliases.length > 0 ? (
            <div className="glh-char-card-alias" title={character.aliases.join(' · ')}>
              {character.aliases.join(' · ')}
            </div>
          ) : null}

          {snippet ? (
            <div className="glh-char-card-summary">{snippet}</div>
          ) : null}

          <div className="glh-char-card-meta-row">
            <span className="glh-char-card-meta-item">
              <GitBranch size={11} strokeWidth={1.75} />
              <span>关系 {character.relationCount}</span>
            </span>
            <span className="glh-char-card-meta-item">
              <ImageIcon size={11} strokeWidth={1.75} />
              <span>素材 {character.assetCount}</span>
            </span>
          </div>
        </div>
      </div>
    </article>
  )
}

const SORT_OPTIONS: Array<{ value: EntitySortBy; label: string }> = [
  { value: 'updated_desc', label: '最近更新' },
  { value: 'name_asc', label: '按名称排序' },
  { value: 'assets_desc', label: '按素材数排序' },
]

export function CharactersPage() {
  const { gameId } = useParams<{ gameId: string }>()
  const navigate = useNavigate()
  const { message } = AntdApp.useApp()
  const { games, loading: gamesLoading, refreshGames } = useGames()

  const game = useMemo(
    () => (gameId ? games.find((item) => item.id === gameId) ?? null : null),
    [games, gameId],
  )

  const [trackedGameId, setTrackedGameId] = useState<string | undefined>(gameId)
  const [viewMode, setViewMode] = useState<ViewMode>(() => readStoredViewMode())
  const [searchInput, setSearchInput] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [selectedFaction, setSelectedFaction] = useState<string | null>(null)
  const [selectedFolder, setSelectedFolder] = useState<string | null>(null)
  const [sortBy, setSortBy] = useState<EntitySortBy>('updated_desc')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(24)

  const [formDrawerOpen, setFormDrawerOpen] = useState(false)
  const [formDrawerMode, setFormDrawerMode] = useState<'create' | 'edit'>('create')
  const [editingCharacter, setEditingCharacter] = useState<EntityListItem | null>(null)
  const [deletingCharacter, setDeletingCharacter] = useState<EntityListItem | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)

  if (trackedGameId !== gameId) {
    setTrackedGameId(gameId)
    setSearchInput('')
    setDebouncedQuery('')
    setSelectedFaction(null)
    setSelectedFolder(null)
    setSortBy('updated_desc')
    setPage(1)
    setFormDrawerOpen(false)
    setEditingCharacter(null)
    setDeletingCharacter(null)
  }

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(searchInput.trim())
      setPage(1)
    }, 200)
    return () => window.clearTimeout(timer)
  }, [searchInput])

  const [items, setItems] = useState<EntityListItem[]>([])
  const [total, setTotal] = useState(0)
  const [totalCharacters, setTotalCharacters] = useState(0)
  const [allCharacters, setAllCharacters] = useState<EntityListItem[]>([])
  const [allEntities, setAllEntities] = useState<EntityListItem[]>([])
  const [factionSuggestions, setFactionSuggestions] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiError | null>(null)

  const hasActiveFilter =
    debouncedQuery.length > 0 ||
    selectedFaction !== null ||
    selectedFolder !== null

  useEffect(() => {
    if (!gameId || !game) return
    const controller = new AbortController()
    let active = true

    const filteredPromise = listEntities(
      gameId,
      {
        type: 'character',
        q: debouncedQuery || null,
        faction: selectedFaction,
        folderPath: selectedFolder,
        recursive: true,
        sort: sortBy,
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
        setTotalCharacters(filteredRes.typeCounts.character ?? 0)
        setAllEntities(fullRes.items)
        setAllCharacters(fullRes.items.filter((e) => e.type === 'character'))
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
                message: err instanceof Error ? err.message : '加载人物角色失败',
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
    game,
    gameId,
    page,
    pageSize,
    reloadNonce,
    selectedFaction,
    selectedFolder,
    sortBy,
  ])

  const triggerReload = useCallback(() => {
    setLoading(true)
    setReloadNonce((prev) => prev + 1)
  }, [])

  const handleViewModeChange = (nextMode: ViewMode) => {
    setViewMode(nextMode)
    try {
      window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, nextMode)
    } catch {
      // Ignore storage errors.
    }
  }

  const openCreateDrawer = useCallback(() => {
    setFormDrawerMode('create')
    setEditingCharacter(null)
    setFormDrawerOpen(true)
  }, [])

  const openEditDrawer = useCallback((character: EntityListItem) => {
    setFormDrawerMode('edit')
    setEditingCharacter(character)
    setFormDrawerOpen(true)
  }, [])

  const openCharacterDetail = useCallback(
    (characterId: string) => {
      if (!gameId) return
      navigate(buildCharacterDetailPath(gameId, characterId))
    },
    [gameId, navigate],
  )

  const handleCreated = useCallback(
    async (created: EntityDetail, openDetailAfter: boolean) => {
      message.success(`已创建角色「${created.name}」`)
      setFormDrawerOpen(false)
      setReloadNonce((prev) => prev + 1)
      void refreshGames()
      if (openDetailAfter && gameId) {
        navigate(buildCharacterDetailPath(gameId, created.id))
      }
    },
    [gameId, message, navigate, refreshGames],
  )

  const handleUpdated = useCallback(
    async (updated: EntityDetail) => {
      message.success(`已保存角色「${updated.name}」`)
      setFormDrawerOpen(false)
      setEditingCharacter(null)
      setReloadNonce((prev) => prev + 1)
    },
    [message],
  )

  const handleConfirmDelete = useCallback(
    async (targetId: string) => {
      if (!gameId) return
      const targetName = deletingCharacter?.name ?? ''
      await deleteEntity(gameId, targetId)
      message.success(`已删除角色「${targetName}」`)
      setDeletingCharacter(null)
      setReloadNonce((prev) => prev + 1)
      void refreshGames()
    },
    [deletingCharacter?.name, gameId, message, refreshGames],
  )

  const headerActions = useMemo(
    () => (
      <Space size={8}>
        <Tooltip title="刷新角色列表">
          <Button
            aria-label="刷新角色列表"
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
          新建角色
        </Button>
      </Space>
    ),
    [game, loading, openCreateDrawer, triggerReload],
  )
  useHeaderActions(headerActions)

  const characterFactionOptions = useMemo(() => {
    const counts = new Map<string, number>()
    for (const ch of allCharacters) {
      const f = ch.faction.trim()
      if (!f) continue
      counts.set(f, (counts.get(f) ?? 0) + 1)
    }
    return Array.from(counts.entries())
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'))
      .map(([fac, count]) => ({
        value: fac,
        label: `${fac} (${count})`,
      }))
  }, [allCharacters])

  const folderTreeData = useMemo(
    () => buildCharacterFolderTree(allCharacters),
    [allCharacters],
  )

  const tableColumns = useMemo<TableColumnsType<EntityListItem>>(
    () => [
      {
        title: '角色',
        dataIndex: 'name',
        key: 'name',
        width: 240,
        render: (_value, record) => (
          <div className="glh-table-entity-cell">
            <EntityAvatarThumb
              name={record.name}
              type="character"
              coverThumbUrl={record.coverThumbUrl}
              size={40}
            />
            <div style={{ minWidth: 0 }}>
              <Text strong ellipsis style={{ display: 'block', maxWidth: 175 }}>
                {record.name}
              </Text>
              {record.aliases.length > 0 ? (
                <Text
                  type="secondary"
                  ellipsis
                  style={{ display: 'block', fontSize: 12, maxWidth: 175 }}
                >
                  {record.aliases.join(' / ')}
                </Text>
              ) : null}
            </div>
          </div>
        ),
      },
      {
        title: '所属势力',
        dataIndex: 'faction',
        key: 'faction',
        width: 144,
        render: (factionVal: string) =>
          factionVal ? (
            <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
              {factionVal}
            </Tag>
          ) : (
            <Text type="secondary">-</Text>
          ),
      },
      {
        title: '角色简介 / 视觉锚点',
        key: 'preview',
        render: (_value, record) => {
          const previewText = record.summary || record.visualAnchor
          return previewText ? (
            <Text
              type="secondary"
              ellipsis={{ tooltip: previewText }}
              style={{ maxWidth: 420, display: 'block' }}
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
        width: 172,
        render: (_value, record) => (
          <Space size={6} wrap={false}>
            <span className="glh-stat-pill">关系 {record.relationCount}</span>
            <span className="glh-stat-pill">素材 {record.assetCount}</span>
          </Space>
        ),
      },
      {
        title: '更新时间',
        dataIndex: 'updatedAt',
        key: 'updatedAt',
        width: 138,
        render: (iso: string) => (
          <Text
            type="secondary"
            style={{ fontSize: 12.5, whiteSpace: 'nowrap' }}
          >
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
            <Tooltip title="编辑资料">
              <Button
                type="text"
                size="small"
                aria-label={`编辑 ${record.name}`}
                icon={<Pencil size={14} strokeWidth={1.75} />}
                onClick={() => openEditDrawer(record)}
              />
            </Tooltip>
            <Tooltip title="删除角色">
              <Button
                type="text"
                size="small"
                danger
                aria-label={`删除 ${record.name}`}
                icon={<Trash2 size={14} strokeWidth={1.75} />}
                onClick={() => setDeletingCharacter(record)}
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

  const clearAllFilters = () => {
    setSearchInput('')
    setDebouncedQuery('')
    setSelectedFaction(null)
    setSelectedFolder(null)
    setPage(1)
  }

  return (
    <div className="glh-page-container">
      <div className="glh-page-head">
        <div>
          <Space size={10} align="center" wrap>
            <Title level={3} style={{ margin: 0 }}>
              人物角色
            </Title>
            <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
              {game.name}
            </Tag>
          </Space>
          <Text type="secondary" style={{ display: 'block', marginTop: 4 }}>
            共 {totalCharacters} 位人物角色 · 点击任意角色卡片进入独立档案与视觉素材详情页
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

      <div className="glh-characters-toolbar">
        <div className="glh-entities-filter-controls">
          <Select
            aria-label="按所属势力筛选角色"
            placeholder="按所属势力筛选"
            allowClear
            showSearch={{
              filterOption: (input, option) =>
                (option?.value ?? '').toLowerCase().includes(input.trim().toLowerCase()),
            }}
            style={{ width: 190 }}
            value={selectedFaction ?? undefined}
            disabled={characterFactionOptions.length === 0 && !selectedFaction}
            options={characterFactionOptions}
            onChange={(val) => {
              setLoading(true)
              setSelectedFaction(val ?? null)
              setPage(1)
            }}
          />

          {folderTreeData.length > 0 || selectedFolder !== null ? (
            <TreeSelect
              aria-label="按目录层级筛选角色"
              placeholder="按目录筛选"
              allowClear
              treeDefaultExpandAll
              style={{ width: 176 }}
              value={selectedFolder ?? undefined}
              treeData={folderTreeData}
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

          <Input
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="搜索角色名、别名、势力或外貌锚点..."
            allowClear
            prefix={
              <span
                className="glh-inline-icon"
                style={{ color: 'var(--glh-text-tertiary)' }}
              >
                <Search size={15} strokeWidth={1.75} />
              </span>
            }
            style={{ width: 280 }}
          />
        </div>

        <div className="glh-entities-filter-controls">
          {hasActiveFilter ? (
            <Text type="secondary" style={{ fontSize: 12.5 }}>
              已筛选 {total} 位
            </Text>
          ) : null}
          <Select<EntitySortBy>
            aria-label="角色排序方式"
            style={{ width: 152 }}
            value={sortBy}
            options={SORT_OPTIONS}
            prefix={
              <ArrowUpDown
                size={13.5}
                strokeWidth={1.75}
                style={{ color: 'var(--glh-text-tertiary)' }}
              />
            }
            onChange={(val) => {
              setLoading(true)
              setSortBy(val)
              setPage(1)
            }}
          />
        </div>
      </div>

      {error ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 20 }}
          title={`加载人物角色失败（${error.code}）`}
          description={error.message}
          action={
            <Button size="small" onClick={triggerReload}>
              重试
            </Button>
          }
        />
      ) : null}

      {loading && items.length === 0 ? (
        <div className="glh-char-gallery-grid">
          {[1, 2, 3, 4, 5].map((placeholder) => (
            <Card key={placeholder} className="glh-card" styles={{ body: { padding: 12 } }}>
              <Skeleton.Image active style={{ width: '100%', height: 220 }} />
            </Card>
          ))}
        </div>
      ) : totalCharacters === 0 && !hasActiveFilter ? (
        <Card className="glh-card" style={{ paddingBlock: 36 }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Space orientation="vertical" size={4}>
                <Text strong>「{game.name}」还没有录入人物角色</Text>
                <Text type="secondary">
                  创建第一位角色后，即可在独立角色详情页中管理完整档案、人物关系与全部立绘素材。
                </Text>
              </Space>
            }
          >
            <Button
              type="primary"
              icon={<Plus size={16} strokeWidth={1.75} />}
              onClick={openCreateDrawer}
            >
              新建第一位角色
            </Button>
          </Empty>
        </Card>
      ) : items.length === 0 ? (
        <Card className="glh-card" style={{ paddingBlock: 28 }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="当前筛选条件下没有匹配的人物角色"
          >
            <Space size={8}>
              <Button onClick={clearAllFilters}>清空筛选条件</Button>
              <Button
                type="primary"
                icon={<Plus size={15} strokeWidth={1.75} />}
                onClick={openCreateDrawer}
              >
                新建角色
              </Button>
            </Space>
          </Empty>
        </Card>
      ) : viewMode === 'gallery' ? (
        <>
          <div className="glh-char-gallery-grid">
            {items.map((character) => (
              <CharacterOverlayCard
                key={character.id}
                character={character}
                onOpenDetail={openCharacterDetail}
                onEdit={openEditDrawer}
                onDelete={setDeletingCharacter}
              />
            ))}
          </div>

          {total > pageSize || page > 1 ? (
            <div className="glh-pagination-wrap">
              <Pagination
                current={page}
                pageSize={pageSize}
                total={total}
                showSizeChanger
                pageSizeOptions={[24, 48, 96]}
                showTotal={(count) => `共 ${count} 位角色`}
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
              showTotal: (count) => `共 ${count} 位角色`,
              onChange: (nextPage, nextSize) => {
                setLoading(true)
                setPage(nextPage)
                if (nextSize !== pageSize) {
                  setPageSize(nextSize)
                }
              },
            }}
            onRow={(record) => ({
              onClick: () => openCharacterDetail(record.id),
              style: { cursor: 'pointer' },
            })}
          />
        </Card>
      )}

      <CharacterFormDrawer
        gameId={gameId}
        open={formDrawerOpen}
        mode={formDrawerMode}
        character={editingCharacter}
        allEntities={allEntities}
        factionSuggestions={factionSuggestions}
        onClose={() => {
          setFormDrawerOpen(false)
          setEditingCharacter(null)
        }}
        onCreated={handleCreated}
        onUpdated={handleUpdated}
      />

      <EntityDeleteModal
        entity={deletingCharacter}
        onCancel={() => setDeletingCharacter(null)}
        onConfirmDelete={handleConfirmDelete}
      />
    </div>
  )
}
