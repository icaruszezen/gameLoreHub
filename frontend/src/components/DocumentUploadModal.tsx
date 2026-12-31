import { useEffect, useMemo, useState } from 'react'
import {
  Alert,
  AutoComplete,
  Button,
  Collapse,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Tag,
  Typography,
  Upload,
} from 'antd'
import type { UploadFile } from 'antd'
import {
  AlertCircle,
  CheckCircle2,
  CopyCheck,
  FileJson2,
  FileUp,
  SlidersHorizontal,
  Trash2,
} from 'lucide-react'
import { formatFileSize } from '../api/assets'
import { ApiError } from '../api/client'
import {
  ACCEPTED_DOCUMENT_EXTENSIONS,
  DEFAULT_CHUNK_OVERLAP,
  DEFAULT_CHUNK_SIZE,
  DEFAULT_MIN_CHUNK_SIZE,
  DOCUMENT_CATEGORY_LABELS,
  DOCUMENT_CATEGORY_LIST,
  isJsonFilename,
  MAX_UPLOAD_DOCUMENTS_PER_BATCH,
  uploadDocuments,
  type DocumentCategory,
  type DocumentUploadResponse,
  type JsonMappingPayload,
} from '../api/documents'
import {
  extractFieldsForItemsPath,
  inspectJsonFile,
  type JsonInspectionResult,
} from '../utils/jsonPreview'

const { Text } = Typography

interface DocumentUploadModalProps {
  gameId: string
  open: boolean
  sessionKey: number
  initialCategory: DocumentCategory
  initialFiles?: File[]
  onClose: () => void
  onUploaded: (result: DocumentUploadResponse) => Promise<void> | void
}

interface StagedDocEntry {
  uid: string
  file: File
}

function getFileExtBadge(filename: string): string {
  const dot = filename.lastIndexOf('.')
  if (dot < 0) return 'FILE'
  return filename.slice(dot + 1).toUpperCase().slice(0, 6)
}

export function DocumentUploadModal({
  gameId,
  open,
  sessionKey,
  initialCategory,
  initialFiles,
  onClose,
  onUploaded,
}: DocumentUploadModalProps) {
  return (
    <DocumentUploadModalInner
      key={open ? `${gameId}-${sessionKey}` : 'closed'}
      gameId={gameId}
      open={open}
      initialCategory={initialCategory}
      initialFiles={initialFiles}
      onClose={onClose}
      onUploaded={onUploaded}
    />
  )
}

