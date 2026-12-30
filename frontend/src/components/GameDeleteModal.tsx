import { useState } from 'react'
import { Alert, Input, Modal, Space, Typography } from 'antd'
import { AlertTriangle } from 'lucide-react'
import { ApiError } from '../api/client'
import type { GameItem } from '../api/games'

const { Text, Paragraph } = Typography

interface GameDeleteModalProps {
  game: GameItem | null
  onCancel: () => void
  onConfirmDelete: (gameId: string) => Promise<void>
}

export function GameDeleteModal({
  game,
  onCancel,
  onConfirmDelete,
}: GameDeleteModalProps) {
  const [confirmInput, setConfirmInput] = useState('')
  const [deleting, setDeleting] = useState(false)
  const [deleteError, setDeleteError] = useState<string | null>(null)

  const resetLocalState = () => {
    setConfirmInput('')
    setDeleteError(null)
    setDeleting(false)
  }

  const handleClose = () => {
    if (deleting) return
    resetLocalState()
    onCancel()
  }

  const isMatched = game !== null && confirmInput.trim() === game.name

  const handleOk = async () => {
    if (!game || !isMatched) return
    setDeleting(true)
    setDeleteError(null)
    try {
      await onConfirmDelete(game.id)
      resetLocalState()
      onCancel()
    } catch (err: unknown) {
      if (err instanceof ApiError) {
        setDeleteError(err.message)
      } else {
        setDeleteError(err instanceof Error ? err.message : '删除游戏项目失败')
      }
    } finally {
      setDeleting(false)
    }
  }

  return (
    <Modal
      open={game !== null}
      destroyOnHidden
      afterOpenChange={(visible) => {
        if (!visible) {
          resetLocalState()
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
          <span>永久删除游戏项目</span>
        </Space>
      }
      okText="确认永久删除"
      cancelText="取消"
      okButtonProps={{
        danger: true,
        disabled: !isMatched,
        loading: deleting,
      }}
      cancelButtonProps={{ disabled: deleting }}
      onOk={() => void handleOk()}
      onCancel={handleClose}
    >
      {game ? (
        <Space orientation="vertical" size={14} style={{ width: '100%', marginTop: 8 }}>
          <Alert
            type="error"
            showIcon
            title="此操作不可恢复"
            description={
              <Space orientation="vertical" size={4}>
                <Text>
                  将关闭该项目的数据库连接并物理删除整个目录{' '}
                  <Text code>data/games/{game.id}/</Text>，包含独立{' '}
                  <Text code>knowledge.db</Text>、原始文档、原图素材与缩略图。
                </Text>
                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  当前已收纳：实体 {game.stats.entityCount} · 文档{' '}
                  {game.stats.documentCount} · 切片 {game.stats.chunkCount} · 素材{' '}
                  {game.stats.assetCount}
                </Text>
              </Space>
            }
          />

          {deleteError ? (
            <Alert type="warning" showIcon title={deleteError} />
          ) : null}

          <div>
            <Paragraph style={{ marginBottom: 8 }}>
              请输入完整游戏名称{' '}
              <Text strong copyable={{ text: game.name }}>
                {game.name}
              </Text>{' '}
              以确认删除：
            </Paragraph>
            <Input
              value={confirmInput}
              onChange={(e) => setConfirmInput(e.target.value)}
              placeholder={`请输入“${game.name}”`}
              disabled={deleting}
              onPressEnter={() => {
                if (isMatched && !deleting) {
                  void handleOk()
                }
              }}
            />
          </div>
        </Space>
      ) : null}
    </Modal>
  )
}
