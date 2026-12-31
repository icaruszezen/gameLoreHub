import { useEffect, useMemo, useRef, useState } from 'react'
import {
  App as AntdApp,
  Button,
  Empty,
  Image,
  Input,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import {
  FolderOpen,
  ImagePlus,
  Maximize2,
  Pencil,
  Search,
  SlidersHorizontal,
  Star,
  Unlink,
} from 'lucide-react'
import { ApiError } from '../api/client'
import {
  ASSET_ROLE_LIST,
  getAsset,
  replaceAssetEntities,
  VLM_STATUS_LABELS,
  type AssetEntityBindingInput,
} from '../api/assets'
import {
  ASSET_ROLE_LABELS,
  updateEntity,
  type AssetRole,
  type EntityBoundAssetItem,
  type EntityDetail,
} from '../api/entities'

const { Text } = Typography

type RoleFilter = 'all' | AssetRole

const ROLE_DISPLAY_ORDER: readonly AssetRole[] = [
  'default_portrait',
  'three_view',
  'expression',
  'battle_damaged',
  'cg_screenshot',
  'scene_ref',
  'prop_ref',
  'other',
] as const

interface IndexedAsset {
  asset: EntityBoundAssetItem
  flatIndex: number
}

function estimateMasonryWeight(asset: EntityBoundAssetItem): number {
  const w = asset.width || 400
  const h = asset.height || 300
  const isSmallIcon = w <= 260 && h <= 260
  if (isSmallIcon) {
    return 0.78
  }
  const ratio = h / w
  if (ratio > 2.2) {
    return 1.65
  }
  return Math.max(0.55, Math.min(1.6, ratio)) + 0.36
}

function resolveColumnCount(width: number): number {
  if (width >= 1080) return 4
  if (width >= 760) return 3
  if (width >= 480) return 2
  return 1
}

export interface CharacterAssetsGalleryProps {
  gameId: string
  character: EntityDetail
  onAssetsChanged: () => Promise<void>
  onRequestUpload: () => void
  onRequestPick: () => void
  onOpenAssetDetail: (assetId: string) => void
}

export function CharacterAssetsGallery({
  gameId,
  character,
  onAssetsChanged,
  onRequestUpload,
  onRequestPick,
  onOpenAssetDetail,
}: CharacterAssetsGalleryProps) {
  const { message } = AntdApp.useApp()

  const [roleFilter, setRoleFilter] = useState<RoleFilter>('all')
  const [keyword, setKeyword] = useState('')
  const [busyKey, setBusyKey] = useState<string | null>(null)

  // Responsive masonry column measurement
  const containerRef = useRef<HTMLDivElement | null>(null)
  const [columnCount, setColumnCount] = useState<number>(3)

  // High-res lightbox state
  const [lightboxOpen, setLightboxOpen] = useState(false)
  const [lightboxIndex, setLightboxIndex] = useState(0)

  // Edit role/note modal state
  const [editingItem, setEditingItem] = useState<EntityBoundAssetItem | null>(null)
  const [editRole, setEditRole] = useState<AssetRole>('other')
  const [editNote, setEditNote] = useState('')
  const [savingEdit, setSavingEdit] = useState(false)

  useEffect(() => {
    const el = containerRef.current
    if (!el) return
    const updateCols = () => {
      const width = el.clientWidth
      if (width <= 0) return
      setColumnCount(resolveColumnCount(width))
    }
    updateCols()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => updateCols())
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  // Compute counts per role present on this character.
  const roleCounts = useMemo(() => {
    const counts = new Map<AssetRole, number>()
    for (const asset of character.assets) {
      counts.set(asset.assetRole, (counts.get(asset.assetRole) ?? 0) + 1)
    }
    return counts
  }, [character.assets])

  // Ensure roleFilter resets cleanly if the selected role no longer exists.
  const effectiveRoleFilter: RoleFilter =
    roleFilter === 'all' || (roleCounts.get(roleFilter) ?? 0) > 0
      ? roleFilter
      : 'all'

  const roleFilterOptions = useMemo(() => {
    const opts: Array<{ value: RoleFilter; label: string }> = [
      { value: 'all', label: `全部 ${character.assets.length}` },
    ]
    for (const role of ROLE_DISPLAY_ORDER) {
      const count = roleCounts.get(role) ?? 0
      if (count > 0) {
        opts.push({
          value: role,
          label: `${ASSET_ROLE_LABELS[role]} ${count}`,
        })
      }
    }
    return opts
  }, [character.assets.length, roleCounts])

  const filteredAssets = useMemo(() => {
    const q = keyword.trim().toLowerCase()
    return character.assets.filter((asset) => {
      if (effectiveRoleFilter !== 'all' && asset.assetRole !== effectiveRoleFilter) {
        return false
      }
      if (!q) return true
      const haystacks = [
        asset.originalName,
        asset.note,
        asset.vlmCaption,
        ASSET_ROLE_LABELS[asset.assetRole],
        ...asset.tags,
      ]
      return haystacks.some((text) => text.toLowerCase().includes(q))
    })
  }, [character.assets, effectiveRoleFilter, keyword])

  // Shortest-column balanced masonry distribution with deterministic reading order.
  const masonryColumns = useMemo<IndexedAsset[][]>(() => {
    const cols: IndexedAsset[][] = Array.from({ length: columnCount }, () => [])
    const heights = new Array<number>(columnCount).fill(0)

    filteredAssets.forEach((asset, flatIndex) => {
      let shortestCol = 0
      for (let i = 1; i < columnCount; i += 1) {
        if (heights[i] < heights[shortestCol]) {
          shortestCol = i
        }
      }
      cols[shortestCol].push({ asset, flatIndex })
      heights[shortestCol] += estimateMasonryWeight(asset)
    })

    return cols
  }, [columnCount, filteredAssets])

  const roleSelectOptions = useMemo(
    () =>
      ASSET_ROLE_LIST.map((role) => ({
        value: role,
        label: ASSET_ROLE_LABELS[role],
      })),
    [],
  )

  const handleToggleCover = async (asset: EntityBoundAssetItem) => {
    const isExplicitCover = character.coverAssetId === asset.assetId
    const opKey = `cover:${asset.assetId}`
    setBusyKey(opKey)
    try {
      await updateEntity(gameId, character.id, {
        coverAssetId: isExplicitCover ? null : asset.assetId,
      })
      message.success(
        isExplicitCover ? '已取消显式封面（将按默认立绘自动回退）' : '已设为当前角色封面',
      )
      await onAssetsChanged()
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '更新角色封面失败',
      )
    } finally {
      setBusyKey(null)
    }
  }

  const handleUnbind = async (asset: EntityBoundAssetItem) => {
    const opKey = `unbind:${asset.assetId}:${asset.assetRole}`
    setBusyKey(opKey)
    try {
      const fullAsset = await getAsset(gameId, asset.assetId)
      const nextBindings: AssetEntityBindingInput[] = fullAsset.entities
        .filter(
          (b) => !(b.entityId === character.id && b.assetRole === asset.assetRole),
        )
        .map((b, idx) => ({
          entityId: b.entityId,
          assetRole: b.assetRole,
          note: b.note,
          sortOrder: idx,
        }))
      await replaceAssetEntities(gameId, asset.assetId, nextBindings)
      message.success('已解除该素材与当前角色的关联（原素材保留在素材库中）')
      await onAssetsChanged()
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '解除素材关联失败',
      )
    } finally {
      setBusyKey(null)
    }
  }

  const handleSaveEditBinding = async () => {
    if (!editingItem) return
    setSavingEdit(true)
    try {
      const fullAsset = await getAsset(gameId, editingItem.assetId)
      const conflict = fullAsset.entities.some(
        (b) =>
          !(b.entityId === character.id && b.assetRole === editingItem.assetRole) &&
          b.entityId === character.id &&
          b.assetRole === editRole,
      )
      if (conflict) {
        message.error('当前角色已以相同用途绑定了该素材')
        return
      }
      const nextBindings: AssetEntityBindingInput[] = fullAsset.entities.map(
        (b, idx) => {
          if (b.entityId === character.id && b.assetRole === editingItem.assetRole) {
            return {
              entityId: b.entityId,
              assetRole: editRole,
              note: editNote.trim(),
              sortOrder: idx,
            }
          }
          return {
            entityId: b.entityId,
            assetRole: b.assetRole,
            note: b.note,
            sortOrder: idx,
          }
        },
      )
      await replaceAssetEntities(gameId, editingItem.assetId, nextBindings)
      message.success('已更新素材关联用途与备注')
      setEditingItem(null)
      await onAssetsChanged()
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '更新素材关联失败',
      )
    } finally {
      setSavingEdit(false)
    }
  }

  const openLightboxAt = (index: number) => {
    setLightboxIndex(index)
    setLightboxOpen(true)
  }

  return (
    <div className="glh-char-assets-tab">
      <div className="glh-char-assets-toolbar">
        <div className="glh-entities-segmented-wrap">
          {roleFilterOptions.length > 1 ? (
            <Segmented<RoleFilter>
              value={effectiveRoleFilter}
              options={roleFilterOptions}
              onChange={(val) => setRoleFilter(val)}
            />
          ) : (
            <Text type="secondary" style={{ fontSize: 13 }}>
              共 {character.assets.length} 张关联视觉素材
            </Text>
          )}
        </div>

        <div className="glh-entities-filter-controls">
          {character.assets.length > 0 ? (
            <Input
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="筛选文件名、备注、标签或画面描述..."
              allowClear
              prefix={
                <span
                  className="glh-inline-icon"
                  style={{ color: 'var(--glh-text-tertiary)' }}
                >
                  <Search size={14} strokeWidth={1.75} />
                </span>
              }
              style={{ width: 240 }}
            />
          ) : null}

          <Button
            icon={<FolderOpen size={14} strokeWidth={1.75} />}
            onClick={onRequestPick}
          >
            从素材库挑选
          </Button>
          <Button
            type="primary"
            icon={<ImagePlus size={14} strokeWidth={1.75} />}
            onClick={onRequestUpload}
          >
            上传并绑定
          </Button>
        </div>
      </div>

      {character.assets.length === 0 ? (
        <div className="glh-card" style={{ padding: '44px 24px' }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Space orientation="vertical" size={4}>
                <Text strong>「{character.name}」还没有绑定视觉素材</Text>
                <Text type="secondary">
                  上传角色立绘、三视图、表情差分或剧情 CG，也可以直接从当前游戏的素材库挑选挂载。
                </Text>
              </Space>
            }
          >
            <Space size={8}>
              <Button
                icon={<FolderOpen size={14} strokeWidth={1.75} />}
                onClick={onRequestPick}
              >
                从素材库挑选
              </Button>
              <Button
                type="primary"
                icon={<ImagePlus size={14} strokeWidth={1.75} />}
                onClick={onRequestUpload}
              >
                上传第一张素材
              </Button>
            </Space>
          </Empty>
        </div>
      ) : filteredAssets.length === 0 ? (
        <div className="glh-card" style={{ padding: '32px 24px' }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="当前筛选条件下没有匹配的视觉素材"
          >
            <Button
              onClick={() => {
                setRoleFilter('all')
                setKeyword('')
              }}
            >
              清空筛选
            </Button>
          </Empty>
        </div>
      ) : (
        <div ref={containerRef} className="glh-masonry-grid">
          {masonryColumns.map((colItems, colIdx) => (
            <div key={colIdx} className="glh-masonry-column">
              {colItems.map(({ asset, flatIndex }) => {
                const isExplicitCover = character.coverAssetId === asset.assetId
                const isEffectiveCover =
                  character.effectiveCoverAssetId === asset.assetId
                const isSmallIcon =
                  asset.width > 0 &&
                  asset.height > 0 &&
                  asset.width <= 260 &&
                  asset.height <= 260
                const isTallStrip =
                  asset.width > 0 && asset.height / asset.width > 2.2
                const coverKey = `cover:${asset.assetId}`
                const unbindKey = `unbind:${asset.assetId}:${asset.assetRole}`
                const captionText = asset.note || asset.vlmCaption

                return (
                  <article
                    key={`${asset.assetId}-${asset.assetRole}`}
                    className="glh-masonry-card"
                  >
                    <div
                      className={`glh-masonry-media${isSmallIcon ? ' glh-masonry-media--icon' : ''}${isTallStrip ? ' glh-masonry-media--tall' : ''}`}
                      role="button"
                      tabIndex={0}
                      aria-label={`高清灯箱预览 ${asset.originalName}`}
                      onClick={() => openLightboxAt(flatIndex)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault()
                          openLightboxAt(flatIndex)
                        }
                      }}
                    >
                      <img
                        src={asset.thumbUrl}
                        alt={asset.note || asset.originalName}
                        loading="lazy"
                        className="glh-masonry-img"
                        style={
                          isSmallIcon
                            ? {
                                width: 'auto',
                                maxWidth: `min(100%, ${Math.max(asset.width, 120)}px)`,
                                height: 'auto',
                              }
                            : undefined
                        }
                      />

                      <span className="glh-masonry-res-badge glh-mono">
                        {asset.width}×{asset.height}
                      </span>

                      <Tooltip title="无损大图灯箱预览">
                        <button
                          type="button"
                          className="glh-masonry-zoom-btn"
                          aria-label={`灯箱查看 ${asset.originalName}`}
                          onClick={(e) => {
                            e.stopPropagation()
                            openLightboxAt(flatIndex)
                          }}
                        >
                          <Maximize2 size={13} strokeWidth={1.75} />
                        </button>
                      </Tooltip>
                    </div>

                    <div className="glh-masonry-body">
                      <div className="glh-masonry-tags-row">
                        <Space size={4} wrap>
                          <Tag
                            variant="outlined"
                            style={{ marginInlineEnd: 0, fontSize: 11.5 }}
                          >
                            {ASSET_ROLE_LABELS[asset.assetRole]}
                          </Tag>
                          {isExplicitCover ? (
                            <Tag
                              variant="outlined"
                              style={{
                                marginInlineEnd: 0,
                                fontSize: 11.5,
                                fontWeight: 500,
                              }}
                            >
                              角色封面
                            </Tag>
                          ) : isEffectiveCover ? (
                            <Tag
                              variant="outlined"
                              style={{ marginInlineEnd: 0, fontSize: 11.5 }}
                            >
                              默认封面
                            </Tag>
                          ) : null}
                        </Space>
                      </div>

                      {captionText ? (
                        <Tooltip title={captionText}>
                          <p className="glh-masonry-caption">{captionText}</p>
                        </Tooltip>
                      ) : (
                        <Text
                          type="secondary"
                          ellipsis={{ tooltip: asset.originalName }}
                          style={{
                            display: 'block',
                            fontSize: 12,
                            marginTop: 6,
                          }}
                        >
                          {asset.originalName}
                        </Text>
                      )}

                      {asset.tags.length > 0 ? (
                        <div className="glh-masonry-subtags">
                          {asset.tags.slice(0, 3).map((tag) => (
                            <span key={tag} className="glh-sp-source-chip">
                              {tag}
                            </span>
                          ))}
                          {asset.tags.length > 3 ? (
                            <span className="glh-sp-source-chip">
                              +{asset.tags.length - 3}
                            </span>
                          ) : null}
                        </div>
                      ) : null}

                      <div className="glh-masonry-footer">
                        <Text
                          type="secondary"
                          style={{ fontSize: 11.5 }}
                          ellipsis={{ tooltip: `VLM 状态：${VLM_STATUS_LABELS[asset.vlmStatus]}` }}
                        >
                          {asset.vlmStatus === 'done'
                            ? '已语义打标'
                            : VLM_STATUS_LABELS[asset.vlmStatus]}
                        </Text>

                        <Space size={2}>
                          <Tooltip
                            title={isExplicitCover ? '取消显式封面' : '设为角色封面'}
                          >
                            <Button
                              type="text"
                              size="small"
                              loading={busyKey === coverKey}
                              disabled={busyKey !== null && busyKey !== coverKey}
                              aria-label={`切换 ${asset.originalName} 角色封面`}
                              icon={
                                <Star
                                  size={13}
                                  strokeWidth={1.75}
                                  fill={isExplicitCover ? 'currentColor' : 'none'}
                                />
                              }
                              onClick={() => void handleToggleCover(asset)}
                            />
                          </Tooltip>
                          <Tooltip title="编辑用途与备注">
                            <Button
                              type="text"
                              size="small"
                              disabled={busyKey !== null}
                              aria-label={`编辑 ${asset.originalName} 用途与备注`}
                              icon={<Pencil size={13} strokeWidth={1.75} />}
                              onClick={() => {
                                setEditingItem(asset)
                                setEditRole(asset.assetRole)
                                setEditNote(asset.note)
                              }}
                            />
                          </Tooltip>
                          <Tooltip title="精修 VLM 画面描述与标签">
                            <Button
                              type="text"
                              size="small"
                              aria-label={`打开 ${asset.originalName} 素材详情`}
                              icon={<SlidersHorizontal size={13} strokeWidth={1.75} />}
                              onClick={() => onOpenAssetDetail(asset.assetId)}
                            />
                          </Tooltip>
                          <Popconfirm
                            title="解除该素材与当前角色的关联？"
                            description="原素材仍会保留在视觉素材库中。"
                            okText="解除关联"
                            cancelText="取消"
                            okButtonProps={{ danger: true }}
                            onConfirm={() => void handleUnbind(asset)}
                          >
                            <Tooltip title="解除关联">
                              <Button
                                type="text"
                                size="small"
                                danger
                                loading={busyKey === unbindKey}
                                disabled={busyKey !== null && busyKey !== unbindKey}
                                aria-label={`解除 ${asset.originalName} 关联`}
                                icon={<Unlink size={13} strokeWidth={1.75} />}
                              />
                            </Tooltip>
                          </Popconfirm>
                        </Space>
                      </div>
                    </div>
                  </article>
                )
              })}
            </div>
          ))}
        </div>
      )}

      {/* Hidden high-res lightbox for currently filtered assets */}
      {filteredAssets.length > 0 ? (
        <div style={{ display: 'none' }} aria-hidden="true">
          <Image.PreviewGroup
            items={filteredAssets.map((asset) => ({
              src: asset.fileUrl,
              alt: asset.note || asset.originalName,
            }))}
            preview={{
              open: lightboxOpen,
              current: lightboxIndex,
              onChange: (next) => setLightboxIndex(next),
              onOpenChange: (vis) => {
                if (!vis) setLightboxOpen(false)
              },
            }}
          />
        </div>
      ) : null}

      <Modal
        title="编辑素材关联用途与备注"
        open={editingItem !== null}
        width={420}
        destroyOnHidden
        okText="保存"
        cancelText="取消"
        confirmLoading={savingEdit}
        onOk={() => void handleSaveEditBinding()}
        onCancel={() => {
          if (!savingEdit) setEditingItem(null)
        }}
      >
        <Space orientation="vertical" size={12} style={{ width: '100%', marginTop: 8 }}>
          <div>
            <Text style={{ display: 'block', marginBottom: 6 }}>用途标签</Text>
            <Select
              style={{ width: '100%' }}
              disabled={savingEdit}
              value={editRole}
              options={roleSelectOptions}
              onChange={(val) => setEditRole(val)}
            />
          </div>
          <div>
            <Text style={{ display: 'block', marginBottom: 6 }}>关联备注（可选）</Text>
            <Input
              disabled={savingEdit}
              maxLength={500}
              placeholder="例如：全身立绘 / 表情差分 / 主线插画"
              value={editNote}
              onChange={(e) => setEditNote(e.target.value)}
              onPressEnter={() => void handleSaveEditBinding()}
            />
          </div>
        </Space>
      </Modal>
    </div>
  )
}
