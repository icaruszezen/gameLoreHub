import { useMemo, useState } from 'react'
import {
  Alert,
  App as AntdApp,
  AutoComplete,
  Button,
  Drawer,
  Form,
  Input,
  Select,
  Space,
  Tag,
  Typography,
} from 'antd'
import { FilePlus2, Pencil, Save, Trash2 } from 'lucide-react'
import type { VectorSyncResult } from '../api/assets'
import { ApiError } from '../api/client'
import {
  CHUNK_EMBEDDING_STATUS_LABELS,
  createDocumentChunk,
  updateChunk,
  type ChunkItem,
  type ChunkMutationResponse,
} from '../api/documents'
import { ENTITY_TYPE_CONFIG, type EntityListItem } from '../api/entities'

const { Text } = Typography
const { TextArea } = Input

interface ChunkFormValues {
  headingPath?: string
  content: string
  linkedEntityIds?: string[]
}

export interface ChunkEditDrawerProps {
  gameId: string
  documentId: string
  documentTitle: string
  open: boolean
  sessionKey: number
  editingChunk: ChunkItem | null
  insertAfterChunk: ChunkItem | null
  availableHeadingPaths: string[]
  entities: EntityListItem[]
  onClose: () => void
  onSaved: (saved: ChunkMutationResponse, isCreate: boolean) => Promise<void> | void
  onRequestDelete?: (chunk: ChunkItem) => void
}

function estimateTokensApprox(text: string): number {
  const cleaned = text.trim()
  if (!cleaned) return 0
  const cjk = (cleaned.match(/[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]/g) ?? []).length
  const nonCjkRuns =
    cleaned.match(/[^\s\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]+/g) ?? []
  const nonCjkTokens = nonCjkRuns.reduce(
    (sum, run) => sum + Math.max(1, Math.ceil(run.length / 4)),
    0,
  )
  return Math.max(1, cjk + nonCjkTokens)
}

export function ChunkEditDrawer(props: ChunkEditDrawerProps) {
  const key = props.open
    ? `${props.gameId}-${props.documentId}-${props.editingChunk?.id ?? 'new'}-${props.insertAfterChunk?.id ?? 'end'}-${props.sessionKey}`
    : 'closed'
  return <ChunkEditDrawerInner key={key} {...props} />
}

