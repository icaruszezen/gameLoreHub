import { useMemo, useState } from 'react'
import { Alert, Button, Drawer, Form, Input, Space, Typography } from 'antd'
import { ApiError } from '../api/client'
import {
  GAME_SLUG_PATTERN,
  type GameCreatePayload,
  type GameItem,
  type GameUpdatePayload,
} from '../api/games'

const { Text } = Typography

interface GameFormValues {
  name: string
  slug?: string
  artStyleAnchor?: string
  description?: string
}

interface GameFormDrawerProps {
  open: boolean
  editingGame: GameItem | null
  onClose: () => void
  onCreate: (payload: GameCreatePayload) => Promise<GameItem>
  onUpdate: (gameId: string, payload: GameUpdatePayload) => Promise<GameItem>
}

function formatDateTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', { hour12: false })
}

export function GameFormDrawer({
  open,
  editingGame,
  onClose,
  onCreate,
  onUpdate,
}: GameFormDrawerProps) {
  const [form] = Form.useForm<GameFormValues>()
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)

  const isEdit = editingGame !== null

  const initialValues = useMemo<GameFormValues>(
    () =>
      editingGame
        ? {
            name: editingGame.name,
            slug: editingGame.slug ?? '',
            artStyleAnchor: editingGame.artStyleAnchor,
            description: editingGame.description,
          }
        : {
            name: '',
            slug: '',
            artStyleAnchor: '',
            description: '',
          },
    [editingGame],
  )

  const handleClose = () => {
    if (submitting) return
    setSubmitError(null)
    onClose()
  }

  const handleSubmit = async () => {
    let values: GameFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }

    const cleanedName = values.name.trim()
    const rawSlug = values.slug?.trim().toLowerCase() ?? ''
    const cleanedSlug = rawSlug.length > 0 ? rawSlug : null
    const cleanedArtStyle = values.artStyleAnchor?.trim() ?? ''
    const cleanedDescription = values.description?.trim() ?? ''

    setSubmitting(true)
    setSubmitError(null)
    try {
      if (editingGame) {
        await onUpdate(editingGame.id, {
          name: cleanedName,
          slug: cleanedSlug,
          artStyleAnchor: cleanedArtStyle,
          description: cleanedDescription,
        })
      } else {
        await onCreate({
          name: cleanedName,
          slug: cleanedSlug,
          artStyleAnchor: cleanedArtStyle,
          description: cleanedDescription,
        })
      }
      setSubmitError(null)
      onClose()
    } catch (err: unknown) {
      if (err instanceof ApiError) {
        if (err.code === 'GAME_SLUG_CONFLICT') {
          form.setFields([{ name: 'slug', errors: [err.message] }])
        } else {
          setSubmitError(err.message)
        }
      } else {
        setSubmitError(err instanceof Error ? err.message : '保存游戏项目失败')
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Drawer
      title={isEdit ? '编辑游戏项目' : '新建游戏项目'}
      open={open}
      size={540}
      destroyOnHidden
      afterOpenChange={(visible) => {
        if (!visible) {
          setSubmitError(null)
        }
      }}
      mask={{ closable: !submitting }}
      onClose={handleClose}
      footer={
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
          <Button onClick={handleClose} disabled={submitting}>
            取消
          </Button>
          <Button
            type="primary"
            loading={submitting}
            onClick={() => void handleSubmit()}
          >
            {isEdit ? '保存更改' : '创建并初始化目录'}
          </Button>
        </div>
      }
    >
      <Space orientation="vertical" size={16} style={{ width: '100%' }}>
        {submitError ? (
          <Alert type="error" showIcon title={submitError} />
        ) : null}

        <Form
          key={editingGame?.id ?? 'create'}
          form={form}
          layout="vertical"
          requiredMark="optional"
          initialValues={initialValues}
          disabled={submitting}
        >
          <Form.Item
            name="name"
            label="游戏名称"
            rules={[
              { required: true, whitespace: true, message: '请输入游戏名称' },
              { max: 120, message: '游戏名称最多 120 个字符' },
            ]}
          >
            <Input
              placeholder="例如：艾尔登法环 / 崩坏：星穹铁道"
              maxLength={120}
              showCount
            />
          </Form.Item>

          <Form.Item
            name="slug"
            label="可读标识（Slug，可选）"
            extra="仅允许小写英文字母、数字和连字符（-），1~64 位，用于快速辨识项目。"
            rules={[
              {
                validator: async (_, rawValue?: string) => {
                  const value = rawValue?.trim().toLowerCase() ?? ''
                  if (!value) return
                  if (!GAME_SLUG_PATTERN.test(value)) {
                    throw new Error(
                      '仅允许小写英文字母、数字与连字符(-)，不能以连字符开头或结尾',
                    )
                  }
                },
              },
            ]}
          >
            <Input
              placeholder="例如：elden-ring"
              maxLength={64}
              allowClear
              className="glh-mono"
            />
          </Form.Item>

          <Form.Item
            name="artStyleAnchor"
            label="画风视觉锚点（可选）"
            extra="描述整体画风、时代质感、光影与色彩基准，供下游视觉检索与创作参考。"
            rules={[{ max: 2000, message: '画风视觉锚点最多 2000 个字符' }]}
          >
            <Input.TextArea
              rows={3}
              maxLength={2000}
              showCount
              placeholder="例如：写实暗黑中世纪油画质感，低饱和青灰阴影配琥珀暖金圣光，哥特石雕建筑与破败荒野。"
            />
          </Form.Item>

          <Form.Item
            name="description"
            label="项目简介（可选）"
            rules={[{ max: 2000, message: '项目简介最多 2000 个字符' }]}
          >
            <Input.TextArea
              rows={4}
              maxLength={2000}
              showCount
              placeholder="简要记录该游戏的世界观范围、收纳的版本章节或素材用途说明。"
            />
          </Form.Item>
        </Form>

        {editingGame ? (
          <div className="glh-meta-box">
            <Space orientation="vertical" size={6} style={{ width: '100%' }}>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 8,
                  flexWrap: 'wrap',
                }}
              >
                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  不可变项目 UUID（用于 API / MCP 隔离寻址）
                </Text>
                <Text code copyable={{ text: editingGame.id }} style={{ fontSize: 12 }}>
                  {editingGame.id}
                </Text>
              </div>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 8,
                  flexWrap: 'wrap',
                }}
              >
                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  独立物理目录
                </Text>
                <Text code style={{ fontSize: 12 }}>
                  data/games/{editingGame.id}/
                </Text>
              </div>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 8,
                  flexWrap: 'wrap',
                }}
              >
                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  创建时间 / 更新时间
                </Text>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {formatDateTime(editingGame.createdAt)} ·{' '}
                  {formatDateTime(editingGame.updatedAt)}
                </Text>
              </div>
            </Space>
          </div>
        ) : null}
      </Space>
    </Drawer>
  )
}
