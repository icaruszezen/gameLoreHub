import { useEffect, useMemo, useState } from 'react'
import {
  Alert,
  Button,
  Checkbox,
  Empty,
  Input,
  Modal,
  Pagination,
  Segmented,
  Select,
  Skeleton,
  Space,
  Tag,
  Typography,
} from 'antd'
import { Search } from 'lucide-react'
import { ApiError } from '../api/client'
import {
  ASSET_ROLE_LIST,
  batchBindAssetEntities,
  getDefaultAssetRoleForEntityType,
  listAssets,
  UNASSIGNED_ENTITY_FILTER,
  type AssetItem,
} from '../api/assets'
import {
  ASSET_ROLE_LABELS,
  type AssetRole,
  type EntityDetail,
} from '../api/entities'

const { Text } = Typography

type ScopeFilter = 'all' | 'unassigned'

interface EntityAssetPickerModalProps {
  gameId: string
  entity: EntityDetail
  open: boolean
  onClose: () => void
  onBound: (summary: { addedBindingCount: number; skippedCount: number }) => Promise<void> | void
}

function PickerBody({
  gameId,
  entity,
  onClose,
  onBound,
}: Omit<EntityAssetPickerModalProps, 'open'>) {
  const [scope, setScope] = useState<ScopeFilter>('all')
  const [searchInput, setSearchInput] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [page, setPage] = useState(1)
  const pageSize = 12

  const [items, setItems] = useState<AssetItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)

  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [assetRole, setAssetRole] = useState<AssetRole>(() =>
    getDefaultAssetRoleForEntityType(entity.type),
  )
  const [note, setNote] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)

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

  useEffect(() => {
    const controller = new AbortController()
    let active = true

    listAssets(
      gameId,
      {
        entityId: scope === 'unassigned' ? UNASSIGNED_ENTITY_FILTER : null,
        q: debouncedQuery || null,
        page,
        pageSize,
      },
      controller.signal,
    )
      .then((res) => {
        if (!active) return
        setItems(res.items)
        setTotal(res.total)
        setLoadError(null)
        setLoading(false)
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
              : '加载素材库失败',
        )
        setLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [debouncedQuery, gameId, page, scope])

  const alreadyBoundWithRole = useMemo(() => {
    const set = new Set<string>()
    for (const bound of entity.assets) {
      if (bound.assetRole === assetRole) {
        set.add(bound.assetId)
      }
    }
    return set
  }, [assetRole, entity.assets])

  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds])

  const toggleAsset = (assetId: string) => {
    if (alreadyBoundWithRole.has(assetId)) return
    setSelectedIds((prev) =>
      prev.includes(assetId) ? prev.filter((id) => id !== assetId) : [...prev, assetId],
    )
  }

  const handleConfirm = async () => {
    const validIds = selectedIds.filter((id) => !alreadyBoundWithRole.has(id))
    if (validIds.length === 0) {
      setSubmitError('请至少选择一张尚未以当前用途绑定的素材')
      return
    }
    setSubmitting(true)
    setSubmitError(null)
    try {
      const res = await batchBindAssetEntities(gameId, {
        assetIds: validIds,
        entityId: entity.id,
        assetRole,
        note: note.trim(),
      })
      await onBound({
        addedBindingCount: res.addedBindingCount,
        skippedCount: res.skippedCount,
      })
      onClose()
    } catch (err: unknown) {
      setSubmitError(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '绑定素材失败',
      )
    } finally {
      setSubmitting(false)
    }
  }

  const roleOptions = useMemo(
    () =>
      ASSET_ROLE_LIST.map((role) => ({
        value: role,
        label: ASSET_ROLE_LABELS[role],
      })),
    [],
  )

  return (
    <Space orientation="vertical" size={14} style={{ width: '100%' }}>
      {submitError ? <Alert type="error" showIcon title={submitError} /> : null}
      {loadError ? <Alert type="error" showIcon title={loadError} /> : null}

      <div className="glh-picker-toolbar">
        <Segmented<ScopeFilter>
          size="small"
          value={scope}
          options={[
            { value: 'all', label: '全部素材' },
            { value: 'unassigned', label: '未关联实体' },
          ]}
          onChange={(val) => {
            setLoading(true)
            setScope(val)
            setPage(1)
          }}
        />
        <Input
          size="small"
          value={searchInput}
          onChange={(e) => setSearchInput(e.target.value)}
          placeholder="搜索文件名、标签或描述..."
          allowClear
          prefix={
            <span className="glh-inline-icon" style={{ color: 'var(--glh-text-tertiary)' }}>
              <Search size={14} strokeWidth={1.75} />
            </span>
          }
          style={{ width: 240 }}
        />
      </div>

      <div className="glh-meta-box" style={{ padding: '10px 12px' }}>
        <div className="glh-upload-opts-grid">
          <div>
            <Text type="secondary" style={{ display: 'block', fontSize: 12, marginBottom: 4 }}>
              本次绑定的用途标签
            </Text>
            <Select
              size="small"
              style={{ width: '100%' }}
              disabled={submitting}
              value={assetRole}
              options={roleOptions}
              onChange={(val) => {
                setAssetRole(val)
                setSubmitError(null)
              }}
            />
          </div>
          <div>
            <Text type="secondary" style={{ display: 'block', fontSize: 12, marginBottom: 4 }}>
              关联备注（可选）
            </Text>
            <Input
              size="small"
              disabled={submitting}
              maxLength={500}
              placeholder="例如：多人同框 CG / 剧情高光"
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>
        </div>
      </div>

      {loading && items.length === 0 ? (
        <Skeleton active paragraph={{ rows: 5 }} />
      ) : items.length === 0 ? (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="当前筛选条件下暂无可选素材，请先上传素材"
        />
      ) : (
        <div className="glh-picker-grid">
          {items.map((asset) => {
            const isBound = alreadyBoundWithRole.has(asset.id)
            const isSelected = selectedSet.has(asset.id) && !isBound
            return (
              <div
                key={asset.id}
                className={`glh-picker-card${isSelected ? ' glh-picker-card--selected' : ''}${isBound ? ' glh-picker-card--disabled' : ''}`}
                role="button"
                tabIndex={isBound ? -1 : 0}
                onClick={() => toggleAsset(asset.id)}
                onKeyDown={(e) => {
                  if (!isBound && (e.key === 'Enter' || e.key === ' ')) {
                    e.preventDefault()
                    toggleAsset(asset.id)
                  }
                }}
              >
                <div className="glh-picker-thumb">
                  <img src={asset.thumbUrl} alt={asset.originalName} loading="lazy" />
                  <div className="glh-picker-check">
                    <Checkbox checked={isSelected} disabled={isBound} />
                  </div>
                  {isBound ? (
                    <span className="glh-picker-bound-stamp">已以该用途绑定</span>
                  ) : null}
                </div>
                <div className="glh-picker-meta">
                  <Text ellipsis style={{ display: 'block', fontSize: 12 }}>
                    {asset.originalName}
                  </Text>
                  {asset.entities.length > 0 ? (
                    <Tag
                      variant="outlined"
                      style={{ marginInlineEnd: 0, marginTop: 4, fontSize: 11 }}
                    >
                      已关联 {asset.entities.length} 项
                    </Tag>
                  ) : null}
                </div>
              </div>
            )
          })}
        </div>
      )}

      {total > pageSize ? (
        <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
          <Pagination
            size="small"
            current={page}
            pageSize={pageSize}
            total={total}
            showSizeChanger={false}
            onChange={(nextPage) => {
              setLoading(true)
              setPage(nextPage)
            }}
          />
        </div>
      ) : null}

      <div className="glh-picker-footer">
        <Text type="secondary" style={{ fontSize: 12.5 }}>
          已选 {selectedIds.filter((id) => !alreadyBoundWithRole.has(id)).length} 张素材
        </Text>
        <Space size={8}>
          <Button disabled={submitting} onClick={onClose}>
            取消
          </Button>
          <Button
            type="primary"
            loading={submitting}
            disabled={
              selectedIds.filter((id) => !alreadyBoundWithRole.has(id)).length === 0
            }
            onClick={() => void handleConfirm()}
          >
            确认关联至当前实体
          </Button>
        </Space>
      </div>
    </Space>
  )
}

export function EntityAssetPickerModal({
  gameId,
  entity,
  open,
  onClose,
  onBound,
}: EntityAssetPickerModalProps) {
  return (
    <Modal
      title={`从素材库挑选并关联至「${entity.name}」`}
      open={open}
      width={760}
      destroyOnHidden
      footer={null}
      onCancel={onClose}
    >
      {open ? (
        <PickerBody
          key={`${gameId}-${entity.id}`}
          gameId={gameId}
          entity={entity}
          onClose={onClose}
          onBound={onBound}
        />
      ) : null}
    </Modal>
  )
}