function ChunkEditDrawerInner({
  gameId,
  documentId,
  documentTitle,
  open,
  editingChunk,
  insertAfterChunk,
  availableHeadingPaths,
  entities,
  onClose,
  onSaved,
  onRequestDelete,
}: ChunkEditDrawerProps) {
  const { message } = AntdApp.useApp()
  const [form] = Form.useForm<ChunkFormValues>()
  const [saving, setSaving] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [lastSync, setLastSync] = useState<VectorSyncResult | null>(null)

  const isEdit = editingChunk !== null
  const watchedContent = Form.useWatch('content', form) ?? ''

  const entityOptions = useMemo(
    () =>
      entities.map((item) => ({
        value: item.id,
        label: `${item.name}（${ENTITY_TYPE_CONFIG[item.type].label}）`,
        searchText: `${item.name} ${item.aliases.join(' ')} ${item.faction}`.toLowerCase(),
      })),
    [entities],
  )

  const headingOptions = useMemo(
    () => availableHeadingPaths.map((hp) => ({ value: hp, label: hp })),
    [availableHeadingPaths],
  )

  const initialValues = useMemo<ChunkFormValues>(
    () =>
      editingChunk
        ? {
            headingPath: editingChunk.headingPath,
            content: editingChunk.content,
            linkedEntityIds: editingChunk.linkedEntityIds,
          }
        : {
            headingPath: insertAfterChunk?.headingPath ?? '',
            content: '',
            linkedEntityIds: [],
          },
    [editingChunk, insertAfterChunk],
  )

  const handleClose = () => {
    if (saving) return
    onClose()
  }

  const handleSubmit = async () => {
    let values: ChunkFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }

    setErrorMsg(null)
    setSaving(true)
    try {
      let saved: ChunkMutationResponse
      if (editingChunk) {
        saved = await updateChunk(gameId, editingChunk.id, {
          headingPath: values.headingPath?.trim() ?? '',
          content: values.content.trim(),
          linkedEntityIds: values.linkedEntityIds ?? [],
        })
      } else {
        saved = await createDocumentChunk(gameId, documentId, {
          headingPath: values.headingPath?.trim() ?? '',
          content: values.content.trim(),
          linkedEntityIds: values.linkedEntityIds ?? [],
          afterChunkId: insertAfterChunk?.id ?? null,
        })
      }

      setLastSync(saved.vectorSync ?? null)
      const syncStatus = saved.vectorSync?.status
      if (
        syncStatus === 'unconfigured' ||
        syncStatus === 'dim_mismatch' ||
        syncStatus === 'error'
      ) {
        message.warning(
          saved.vectorSync?.message || '切片已保存，但语义向量索引同步未完成',
          6,
        )
      } else {
        message.success(
          isEdit
            ? '切片已精修保存，中文分词与语义向量已即时更新'
            : '切片已新增并完成索引同步',
        )
      }

      await onSaved(saved, !isEdit)
      onClose()
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : '保存切片失败，请稍后重试')
    } finally {
      setSaving(false)
    }
  }

  const charCount = watchedContent.trim().length
  const tokenEst = estimateTokensApprox(watchedContent)

  const embTagColor =
    editingChunk?.embeddingStatus === 'ready'
      ? 'success'
      : editingChunk?.embeddingStatus === 'error'
        ? 'error'
        : 'default'

  return (
    <Drawer
      open={open}
      size={720}
      destroyOnHidden
      mask={{ closable: !saving }}
      onClose={handleClose}
      title={
        <Space size={8} align="center" wrap>
          {isEdit ? (
            <Pencil size={16} strokeWidth={1.75} />
          ) : (
            <FilePlus2 size={16} strokeWidth={1.75} />
          )}
          <span>
            {isEdit
              ? `精修切片 #${editingChunk.seqIndex + 1}`
              : insertAfterChunk
                ? `在切片 #${insertAfterChunk.seqIndex + 1} 后方插入新切片`
                : '新增知识切片'}
          </span>
          {editingChunk?.isManualEdited ? (
            <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
              手工精修
            </Tag>
          ) : null}
          {editingChunk ? (
            <Tag color={embTagColor} variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
              {CHUNK_EMBEDDING_STATUS_LABELS[editingChunk.embeddingStatus]}
            </Tag>
          ) : null}
        </Space>
      }
      footer={
        <div className="glh-drawer-footer-row">
          <div>
            {isEdit && onRequestDelete ? (
              <Button
                danger
                disabled={saving}
                icon={<Trash2 size={14} strokeWidth={1.75} />}
                onClick={() => onRequestDelete(editingChunk)}
              >
                删除此切片
              </Button>
            ) : (
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                所属文档：{documentTitle}
              </Text>
            )}
          </div>
          <Space size={8}>
            <Button onClick={handleClose} disabled={saving}>
              取消
            </Button>
            <Button
              type="primary"
              loading={saving}
              icon={<Save size={14} strokeWidth={1.75} />}
              onClick={() => void handleSubmit()}
            >
              {isEdit ? '保存并同步索引' : '新增并同步索引'}
            </Button>
          </Space>
        </div>
      }
    >
      <Space orientation="vertical" size={14} style={{ width: '100%' }}>
        <Alert
          type="info"
          showIcon
          title={
            isEdit
              ? '修改正文或章节路径后将标记为「手工精修」并即时更新分词与向量索引；若仅增删关联实体则保留原标记且不重复计算向量。'
              : insertAfterChunk
                ? `新切片将插入至切片 #${insertAfterChunk.seqIndex + 1} 之后并自动重排顺序，同时标记为「手工精修」。`
                : '新切片将追加至当前文档末尾并标记为「手工精修」，保存后即时纳入混合检索。'
          }
        />

        {errorMsg ? <Alert type="error" showIcon title={errorMsg} /> : null}

        {lastSync && lastSync.message && lastSync.status !== 'synced' ? (
          <Alert type="warning" showIcon title={lastSync.message} />
        ) : null}

        <Form<ChunkFormValues>
          form={form}
          layout="vertical"
          requiredMark="optional"
          initialValues={initialValues}
          disabled={saving}
        >
          <Form.Item
            name="headingPath"
            label="章节标题路径（headingPath，可选）"
            extra="用于记录该段剧情或设定所属的章节层级，检索结果会连同出处一并返回。"
            rules={[{ max: 500, message: '章节路径不能超过 500 个字符' }]}
          >
            <AutoComplete
              options={headingOptions}
              allowClear
              placeholder="例如：第一章 天空圣殿的陨落 / 誓言破碎"
              filterOption={(input, option) =>
                String(option?.value ?? '')
                  .toLowerCase()
                  .includes(input.trim().toLowerCase())
              }
            />
          </Form.Item>

          <Form.Item
            name="content"
            label={
              <Space size={10} align="center">
                <span>切片正文内容</span>
                <Text type="secondary" style={{ fontSize: 12, fontWeight: 400 }}>
                  {charCount} 字 · 约 {tokenEst} tokens
                </Text>
              </Space>
            }
            rules={[
              { required: true, message: '请输入切片正文内容' },
              { whitespace: true, message: '切片正文内容不能为空白' },
              { max: 20000, message: '单条切片内容不能超过 20,000 字' },
            ]}
          >
            <TextArea
              autoSize={{ minRows: 10, maxRows: 22 }}
              placeholder="输入或精修该切片的剧情、对话或世界观正文..."
              style={{ lineHeight: 1.7 }}
            />
          </Form.Item>

          <Form.Item
            name="linkedEntityIds"
            label="关联实体（可选，限定当前游戏）"
            extra="绑定该切片直接涉及的角色、场景、道具或势力，便于下游检索与知识联动。"
          >
            <Select
              mode="multiple"
              allowClear
              showSearch={{
                filterOption: (input, option) =>
                  String(option?.searchText ?? '').includes(input.trim().toLowerCase()),
              }}
              maxTagCount="responsive"
              placeholder={
                entityOptions.length > 0
                  ? '搜索并选择关联实体...'
                  : '当前游戏尚未创建实体'
              }
              options={entityOptions}
              notFoundContent="未找到匹配的实体"
            />
          </Form.Item>
        </Form>
      </Space>
    </Drawer>
  )
}
