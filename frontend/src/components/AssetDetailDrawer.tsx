import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import {
  Alert,
  App as AntdApp,
  Button,
  Divider,
  Drawer,
  Form,
  Image,
  Input,
  Select,
  Skeleton,
  Space,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import {
  Check,
  ExternalLink,
  Link2,
  Pencil,
  Plus,
  RotateCcw,
  RotateCw,
  Save,
  ScanEye,
  Star,
  Trash2,
  Unlink,
  X,
} from 'lucide-react'
import { ApiError } from '../api/client'
import {
  ASSET_ROLE_LIST,
  deleteAsset,
  formatFileSize,
  getAsset,
  getDefaultAssetRoleForEntityType,
  replaceAssetEntities,
  updateAsset,
  VLM_CAPTION_SOURCE_LABELS,
  VLM_STATUS_LABELS,
  type AssetDetail,
  type AssetEntityBindingInput,
  type AssetEntityBindingItem,
  type VectorSyncResult,
} from '../api/assets'
import { triggerVlmBatch } from '../api/jobs'
import {
  ASSET_ROLE_LABELS,
  ENTITY_TYPE_CONFIG,
  updateEntity,
  type AssetRole,
  type EntityListItem,
} from '../api/entities'
import { EntityAvatarThumb } from './EntityCover'
import { useGames } from '../context/gamesContext'
import { buildEntityTargetPath } from '../navigation/gameModules'

const { Text } = Typography

function formatDateTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', { hour12: false })
}

interface MetadataFormValues {
  originalName: string
  tags?: string[]
  vlmCaption?: string
}

interface AssetDetailDrawerProps {
  gameId: string
  open: boolean
  assetId: string | null
  entities: EntityListItem[]
  availableTags: string[]
  onClose: () => void
  onMutated: () => Promise<void> | void
  onDeleted: (deletedId: string) => Promise<void> | void
}

interface AssetDrawerBodyProps {
  gameId: string
  assetId: string
  entities: EntityListItem[]
  availableTags: string[]
  isDirty: boolean
  onDirtyChange: (dirty: boolean) => void
  onBusyChange: (busy: boolean) => void
  onTitleChange: (title: string) => void
  onMutated: () => Promise<void> | void
  onDeleted: (deletedId: string) => Promise<void> | void
  onRequestNavigateEntity: (entityId: string, entityType: AssetEntityBindingItem['entity']['type']) => void
  saveRef: React.MutableRefObject<(() => Promise<void>) | null>
  deleteRef: React.MutableRefObject<(() => void) | null>
}

