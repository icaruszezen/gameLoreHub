import { useCallback, useEffect, useMemo, useState } from 'react'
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
  Select,
  Skeleton,
  Space,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import {
  Link2,
  Maximize2,
  RefreshCw,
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
} from '../api/assets'
import {
  ASSET_ROLE_LABELS,
  ENTITY_TYPE_CONFIG,
  listEntities,
  type AssetRole,
  type EntityListItem,
  type VlmStatus,
} from '../api/entities'
import { AssetBatchBindModal, AssetBatchTagsModal } from '../components/AssetBatchModals'
import { AssetDetailDrawer } from '../components/AssetDetailDrawer'
import { AssetUploadModal } from '../components/AssetUploadModal'
import { useGames } from '../context/gamesContext'
import { useHeaderActions } from '../context/headerActionsContext'

const { Title, Text } = Typography

const EMPTY_VLM_COUNTS: Record<VlmStatus, number> = {
  none: 0,
  queued: 0,
  running: 0,
  done: 0,
  error: 0,
}

export function AssetsPage() {
  const { gameId } = useParams<{ gameId: string }>()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const { message, modal } = AntdApp.useApp()
  const { games, loading: gamesLoading, refreshGames } = useGames()

  const game = useMemo(
    () => (gameId ? games.find((item) => item.id === gameId) ?? null : null),
    [games, gameId],
  )

  const urlAssetId = searchParams.get('assetId')

  // Local filter, pagination, selection, and modal state (reset cleanly when gameId changes).
  const [trackedGameId, setTrackedGameId] = useState<string | undefined>(gameId)
  const [entityFilter, setEntityFilter] = useState<string | null>(null)
  const [roleFilter, setRoleFilter] = useState<AssetRole | null>(null)
  const [vlmFilter, setVlmFilter] = useState<VlmStatus | null>(null)
  const [tagFilter, setTagFilter] = useState<string | null>(null)
  const [searchInput, setSearchInput] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(24)

  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [uploadModalOpen, setUploadModalOpen] = useState(false)
  const [batchBindOpen, setBatchBindOpen] = useState(false)
  const [batchTagsOpen, setBatchTagsOpen] = useState(false)
  const [lightboxOpen, setLightboxOpen] = useState(false)
  const [lightboxIndex, setLightboxIndex] = useState(0)
  const [reloadNonce, setReloadNonce] = useState(0)

  if (trackedGameId !== gameId) {
    setTrackedGameId(gameId)
    setEntityFilter(null)
    setRoleFilter(null)
    setVlmFilter(null)
    setTagFilter(null)
    setSearchInput('')
    setDebouncedQuery('')
    setPage(1)
    setSelectedIds([])
    setUploadModalOpen(false)
    setBatchBindOpen(false)
    setBatchTagsOpen(false)
    setLightboxOpen(false)
    setLightboxIndex(0)
  }

  useEffect(() => {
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
  }, [searchInput])

  // Remote data state.
  const [items, setItems] = useState<AssetItem[]>([])
  const [total, setTotal] = useState(0)
  const [totalAll, setTotalAll] = useState(0)
  const [unassignedCount, setUnassignedCount] = useState(0)
  const [vlmStatusCounts, setVlmStatusCounts] =
    useState<Record<VlmStatus, number>>(EMPTY_VLM_COUNTS)
  const [availableTags, setAvailableTags] = useState<string[]>([])
  const [entities, setEntities] = useState<EntityListItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiError | null>(null)

  const hasActiveFilter =
    entityFilter !== null ||
    roleFilter !== null ||
    vlmFilter !== null ||
    tagFilter !== null ||
    debouncedQuery.length > 0

  // Fetch entity directory for filters & binding selectors.
  useEffect(() => {
    if (!gameId || !game) return
    const controller = new AbortController()
    let active = true

    listEntities(gameId, undefined, controller.signal)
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
  }, [game, gameId, reloadNonce])

  // Fetch paginated assets list.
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
        q: debouncedQuery || null,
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
    roleFilter,
    tagFilter,
    vlmFilter,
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

  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds])

  const toggleSelect = useCallback((assetId: string) => {
    setSelectedIds((prev) =>
      prev.includes(assetId) ? prev.filter((id) => id !== assetId) : [...prev, assetId],
    )
  }, [])

  const allOnPageSelected =
    items.length > 0 && items.every((item) => selectedSet.has(item.id))
  const someOnPageSelected =
    items.some((item) => selectedSet.has(item.id)) && !allOnPageSelected

  const handleToggleSelectPage = () => {
    if (allOnPageSelected) {
      const pageIds = new Set(items.map((item) => item.id))
      setSelectedIds((prev) => prev.filter((id) => !pageIds.has(id)))
    } else {
      setSelectedIds((prev) => {
        const merged = new Set(prev)
        for (const item of items) {
          merged.add(item.id)
        }
        return Array.from(merged)
      })
    }
  }

  const handleUploaded = useCallback(
    async (result: AssetUploadResponse) => {
      if (result.createdCount > 0 || result.duplicateCount > 0) {
        setReloadNonce((prev) => prev + 1)
        void refreshGames()
      }
    },
    [refreshGames],
  )

  const handleDrawerMutated = useCallback(async () => {
    setReloadNonce((prev) => prev + 1)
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

  const handleConfirmBatchDelete = () => {
    if (!gameId || selectedIds.length === 0) return
    const selectedItems = items.filter((item) => selectedSet.has(item.id))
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
            删除后将永久清除对应原图与 WebP 缩略图文件，此操作无法撤销。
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
    setPage(1)
  }

  const headerActions = useMemo(
    () => (
      <Space size={8}>
        <Tooltip title="刷新素材列表">
          <Button
            aria-label="刷新素材列表"
            icon={<RefreshCw size={15} strokeWidth={1.75} />}
            loading={loading}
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
    [game, loading, triggerReload],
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
      items.map((item) => ({
        src: item.fileUrl,
        alt: item.originalName,
      })),
    [items],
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
            共 {totalAll} 张素材 · {unassignedCount} 张尚未关联实体 · 默认加载 400px WebP 缩略图，可一键灯箱预览无损原图
          </Text>
        </div>

        {items.length > 0 ? (
          <Checkbox
            checked={allOnPageSelected}
            indeterminate={someOnPageSelected}
            onChange={handleToggleSelectPage}
          >
            <Text type="secondary" style={{ fontSize: 13 }}>
              全选本页（{items.length}）
            </Text>
          </Checkbox>
        ) : null}
      </div>

      {/* Filter toolbar */}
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
            style={{ width: 196 }}
            value={entityFilter ?? undefined}
            options={entityFilterOptions}
            onChange={(val) => {
              setLoading(true)
              setEntityFilter(val ?? null)
              setPage(1)
            }}
          />

          <Select
            aria-label="按素材用途筛选"
            placeholder="用途标签"
            allowClear
            style={{ width: 132 }}
            value={roleFilter ?? undefined}
            options={roleFilterOptions}
            onChange={(val) => {
              setLoading(true)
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
            style={{ width: 144 }}
            value={tagFilter ?? undefined}
            options={tagFilterOptions}
            onChange={(val) => {
              setLoading(true)
              setTagFilter(val ?? null)
              setPage(1)
            }}
          />

          <Select
            aria-label="按 VLM 状态筛选"
            placeholder="打标状态"
            allowClear
            style={{ width: 144 }}
            value={vlmFilter ?? undefined}
            options={vlmFilterOptions}
            onChange={(val) => {
              setLoading(true)
              setVlmFilter(val ?? null)
              setPage(1)
            }}
          />
        </div>

        <div className="glh-assets-search-group">
          <Input
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="搜索文件名、标签、描述或实体..."
            allowClear
            prefix={
              <span
                className="glh-inline-icon"
                style={{ color: 'var(--glh-text-tertiary)' }}
              >
                <Search size={15} strokeWidth={1.75} />
              </span>
            }
            style={{ width: 256 }}
          />
          {hasActiveFilter ? (
            <Button onClick={clearAllFilters}>清空筛选</Button>
          ) : null}
        </div>
      </div>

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

      {error ? (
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

      {loading && items.length === 0 ? (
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
                  上传角色立绘、三视图、场景概念图或多人 CG 截图；系统将自动去重、生成 WebP 缩略图并支持多实体关联。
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
      ) : items.length === 0 ? (
        <Card className="glh-card" style={{ paddingBlock: 28 }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="当前筛选条件下没有匹配的视觉素材"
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
            {items.map((asset, index) => {
              const isSelected = selectedSet.has(asset.id)
              const visibleBindings = asset.entities.slice(0, 2)
              const extraBindingsCount = asset.entities.length - visibleBindings.length
              const visibleTags = asset.tags.slice(0, 2)
              const extraTagsCount = asset.tags.length - visibleTags.length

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

          {total > pageSize || page > 1 ? (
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
        onSuccess={async ({ addedBindingCount, skippedCount }) => {
          message.success(
            skippedCount > 0
              ? `已追加 ${addedBindingCount} 条绑定（跳过 ${skippedCount} 条已存在关联）`
              : `已成功追加 ${addedBindingCount} 条实体绑定`,
          )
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
        onSuccess={async (updatedCount) => {
          message.success(`已更新 ${updatedCount} 张素材的标签`)
          setSelectedIds([])
          setReloadNonce((prev) => prev + 1)
        }}
      />
    </div>
  )
}
