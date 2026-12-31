import { useState } from 'react'
import {
  Alert,
  Checkbox,
  Collapse,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Typography,
} from 'antd'
import { FileJson2, RotateCw, SlidersHorizontal } from 'lucide-react'
import { ApiError } from '../api/client'
import {
  DEFAULT_CHUNK_OVERLAP,
  DEFAULT_CHUNK_SIZE,
  DEFAULT_MIN_CHUNK_SIZE,
  reparseDocument,
  type DocumentItem,
  type DocumentReparseResponse,
  type JsonMappingPayload,
} from '../api/documents'

const { Text } = Typography

interface DocumentReparseModalProps {
  gameId: string
  document: DocumentItem | null
  open: boolean
  sessionKey: number
  onClose: () => void
  onReparsed: (result: DocumentReparseResponse) => Promise<void> | void
}

export function DocumentReparseModal(props: DocumentReparseModalProps) {
  const key = props.open && props.document ? `${props.document.id}-${props.sessionKey}` : 'closed'
  return <DocumentReparseModalInner key={key} {...props} />
}

function DocumentReparseModalInner({
  gameId,
  document,
  open,
  onClose,
  onReparsed,
}: DocumentReparseModalProps) {
  const [chunkSize, setChunkSize] = useState<number>(DEFAULT_CHUNK_SIZE)
  const [chunkOverlap, setChunkOverlap] = useState<number>(DEFAULT_CHUNK_OVERLAP)
  const [minChunkSize, setMinChunkSize] = useState<number>(DEFAULT_MIN_CHUNK_SIZE)
  const [overwriteManual, setOverwriteManual] = useState(false)
  const [serverManualCount, setServerManualCount] = useState<number | null>(null)

  // Optional JSON mapping overrides when reparsing a JSON document.
  const [itemsPath, setItemsPath] = useState('')
  const [titleField, setTitleField] = useState('')
  const [contentField, setContentField] = useState('')
  const [headingField, setHeadingField] = useState('')
  const [extraFields, setExtraFields] = useState<string[]>([])

  const [submitting, setSubmitting] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const manualCount = serverManualCount ?? document?.manualEditedCount ?? 0
  const requiresOverwriteAck = manualCount > 0
  const maxOverlap = Math.floor(chunkSize / 2)

  const handleChunkSizeChange = (val: number | null) => {
    const nextSize =
      typeof val === 'number' && Number.isFinite(val) ? Math.round(val) : DEFAULT_CHUNK_SIZE
    const clamped = Math.max(200, Math.min(4000, nextSize))
    setChunkSize(clamped)
    const nextMaxOverlap = Math.floor(clamped / 2)
    if (chunkOverlap > nextMaxOverlap) {
      setChunkOverlap(nextMaxOverlap)
    }
  }

  const handleConfirm = async () => {
    if (!document) return
    if (requiresOverwriteAck && !overwriteManual) {
      setErrorMsg('请先勾选确认覆盖手工精修切片，再执行重新解析')
      return
    }
    setErrorMsg(null)
    setSubmitting(true)
    try {
      let jsonMapping: JsonMappingPayload | null = null
      if (document.sourceFormat === 'json') {
        const candidate: JsonMappingPayload = {
          itemsPath: itemsPath.trim() || undefined,
          titleField: titleField.trim() || undefined,
          contentField: contentField.trim() || undefined,
          headingField: headingField.trim() || undefined,
          extraFields: extraFields.length > 0 ? extraFields : undefined,
        }
        if (
          candidate.itemsPath ||
          candidate.titleField ||
          candidate.contentField ||
          candidate.headingField ||
          (candidate.extraFields && candidate.extraFields.length > 0)
        ) {
          jsonMapping = candidate
        }
      }

      const res = await reparseDocument(gameId, document.id, {
        overwriteManual: requiresOverwriteAck ? overwriteManual : false,
        chunkSize,
        chunkOverlap: Math.min(chunkOverlap, maxOverlap),
        minChunkSize,
        jsonMapping,
      })
      await onReparsed(res)
      onClose()
    } catch (err) {
      if (err instanceof ApiError && err.code === 'MANUAL_EDITED_CHUNKS_EXIST') {
        const details = err.details as { manualEditedCount?: number } | null
        if (typeof details?.manualEditedCount === 'number') {
          setServerManualCount(details.manualEditedCount)
        }
        setOverwriteManual(false)
        setErrorMsg(err.message)
      } else {
        setErrorMsg(err instanceof ApiError ? err.message : '发起重新解析任务失败')
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open={open}
      onCancel={() => {
        if (!submitting) onClose()
      }}
      onOk={() => void handleConfirm()}
      confirmLoading={submitting}
      okText="开始重新解析"
      cancelText="取消"
      okButtonProps={{
        danger: requiresOverwriteAck,
        disabled: requiresOverwriteAck && !overwriteManual,
      }}
      width={560}
      destroyOnHidden
      mask={{ closable: !submitting }}
      title={
        <Space size={8} align="center">
          <RotateCw size={16} strokeWidth={1.75} />
          <span>重新解析文档</span>
        </Space>
      }
    >
      <Space orientation="vertical" size={14} style={{ width: '100%' }}>
        <Text type="secondary" style={{ fontSize: 13 }}>
          将从磁盘备份（<Text code>{document?.rawPath}</Text>
          ）重新读取原始文档、执行切片并刷新中文分词与语义向量索引。
        </Text>

        {requiresOverwriteAck ? (
          <Alert
            type="warning"
            showIcon
            title={`检测到 ${manualCount} 条手工精修切片（默认受保护）`}
            description={
              <Space orientation="vertical" size={8} style={{ width: '100%', marginTop: 4 }}>
                <Text style={{ fontSize: 13 }}>
                  重新解析将清空该文档当前全部切片并按原文件重新切分，包含人工修改和新增的切片。若仅需修复向量索引，请使用「重建向量索引」而非重新解析。
                </Text>
                <Checkbox
                  checked={overwriteManual}
                  disabled={submitting}
                  onChange={(e) => {
                    setOverwriteManual(e.target.checked)
                    if (e.target.checked) setErrorMsg(null)
                  }}
                >
                  <Text strong>
                    我已确认，覆盖全部 {manualCount} 条手工精修切片并重新生成
                  </Text>
                </Checkbox>
              </Space>
            }
          />
        ) : (
          <Alert
            type="info"
            showIcon
            title="该文档当前不包含手工精修切片，可直接重新解析并刷新索引。"
          />
        )}

        {errorMsg ? <Alert type="error" showIcon title={errorMsg} /> : null}

        <div className="glh-doc-chunk-params-grid" style={{ marginTop: 0 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
              单切片目标字数上限（200–4000）
            </Text>
            <InputNumber
              style={{ width: '100%', marginTop: 4 }}
              min={200}
              max={4000}
              step={50}
              value={chunkSize}
              disabled={submitting}
              suffix="字"
              onChange={handleChunkSizeChange}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
              相邻切片重叠字数（0–{maxOverlap}）
            </Text>
            <InputNumber
              style={{ width: '100%', marginTop: 4 }}
              min={0}
              max={maxOverlap}
              step={10}
              value={chunkOverlap}
              disabled={submitting}
              suffix="字"
              onChange={(val) =>
                setChunkOverlap(
                  typeof val === 'number' && Number.isFinite(val)
                    ? Math.max(0, Math.min(maxOverlap, Math.round(val)))
                    : DEFAULT_CHUNK_OVERLAP,
                )
              }
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
              同级短小节合并阈值（0 关闭，默认 {DEFAULT_MIN_CHUNK_SIZE}）
            </Text>
            <InputNumber
              style={{ width: '100%', marginTop: 4 }}
              min={0}
              max={1000}
              step={20}
              value={minChunkSize}
              disabled={submitting}
              suffix="字"
              onChange={(val) =>
                setMinChunkSize(
                  typeof val === 'number' && Number.isFinite(val)
                    ? Math.max(0, Math.min(1000, Math.round(val)))
                    : DEFAULT_MIN_CHUNK_SIZE,
                )
              }
            />
          </div>
        </div>

        {document?.sourceFormat === 'json' ? (
          <Collapse
            size="small"
            ghost
            items={[
              {
                key: 'json-mapping',
                label: (
                  <Space size={6} align="center">
                    <FileJson2 size={14} strokeWidth={1.75} />
                    <Text style={{ fontSize: 13 }}>
                      自定义 JSON 字段映射（可选，留空自动识别）
                    </Text>
                  </Space>
                ),
                children: (
                  <Space orientation="vertical" size={10} style={{ width: '100%' }}>
                    <div className="glh-doc-json-grid" style={{ marginTop: 0 }}>
                      <div>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          数组路径（itemsPath）
                        </Text>
                        <Input
                          style={{ marginTop: 4 }}
                          value={itemsPath}
                          disabled={submitting}
                          placeholder="如 data.items"
                          onChange={(e) => setItemsPath(e.target.value)}
                        />
                      </div>
                      <div>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          标题字段（titleField）
                        </Text>
                        <Input
                          style={{ marginTop: 4 }}
                          value={titleField}
                          disabled={submitting}
                          placeholder="如 title / name"
                          onChange={(e) => setTitleField(e.target.value)}
                        />
                      </div>
                      <div>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          正文字段（contentField）
                        </Text>
                        <Input
                          style={{ marginTop: 4 }}
                          value={contentField}
                          disabled={submitting}
                          placeholder="如 content / text"
                          onChange={(e) => setContentField(e.target.value)}
                        />
                      </div>
                      <div>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          层级标题字段（headingField）
                        </Text>
                        <Input
                          style={{ marginTop: 4 }}
                          value={headingField}
                          disabled={submitting}
                          placeholder="如 chapter / section"
                          onChange={(e) => setHeadingField(e.target.value)}
                        />
                      </div>
                    </div>
                    <div>
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        附加元数据字段（extraFields）
                      </Text>
                      <Select
                        mode="tags"
                        style={{ width: '100%', marginTop: 4 }}
                        value={extraFields}
                        disabled={submitting}
                        placeholder="输入字段名并回车，如 speaker、faction"
                        onChange={setExtraFields}
                      />
                    </div>
                  </Space>
                ),
              },
            ]}
          />
        ) : (
          <Space size={6} align="center">
            <SlidersHorizontal
              size={13.5}
              strokeWidth={1.75}
              style={{ color: 'var(--glh-text-tertiary)' }}
            />
            <Text type="secondary" style={{ fontSize: 12 }}>
              调整窗口大小或重叠字数可重新优化长段剧情切片粒度。
            </Text>
          </Space>
        )}
      </Space>
    </Modal>
  )
}
