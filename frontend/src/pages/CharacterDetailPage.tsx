import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router'
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Descriptions,
  Empty,
  Image,
  Skeleton,
  Space,
  Tabs,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import {
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Check,
  Copy,
  Eye,
  FileText,
  Folder,
  GitBranch,
  Image as ImageIcon,
  ImagePlus,
  Maximize2,
  MessageSquareQuote,
  Pencil,
  RefreshCw,
  Trash2,
} from 'lucide-react'
import { listAssets } from '../api/assets'
import { ApiError } from '../api/client'
import {
  ASSET_ROLE_LABELS,
  deleteEntity,
  getEntity,
  listEntities,
  type AssetRole,
  type EntityBoundAssetItem,
  type EntityDetail,
  type EntityListItem,
} from '../api/entities'
import { AssetDetailDrawer } from '../components/AssetDetailDrawer'
import { AssetUploadModal } from '../components/AssetUploadModal'
import { CharacterAssetsGallery } from '../components/CharacterAssetsGallery'
import { CharacterFormDrawer } from '../components/CharacterFormDrawer'
import { CharacterRelatedLoreTab } from '../components/CharacterRelatedLoreTab'
import { EntityAssetPickerModal } from '../components/EntityAssetPickerModal'
import { EntityDeleteModal } from '../components/EntityDeleteModal'
import { EntityRelationsPanel } from '../components/EntityRelationsPanel'
import { LoreContentRenderer } from '../components/LoreContentRenderer'
import { useGames } from '../context/gamesContext'
import {
  useHeaderActions,
  useHeaderBreadcrumbTail,
} from '../context/headerActionsContext'
import {
  buildCharactersListPath,
  buildEntityDrawerPath,
  buildEntityTargetPath,
} from '../navigation/gameModules'
import {
  extractHeroExtraHighlights,
  formatCharacterExtraEntries,
} from '../utils/characterMeta'

const { Title, Text } = Typography

type DetailTabKey = 'profile' | 'assets' | 'lore'

const HERO_ROLE_PRIORITY: Record<AssetRole, number> = {
  default_portrait: 0,
  three_view: 1,
  battle_damaged: 2,
  expression: 3,
  cg_screenshot: 4,
  scene_ref: 5,
  prop_ref: 6,
  other: 7,
}

function isDetailTabKey(value: string | null): value is DetailTabKey {
  return value === 'profile' || value === 'assets' || value === 'lore'
}

function formatDateTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', { hour12: false })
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

/**
 * Renders personality & speech text cleanly:
 * - If structured lines begin with `【...】` (e.g. voice cues / speech traits),
 *   formats each entry cleanly with a crisp editorial cue tag.
 * - Otherwise renders comfortable pre-line prose.
 */
function PersonalitySpeechView({
  gameId,
  content,
  entityNameMap,
  onOpenEntity,
  onOpenAsset,
}: {
  gameId: string
  content: string
  entityNameMap: Map<string, string>
  onOpenEntity: (entityId: string) => void
  onOpenAsset: (assetId: string) => void
}) {
  const lines = content
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)

  const taggedLineRegex = /^【([^】]{1,28})】\s*(.+)$/
  const taggedCount = lines.filter((line) => taggedLineRegex.test(line)).length
  const useStructuredLines = lines.length >= 2 && taggedCount >= Math.ceil(lines.length * 0.5)

  if (!useStructuredLines) {
    return (
      <div className="glh-char-prose-body">
        <LoreContentRenderer
          gameId={gameId}
          content={content}
          entityNameMap={entityNameMap}
          onOpenEntity={onOpenEntity}
          onOpenAsset={onOpenAsset}
        />
      </div>
    )
  }

  return (
    <div className="glh-char-speech-list">
      {lines.map((line, idx) => {
        const match = taggedLineRegex.exec(line)
        if (match) {
          return (
            <div key={idx} className="glh-char-speech-line">
              <span className="glh-char-speech-cue">{match[1]}</span>
              <span className="glh-char-speech-text">
                <LoreContentRenderer
                  gameId={gameId}
                  content={match[2]}
                  entityNameMap={entityNameMap}
                  onOpenEntity={onOpenEntity}
                  onOpenAsset={onOpenAsset}
                />
              </span>
            </div>
          )
        }
        return (
          <p key={idx} className="glh-char-speech-plain">
            <LoreContentRenderer
              gameId={gameId}
              content={line}
              entityNameMap={entityNameMap}
              onOpenEntity={onOpenEntity}
              onOpenAsset={onOpenAsset}
            />
          </p>
        )
      })}
    </div>
  )
}