function DocumentUploadModalInner({
  gameId,
  open,
  initialCategory,
  initialFiles,
  onClose,
  onUploaded,
}: Omit<DocumentUploadModalProps, 'sessionKey'>) {
  const [stagedFiles, setStagedFiles] = useState<StagedDocEntry[]>(() =>
    (initialFiles ?? []).map((file, idx) => ({
      uid: `init-${idx}-${file.name}-${file.size}`,
      file,
    })),
  )
  const [category, setCategory] = useState<DocumentCategory>(initialCategory)
  const [folderPath, setFolderPath] = useState('')

  // Optional JSON field mapping state (blank = backend auto-detection).
  const [itemsPath, setItemsPath] = useState('')
  const [titleField, setTitleField] = useState('')
  const [contentField, setContentField] = useState('')
  const [headingField, setHeadingField] = useState('')
  const [extraFields, setExtraFields] = useState<string[]>([])
  const [jsonInspection, setJsonInspection] = useState<JsonInspectionResult | null>(null)

  // Optional advanced chunking parameters.
  const [chunkSize, setChunkSize] = useState<number>(DEFAULT_CHUNK_SIZE)
  const [chunkOverlap, setChunkOverlap] = useState<number>(DEFAULT_CHUNK_OVERLAP)
  const [minChunkSize, setMinChunkSize] = useState<number>(DEFAULT_MIN_CHUNK_SIZE)

  const [uploading, setUploading] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [result, setResult] = useState<DocumentUploadResponse | null>(null)

  const firstJsonFile = useMemo(
    () => stagedFiles.find((entry) => isJsonFilename(entry.file.name))?.file ?? null,
    [stagedFiles],
  )

  useEffect(() => {
    if (!open || !firstJsonFile) {
      return
    }
    let active = true
    void inspectJsonFile(firstJsonFile).then((info) => {
      if (!active) return
      setJsonInspection(info)
    })
    return () => {
      active = false
    }
  }, [open, firstJsonFile])

  const activeJsonInspection =
    firstJsonFile && jsonInspection?.filename === firstJsonFile.name
      ? jsonInspection
      : null

  const categoryOptions = useMemo(
    () =>
      DOCUMENT_CATEGORY_LIST.map((cat) => ({
        value: cat,
        label: DOCUMENT_CATEGORY_LABELS[cat],
      })),
    [],
  )

  const candidateItemsPathOptions = useMemo(
    () =>
      (activeJsonInspection?.candidateItemsPaths ?? []).map((path) => ({
        value: path,
        label: path,
      })),
    [activeJsonInspection],
  )

  const candidateFieldOptions = useMemo(() => {
    if (!activeJsonInspection) return []
    const trimmedPath = itemsPath.trim()
    if (trimmedPath && activeJsonInspection.rawText) {
      const custom = extractFieldsForItemsPath(activeJsonInspection.rawText, trimmedPath)
      if (custom) {
        return custom.candidateFields.map((field) => ({ value: field, label: field }))
      }
    }
    return activeJsonInspection.candidateFields.map((field) => ({
      value: field,
      label: field,
    }))
  }, [activeJsonInspection, itemsPath])

  const maxOverlap = Math.floor(chunkSize / 2)

  const handleClose = () => {
    if (uploading) return
    onClose()
  }

  const handleChunkSizeChange = (val: number | null) => {
    const nextSize = typeof val === 'number' && Number.isFinite(val) ? Math.round(val) : DEFAULT_CHUNK_SIZE
    const clampedSize = Math.max(200, Math.min(4000, nextSize))
    setChunkSize(clampedSize)
    const nextMaxOverlap = Math.floor(clampedSize / 2)
    if (chunkOverlap > nextMaxOverlap) {
      setChunkOverlap(nextMaxOverlap)
    }
  }

  const handleRemoveFile = (uid: string) => {
    setStagedFiles((prev) => prev.filter((item) => item.uid !== uid))
  }

  const handleStartUpload = async () => {
    if (stagedFiles.length === 0) {
      setErrorMsg('请先选择或拖拽至少一个知识文档文件')
      return
    }
    if (stagedFiles.length > MAX_UPLOAD_DOCUMENTS_PER_BATCH) {
      setErrorMsg(`单次最多导入 ${MAX_UPLOAD_DOCUMENTS_PER_BATCH} 份文档，请分批上传`)
      return
    }
    setErrorMsg(null)
    setUploading(true)
    try {
      let jsonMapping: JsonMappingPayload | null = null
      if (firstJsonFile) {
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

      const res = await uploadDocuments(gameId, {
        files: stagedFiles.map((entry) => entry.file),
        category,
        folderPath: folderPath.trim() || undefined,
        jsonMapping,
        chunkSize,
        chunkOverlap: Math.min(chunkOverlap, maxOverlap),
        minChunkSize,
      })
      setResult(res)
      await onUploaded(res)
      if (res.failedCount === 0 && res.duplicateCount === 0 && res.queuedCount > 0) {
        onClose()
      }
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : '文档上传失败，请稍后重试'
      setErrorMsg(msg)
    } finally {
      setUploading(false)
    }
  }

  const hasResult = result !== null

  return (
    <Modal
      open={open}
      onCancel={handleClose}
      width={660}
      destroyOnHidden
      mask={{ closable: !uploading }}
      title={
        <Space size={8} align="center">
          <FileUp size={17} strokeWidth={1.75} />
          <span>导入知识文档</span>
        </Space>
      }
      footer={
        hasResult ? (
          <Space>
            <Button
              onClick={() => {
                setStagedFiles([])
                setResult(null)
                setErrorMsg(null)
              }}
            >
              继续导入
            </Button>
            <Button type="primary" onClick={handleClose}>
              完成
            </Button>
          </Space>
        ) : (
          <Space>
            <Button onClick={handleClose} disabled={uploading}>
              取消
            </Button>
            <Button
              type="primary"
              loading={uploading}
              disabled={stagedFiles.length === 0}
              onClick={() => void handleStartUpload()}
            >
              {stagedFiles.length > 0
                ? `开始导入并解析（${stagedFiles.length} 份）`
                : '开始导入并解析'}
            </Button>
          </Space>
        )
      }
    >
      <Space orientation="vertical" size={14} style={{ width: '100%' }}>
        {errorMsg ? (
          <Alert type="error" showIcon title={errorMsg} />
        ) : null}

        {!hasResult ? (
          <>
            <Upload.Dragger
              multiple
              accept={ACCEPTED_DOCUMENT_EXTENSIONS}
              showUploadList={false}
              disabled={uploading}
              beforeUpload={(file: UploadFile & File) => {
                setErrorMsg(null)
                setStagedFiles((prev) => [
                  ...prev,
                  {
                    uid: file.uid || `${Date.now()}-${Math.random()}-${file.name}`,
                    file,
                  },
                ])
                return false
              }}
              className="glh-upload-dragger"
            >
              <div className="glh-upload-dragger-inner">
                <FileUp
                  size={22}
                  strokeWidth={1.75}
                  style={{ color: 'var(--glh-text-secondary)' }}
                />
                <Text strong style={{ fontSize: 13.5 }}>
                  点击选择或将文档拖拽至此区域
                </Text>
                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  支持 MD、TXT、PDF、DOCX、JSON 批量导入，后台异步解析并保留标题层级切片
                </Text>
              </div>
            </Upload.Dragger>

            {stagedFiles.length > 0 ? (
              <div className="glh-doc-staged-list">
                <div className="glh-doc-staged-header">
                  <Text type="secondary" style={{ fontSize: 12.5 }}>
                    待导入文件（{stagedFiles.length}）
                  </Text>
                  <Button
                    type="text"
                    size="small"
                    disabled={uploading}
                    onClick={() => setStagedFiles([])}
                  >
                    清空列表
                  </Button>
                </div>
                <div className="glh-doc-staged-scroll">
                  {stagedFiles.map((entry) => (
                    <div key={entry.uid} className="glh-doc-staged-row">
                      <Space size={8} style={{ minWidth: 0, flex: 1 }}>
                        <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                          {getFileExtBadge(entry.file.name)}
                        </Tag>
                        <Text ellipsis style={{ maxWidth: 380, fontSize: 13 }}>
                          {entry.file.name}
                        </Text>
                        <Text type="secondary" style={{ fontSize: 12, flexShrink: 0 }}>
                          {formatFileSize(entry.file.size)}
                        </Text>
                      </Space>
                      <Button
                        type="text"
                        size="small"
                        disabled={uploading}
                        aria-label={`移除 ${entry.file.name}`}
                        icon={<Trash2 size={14} strokeWidth={1.75} />}
                        onClick={() => handleRemoveFile(entry.uid)}
                      />
                    </div>
                  ))}
                </div>
              </div>
            ) : null}

            <div className="glh-doc-modal-section">
              <div className="glh-doc-modal-field">
                <Text strong style={{ fontSize: 13 }}>
                  目标文档分类
                </Text>
                <Select
                  style={{ width: '100%', marginTop: 6 }}
                  value={category}
                  disabled={uploading}
                  options={categoryOptions}
                  onChange={(val) => setCategory(val)}
                />
              </div>
              <div className="glh-doc-modal-field" style={{ marginTop: 10 }}>
                <Text strong style={{ fontSize: 13 }}>
                  目录层级路径（可选）
                </Text>
                <Input
                  style={{ marginTop: 6 }}
                  value={folderPath}
                  disabled={uploading}
                  maxLength={300}
                  placeholder="例如：剧情/主线/第一章（留空归入根目录，支持 / 分隔）"
                  onChange={(e) => setFolderPath(e.target.value)}
                />
              </div>
            </div>

            {firstJsonFile ? (
              <div className="glh-doc-json-panel">
                <div className="glh-doc-json-panel-header">
                  <Space size={6} align="center">
                    <FileJson2 size={15} strokeWidth={1.75} />
                    <Text strong style={{ fontSize: 13 }}>
                      JSON 字段映射（可选，留空自动识别）
                    </Text>
                  </Space>
                  {activeJsonInspection ? (
                    activeJsonInspection.valid ? (
                      <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
                        {activeJsonInspection.skippedLarge
                          ? '大文件（上传后由后端解析）'
                          : activeJsonInspection.rootKind === 'array'
                            ? `根数组 · ${activeJsonInspection.itemCount} 条`
                            : activeJsonInspection.rootKind === 'wrapped_array'
                              ? `嵌套数组 ${activeJsonInspection.detectedItemsPath} · ${activeJsonInspection.itemCount} 条`
                              : '单对象记录'}
                      </Tag>
                    ) : (
                      <Tag color="error" variant="outlined" style={{ marginInlineEnd: 0 }}>
                        语法异常
                      </Tag>
                    )
                  ) : null}
                </div>

                {activeJsonInspection && !activeJsonInspection.valid ? (
                  <Alert
                    type="warning"
                    showIcon
                    style={{ marginTop: 8 }}
                    title={`本地预检发现 ${activeJsonInspection.filename} 语法异常`}
                    description={activeJsonInspection.error}
                  />
                ) : null}

                <div className="glh-doc-json-grid">
                  <div>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      数组路径（itemsPath）
                    </Text>
                    <AutoComplete
                      style={{ width: '100%', marginTop: 4 }}
                      value={itemsPath}
                      options={candidateItemsPathOptions}
                      disabled={uploading}
                      placeholder={
                        activeJsonInspection?.detectedItemsPath
                          ? `自动识别：${activeJsonInspection.detectedItemsPath}`
                          : '留空自动识别（如 data.items）'
                      }
                      allowClear
                      onChange={setItemsPath}
                    />
                  </div>
                  <div>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      标题字段（titleField）
                    </Text>
                    <AutoComplete
                      style={{ width: '100%', marginTop: 4 }}
                      value={titleField}
                      options={candidateFieldOptions}
                      disabled={uploading}
                      placeholder="留空自动识别（如 title / name）"
                      allowClear
                      onChange={setTitleField}
                    />
                  </div>
                  <div>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      正文字段（contentField）
                    </Text>
                    <AutoComplete
                      style={{ width: '100%', marginTop: 4 }}
                      value={contentField}
                      options={candidateFieldOptions}
                      disabled={uploading}
                      placeholder="留空自动识别（如 content / text）"
                      allowClear
                      onChange={setContentField}
                    />
                  </div>
                  <div>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      层级标题字段（headingField）
                    </Text>
                    <AutoComplete
                      style={{ width: '100%', marginTop: 4 }}
                      value={headingField}
                      options={candidateFieldOptions}
                      disabled={uploading}
                      placeholder="可选（如 chapter / section）"
                      allowClear
                      onChange={setHeadingField}
                    />
                  </div>
                </div>

                <div style={{ marginTop: 10 }}>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    附加元数据字段（extraFields，拼入每条切片顶部）
                  </Text>
                  <Select
                    mode="tags"
                    style={{ width: '100%', marginTop: 4 }}
                    value={extraFields}
                    disabled={uploading}
                    options={candidateFieldOptions}
                    placeholder="可选，如 speaker、faction、tags"
                    onChange={setExtraFields}
                  />
                </div>
              </div>
            ) : null}

            <Collapse
              size="small"
              ghost
              items={[
                {
                  key: 'chunk-params',
                  label: (
                    <Space size={6} align="center">
                      <SlidersHorizontal size={14} strokeWidth={1.75} />
                      <Text style={{ fontSize: 13 }}>
                        高级切片参数（默认 {DEFAULT_CHUNK_SIZE} 字窗口 / {DEFAULT_CHUNK_OVERLAP}{' '}
                        字重叠）
                      </Text>
                    </Space>
                  ),
                  children: (
                    <div className="glh-doc-chunk-params-grid">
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
                          disabled={uploading}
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
                          disabled={uploading}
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
                          disabled={uploading}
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
                  ),
                },
              ]}
            />
          </>
        ) : (
          <div className="glh-doc-upload-result">
            <Alert
              type={
                result.failedCount > 0
                  ? result.queuedCount > 0 || result.duplicateCount > 0
                    ? 'warning'
                    : 'error'
                  : 'info'
              }
              showIcon
              title={`共处理 ${result.totalCount} 份文档：提交解析 ${result.queuedCount} 份，SHA-256 去重复用 ${result.duplicateCount} 份，未通过校验 ${result.failedCount} 份`}
            />
            <div className="glh-doc-staged-scroll" style={{ marginTop: 10 }}>
              {result.items.map((item, idx) => (
                <div key={`${item.filename}-${idx}`} className="glh-doc-staged-row">
                  <Space size={8} style={{ minWidth: 0, flex: 1 }}>
                    {item.status === 'queued' ? (
                      <CheckCircle2
                        size={15}
                        strokeWidth={1.75}
                        style={{ color: '#2E6F40', flexShrink: 0 }}
                      />
                    ) : item.status === 'duplicate' ? (
                      <CopyCheck
                        size={15}
                        strokeWidth={1.75}
                        style={{ color: '#1677ff', flexShrink: 0 }}
                      />
                    ) : (
                      <AlertCircle
                        size={15}
                        strokeWidth={1.75}
                        style={{ color: '#B42318', flexShrink: 0 }}
                      />
                    )}
                    <div style={{ minWidth: 0 }}>
                      <Text strong style={{ fontSize: 13, display: 'block' }} ellipsis>
                        {item.filename}
                      </Text>
                      <Text
                        type={item.status === 'failed' ? 'danger' : 'secondary'}
                        style={{ fontSize: 12 }}
                      >
                        {item.message}
                      </Text>
                    </div>
                  </Space>
                </div>
              ))}
            </div>
          </div>
        )}
      </Space>
    </Modal>
  )
}