function AssetDrawerBody({
  gameId,
  assetId,
  entities,
  availableTags,
  isDirty,
  onDirtyChange,
  onBusyChange,
  onTitleChange,
  onMutated,
  onDeleted,
  onRequestNavigateEntity,
  saveRef,
  deleteRef,
}: AssetDrawerBodyProps) {
  const navigate = useNavigate()
  const { message, modal } = AntdApp.useApp()
  const { updateGame } = useGames()
  const [form] = Form.useForm<MetadataFormValues>()

  const [detail, setDetail] = useState<AssetDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reloadTick, setReloadTick] = useState(0)

  const [savingMeta, setSavingMeta] = useState(false)
  const [metaError, setMetaError] = useState<string | null>(null)
  const [mutatingBinding, setMutatingBinding] = useState(false)
  const [togglingGameCover, setTogglingGameCover] = useState(false)
  const [coverLoadingEntityId, setCoverLoadingEntityId] = useState<string | null>(null)
  const [triggeringVlm, setTriggeringVlm] = useState(false)
  const [lastVectorSync, setLastVectorSync] = useState<VectorSyncResult | null>(null)
  const isDirtyRef = useRef(isDirty)

  useEffect(() => {
    isDirtyRef.current = isDirty
  }, [isDirty])

  // Inline add-binding form state.
  const [newEntityId, setNewEntityId] = useState<string | null>(null)
  const [newRole, setNewRole] = useState<AssetRole>('default_portrait')
  const [newNote, setNewNote] = useState('')
  const [bindingError, setBindingError] = useState<string | null>(null)

  // Inline edit-binding state keyed by `${entityId}:${assetRole}`.
  const [editingKey, setEditingKey] = useState<string | null>(null)
  const [editRole, setEditRole] = useState<AssetRole>('other')
  const [editNote, setEditNote] = useState('')

  const syncFormFromDetail = useCallback(
    (item: AssetDetail) => {
      form.setFieldsValue({
        originalName: item.originalName,
        tags: item.tags,
        vlmCaption: item.vlmCaption,
      })
      onDirtyChange(false)
      setMetaError(null)
    },
    [form, onDirtyChange],
  )

  useEffect(() => {
    const controller = new AbortController()
    let active = true

    getAsset(gameId, assetId, controller.signal)
      .then((fetched) => {
        if (!active) return
        setDetail(fetched)
        setLoadError(null)
        setLoading(false)
        syncFormFromDetail(fetched)
        onTitleChange(fetched.originalName)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        setLoadError(
          err instanceof ApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : '加载素材详情失败',
        )
        setLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [assetId, gameId, onTitleChange, reloadTick, syncFormFromDetail])

  const entityOptions = useMemo(
    () =>
      entities.map((item) => ({
        value: item.id,
        label: `${item.name}（${ENTITY_TYPE_CONFIG[item.type].label}）`,
        searchText: `${item.name} ${item.aliases.join(' ')} ${item.faction}`.toLowerCase(),
      })),
    [entities],
  )

  const roleOptions = useMemo(
    () =>
      ASSET_ROLE_LIST.map((role) => ({
        value: role,
        label: ASSET_ROLE_LABELS[role],
      })),
    [],
  )

  const tagOptions = useMemo(
    () => availableTags.map((t) => ({ value: t, label: t })),
    [availableTags],
  )

  // Poll single asset status while it is actively queued or running VLM tagging.
  const isAssetVlmActive = detail?.vlmStatus === 'queued' || detail?.vlmStatus === 'running'
  useEffect(() => {
    if (!isAssetVlmActive) return
    let active = true
    const timer = window.setInterval(() => {
      getAsset(gameId, assetId)
        .then((fresh) => {
          if (!active) return
          setDetail(fresh)
          if (!isDirtyRef.current) {
            syncFormFromDetail(fresh)
          }
          if (fresh.vlmStatus !== 'queued' && fresh.vlmStatus !== 'running') {
            void onMutated()
          }
        })
        .catch(() => {
          // Non-fatal polling error; next tick will retry.
        })
    }, 1500)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [assetId, gameId, isAssetVlmActive, onMutated, syncFormFromDetail])

  const executeSingleVlm = async (overwriteManual: boolean) => {
    if (!detail) return
    setTriggeringVlm(true)
    try {
      const res = await triggerVlmBatch(gameId, {
        assetIds: [detail.id],
        force: true,
        overwriteManual,
      })
      if (res.queuedCount > 0) {
        message.success('已加入语义打标队列，完成后将自动刷新画面描述与向量')
        setDetail((prev) =>
          prev ? { ...prev, vlmStatus: 'queued', vlmError: null } : prev,
        )
        await onMutated()
      } else {
        message.info(res.message)
      }
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '发起语义打标失败',
      )
    } finally {
      setTriggeringVlm(false)
    }
  }

  const handleTriggerSingleVlm = () => {
    if (!detail) return
    if (detail.vlmCaptionSource === 'manual' && detail.vlmCaption.trim().length > 0) {
      modal.confirm({
        title: '覆盖当前人工精修的画面描述？',
        content:
          '该素材的画面语义描述（vlmCaption）已由人工精修保存，默认受保护。确认重新打标将使用 VLM 生成结果替换当前描述。',
        okText: '确认覆盖并打标',
        cancelText: '取消',
        okButtonProps: { danger: true },
        onOk: () => executeSingleVlm(true),
      })
      return
    }
    void executeSingleVlm(false)
  }

  const reportVectorSyncFeedback = useCallback(
    (sync: VectorSyncResult | null | undefined, baseSuccessText: string) => {
      setLastVectorSync(sync ?? null)
      if (!sync) {
        message.success(baseSuccessText)
        return
      }
      if (sync.status === 'synced') {
        message.success(`${baseSuccessText}，并已即时更新以文搜图向量`)
      } else if (sync.status === 'skipped') {
        message.success(baseSuccessText)
      } else if (sync.message) {
        message.warning(sync.message)
      } else {
        message.warning(`${baseSuccessText}，但向量同步未完成`)
      }
    },
    [message],
  )

  const handleSaveMeta = useCallback(async () => {
    if (!detail) return
    let values: MetadataFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }

    setSavingMeta(true)
    onBusyChange(true)
    setMetaError(null)
    try {
      const updated = await updateAsset(gameId, detail.id, {
        originalName: values.originalName.trim(),
        tags: values.tags ?? [],
        vlmCaption: values.vlmCaption?.trim() ?? '',
      })
      setDetail(updated)
      syncFormFromDetail(updated)
      onTitleChange(updated.originalName)
      reportVectorSyncFeedback(updated.vectorSync, '已保存素材信息')
      await onMutated()
    } catch (err: unknown) {
      setMetaError(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '保存素材信息失败',
      )
    } finally {
      setSavingMeta(false)
      onBusyChange(false)
    }
  }, [
    detail,
    form,
    gameId,
    onBusyChange,
    onMutated,
    onTitleChange,
    reportVectorSyncFeedback,
    syncFormFromDetail,
  ])

  const handleRequestDelete = useCallback(() => {
    if (!detail) return
    const impactLines: string[] = []
    if (detail.entities.length > 0) {
      impactLines.push(`解除与 ${detail.entities.length} 条实体关联记录的绑定`)
    }
    if (detail.coverEntityIds.length > 0) {
      impactLines.push(`清除 ${detail.coverEntityIds.length} 个实体的显式封面引用（自动回退至其他立绘或默认占位）`)
    }
    if (detail.isGameCover) {
      impactLines.push('清除当前游戏项目的封面引用')
    }
    modal.confirm({
      title: `删除素材「${detail.originalName}」？`,
      content: (
        <Space orientation="vertical" size={6} style={{ marginTop: 6 }}>
          <Text>
            删除后将永久移除磁盘上的原图与 WebP 缩略图，此操作无法撤销。
          </Text>
          {impactLines.length > 0 ? (
            <div className="glh-meta-box" style={{ padding: '8px 10px' }}>
              <Text type="secondary" style={{ fontSize: 12.5, display: 'block' }}>
                级联影响：
              </Text>
              {impactLines.map((line) => (
                <Text
                  key={line}
                  type="secondary"
                  style={{ fontSize: 12.5, display: 'block' }}
                >
                  · {line}
                </Text>
              ))}
            </div>
          ) : null}
        </Space>
      ),
      okText: '确认删除',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        await deleteAsset(gameId, detail.id)
        message.success(`已删除素材「${detail.originalName}」`)
        await onDeleted(detail.id)
      },
    })
  }, [detail, gameId, message, modal, onDeleted])

  useEffect(() => {
    saveRef.current = handleSaveMeta
    deleteRef.current = handleRequestDelete
    return () => {
      saveRef.current = null
      deleteRef.current = null
    }
  }, [deleteRef, handleRequestDelete, handleSaveMeta, saveRef])

  const commitBindings = async (nextBindings: AssetEntityBindingInput[], successMsg: string) => {
    if (!detail) return
    setMutatingBinding(true)
    setBindingError(null)
    try {
      const updated = await replaceAssetEntities(gameId, detail.id, nextBindings)
      setDetail(updated)
      reportVectorSyncFeedback(updated.vectorSync, successMsg)
      await onMutated()
    } catch (err: unknown) {
      setBindingError(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '更新实体关联失败',
      )
    } finally {
      setMutatingBinding(false)
    }
  }

  const handleAddBinding = async () => {
    if (!detail) return
    if (!newEntityId) {
      setBindingError('请选择要关联的实体')
      return
    }
    const duplicate = detail.entities.some(
      (item) => item.entityId === newEntityId && item.assetRole === newRole,
    )
    if (duplicate) {
      setBindingError('该实体已以相同用途关联了这张素材')
      return
    }

    const nextBindings: AssetEntityBindingInput[] = [
      ...detail.entities.map((b, idx) => ({
        entityId: b.entityId,
        assetRole: b.assetRole,
        note: b.note,
        sortOrder: idx,
      })),
      {
        entityId: newEntityId,
        assetRole: newRole,
        note: newNote.trim(),
        sortOrder: detail.entities.length,
      },
    ]
    await commitBindings(nextBindings, '已添加实体关联')
    setNewEntityId(null)
    setNewNote('')
  }

  const handleRemoveBinding = async (target: AssetEntityBindingItem) => {
    if (!detail) return
    const nextBindings: AssetEntityBindingInput[] = detail.entities
      .filter(
        (b) => !(b.entityId === target.entityId && b.assetRole === target.assetRole),
      )
      .map((b, idx) => ({
        entityId: b.entityId,
        assetRole: b.assetRole,
        note: b.note,
        sortOrder: idx,
      }))
    await commitBindings(nextBindings, `已移除与「${target.entity.name}」的关联`)
  }

  const handleSaveEditBinding = async (target: AssetEntityBindingItem) => {
    if (!detail) return
    const conflict = detail.entities.some(
      (b) =>
        !(b.entityId === target.entityId && b.assetRole === target.assetRole) &&
        b.entityId === target.entityId &&
        b.assetRole === editRole,
    )
    if (conflict) {
      setBindingError('同一实体下已存在相同用途的关联记录')
      return
    }

    const nextBindings: AssetEntityBindingInput[] = detail.entities.map((b, idx) => {
      if (b.entityId === target.entityId && b.assetRole === target.assetRole) {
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
    })
    await commitBindings(nextBindings, '已更新用途与备注')
    setEditingKey(null)
  }

  const handleToggleGameCover = async () => {
    if (!detail) return
    setTogglingGameCover(true)
    try {
      const nextCoverId = detail.isGameCover ? null : detail.id
      await updateGame(gameId, { coverAssetId: nextCoverId })
      const refreshed = await getAsset(gameId, detail.id)
      setDetail(refreshed)
      message.success(nextCoverId ? '已设为当前游戏项目封面' : '已取消游戏项目封面')
      await onMutated()
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '更新游戏封面失败',
      )
    } finally {
      setTogglingGameCover(false)
    }
  }

  const handleToggleEntityCover = async (binding: AssetEntityBindingItem) => {
    if (!detail) return
    setCoverLoadingEntityId(binding.entityId)
    try {
      const nextCoverId = binding.isEntityCover ? null : detail.id
      await updateEntity(gameId, binding.entityId, { coverAssetId: nextCoverId })
      const refreshed = await getAsset(gameId, detail.id)
      setDetail(refreshed)
      message.success(
        nextCoverId
          ? `已设为「${binding.entity.name}」封面`
          : `已取消「${binding.entity.name}」显式封面`,
      )
      await onMutated()
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '更新实体封面失败',
      )
    } finally {
      setCoverLoadingEntityId(null)
    }
  }

  if (loading) {
    return (
      <div className="glh-asset-drawer-split">
        <Skeleton active paragraph={{ rows: 7 }} />
        <Skeleton active paragraph={{ rows: 9 }} />
      </div>
    )
  }

  if (loadError || !detail) {
    return (
      <Alert
        type="error"
        showIcon
        title="无法加载素材详情"
        description={loadError ?? '该素材可能已被删除。'}
        action={
          <Button
            size="small"
            onClick={() => {
              setLoading(true)
              setLoadError(null)
              setReloadTick((prev) => prev + 1)
            }}
          >
            重试
          </Button>
        }
      />
    )
  }

  return (
    <div className="glh-asset-drawer-split">
      {/* Left column: High-res preview, cover controls, and immutable file metadata */}
      <div className="glh-asset-drawer-left">
        <div className="glh-asset-preview-frame">
          <Image
            src={detail.thumbUrl}
            alt={detail.originalName}
            preview={{ src: detail.fileUrl }}
            style={{
              width: '100%',
              maxHeight: 340,
              objectFit: 'contain',
              display: 'block',
            }}
          />
        </div>

        <Space size={8} wrap>
          <Button
            size="small"
            type={detail.isGameCover ? 'primary' : 'default'}
            loading={togglingGameCover}
            icon={<Star size={13.5} strokeWidth={1.75} />}
            onClick={() => void handleToggleGameCover()}
          >
            {detail.isGameCover ? '当前游戏封面（点击取消）' : '设为游戏封面'}
          </Button>
          <Button
            size="small"
            icon={<ExternalLink size={13.5} strokeWidth={1.75} />}
            href={detail.fileUrl}
            target="_blank"
            rel="noopener noreferrer"
          >
            查看无损原图
          </Button>
        </Space>

        <div className="glh-meta-box">
          <Space orientation="vertical" size={8} style={{ width: '100%' }}>
            <div className="glh-meta-kv-row">
              <Text type="secondary" style={{ fontSize: 12 }}>
                分辨率 / 体积
              </Text>
              <Text style={{ fontSize: 12.5 }}>
                {detail.width} × {detail.height} · {formatFileSize(detail.fileSize)}
              </Text>
            </div>
            <div className="glh-meta-kv-row">
              <Text type="secondary" style={{ fontSize: 12 }}>
                格式类型
              </Text>
              <Text code style={{ fontSize: 11.5 }}>
                {detail.mimeType}
              </Text>
            </div>
            <div className="glh-meta-kv-row">
              <Text type="secondary" style={{ fontSize: 12 }}>
                语义打标状态
              </Text>
              <Space size={6} align="center">
                <Tag
                  variant="outlined"
                  color={
                    detail.vlmStatus === 'done'
                      ? 'success'
                      : detail.vlmStatus === 'error'
                        ? 'error'
                        : detail.vlmStatus === 'queued' || detail.vlmStatus === 'running'
                          ? 'processing'
                          : 'default'
                  }
                  style={{ marginInlineEnd: 0, fontSize: 11.5 }}
                >
                  {VLM_STATUS_LABELS[detail.vlmStatus]}
                </Tag>
                <Button
                  size="small"
                  loading={triggeringVlm || isAssetVlmActive}
                  disabled={isAssetVlmActive}
                  icon={
                    detail.vlmStatus === 'error' || detail.vlmStatus === 'done' ? (
                      <RotateCw size={12} strokeWidth={1.75} />
                    ) : (
                      <ScanEye size={12} strokeWidth={1.75} />
                    )
                  }
                  onClick={() => void handleTriggerSingleVlm()}
                >
                  {detail.vlmStatus === 'error'
                    ? '重试打标'
                    : detail.vlmStatus === 'done'
                      ? '重新打标'
                      : isAssetVlmActive
                        ? '处理中'
                        : '语义打标'}
                </Button>
              </Space>
            </div>
            {detail.vlmError ? (
              <Alert
                type="error"
                showIcon
                title="最近一次打标报错"
                description={detail.vlmError}
                action={
                  <Button
                    size="small"
                    loading={triggeringVlm}
                    disabled={isAssetVlmActive}
                    onClick={() => void handleTriggerSingleVlm()}
                  >
                    重试
                  </Button>
                }
              />
            ) : null}
            <div>
              <Text
                type="secondary"
                style={{ display: 'block', fontSize: 12, marginBottom: 2 }}
              >
                素材不可变 UUID（API / MCP 寻址）
              </Text>
              <Text code copyable={{ text: detail.id }} style={{ fontSize: 11.5 }}>
                {detail.id}
              </Text>
            </div>
            <div>
              <Text
                type="secondary"
                style={{ display: 'block', fontSize: 12, marginBottom: 2 }}
              >
                站内 Markdown 引用协议（可直接粘贴到剧情文档）
              </Text>
              <Text
                code
                copyable={{
                  text: `![${detail.originalName}](${detail.refUri || `gamelore://asset/${detail.id}`})`,
                }}
                style={{ fontSize: 11.5 }}
              >
                {detail.refUri || `gamelore://asset/${detail.id}`}
              </Text>
            </div>
            <div>
              <Text
                type="secondary"
                style={{ display: 'block', fontSize: 12, marginBottom: 2 }}
              >
                SHA-256 内容指纹
              </Text>
              <Text
                code
                copyable={{ text: detail.sha256 }}
                style={{ fontSize: 11.5 }}
              >
                {detail.sha256.slice(0, 20)}...
              </Text>
            </div>
            <div className="glh-meta-kv-row">
              <Text type="secondary" style={{ fontSize: 12 }}>
                上传 / 更新
              </Text>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {formatDateTime(detail.createdAt)}
              </Text>
            </div>
          </Space>
        </div>
      </div>

      {/* Right column: Many-to-many entity bindings + editable metadata */}
      <div className="glh-asset-drawer-right">
        <div className="glh-panel-section-head">
          <Space size={6} align="center">
            <span className="glh-inline-icon" style={{ color: 'var(--glh-text-secondary)' }}>
              <Link2 size={15} strokeWidth={1.75} />
            </span>
            <Text strong style={{ fontSize: 14 }}>
              关联实体与用途标签
            </Text>
            <span className="glh-stat-pill">{detail.entities.length}</span>
          </Space>
        </div>

        <Text type="secondary" style={{ display: 'block', fontSize: 12.5, marginBottom: 10 }}>
          一张多人 CG 或场景截图可同时关联多个角色、场景与道具，并分别标注用途。
        </Text>

        {bindingError ? (
          <Alert
            type="error"
            showIcon
            style={{ marginBottom: 10 }}
            title={bindingError}
          />
        ) : null}

        <div className="glh-relation-add-box">
          <Space orientation="vertical" size={8} style={{ width: '100%' }}>
            <div className="glh-relation-form-grid">
              <Select
                size="small"
                showSearch={{
                  filterOption: (input, option) =>
                    String(option?.searchText ?? '').includes(input.trim().toLowerCase()),
                }}
                placeholder="选择实体（角色/场景/道具...）"
                disabled={mutatingBinding}
                value={newEntityId ?? undefined}
                options={entityOptions}
                onChange={(val) => {
                  setNewEntityId(val)
                  const matched = entities.find((item) => item.id === val)
                  if (matched) {
                    setNewRole(getDefaultAssetRoleForEntityType(matched.type))
                  }
                  setBindingError(null)
                }}
              />
              <Select
                size="small"
                disabled={mutatingBinding}
                value={newRole}
                options={roleOptions}
                onChange={(val) => {
                  setNewRole(val)
                  setBindingError(null)
                }}
              />
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <Input
                size="small"
                disabled={mutatingBinding}
                maxLength={500}
                placeholder="备注说明（可选，例如：左侧立绘 / 破损形态）"
                value={newNote}
                onChange={(e) => setNewNote(e.target.value)}
                onPressEnter={() => void handleAddBinding()}
              />
              <Button
                size="small"
                type="primary"
                loading={mutatingBinding}
                icon={<Plus size={13} strokeWidth={1.75} />}
                onClick={() => void handleAddBinding()}
              >
                添加关联
              </Button>
            </div>
          </Space>
        </div>

        {detail.entities.length === 0 ? (
          <div className="glh-extra-empty" style={{ marginBottom: 4 }}>
            <Text type="secondary" style={{ fontSize: 12.5 }}>
              暂未关联任何实体，可在上方选择角色、场景或道具建立关联。
            </Text>
          </div>
        ) : (
          <Space orientation="vertical" size={8} style={{ width: '100%' }}>
            {detail.entities.map((binding) => {
              const rowKey = `${binding.entityId}:${binding.assetRole}`
              const isEditing = editingKey === rowKey
              return (
                <div key={rowKey} className="glh-relation-item">
                  <div className="glh-relation-item-main">
                    <div className="glh-relation-item-top">
                      <button
                        type="button"
                        className="glh-relation-entity-link"
                        onClick={() =>
                          onRequestNavigateEntity(binding.entityId, binding.entity.type)
                        }
                      >
                        <EntityAvatarThumb
                          name={binding.entity.name}
                          type={binding.entity.type}
                          coverThumbUrl={binding.entity.coverThumbUrl}
                          size={20}
                        />
                        <span className="glh-relation-entity-name">
                          {binding.entity.name}
                        </span>
                        <span className="glh-relation-entity-type">
                          {ENTITY_TYPE_CONFIG[binding.entity.type].label}
                        </span>
                      </button>

                      {!isEditing ? (
                        <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
                          {ASSET_ROLE_LABELS[binding.assetRole]}
                        </Tag>
                      ) : null}

                      {binding.isEntityCover ? (
                        <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
                          实体封面
                        </Tag>
                      ) : null}
                    </div>

                    {isEditing ? (
                      <Space
                        orientation="vertical"
                        size={6}
                        style={{ width: '100%', marginTop: 8 }}
                      >
                        <div className="glh-relation-form-grid">
                          <Select
                            size="small"
                            disabled={mutatingBinding}
                            value={editRole}
                            options={roleOptions}
                            onChange={(val) => setEditRole(val)}
                          />
                          <Input
                            size="small"
                            disabled={mutatingBinding}
                            maxLength={500}
                            placeholder="备注说明（可选）"
                            value={editNote}
                            onChange={(e) => setEditNote(e.target.value)}
                          />
                        </div>
                        <Space size={6}>
                          <Button
                            size="small"
                            type="primary"
                            loading={mutatingBinding}
                            icon={<Check size={12} strokeWidth={1.75} />}
                            onClick={() => void handleSaveEditBinding(binding)}
                          >
                            保存
                          </Button>
                          <Button
                            size="small"
                            disabled={mutatingBinding}
                            icon={<X size={12} strokeWidth={1.75} />}
                            onClick={() => setEditingKey(null)}
                          >
                            取消
                          </Button>
                        </Space>
                      </Space>
                    ) : binding.note ? (
                      <Text
                        type="secondary"
                        style={{ display: 'block', fontSize: 12.5, marginTop: 5 }}
                      >
                        {binding.note}
                      </Text>
                    ) : null}
                  </div>

                  {!isEditing ? (
                    <Space size={2}>
                      <Tooltip
                        title={
                          binding.isEntityCover
                            ? '取消该实体显式封面'
                            : '设为该实体封面'
                        }
                      >
                        <Button
                          type="text"
                          size="small"
                          loading={coverLoadingEntityId === binding.entityId}
                          aria-label={`切换 ${binding.entity.name} 封面`}
                          icon={
                            <Star
                              size={13.5}
                              strokeWidth={1.75}
                              fill={binding.isEntityCover ? 'currentColor' : 'none'}
                            />
                          }
                          onClick={() => void handleToggleEntityCover(binding)}
                        />
                      </Tooltip>
                      <Tooltip title="编辑用途与备注">
                        <Button
                          type="text"
                          size="small"
                          disabled={mutatingBinding}
                          aria-label={`编辑 ${binding.entity.name} 用途`}
                          icon={<Pencil size={13.5} strokeWidth={1.75} />}
                          onClick={() => {
                            setEditingKey(rowKey)
                            setEditRole(binding.assetRole)
                            setEditNote(binding.note)
                            setBindingError(null)
                          }}
                        />
                      </Tooltip>
                      <Tooltip title="移除实体关联">
                        <Button
                          type="text"
                          size="small"
                          danger
                          disabled={mutatingBinding}
                          aria-label={`移除 ${binding.entity.name} 关联`}
                          icon={<Unlink size={13.5} strokeWidth={1.75} />}
                          onClick={() => void handleRemoveBinding(binding)}
                        />
                      </Tooltip>
                    </Space>
                  ) : null}
                </div>
              )
            })}
          </Space>
        )}

        <Divider style={{ margin: '18px 0 16px' }} />

        {metaError ? (
          <Alert
            type="error"
            showIcon
            style={{ marginBottom: 12 }}
            title={metaError}
          />
        ) : null}

        {lastVectorSync &&
        ['unconfigured', 'dim_mismatch', 'error'].includes(lastVectorSync.status) &&
        lastVectorSync.message ? (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 12 }}
            title="向量索引尚未同步"
            description={lastVectorSync.message}
            action={
              lastVectorSync.status === 'unconfigured' ? (
                <Button size="small" onClick={() => navigate('/settings')}>
                  模型设置
                </Button>
              ) : undefined
            }
          />
        ) : null}

        <Form
          form={form}
          layout="vertical"
          requiredMark="optional"
          onValuesChange={() => onDirtyChange(true)}
        >
          <Form.Item
            name="originalName"
            label="素材名称"
            rules={[
              { required: true, whitespace: true, message: '素材名称不能为空' },
              { max: 255, message: '素材名称最多 255 个字符' },
            ]}
            style={{ marginBottom: 14 }}
          >
            <Input disabled={savingMeta} maxLength={255} />
          </Form.Item>

          <Form.Item
            name="tags"
            label="素材标签"
            extra="输入关键词回车创建新标签，或从当前游戏已有标签中选取。"
            style={{ marginBottom: 14 }}
          >
            <Select
              mode="tags"
              disabled={savingMeta}
              tokenSeparators={[',', '，']}
              placeholder="例如：立绘、夜景、雨天、特写"
              options={tagOptions}
            />
          </Form.Item>

          <Form.Item
            name="vlmCaption"
            label={
              <Space size={8} align="center">
                <span>画面语义描述（VLM Caption）</span>
                {detail.vlmCaptionSource && detail.vlmCaptionSource !== 'none' ? (
                  <Tag
                    variant="outlined"
                    color={
                      detail.vlmCaptionSource === 'manual'
                        ? 'warning'
                        : detail.vlmCaptionSource === 'imported'
                          ? 'processing'
                          : 'default'
                    }
                    style={{ marginInlineEnd: 0, fontSize: 11 }}
                  >
                    来源：{VLM_CAPTION_SOURCE_LABELS[detail.vlmCaptionSource]}
                  </Tag>
                ) : null}
              </Space>
            }
            extra="记录画风、人物服饰外观、构图景别、天气光影与关键物件；手工保存后将标记为「人工精修」并在批量 VLM 中默认防覆写。"
            rules={[{ max: 4000, message: '画面描述最多 4000 个字符' }]}
            style={{ marginBottom: 10 }}
          >
            <Input.TextArea
              disabled={savingMeta}
              rows={5}
              maxLength={4000}
              showCount
              placeholder="可点击左侧「语义打标」自动生成画面描述，或直接在此手动补充与精修。"
            />
          </Form.Item>
        </Form>

        {isDirty ? (
          <div className="glh-dirty-bar">
            <Text type="secondary" style={{ fontSize: 12.5 }}>
              素材名称、标签或画面描述有未保存的更改
            </Text>
            <Space size={8}>
              <Button
                size="small"
                disabled={savingMeta}
                icon={<RotateCcw size={13} strokeWidth={1.75} />}
                onClick={() => syncFormFromDetail(detail)}
              >
                撤销
              </Button>
              <Button
                size="small"
                type="primary"
                loading={savingMeta}
                icon={<Save size={13} strokeWidth={1.75} />}
                onClick={() => void handleSaveMeta()}
              >
                保存信息
              </Button>
            </Space>
          </div>
        ) : null}
      </div>
    </div>
  )
}

