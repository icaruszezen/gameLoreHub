import { useState } from 'react'
import { Alert, Modal, Space, Tag, Typography } from 'antd'
import { AlertTriangle } from 'lucide-react'
import { ApiError } from '../api/client'
import { ENTITY_TYPE_CONFIG, type EntityListItem } from '../api/entities'

const { Text } = Typography

interface EntityDeleteModalProps {
  entity: EntityListItem | null
  onCancel: () => void
  onConfirmDelete: (entityId: string) => Promise<void>
}

export function EntityDeleteModal({
  entity,
  onCancel,
  onConfirmDelete,
}: EntityDeleteModalProps) {
  const [deleting, setDeleting] = useState(false)
  const [errorText, setErrorText] = useState<string | null>(null)

  const handleClose = () => {
    if (deleting) return
    setErrorText(null)
    onCancel()
  }

  const handleOk = async () => {
    if (!entity) return
    setDeleting(true)
    setErrorText(null)
    try {
      await onConfirmDelete(entity.id)
      onCancel()
    } catch (err: unknown) {
      if (err instanceof ApiError) {
        setErrorText(err.message)
      } else {
        setErrorText(err instanceof Error ? err.message : '删除实体失败')
      }
    } finally {
      setDeleting(false)
    }
  }

  return (
    <Modal
      open={entity !== null}
      destroyOnHidden
      afterOpenChange={(visible) => {
        if (!visible) {
          setErrorText(null)
          setDeleting(false)
        }
      }}
      mask={{ closable: !deleting }}
      title={
        <Space size={8} align="center">
          <span
            className="glh-inline-icon"
            style={{ color: 'var(--ant-color-error, #b42318)' }}
          >
            <AlertTriangle size={18} strokeWidth={1.75} />
          </span>
          <span>删除实体卡片</span>
        </Space>
      }
      okText="确认删除"
      cancelText="取消"
      okButtonProps={{ danger: true, loading: deleting }}
      cancelButtonProps={{ disabled: deleting }}
      onOk={() => void handleOk()}
      onCancel={handleClose}
    >
      {entity ? (
        <Space orientation="vertical" size={14} style={{ width: '100%', marginTop: 8 }}>
          <Space size={8} align="center" wrap>
            <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
              {ENTITY_TYPE_CONFIG[entity.type].label}
            </Tag>
            <Text strong>{entity.name}</Text>
            {entity.faction ? (
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                · {entity.faction}
              </Text>
            ) : null}
          </Space>

          <Alert
            type="warning"
            showIcon
            title="删除后无法撤销"
            description={
              <Space orientation="vertical" size={4}>
                <Text>
                  将永久移除该实体卡片
                  {entity.relationCount > 0
                    ? `，并同步级联删除关联的 ${entity.relationCount} 条实体关系`
                    : ''}
                  {entity.assetCount > 0
                    ? `（已绑定的 ${entity.assetCount} 项素材将自动解除绑定，原图片保留在素材库中）`
                    : ''}
                  。
                </Text>
              </Space>
            }
          />

          {errorText ? <Alert type="error" showIcon title={errorText} /> : null}
        </Space>
      ) : null}
    </Modal>
  )
}
