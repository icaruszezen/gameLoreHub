import { useState } from 'react'
import { Alert, Checkbox, Modal, Space, Typography } from 'antd'
import { ApiError } from '../api/client'
import { triggerVlmBatch, type VlmBatchResponse } from '../api/jobs'

const { Text } = Typography

interface AssetBatchVlmModalProps {
  gameId: string
  open: boolean
  assetIds: string[]
  doneCount: number
  protectedCount?: number
  pendingOrFailedCount: number
  inProgressCount: number
  unknownCount?: number
  onClose: () => void
  onQueued: (response: VlmBatchResponse) => Promise<void> | void
}

export function AssetBatchVlmModal({
  gameId,
  open,
  assetIds,
  doneCount,
  protectedCount = 0,
  pendingOrFailedCount,
  inProgressCount,
  unknownCount = 0,
  onClose,
  onQueued,
}: AssetBatchVlmModalProps) {
  const [forceOverwrite, setForceOverwrite] = useState(
    pendingOrFailedCount === 0 && unknownCount === 0,
  )
  const [overwriteManual, setOverwriteManual] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const expectedCount = forceOverwrite
    ? assetIds.length - inProgressCount
    : pendingOrFailedCount + unknownCount

  const handleClose = () => {
    if (submitting) return
    setErrorMsg(null)
    onClose()
  }

  const handleOk = async () => {
    if (expectedCount <= 0) {
      setErrorMsg('当前未勾选覆盖已有描述，没有可入队的待打标素材')
      return
    }
    setSubmitting(true)
    setErrorMsg(null)
    try {
      const res = await triggerVlmBatch(gameId, {
        assetIds,
        force: forceOverwrite,
        overwriteManual: forceOverwrite && overwriteManual,
      })
      await onQueued(res)
      onClose()
    } catch (err: unknown) {
      setErrorMsg(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '启动批量语义打标失败',
      )
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      title={`批量语义打标（已选 ${assetIds.length} 张素材）`}
      open={open}
      width={520}
      destroyOnHidden
      okText={expectedCount > 0 ? `开始打标（预计最多 ${expectedCount} 张）` : '开始打标'}
      cancelText="取消"
      okButtonProps={{ disabled: expectedCount <= 0 }}
      confirmLoading={submitting}
      onOk={() => void handleOk()}
      onCancel={handleClose}
    >
      <Space orientation="vertical" size={14} style={{ width: '100%', marginTop: 8 }}>
        {errorMsg ? <Alert type="error" showIcon title={errorMsg} /> : null}

        <div className="glh-meta-box">
          <Space orientation="vertical" size={4} style={{ width: '100%' }}>
            <Text style={{ fontSize: 13 }}>
              所选素材状态分布：未打标或失败 <Text strong>{pendingOrFailedCount}</Text> 张 · 已打标{' '}
              <Text strong>{doneCount}</Text> 张
              {protectedCount > 0 ? (
                <>
                  {' '}
                  · 含受保护描述 <Text strong>{protectedCount}</Text> 张
                </>
              ) : null}
              {unknownCount > 0 ? ` · 其他分页 ${unknownCount} 张` : ''}
              {inProgressCount > 0 ? ` · 正在队列中 ${inProgressCount} 张（自动跳过）` : ''}
            </Text>
            <Text type="secondary" style={{ fontSize: 12.5 }}>
              默认保护「人工精修」与「外部导入」描述不被覆写；VLM 建议标签将采用追加模式合并，不会清空已有手工标签。
            </Text>
          </Space>
        </div>

        <Checkbox
          checked={forceOverwrite}
          disabled={submitting}
          onChange={(e) => {
            setForceOverwrite(e.target.checked)
            if (!e.target.checked) {
              setOverwriteManual(false)
            }
            setErrorMsg(null)
          }}
        >
          覆盖已打标及外部导入素材的画面描述并重新打标
          {doneCount > 0 ? `（含本页 ${doneCount} 张已完成素材）` : ''}
        </Checkbox>

        {forceOverwrite ? (
          <Checkbox
            checked={overwriteManual}
            disabled={submitting}
            style={{ marginLeft: 20 }}
            onChange={(e) => {
              setOverwriteManual(e.target.checked)
              setErrorMsg(null)
            }}
          >
            <Text type="warning">同时强制覆盖「人工精修」画面描述（谨慎勾选）</Text>
          </Checkbox>
        ) : null}
      </Space>
    </Modal>
  )
}