export function AssetDetailDrawer({
  gameId,
  open,
  assetId,
  entities,
  availableTags,
  onClose,
  onMutated,
  onDeleted,
}: AssetDetailDrawerProps) {
  const navigate = useNavigate()
  const { modal } = AntdApp.useApp()
  const [isDirty, setIsDirty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [drawerTitle, setDrawerTitle] = useState('素材详情')
  const saveRef = useRef<(() => Promise<void>) | null>(null)
  const deleteRef = useRef<(() => void) | null>(null)

  const confirmDiscardIfDirty = useCallback(
    (action: () => void) => {
      if (busy) return
      if (!isDirty) {
        action()
        return
      }
      modal.confirm({
        title: '放弃未保存的更改？',
        content: '素材名称、标签或画面描述尚有未保存修改，继续操作将丢失这些更改。',
        okText: '放弃更改',
        cancelText: '继续编辑',
        okButtonProps: { danger: true },
        onOk: () => {
          setIsDirty(false)
          action()
        },
      })
    },
    [busy, isDirty, modal],
  )

  const handleCloseAttempt = useCallback(() => {
    confirmDiscardIfDirty(onClose)
  }, [confirmDiscardIfDirty, onClose])

  const handleNavigateEntity = useCallback(
    (targetEntityId: string, targetType: AssetEntityBindingItem['entity']['type']) => {
      confirmDiscardIfDirty(() => {
        onClose()
        navigate(buildEntityTargetPath(gameId, targetEntityId, targetType))
      })
    },
    [confirmDiscardIfDirty, gameId, navigate, onClose],
  )

  return (
    <Drawer
      title={drawerTitle}
      open={open && Boolean(assetId)}
      size={860}
      destroyOnHidden
      mask={{ closable: !busy }}
      onClose={handleCloseAttempt}
      afterOpenChange={(visible) => {
        if (!visible) {
          setIsDirty(false)
          setBusy(false)
          setDrawerTitle('素材详情')
        }
      }}
      footer={
        <div className="glh-drawer-footer-row">
          <Button
            danger
            disabled={busy}
            icon={<Trash2 size={14} strokeWidth={1.75} />}
            onClick={() => deleteRef.current?.()}
          >
            删除素材
          </Button>
          <Space size={8}>
            <Button disabled={busy} onClick={handleCloseAttempt}>
              关闭
            </Button>
            <Button
              type="primary"
              loading={busy}
              disabled={!isDirty}
              icon={<Save size={14} strokeWidth={1.75} />}
              onClick={() => void saveRef.current?.()}
            >
              保存信息
            </Button>
          </Space>
        </div>
      }
    >
      {open && assetId ? (
        <AssetDrawerBody
          key={assetId}
          gameId={gameId}
          assetId={assetId}
          entities={entities}
          availableTags={availableTags}
          isDirty={isDirty}
          onDirtyChange={setIsDirty}
          onBusyChange={setBusy}
          onTitleChange={setDrawerTitle}
          onMutated={onMutated}
          onDeleted={onDeleted}
          onRequestNavigateEntity={handleNavigateEntity}
          saveRef={saveRef}
          deleteRef={deleteRef}
        />
      ) : null}
    </Drawer>
  )
}
