import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import {
  App as AntdApp,
  Button,
  Image,
  Input,
  Modal,
  Select,
  Space,
  Switch,
  Tag,
  Tooltip,
  Typography,
  Upload,
} from 'antd'
import {
  ExternalLink,
  FolderOpen,
  Image as ImageIcon,
  Pencil,
  Star,
  Unlink,
  Upload as UploadIcon,
} from 'lucide-react'
import { ApiError } from '../api/client'
import {
  ACCEPTED_IMAGE_EXTENSIONS,
  ASSET_ROLE_LIST,
  getAsset,
  getDefaultAssetRoleForEntityType,
  replaceAssetEntities,
  uploadAssets,
  type AssetEntityBindingInput,
} from '../api/assets'
import {
  ASSET_ROLE_LABELS,
  updateEntity,
  type AssetRole,
  type EntityBoundAssetItem,
  type EntityDetail,
} from '../api/entities'
import { getModelSettings } from '../api/settings'
import { EntityAssetPickerModal } from './EntityAssetPickerModal'

const { Text } = Typography

function formatDateTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', { hour12: false })
}

interface EntityAssetsPanelProps {
  gameId: string
  entity: EntityDetail
  onAssetsChanged: () => Promise<void>
}

export function EntityAssetsPanel({
  gameId,
  entity,
  onAssetsChanged,
}: EntityAssetsPanelProps) {
  const navigate = useNavigate()
  const { message } = AntdApp.useApp()

  const [uploadRole, setUploadRole] = useState<AssetRole>(() =>
    getDefaultAssetRoleForEntityType(entity.type),
  )
  const [autoVlm, setAutoVlm] = useState(false)
  const [vlmConfigured, setVlmConfigured] = useState<boolean | null>(null)
  const [uploading, setUploading] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    getModelSettings(controller.signal)
      .then((settings) => {
        if (!active) return
        setVlmConfigured(settings.vlm.isConfigured)
        if (!settings.vlm.isConfigured) {
          setAutoVlm(false)
        }
      })
      .catch(() => {
        if (!active) return
        setVlmConfigured(null)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [])
  const [pickerOpen, setPickerOpen] = useState(false)
  const [busyKey, setBusyKey] = useState<string | null>(null)

  // Modal state for editing a single bound asset's role & note for this entity.
  const [editingItem, setEditingItem] = useState<EntityBoundAssetItem | null>(null)
  const [editRole, setEditRole] = useState<AssetRole>('other')
  const [editNote, setEditNote] = useState('')
  const [savingEdit, setSavingEdit] = useState(false)

  // Track queued files for a single multi-file drag-drop batch.
  const pendingFilesRef = useRef<File[]>([])
  const flushScheduledRef = useRef(false)

  const roleOptions = useMemo(
    () =>
      ASSET_ROLE_LIST.map((role) => ({
        value: role,
        label: ASSET_ROLE_LABELS[role],
      })),
    [],
  )

  const flushUploadBatch = async () => {
    const batch = pendingFilesRef.current.splice(0, pendingFilesRef.current.length)
    flushScheduledRef.current = false
    if (batch.length === 0) return

    setUploading(true)
    try {
      const res = await uploadAssets(gameId, {
        files: batch,
        entityId: entity.id,
        assetRole: uploadRole,
        autoVlm,
      })

      const addedDuplicateBindings = res.items.filter(
        (item) => item.duplicate && item.bindingAdded,
      ).length
      const unchangedDuplicates = res.duplicateCount - addedDuplicateBindings

      if (res.failedCount > 0 && res.createdCount + res.duplicateCount === 0) {
        const firstErr = res.items.find((item) => item.status === 'failed')?.message
        message.error(firstErr ? `上传失败：${firstErr}` : '图片上传失败')
      } else {
        const parts: string[] = []
        if (res.createdCount > 0) parts.push(`新增 ${res.createdCount} 张`)
        if (addedDuplicateBindings > 0) {
          parts.push(`复用已有素材并关联 ${addedDuplicateBindings} 张`)
        }
        if (unchangedDuplicates > 0) {
          parts.push(`${unchangedDuplicates} 张已存在相同关联`)
        }
        if (res.failedCount > 0) parts.push(`失败 ${res.failedCount} 张`)
        const summaryText = parts.join('，')
        if (res.failedCount > 0) {
          message.warning(summaryText)
        } else if (res.createdCount === 0 && unchangedDuplicates > 0) {
          message.info(summaryText)
        } else {
          message.success(
            res.vlmJob
              ? `${summaryText}，已加入后台 VLM 打标队列`
              : summaryText,
          )
        }
        if (res.vlmWarning) {
          message.warning(res.vlmWarning)
        } else if (
          res.vectorSync &&
          ['unconfigured', 'dim_mismatch', 'error'].includes(res.vectorSync.status) &&
          res.vectorSync.message
        ) {
          message.warning(res.vectorSync.message)
        }
      }

      if (res.createdCount > 0 || addedDuplicateBindings > 0) {
        await onAssetsChanged()
      }
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '上传关联素材失败',
      )
    } finally {
      setUploading(false)
    }
  }

  const handleToggleCover = async (asset: EntityBoundAssetItem) => {
    const isExplicitCover = entity.coverAssetId === asset.assetId
    const opKey = `cover:${asset.assetId}`
    setBusyKey(opKey)
    try {
      await updateEntity(gameId, entity.id, {
        coverAssetId: isExplicitCover ? null : asset.assetId,
      })
      message.success(
        isExplicitCover ? '已取消显式封面（将按默认立绘自动回退）' : '已设为当前实体封面',
      )
      await onAssetsChanged()
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '更新封面失败',
      )
    } finally {
      setBusyKey(null)
    }
  }

  const handleUnbind = async (asset: EntityBoundAssetItem) => {
    const opKey = `unbind:${asset.assetId}:${asset.assetRole}`
    setBusyKey(opKey)
    try {
      // Fetch full asset bindings first so unbinding this entity never affects other entities!
      const fullAsset = await getAsset(gameId, asset.assetId)
      const nextBindings: AssetEntityBindingInput[] = fullAsset.entities
        .filter(
          (b) => !(b.entityId === entity.id && b.assetRole === asset.assetRole),
        )
        .map((b, idx) => ({
          entityId: b.entityId,
          assetRole: b.assetRole,
          note: b.note,
          sortOrder: idx,
        }))
      await replaceAssetEntities(gameId, asset.assetId, nextBindings)
      message.success('已解除该素材与当前实体的关联（原素材保留在素材库中）')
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
          !(b.entityId === entity.id && b.assetRole === editingItem.assetRole) &&
          b.entityId === entity.id &&
          b.assetRole === editRole,
      )
      if (conflict) {
        message.error('当前实体已以相同用途绑定了该素材')
        return
      }
      const nextBindings: AssetEntityBindingInput[] = fullAsset.entities.map(
        (b, idx) => {
          if (b.entityId === entity.id && b.assetRole === editingItem.assetRole) {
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
      message.success('已更新关联用途与备注')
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

  return (
    <div className="glh-drawer-assets-col">
      <div className="glh-panel-section-head">
        <Space size={6} align="center">
          <span className="glh-inline-icon" style={{ color: 'var(--glh-text-secondary)' }}>
            <ImageIcon size={15} strokeWidth={1.75} />
          </span>
          <Text strong style={{ fontSize: 14 }}>
            关联视觉素材
          </Text>
          <span className="glh-stat-pill">{entity.assetCount}</span>
        </Space>

        <Button
          size="small"
          icon={<FolderOpen size={13} strokeWidth={1.75} />}
          onClick={() => setPickerOpen(true)}
        >
          从素材库挑选
        </Button>
      </div>

      {/* Inline drag-and-drop upload bound to this entity */}
      <div className="glh-entity-upload-box">
        <div className="glh-entity-upload-role-row">
          <Text type="secondary" style={{ fontSize: 12 }}>
            上传默认用途
          </Text>
          <Select
            size="small"
            style={{ width: 132 }}
            disabled={uploading}
            value={uploadRole}
            options={roleOptions}
            onChange={(val) => setUploadRole(val)}
          />
        </div>
        <div className="glh-entity-upload-role-row">
          <Tooltip
            title={
              vlmConfigured === false
                ? '请先在「模型与系统设置」配置 VLM 模型'
                : '上传完成后后台自动执行 VLM 视觉打标并入库向量'
            }
          >
            <Text type="secondary" style={{ fontSize: 12 }}>
              上传后自动打标（VLM）
            </Text>
          </Tooltip>
          <Switch
            size="small"
            checked={autoVlm}
            disabled={uploading || vlmConfigured === false}
            onChange={(checked) => setAutoVlm(checked)}
            aria-label="实体抽屉上传后自动打标"
          />
        </div>
        <Upload.Dragger
          multiple
          accept={ACCEPTED_IMAGE_EXTENSIONS}
          showUploadList={false}
          disabled={uploading}
          beforeUpload={(file) => {
            pendingFilesRef.current.push(file)
            if (!flushScheduledRef.current) {
              flushScheduledRef.current = true
              window.setTimeout(() => {
                void flushUploadBatch()
              }, 0)
            }
            return false
          }}
        >
          <div className="glh-entity-dragger-inner">
            <UploadIcon size={16} strokeWidth={1.75} />
            <Text strong style={{ fontSize: 12.5 }}>
              {uploading ? '正在上传并生成缩略图...' : '拖拽或点击图片直接上传并绑定'}
            </Text>
            <Text type="secondary" style={{ fontSize: 11.5 }}>
              重复图片将自动复用已有素材并补齐绑定
            </Text>
          </div>
        </Upload.Dragger>
      </div>

      {entity.assets.length > 0 ? (
        <Image.PreviewGroup>
          <div className="glh-drawer-asset-grid">
            {entity.assets.map((asset) => {
              const isExplicitCover = entity.coverAssetId === asset.assetId
              const isEffectiveCover = entity.effectiveCoverAssetId === asset.assetId
              const coverKey = `cover:${asset.assetId}`
              const unbindKey = `unbind:${asset.assetId}:${asset.assetRole}`

              return (
                <div
                  key={`${asset.assetId}-${asset.assetRole}`}
                  className="glh-drawer-asset-card"
                >
                  <div className="glh-drawer-asset-thumb">
                    <Image
                      src={asset.thumbUrl}
                      alt={asset.originalName}
                      preview={{ src: asset.fileUrl }}
                      style={{ width: '100%', height: '100%', objectFit: 'cover' }}
                    />
                  </div>
                  <div className="glh-drawer-asset-meta">
                    <Space size={4} wrap>
                      <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                        {ASSET_ROLE_LABELS[asset.assetRole]}
                      </Tag>
                      {isExplicitCover ? (
                        <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                          封面
                        </Tag>
                      ) : isEffectiveCover ? (
                        <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                          默认封面
                        </Tag>
                      ) : null}
                    </Space>
                    <Tooltip title={asset.note || asset.vlmCaption || asset.originalName}>
                      <Text
                        type="secondary"
                        ellipsis
                        style={{ fontSize: 11.5, display: 'block', marginTop: 4 }}
                      >
                        {asset.note || asset.vlmCaption || asset.originalName}
                      </Text>
                    </Tooltip>

                    <div className="glh-drawer-asset-actions">
                      <Tooltip title={isExplicitCover ? '取消显式封面' : '设为实体封面'}>
                        <Button
                          type="text"
                          size="small"
                          loading={busyKey === coverKey}
                          disabled={busyKey !== null && busyKey !== coverKey}
                          aria-label={`切换 ${asset.originalName} 实体封面`}
                          icon={
                            <Star
                              size={12.5}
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
                          aria-label={`编辑 ${asset.originalName} 用途`}
                          icon={<Pencil size={12.5} strokeWidth={1.75} />}
                          onClick={() => {
                            setEditingItem(asset)
                            setEditRole(asset.assetRole)
                            setEditNote(asset.note)
                          }}
                        />
                      </Tooltip>
                      <Tooltip title="在视觉素材库中查看">
                        <Button
                          type="text"
                          size="small"
                          aria-label={`在素材库查看 ${asset.originalName}`}
                          icon={<ExternalLink size={12.5} strokeWidth={1.75} />}
                          onClick={() =>
                            navigate(
                              `/games/${encodeURIComponent(gameId)}/assets?assetId=${encodeURIComponent(asset.assetId)}`,
                            )
                          }
                        />
                      </Tooltip>
                      <Tooltip title="解除关联">
                        <Button
                          type="text"
                          size="small"
                          danger
                          loading={busyKey === unbindKey}
                          disabled={busyKey !== null && busyKey !== unbindKey}
                          aria-label={`解除 ${asset.originalName} 关联`}
                          icon={<Unlink size={12.5} strokeWidth={1.75} />}
                          onClick={() => void handleUnbind(asset)}
                        />
                      </Tooltip>
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        </Image.PreviewGroup>
      ) : (
        <div className="glh-extra-empty" style={{ textAlign: 'center', padding: '14px 12px' }}>
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            尚未绑定立绘或参考图，可直接拖入上方上传区，或点击「从素材库挑选」挂载已有素材。
          </Text>
        </div>
      )}

      <div className="glh-meta-box" style={{ marginTop: 'auto' }}>
        <Space orientation="vertical" size={8} style={{ width: '100%' }}>
          <div>
            <Text type="secondary" style={{ display: 'block', fontSize: 12, marginBottom: 2 }}>
              实体不可变 UUID（API / MCP 寻址）
            </Text>
            <Text code copyable={{ text: entity.id }} style={{ fontSize: 11.5 }}>
              {entity.id}
            </Text>
          </div>
          <div className="glh-meta-kv-row">
            <Text type="secondary" style={{ fontSize: 12 }}>
              创建时间
            </Text>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {formatDateTime(entity.createdAt)}
            </Text>
          </div>
          <div className="glh-meta-kv-row">
            <Text type="secondary" style={{ fontSize: 12 }}>
              最近更新
            </Text>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {formatDateTime(entity.updatedAt)}
            </Text>
          </div>
        </Space>
      </div>

      <EntityAssetPickerModal
        gameId={gameId}
        entity={entity}
        open={pickerOpen}
        onClose={() => setPickerOpen(false)}
        onBound={async ({ addedBindingCount, skippedCount }) => {
          message.success(
            skippedCount > 0
              ? `已关联 ${addedBindingCount} 张素材（跳过 ${skippedCount} 张已存在绑定）`
              : `已成功关联 ${addedBindingCount} 张素材`,
          )
          await onAssetsChanged()
        }}
      />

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
              options={roleOptions}
              onChange={(val) => setEditRole(val)}
            />
          </div>
          <div>
            <Text style={{ display: 'block', marginBottom: 6 }}>关联备注（可选）</Text>
            <Input
              disabled={savingEdit}
              maxLength={500}
              placeholder="例如：立绘正面 / 战损差分"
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
