import { useMemo, useState } from 'react'
import { Alert, Input, Modal, Select, Space, Typography } from 'antd'
import { ApiError } from '../api/client'
import {
  ASSET_ROLE_LIST,
  batchBindAssetEntities,
  batchUpdateAssetTags,
  getDefaultAssetRoleForEntityType,
  type VectorSyncResult,
} from '../api/assets'
import {
  ASSET_ROLE_LABELS,
  ENTITY_TYPE_CONFIG,
  type AssetRole,
  type EntityListItem,
} from '../api/entities'

const { Text } = Typography

interface AssetBatchBindModalProps {
  gameId: string
  open: boolean
  assetIds: string[]
  entities: EntityListItem[]
  onClose: () => void
  onSuccess: (summary: {
    addedBindingCount: number
    skippedCount: number
    vectorSync?: VectorSyncResult | null
  }) => Promise<void> | void
}

export function AssetBatchBindModal({
  gameId,
  open,
  assetIds,
  entities,
  onClose,
  onSuccess,
}: AssetBatchBindModalProps) {
  const [entityId, setEntityId] = useState<string | null>(null)
  const [assetRole, setAssetRole] = useState<AssetRole>('default_portrait')
  const [note, setNote] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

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

  const handleClose = () => {
    if (submitting) return
    setEntityId(null)
    setNote('')
    setErrorMsg(null)
    onClose()
  }

  const handleOk = async () => {
    if (!entityId) {
      setErrorMsg('请选择要绑定的目标实体')
      return
    }
    setSubmitting(true)
    setErrorMsg(null)
    try {
      const res = await batchBindAssetEntities(gameId, {
        assetIds,
        entityId,
        assetRole,
        note: note.trim(),
      })
      setEntityId(null)
      setNote('')
      await onSuccess({
        addedBindingCount: res.addedBindingCount,
        skippedCount: res.skippedCount,
        vectorSync: res.vectorSync,
      })
      onClose()
    } catch (err: unknown) {
      setErrorMsg(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '批量绑定实体失败',
      )
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      title={`批量绑定实体（已选 ${assetIds.length} 张素材）`}
      open={open}
      width={500}
      destroyOnHidden
      okText="确认追加绑定"
      cancelText="取消"
      confirmLoading={submitting}
      onOk={() => void handleOk()}
      onCancel={handleClose}
    >
      <Space orientation="vertical" size={14} style={{ width: '100%', marginTop: 8 }}>
        <Alert
          type="info"
          showIcon
          title="批量绑定为追加模式"
          description="将保留所选素材原有的其他实体关联（适用于多人 CG 同时挂接多个角色与场景），已存在相同实体与用途的记录会自动跳过。"
        />

        {errorMsg ? <Alert type="error" showIcon title={errorMsg} /> : null}

        <div>
          <Text style={{ display: 'block', marginBottom: 6 }}>目标实体</Text>
          <Select
            showSearch={{
              filterOption: (input, option) =>
                String(option?.searchText ?? '').includes(input.trim().toLowerCase()),
            }}
            placeholder="搜索并选择实体"
            style={{ width: '100%' }}
            disabled={submitting}
            value={entityId ?? undefined}
            options={entityOptions}
            onChange={(val) => {
              setEntityId(val)
              const matched = entities.find((item) => item.id === val)
              if (matched) {
                setAssetRole(getDefaultAssetRoleForEntityType(matched.type))
              }
              setErrorMsg(null)
            }}
          />
        </div>

        <div>
          <Text style={{ display: 'block', marginBottom: 6 }}>素材用途标签</Text>
          <Select
            style={{ width: '100%' }}
            disabled={submitting}
            value={assetRole}
            options={roleOptions}
            onChange={(val) => setAssetRole(val)}
          />
        </div>

        <div>
          <Text style={{ display: 'block', marginBottom: 6 }}>关联备注（可选）</Text>
          <Input
            disabled={submitting}
            maxLength={500}
            placeholder="例如：第二章过场截图"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </div>
      </Space>
    </Modal>
  )
}

interface AssetBatchTagsModalProps {
  gameId: string
  open: boolean
  assetIds: string[]
  availableTags: string[]
  onClose: () => void
  onSuccess: (
    updatedCount: number,
    vectorSync?: VectorSyncResult | null,
  ) => Promise<void> | void
}

export function AssetBatchTagsModal({
  gameId,
  open,
  assetIds,
  availableTags,
  onClose,
  onSuccess,
}: AssetBatchTagsModalProps) {
  const [addTags, setAddTags] = useState<string[]>([])
  const [removeTags, setRemoveTags] = useState<string[]>([])
  const [submitting, setSubmitting] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const tagOptions = useMemo(
    () => availableTags.map((t) => ({ value: t, label: t })),
    [availableTags],
  )

  const handleClose = () => {
    if (submitting) return
    setAddTags([])
    setRemoveTags([])
    setErrorMsg(null)
    onClose()
  }

  const handleOk = async () => {
    if (addTags.length === 0 && removeTags.length === 0) {
      setErrorMsg('请至少填写需要追加或移除的标签')
      return
    }
    setSubmitting(true)
    setErrorMsg(null)
    try {
      const res = await batchUpdateAssetTags(gameId, {
        assetIds,
        addTags,
        removeTags,
      })
      setAddTags([])
      setRemoveTags([])
      await onSuccess(res.updatedCount, res.vectorSync)
      onClose()
    } catch (err: unknown) {
      setErrorMsg(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '批量更新标签失败',
      )
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      title={`批量管理标签（已选 ${assetIds.length} 张素材）`}
      open={open}
      width={500}
      destroyOnHidden
      okText="应用标签变更"
      cancelText="取消"
      confirmLoading={submitting}
      onOk={() => void handleOk()}
      onCancel={handleClose}
    >
      <Space orientation="vertical" size={14} style={{ width: '100%', marginTop: 8 }}>
        {errorMsg ? <Alert type="error" showIcon title={errorMsg} /> : null}

        <div>
          <Text style={{ display: 'block', marginBottom: 6 }}>批量追加标签</Text>
          <Select
            mode="tags"
            style={{ width: '100%' }}
            disabled={submitting}
            tokenSeparators={[',', '，']}
            placeholder="输入或选择要追加的标签"
            value={addTags}
            options={tagOptions}
            onChange={(next) => {
              setAddTags(next)
              setErrorMsg(null)
            }}
          />
        </div>

        <div>
          <Text style={{ display: 'block', marginBottom: 6 }}>批量移除标签（可选）</Text>
          <Select
            mode="tags"
            style={{ width: '100%' }}
            disabled={submitting}
            tokenSeparators={[',', '，']}
            placeholder="选择要从所选素材中移除的标签"
            value={removeTags}
            options={tagOptions}
            onChange={(next) => {
              setRemoveTags(next)
              setErrorMsg(null)
            }}
          />
        </div>
      </Space>
    </Modal>
  )
}