export function CharacterDetailPage() {
  const { gameId, entityId } = useParams<{ gameId: string; entityId: string }>()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const { message } = AntdApp.useApp()
  const { games, loading: gamesLoading, refreshGames } = useGames()

  const game = useMemo(
    () => (gameId ? games.find((item) => item.id === gameId) ?? null : null),
    [games, gameId],
  )

  const rawTab = searchParams.get('tab')
  const activeTab: DetailTabKey = isDetailTabKey(rawTab) ? rawTab : 'profile'

  const [detail, setDetail] = useState<EntityDetail | null>(null)
  const [allEntities, setAllEntities] = useState<EntityListItem[]>([])
  const [factionSuggestions, setFactionSuggestions] = useState<string[]>([])
  const [availableTags, setAvailableTags] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiError | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)

  // Hero portrait showcase state
  const [selectedHeroAssetId, setSelectedHeroAssetId] = useState<string | null>(null)
  const [heroLightboxOpen, setHeroLightboxOpen] = useState(false)
  const [heroLightboxIndex, setHeroLightboxIndex] = useState(0)
  const [copiedAnchor, setCopiedAnchor] = useState(false)

  // Interactive modals & drawers
  const [editDrawerOpen, setEditDrawerOpen] = useState(false)
  const [uploadModalOpen, setUploadModalOpen] = useState(false)
  const [pickerModalOpen, setPickerModalOpen] = useState(false)
  const [inspectAssetId, setInspectAssetId] = useState<string | null>(null)
  const [deleteModalOpen, setDeleteModalOpen] = useState(false)

  // Reset transient visual states when switching characters or games.
  const routePairKey = `${gameId ?? ''}:${entityId ?? ''}`
  const [trackedRouteKey, setTrackedRouteKey] = useState(routePairKey)
  if (trackedRouteKey !== routePairKey) {
    setTrackedRouteKey(routePairKey)
    setDetail(null)
    setLoading(true)
    setError(null)
    setSelectedHeroAssetId(null)
    setHeroLightboxOpen(false)
    setEditDrawerOpen(false)
    setUploadModalOpen(false)
    setPickerModalOpen(false)
    setInspectAssetId(null)
    setDeleteModalOpen(false)
  }

  useHeaderBreadcrumbTail(detail?.name ?? null)

  useEffect(() => {
    if (!gameId || !entityId || !game) return
    const controller = new AbortController()
    let active = true

    Promise.all([
      getEntity(gameId, entityId, controller.signal),
      listEntities(gameId, { pageSize: 500 }, controller.signal),
      listAssets(gameId, { pageSize: 1 }, controller.signal).catch(() => null),
    ])
      .then(([fetchedDetail, entitiesRes, assetsMetaRes]) => {
        if (!active) return
        // Graceful fallback: if UUID belongs to a non-character entity, redirect cleanly.
        if (fetchedDetail.type !== 'character') {
          navigate(buildEntityDrawerPath(gameId, fetchedDetail.id), { replace: true })
          return
        }
        setDetail(fetchedDetail)
        setAllEntities(entitiesRes.items)
        setFactionSuggestions(entitiesRes.factionSuggestions)
        if (assetsMetaRes) {
          setAvailableTags(assetsMetaRes.availableTags)
        }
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
                message: err instanceof Error ? err.message : '加载角色详情失败',
              })
        setError(apiErr)
        setLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [entityId, game, gameId, navigate, reloadNonce])

  const triggerReload = useCallback(() => {
    setReloadNonce((prev) => prev + 1)
  }, [])

  const handleTabChange = useCallback(
    (nextKey: string) => {
      const normalized: DetailTabKey = isDetailTabKey(nextKey) ? nextKey : 'profile'
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (normalized === 'profile') {
            next.delete('tab')
          } else {
            next.set('tab', normalized)
          }
          return next
        },
        { replace: true },
      )
    },
    [setSearchParams],
  )

  const entityMap = useMemo(() => {
    const map = new Map<string, EntityListItem>()
    for (const item of allEntities) {
      map.set(item.id, item)
    }
    return map
  }, [allEntities])

  const entityNameMap = useMemo(() => {
    const map = new Map<string, string>()
    for (const item of allEntities) {
      map.set(item.id, item.name)
    }
    return map
  }, [allEntities])

  // Prioritize unique visual assets for Hero portrait showcase.
  const featuredAssets = useMemo<EntityBoundAssetItem[]>(() => {
    if (!detail || detail.assets.length === 0) return []
    const uniqueByAssetId = new Map<string, EntityBoundAssetItem>()
    for (const item of detail.assets) {
      const existing = uniqueByAssetId.get(item.assetId)
      if (
        !existing ||
        HERO_ROLE_PRIORITY[item.assetRole] < HERO_ROLE_PRIORITY[existing.assetRole]
      ) {
        uniqueByAssetId.set(item.assetId, item)
      }
    }
    const list = Array.from(uniqueByAssetId.values())
    const coverId = detail.coverAssetId || detail.effectiveCoverAssetId
    list.sort((a, b) => {
      if (coverId && a.assetId === coverId && b.assetId !== coverId) return -1
      if (coverId && b.assetId === coverId && a.assetId !== coverId) return 1
      const roleDiff = HERO_ROLE_PRIORITY[a.assetRole] - HERO_ROLE_PRIORITY[b.assetRole]
      if (roleDiff !== 0) return roleDiff
      return a.sortOrder - b.sortOrder
    })
    return list
  }, [detail])

  const activeHeroAsset = useMemo(() => {
    if (featuredAssets.length === 0) return null
    if (selectedHeroAssetId) {
      const found = featuredAssets.find((a) => a.assetId === selectedHeroAssetId)
      if (found) return found
    }
    return featuredAssets[0]
  }, [featuredAssets, selectedHeroAssetId])

  const heroHighlights = useMemo(
    () => extractHeroExtraHighlights(detail?.extra, 5),
    [detail?.extra],
  )

  const extraEntries = useMemo(
    () => formatCharacterExtraEntries(detail?.extra),
    [detail?.extra],
  )

  const coreExtraEntries = useMemo(
    () => extraEntries.filter((entry) => !entry.isTechnical),
    [extraEntries],
  )

  const technicalExtraEntries = useMemo(
    () => extraEntries.filter((entry) => entry.isTechnical),
    [extraEntries],
  )

  const handleNavigateEntity = useCallback(
    (targetEntityId: string) => {
      if (!gameId) return
      const target = entityMap.get(targetEntityId)
      navigate(buildEntityTargetPath(gameId, targetEntityId, target?.type ?? null))
    },
    [entityMap, gameId, navigate],
  )

  const handleCopyVisualAnchor = async () => {
    if (!detail?.visualAnchor) return
    try {
      await navigator.clipboard.writeText(detail.visualAnchor)
      setCopiedAnchor(true)
      message.success('已复制视觉锚点')
      window.setTimeout(() => setCopiedAnchor(false), 1800)
    } catch {
      message.error('复制失败，请手动选中复制')
    }
  }

  const handleDataMutated = useCallback(async () => {
    setReloadNonce((prev) => prev + 1)
    void refreshGames()
  }, [refreshGames])

  const handleUpdatedProfile = useCallback(
    async (updated: EntityDetail) => {
      setDetail(updated)
      setEditDrawerOpen(false)
      message.success(`已保存角色「${updated.name}」资料`)
      setReloadNonce((prev) => prev + 1)
    },
    [message],
  )

  const handleConfirmDelete = useCallback(
    async (targetId: string) => {
      if (!gameId) return
      const targetName = detail?.name ?? ''
      await deleteEntity(gameId, targetId)
      message.success(`已删除角色「${targetName}」`)
      setDeleteModalOpen(false)
      void refreshGames()
      navigate(buildCharactersListPath(gameId), { replace: true })
    },
    [detail?.name, gameId, message, navigate, refreshGames],
  )

  const headerActions = useMemo(
    () => (
      <Space size={8}>
        {gameId ? (
          <Button
            type="text"
            icon={<ArrowLeft size={15} strokeWidth={1.75} />}
            onClick={() => navigate(buildCharactersListPath(gameId))}
          >
            全部角色
          </Button>
        ) : null}
        <Tooltip title="刷新角色详情">
          <Button
            aria-label="刷新角色详情"
            icon={<RefreshCw size={15} strokeWidth={1.75} />}
            loading={loading}
            onClick={triggerReload}
          />
        </Tooltip>
        <Button
          disabled={!detail}
          icon={<ImagePlus size={15} strokeWidth={1.75} />}
          onClick={() => setUploadModalOpen(true)}
        >
          上传素材
        </Button>
        <Button
          type="primary"
          disabled={!detail}
          icon={<Pencil size={15} strokeWidth={1.75} />}
          onClick={() => setEditDrawerOpen(true)}
        >
          编辑资料
        </Button>
        <Tooltip title="删除角色">
          <Button
            danger
            disabled={!detail}
            aria-label="删除角色"
            icon={<Trash2 size={15} strokeWidth={1.75} />}
            onClick={() => setDeleteModalOpen(true)}
          />
        </Tooltip>
      </Space>
    ),
    [detail, gameId, loading, navigate, triggerReload],
  )
  useHeaderActions(headerActions)

  if (gamesLoading || (loading && !detail && !error)) {
    return (
      <div className="glh-page-container">
        <Card className="glh-card" style={{ marginBottom: 20 }}>
          <div className="glh-char-hero-grid">
            <Skeleton.Image active style={{ width: '100%', height: 380 }} />
            <div>
              <Skeleton active paragraph={{ rows: 7 }} />
            </div>
          </div>
        </Card>
        <Card className="glh-card">
          <Skeleton active paragraph={{ rows: 6 }} />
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
            description="未找到对应的游戏项目"
          >
            <Button type="primary" onClick={() => navigate('/')}>
              返回游戏项目大厅
            </Button>
          </Empty>
        </Card>
      </div>
    )
  }

  if (error || !detail) {
    return (
      <div className="glh-page-container--narrow">
        <Card className="glh-card">
          <Space orientation="vertical" size={16} style={{ width: '100%' }}>
            <Alert
              type="error"
              showIcon
              title={
                error
                  ? `加载角色详情失败（${error.code}）`
                  : '未找到该人物角色'
              }
              description={error?.message ?? '该角色可能已被删除或不存在于当前游戏中。'}
            />
            <Space size={8}>
              <Button onClick={() => navigate(buildCharactersListPath(gameId))}>
                返回人物角色列表
              </Button>
              <Button type="primary" onClick={triggerReload}>
                重试加载
              </Button>
            </Space>
          </Space>
        </Card>
      </div>
    )
  }

  const heroThumbs =
    featuredAssets.length > 6 ? featuredAssets.slice(0, 5) : featuredAssets
  const extraHeroCount = Math.max(0, featuredAssets.length - heroThumbs.length)
  const previewAssets = featuredAssets.slice(0, 4)
  const activeHeroIndex = activeHeroAsset
    ? featuredAssets.findIndex((a) => a.assetId === activeHeroAsset.assetId)
    : 0

  return (
    <div className="glh-page-container">
      {/* Top Hero Dossier Card */}
      <section className="glh-char-hero-card" aria-label="角色主视觉档案头">
        <div className="glh-char-hero-grid">
          {/* Left: Full Uncropped Portrait Showcase */}
          <div className="glh-char-hero-visual">
            {activeHeroAsset ? (
              <>
                <div
                  className="glh-char-hero-stage"
                  role="button"
                  tabIndex={0}
                  aria-label={`高清灯箱查看 ${detail.name} ${ASSET_ROLE_LABELS[activeHeroAsset.assetRole]}`}
                  onClick={() => {
                    setHeroLightboxIndex(Math.max(0, activeHeroIndex))
                    setHeroLightboxOpen(true)
                  }}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      setHeroLightboxIndex(Math.max(0, activeHeroIndex))
                      setHeroLightboxOpen(true)
                    }
                  }}
                >
                  <img
                    src={activeHeroAsset.fileUrl}
                    alt={`${detail.name} - ${activeHeroAsset.note || ASSET_ROLE_LABELS[activeHeroAsset.assetRole]}`}
                    className="glh-char-hero-img"
                  />

                  <div className="glh-char-hero-stage-top">
                    <span className="glh-char-stage-pill">
                      {ASSET_ROLE_LABELS[activeHeroAsset.assetRole]}
                    </span>
                    {detail.coverAssetId === activeHeroAsset.assetId ? (
                      <span className="glh-char-stage-pill">角色封面</span>
                    ) : null}
                  </div>

                  <div className="glh-char-hero-stage-bottom">
                    <span className="glh-char-stage-pill glh-mono">
                      {activeHeroAsset.width}×{activeHeroAsset.height}
                    </span>
                    <Tooltip title="无损高清大图预览">
                      <span className="glh-char-stage-zoom-pill">
                        <Maximize2 size={13} strokeWidth={1.75} />
                      </span>
                    </Tooltip>
                  </div>
                </div>

                {featuredAssets.length > 1 ? (
                  <div className="glh-char-hero-thumbs" aria-label="切换主视觉展示图">
                    {heroThumbs.map((asset) => {
                      const isActive = asset.assetId === activeHeroAsset.assetId
                      return (
                        <Tooltip
                          key={asset.assetId}
                          title={asset.note || ASSET_ROLE_LABELS[asset.assetRole]}
                        >
                          <button
                            type="button"
                            className={`glh-char-hero-thumb-btn${isActive ? ' glh-char-hero-thumb-btn--active' : ''}`}
                            aria-label={`预览 ${asset.note || asset.originalName}`}
                            onClick={() => setSelectedHeroAssetId(asset.assetId)}
                          >
                            <img
                              src={asset.thumbUrl}
                              alt={asset.originalName}
                              loading="lazy"
                            />
                          </button>
                        </Tooltip>
                      )
                    })}

                    {extraHeroCount > 0 ? (
                      <button
                        type="button"
                        className="glh-char-hero-thumb-more"
                        onClick={() => handleTabChange('assets')}
                      >
                        +{extraHeroCount}
                      </button>
                    ) : null}
                  </div>
                ) : null}
              </>
            ) : (
              <div className="glh-char-hero-stage glh-char-hero-stage--empty">
                <span className="glh-char-hero-monogram" aria-hidden="true">
                  {buildCharacterMonogram(detail.name)}
                </span>
                <Text type="secondary" style={{ fontSize: 12.5, marginTop: 10 }}>
                  尚未绑定角色立绘
                </Text>
                <Button
                  size="small"
                  style={{ marginTop: 10 }}
                  icon={<ImagePlus size={13.5} strokeWidth={1.75} />}
                  onClick={() => setUploadModalOpen(true)}
                >
                  上传立绘素材
                </Button>
              </div>
            )}
          </div>

          {/* Right: Identity, Key Attributes & Visual Anchor */}
          <div className="glh-char-hero-info">
            <div className="glh-char-hero-badges">
              {detail.faction ? (
                <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
                  {detail.faction}
                </Tag>
              ) : null}
              {detail.folderPath ? (
                <Tag
                  variant="outlined"
                  icon={
                    <span className="glh-inline-icon" style={{ marginInlineEnd: 4 }}>
                      <Folder size={11.5} strokeWidth={1.75} />
                    </span>
                  }
                  style={{ marginInlineEnd: 0 }}
                >
                  {detail.folderPath}
                </Tag>
              ) : null}
            </div>

            <div className="glh-char-hero-title-block">
              <Title level={2} style={{ margin: 0, letterSpacing: '-0.02em' }}>
                {detail.name}
              </Title>
              {detail.aliases.length > 0 ? (
                <Text
                  type="secondary"
                  style={{ display: 'block', marginTop: 4, fontSize: 14 }}
                >
                  {detail.aliases.join(' · ')}
                </Text>
              ) : null}
            </div>

            {heroHighlights.length > 0 ? (
              <div className="glh-char-highlight-row">
                {heroHighlights.map((item) => (
                  <div key={item.rawKey} className="glh-char-highlight-pill">
                    <span className="glh-char-highlight-label">{item.label}</span>
                    <span className="glh-char-highlight-value">{item.value}</span>
                  </div>
                ))}
              </div>
            ) : null}

            <div className="glh-char-anchor-box">
              <div className="glh-char-anchor-head">
                <Space size={6} align="center">
                  <span
                    className="glh-inline-icon"
                    style={{ color: 'var(--glh-text-secondary)' }}
                  >
                    <Eye size={14} strokeWidth={1.75} />
                  </span>
                  <Text strong style={{ fontSize: 13 }}>
                    外貌与服饰视觉锚点
                  </Text>
                </Space>
                {detail.visualAnchor ? (
                  <Button
                    type="text"
                    size="small"
                    icon={
                      copiedAnchor ? (
                        <Check size={13} strokeWidth={1.75} />
                      ) : (
                        <Copy size={13} strokeWidth={1.75} />
                      )
                    }
                    onClick={() => void handleCopyVisualAnchor()}
                  >
                    {copiedAnchor ? '已复制' : '复制锚点'}
                  </Button>
                ) : null}
              </div>

              {detail.visualAnchor ? (
                <div className="glh-char-anchor-text">{detail.visualAnchor}</div>
              ) : (
                <Text type="secondary" style={{ fontSize: 13 }}>
                  暂未填写外貌与服饰视觉锚点，可在右上角「编辑资料」中补充，便于下游跨镜一致参考。
                </Text>
              )}
            </div>

            <div className="glh-char-hero-foot">
              <Space size={8} wrap>
                <button
                  type="button"
                  className="glh-char-metric-btn"
                  onClick={() => handleTabChange('assets')}
                >
                  <ImageIcon size={13.5} strokeWidth={1.75} />
                  <span>视觉素材 {detail.assetCount}</span>
                </button>
                <span className="glh-stat-pill">
                  <GitBranch size={13} strokeWidth={1.75} />
                  <span>人物关系 {detail.relationCount}</span>
                </span>
              </Space>

              <Text type="secondary" style={{ fontSize: 12 }}>
                更新于 {formatDateTime(detail.updatedAt)}
              </Text>
            </div>
          </div>
        </div>
      </section>

      {/* Bottom 3-Tab Editorial Dossier */}
      <div className="glh-char-tabs-wrap">
        <Tabs
          activeKey={activeTab}
          onChange={handleTabChange}
          size="large"
          items={[
            {
              key: 'profile',
              label: (
                <Space size={6} align="center">
                  <BookOpen size={15} strokeWidth={1.75} />
                  <span>角色档案</span>
                </Space>
              ),
              children: (
                <div className="glh-char-profile-grid">
                  {/* Left Main Reading Column */}
                  <div className="glh-char-profile-main">
                    <Card className="glh-card" styles={{ body: { padding: '20px 24px' } }}>
                      <div className="glh-panel-section-head">
                        <Space size={7} align="center">
                          <span
                            className="glh-inline-icon"
                            style={{ color: 'var(--glh-text-secondary)' }}
                          >
                            <BookOpen size={15} strokeWidth={1.75} />
                          </span>
                          <Title level={5} style={{ margin: 0 }}>
                            角色定位与背景简介
                          </Title>
                        </Space>
                      </div>

                      {detail.summary ? (
                        <div className="glh-char-prose-body">
                          <LoreContentRenderer
                            gameId={gameId}
                            content={detail.summary}
                            entityNameMap={entityNameMap}
                            onOpenEntity={handleNavigateEntity}
                            onOpenAsset={(aid) => setInspectAssetId(aid)}
                            onOpenDocument={(did) =>
                              navigate(
                                `/games/${encodeURIComponent(gameId)}/knowledge?docId=${encodeURIComponent(did)}`,
                              )
                            }
                          />
                        </div>
                      ) : (
                        <Text type="secondary">
                          暂未填写角色简介，点击右上角「编辑资料」补充背景与定位。
                        </Text>
                      )}
                    </Card>

                    <Card className="glh-card" styles={{ body: { padding: '20px 24px' } }}>
                      <div className="glh-panel-section-head">
                        <Space size={7} align="center">
                          <span
                            className="glh-inline-icon"
                            style={{ color: 'var(--glh-text-secondary)' }}
                          >
                            <MessageSquareQuote size={15} strokeWidth={1.75} />
                          </span>
                          <Title level={5} style={{ margin: 0 }}>
                            性格与口癖
                          </Title>
                        </Space>
                      </div>

                      {detail.personalitySpeech ? (
                        <PersonalitySpeechView
                          gameId={gameId}
                          content={detail.personalitySpeech}
                          entityNameMap={entityNameMap}
                          onOpenEntity={handleNavigateEntity}
                          onOpenAsset={(aid) => setInspectAssetId(aid)}
                        />
                      ) : (
                        <Text type="secondary">
                          暂未记录角色性格与口癖，可补充说话习惯、口头禅或代表台词。
                        </Text>
                      )}
                    </Card>

                    <Card className="glh-card" styles={{ body: { padding: '20px 24px' } }}>
                      <EntityRelationsPanel
                        gameId={gameId}
                        entity={detail}
                        allEntities={allEntities}
                        onRelationsChanged={handleDataMutated}
                        onNavigateEntity={handleNavigateEntity}
                      />
                    </Card>
                  </div>

                  {/* Right Structured Metadata Column */}
                  <div className="glh-char-profile-side">
                    <Card className="glh-card" styles={{ body: { padding: '18px 20px' } }}>
                      <div className="glh-panel-section-head">
                        <Text strong style={{ fontSize: 14 }}>
                          完整档案属性
                        </Text>
                        <Button
                          type="text"
                          size="small"
                          onClick={() => setEditDrawerOpen(true)}
                        >
                          编辑
                        </Button>
                      </div>

                      {extraEntries.length === 0 ? (
                        <div className="glh-extra-empty">
                          <Text type="secondary" style={{ fontSize: 12.5 }}>
                            暂无自定义扩展属性，可在「编辑资料」中自由添加职业、种族、CV 等键值对。
                          </Text>
                        </div>
                      ) : (
                        <Space orientation="vertical" size={14} style={{ width: '100%' }}>
                          {coreExtraEntries.length > 0 ? (
                            <Descriptions
                              bordered
                              size="small"
                              column={1}
                              styles={{
                                label: { width: 108, whiteSpace: 'nowrap' },
                              }}
                              items={coreExtraEntries.map((entry) => ({
                                key: entry.rawKey,
                                label: entry.isMapped ? (
                                  <Tooltip title={`原始字段：${entry.rawKey}`}>
                                    <span>{entry.label}</span>
                                  </Tooltip>
                                ) : (
                                  entry.label
                                ),
                                children: (
                                  <Text style={{ wordBreak: 'break-word' }}>
                                    {entry.displayValue}
                                  </Text>
                                ),
                              }))}
                            />
                          ) : null}

                          {technicalExtraEntries.length > 0 ? (
                            <div>
                              <Text
                                type="secondary"
                                style={{
                                  display: 'block',
                                  fontSize: 12,
                                  marginBottom: 8,
                                }}
                              >
                                数据与编号元信息
                              </Text>
                              <Descriptions
                                bordered
                                size="small"
                                column={1}
                                styles={{
                                  label: { width: 108, whiteSpace: 'nowrap' },
                                }}
                                items={technicalExtraEntries.map((entry) => ({
                                  key: entry.rawKey,
                                  label: entry.isMapped ? (
                                    <Tooltip title={`原始字段：${entry.rawKey}`}>
                                      <span>{entry.label}</span>
                                    </Tooltip>
                                  ) : (
                                    entry.label
                                  ),
                                  children: (
                                    <Text className="glh-mono" style={{ fontSize: 12.5 }}>
                                      {entry.displayValue}
                                    </Text>
                                  ),
                                }))}
                              />
                            </div>
                          ) : null}
                        </Space>
                      )}
                    </Card>

                    {previewAssets.length > 0 ? (
                      <Card className="glh-card" styles={{ body: { padding: '18px 20px' } }}>
                        <div className="glh-panel-section-head">
                          <Space size={6} align="center">
                            <Text strong style={{ fontSize: 14 }}>
                              视觉素材速览
                            </Text>
                            <span className="glh-stat-pill">{detail.assetCount}</span>
                          </Space>
                          <Button
                            type="text"
                            size="small"
                            icon={<ArrowRight size={13} strokeWidth={1.75} />}
                            iconPlacement="end"
                            onClick={() => handleTabChange('assets')}
                          >
                            全部素材
                          </Button>
                        </div>

                        <div className="glh-char-side-preview-grid">
                          {previewAssets.map((asset, idx) => (
                            <Tooltip
                              key={asset.assetId}
                              title={`${ASSET_ROLE_LABELS[asset.assetRole]} · ${asset.note || asset.originalName}`}
                            >
                              <button
                                type="button"
                                className="glh-char-side-preview-item"
                                onClick={() => {
                                  setHeroLightboxIndex(idx)
                                  setHeroLightboxOpen(true)
                                }}
                              >
                                <img
                                  src={asset.thumbUrl}
                                  alt={asset.originalName}
                                  loading="lazy"
                                />
                                <span className="glh-char-side-preview-role">
                                  {ASSET_ROLE_LABELS[asset.assetRole]}
                                </span>
                              </button>
                            </Tooltip>
                          ))}
                        </div>
                      </Card>
                    ) : null}

                    <div className="glh-meta-box">
                      <Space orientation="vertical" size={8} style={{ width: '100%' }}>
                        <div>
                          <Text
                            type="secondary"
                            style={{ display: 'block', fontSize: 12, marginBottom: 2 }}
                          >
                            不可变 UUID（API / MCP 寻址）
                          </Text>
                          <Text
                            code
                            copyable={{ text: detail.id }}
                            style={{ fontSize: 11.5 }}
                          >
                            {detail.id}
                          </Text>
                        </div>
                        {detail.refUri ? (
                          <div>
                            <Text
                              type="secondary"
                              style={{ display: 'block', fontSize: 12, marginBottom: 2 }}
                            >
                              站内引用 URI
                            </Text>
                            <Text
                              code
                              copyable={{ text: detail.refUri }}
                              style={{ fontSize: 11.5 }}
                            >
                              {detail.refUri}
                            </Text>
                          </div>
                        ) : null}
                        <div className="glh-meta-kv-row">
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            创建时间
                          </Text>
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            {formatDateTime(detail.createdAt)}
                          </Text>
                        </div>
                        <div className="glh-meta-kv-row">
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            最近更新
                          </Text>
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            {formatDateTime(detail.updatedAt)}
                          </Text>
                        </div>
                      </Space>
                    </div>
                  </div>
                </div>
              ),
            },
            {
              key: 'assets',
              label: (
                <Space size={6} align="center">
                  <ImageIcon size={15} strokeWidth={1.75} />
                  <span>视觉素材</span>
                  <span className="glh-stat-pill glh-mono">{detail.assetCount}</span>
                </Space>
              ),
              children: (
                <CharacterAssetsGallery
                  key={detail.id}
                  gameId={gameId}
                  character={detail}
                  onAssetsChanged={handleDataMutated}
                  onRequestUpload={() => setUploadModalOpen(true)}
                  onRequestPick={() => setPickerModalOpen(true)}
                  onOpenAssetDetail={(aid) => setInspectAssetId(aid)}
                />
              ),
            },
            {
              key: 'lore',
              label: (
                <Space size={6} align="center">
                  <FileText size={15} strokeWidth={1.75} />
                  <span>相关剧情与文档</span>
                </Space>
              ),
              children: (
                <CharacterRelatedLoreTab
                  key={detail.id}
                  gameId={gameId}
                  characterName={detail.name}
                  entityNameMap={entityNameMap}
                  onOpenEntity={handleNavigateEntity}
                  onOpenAsset={(aid) => setInspectAssetId(aid)}
                />
              ),
            },
          ]}
        />
      </div>

      {/* Hidden Lightbox for Hero Portrait Showcase */}
      {featuredAssets.length > 0 ? (
        <div style={{ display: 'none' }} aria-hidden="true">
          <Image.PreviewGroup
            items={featuredAssets.map((asset) => ({
              src: asset.fileUrl,
              alt: asset.note || asset.originalName,
            }))}
            preview={{
              open: heroLightboxOpen,
              current: heroLightboxIndex,
              onChange: (next) => setHeroLightboxIndex(next),
              onOpenChange: (vis) => {
                if (!vis) setHeroLightboxOpen(false)
              },
            }}
          />
        </div>
      ) : null}

      {/* Focused Edit Profile Drawer */}
      <CharacterFormDrawer
        gameId={gameId}
        open={editDrawerOpen}
        mode="edit"
        character={detail}
        allEntities={allEntities}
        factionSuggestions={factionSuggestions}
        onClose={() => setEditDrawerOpen(false)}
        onUpdated={handleUpdatedProfile}
      />

      {/* Upload & Auto-Bind Modal */}
      <AssetUploadModal
        gameId={gameId}
        open={uploadModalOpen}
        entities={allEntities}
        availableTags={availableTags}
        initialEntityId={detail.id}
        onClose={() => setUploadModalOpen(false)}
        onUploaded={async () => {
          await handleDataMutated()
        }}
      />

      {/* Pick Existing Assets from DAM Modal */}
      <EntityAssetPickerModal
        gameId={gameId}
        entity={detail}
        open={pickerModalOpen}
        onClose={() => setPickerModalOpen(false)}
        onBound={async ({ addedBindingCount, skippedCount }) => {
          message.success(
            skippedCount > 0
              ? `已关联 ${addedBindingCount} 张素材（跳过 ${skippedCount} 张已存在绑定）`
              : `已成功关联 ${addedBindingCount} 张素材`,
          )
          await handleDataMutated()
        }}
      />

      {/* Asset Detail Drawer for VLM Caption / Tags / Bindings Refinement */}
      <AssetDetailDrawer
        gameId={gameId}
        open={inspectAssetId !== null}
        assetId={inspectAssetId}
        entities={allEntities}
        availableTags={availableTags}
        onClose={() => setInspectAssetId(null)}
        onMutated={handleDataMutated}
        onDeleted={async () => {
          setInspectAssetId(null)
          await handleDataMutated()
        }}
      />

      {/* Delete Character Confirmation Modal */}
      <EntityDeleteModal
        entity={deleteModalOpen ? detail : null}
        onCancel={() => setDeleteModalOpen(false)}
        onConfirmDelete={handleConfirmDelete}
      />
    </div>
  )
}
