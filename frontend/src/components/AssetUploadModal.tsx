import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router'
import {
  Alert,
  Button,
  Input,
  Modal,
  Select,
  Space,
  Switch,
  Tag,
  Typography,
  Upload,
} from 'antd'
import type { UploadFile } from 'antd'
import {
  AlertCircle,
  CheckCircle2,
  CopyCheck,
  ImagePlus,
  Trash2,
} from 'lucide-react'
import { ApiError } from '../api/client'
import {
  ACCEPTED_IMAGE_EXTENSIONS,
  ASSET_ROLE_LIST,
  formatFileSize,
  getDefaultAssetRoleForEntityType,
  MAX_UPLOAD_ASSETS_PER_BATCH,
  uploadAssets,
  type AssetUploadResponse,
} from '../api/assets'
import {
  ASSET_ROLE_LABELS,
  ENTITY_TYPE_CONFIG,
  type AssetRole,
  type EntityListItem,
} from '../api/entities'
import { getModelSettings } from '../api/settings'

const { Text } = Typography

interface AssetUploadModalProps {
  gameId: string
  open: boolean
  entities: EntityListItem[]
  availableTags: string[]
  initialEntityId?: string | null
  onClose: () => void
  onUploaded: (result: AssetUploadResponse) => Promise<void> | void
}

export function AssetUploadModal({
  gameId,
  open,
  entities,
  availableTags,
  initialEntityId = null,
  onClose,
  onUploaded,
}: AssetUploadModalProps) {
  return (
    <AssetUploadModalInner
      key={open ? `${gameId}-${initialEntityId ?? 'none'}` : 'closed'}
      gameId={gameId}
      open={open}
      entities={entities}
      availableTags={availableTags}
      initialEntityId={initialEntityId}
      onClose={onClose}
      onUploaded={onUploaded}
    />
  )
}

function AssetUploadModalInner({
  gameId,
  open,
  entities,
  availableTags,
  initialEntityId = null,
  onClose,
  onUploaded,
}: AssetUploadModalProps) {
  const navigate = useNavigate()
  const [stagedFiles, setStagedFiles] = useState<UploadFile[]>([])
  const [selectedEntityId, setSelectedEntityId] = useState<string | null>(initialEntityId)
  const [selectedRole, setSelectedRole] = useState<AssetRole>(() => {
    const matched = initialEntityId
      ? entities.find((item) => item.id === initialEntityId)
      : undefined
    return matched ? getDefaultAssetRoleForEntityType(matched.type) : 'default_portrait'
  })
  const [note, setNote] = useState('')
  const [tags, setTags] = useState<string[]>([])
  const [autoVlm, setAutoVlm] = useState(false)
  const [vlmConfigured, setVlmConfigured] = useState<boolean | null>(null)
  const [uploading, setUploading] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [result, setResult] = useState<AssetUploadResponse | null>(null)

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    let active = true
    getModelSettings(controller.signal)
      .then((settings) => {
        if (!active) return
        setVlmConfigured(settings.vlm.isConfigured)
        if (!settings.vlm.isConfigured) {
          setAutoVlm(false)
        }
      })
      .catch(() => {
        if (!active) return
        setVlmConfigured(null)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [open])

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

  const resetForMore = () => {
    setStagedFiles([])
    setErrorMsg(null)
    setResult(null)
  }

  const handleClose = () => {
    if (uploading) return
    setStagedFiles([])
    setNote('')
    setTags([])
    setErrorMsg(null)
    setResult(null)
    onClose()
  }

  const handleEntityChange = (nextId: string | undefined) => {
    const resolved = nextId ?? null
    setSelectedEntityId(resolved)
    if (resolved) {
      const entity = entities.find((item) => item.id === resolved)
      if (entity) {
        setSelectedRole(getDefaultAssetRoleForEntityType(entity.type))
      }
    }
  }

  const handleStartUpload = async () => {
    const rawFiles = stagedFiles
      .map((item) => item.originFileObj)
      .filter((file): file is NonNullable<UploadFile['originFileObj']> => Boolean(file))
    if (rawFiles.length === 0) {
      setErrorMsg('请先选择或拖拽至少一张图片文件')
      return
    }
    if (rawFiles.length > MAX_UPLOAD_ASSETS_PER_BATCH) {
      setErrorMsg(`单次批量上传最多支持 ${MAX_UPLOAD_ASSETS_PER_BATCH} 张图片素材，请分批上传`)
      return
    }

    setUploading(true)
    setErrorMsg(null)
    try {
      const uploadRes = await uploadAssets(gameId, {
        files: rawFiles,
        entityId: selectedEntityId,
        assetRole: selectedEntityId ? selectedRole : null,
        note: selectedEntityId ? note : '',
        tags,
        autoVlm,
      })
      setResult(uploadRes)
      setStagedFiles([])
      await onUploaded(uploadRes)
    } catch (err: unknown) {
      setErrorMsg(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '上传失败，请稍后重试',
      )
    } finally {
      setUploading(false)
    }
  }

  return (
    <Modal
      title="批量上传视觉素材"
      open={open}
      width={660}
      destroyOnHidden
      mask={{ closable: !uploading }}
      onCancel={handleClose}
      footer={
        result ? (
          <Space size={8}>
            <Button onClick={resetForMore}>继续上传</Button>
            <Button type="primary" onClick={handleClose}>
              完成
            </Button>
          </Space>
        ) : (
          <Space size={8}>
            <Button disabled={uploading} onClick={handleClose}>
              取消
            </Button>
            <Button
              type="primary"
              loading={uploading}
              disabled={stagedFiles.length === 0}
              onClick={() => void handleStartUpload()}
            >
              {stagedFiles.length > 0 ? `开始上传（${stagedFiles.length} 张）` : '开始上传'}
            </Button>
          </Space>
        )
      }
    >
      <Space orientation="vertical" size={16} style={{ width: '100%' }}>
        {errorMsg ? <Alert type="error" showIcon title={errorMsg} /> : null}

        {result ? (
          <Space orientation="vertical" size={12} style={{ width: '100%' }}>
            <Alert
              type={result.failedCount > 0 ? 'warning' : 'success'}
              showIcon
              title={`本次共处理 ${result.totalCount} 张图片：新增 ${result.createdCount} 张，复用去重 ${result.duplicateCount} 张，失败 ${result.failedCount} 张`}
            />

            {result.vlmJob ? (
              <Alert
                type="info"
                showIcon
                title={`已自动加入后台语义打标队列（共 ${result.vlmJob.total} 张）`}
                description="关闭弹窗后可在画廊顶部实时查看打标进度，支持单张失败重试与随时取消。"
              />
            ) : null}

            {result.vlmWarning ? (
              <Alert type="warning" showIcon title={result.vlmWarning} />
            ) : null}

            {result.vectorSync &&
            ['unconfigured', 'dim_mismatch', 'error'].includes(result.vectorSync.status) &&
            result.vectorSync.message ? (
              <Alert type="warning" showIcon title={result.vectorSync.message} />
            ) : null}

            <div className="glh-upload-result-list">
              {result.items.map((item, idx) => (
                <div
                  key={`${item.filename}-${idx}`}
                  className="glh-upload-result-row"
                >
                  <div className="glh-upload-result-thumb">
                    {item.asset ? (
                      <img src={item.asset.thumbUrl} alt={item.filename} />
                    ) : (
                      <AlertCircle size={16} strokeWidth={1.75} />
                    )}
                  </div>
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div className="glh-upload-result-top">
                      <Text strong ellipsis style={{ maxWidth: 320 }}>
                        {item.filename}
                      </Text>
                      {item.status === 'created' ? (
                        <Tag
                          variant="outlined"
                          color="success"
                          icon={
                            <span className="glh-inline-icon" style={{ marginInlineEnd: 3 }}>
                              <CheckCircle2 size={11} strokeWidth={1.75} />
                            </span>
                          }
                          style={{ marginInlineEnd: 0 }}
                        >
                          新增
                        </Tag>
                      ) : item.status === 'duplicate' ? (
                        <Tag
                          variant="outlined"
                          color="processing"
                          icon={
                            <span className="glh-inline-icon" style={{ marginInlineEnd: 3 }}>
                              <CopyCheck size={11} strokeWidth={1.75} />
                            </span>
                          }
                          style={{ marginInlineEnd: 0 }}
                        >
                          {item.bindingAdded ? '已复用并关联' : '已去重复用'}
                        </Tag>
                      ) : (
                        <Tag variant="outlined" color="error" style={{ marginInlineEnd: 0 }}>
                          失败
                        </Tag>
                      )}
                    </div>
                    <Text type="secondary" style={{ fontSize: 12.5, display: 'block' }}>
                      {item.message}
                      {item.asset
                        ? ` · ${item.asset.width}×${item.asset.height} · ${formatFileSize(item.asset.fileSize)}`
                        : ''}
                    </Text>
                  </div>
                </div>
              ))}
            </div>
          </Space>
        ) : (
          <>
            <Upload.Dragger
              multiple
              accept={ACCEPTED_IMAGE_EXTENSIONS}
              fileList={stagedFiles}
              showUploadList={false}
              disabled={uploading}
              beforeUpload={(file) => {
                setStagedFiles((prev) => [
                  ...prev,
                  {
                    uid: file.uid,
                    name: file.name,
                    size: file.size,
                    type: file.type,
                    originFileObj: file,
                  },
                ])
                setErrorMsg(null)
                return false
              }}
            >
              <div className="glh-dragger-inner">
                <div className="glh-asset-slot-icon">
                  <ImagePlus size={20} strokeWidth={1.75} />
                </div>
                <Text strong style={{ fontSize: 14 }}>
                  点击或拖拽图片文件到此处批量上传
                </Text>
                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  支持 PNG / JPEG / WebP / GIF / BMP / TIFF（单张上限 50MB，单批最多{' '}
                  {MAX_UPLOAD_ASSETS_PER_BATCH} 张）· 自动按 SHA-256 去重并生成 400px WebP 缩略图
                </Text>
              </div>
            </Upload.Dragger>

            {stagedFiles.length > 0 ? (
              <div className="glh-staged-file-list">
                <div className="glh-staged-file-head">
                  <Text
                    type={stagedFiles.length > MAX_UPLOAD_ASSETS_PER_BATCH ? 'danger' : 'secondary'}
                    style={{ fontSize: 12.5 }}
                  >
                    已选择 {stagedFiles.length} / {MAX_UPLOAD_ASSETS_PER_BATCH} 张待上传图片
                    {stagedFiles.length > MAX_UPLOAD_ASSETS_PER_BATCH ? '（超出单批上限，请移除部分文件）' : ''}
                  </Text>
                  <Button
                    type="link"
                    size="small"
                    disabled={uploading}
                    onClick={() => setStagedFiles([])}
                    style={{ paddingInline: 0 }}
                  >
                    清空列表
                  </Button>
                </div>
                <div className="glh-staged-file-items">
                  {stagedFiles.map((file) => (
                    <div key={file.uid} className="glh-staged-file-row">
                      <Text ellipsis style={{ maxWidth: 420, fontSize: 13 }}>
                        {file.name}
                      </Text>
                      <Space size={8}>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          {formatFileSize(file.size ?? 0)}
                        </Text>
                        <Button
                          type="text"
                          size="small"
                          disabled={uploading}
                          aria-label={`移除 ${file.name}`}
                          icon={<Trash2 size={13} strokeWidth={1.75} />}
                          onClick={() =>
                            setStagedFiles((prev) =>
                              prev.filter((item) => item.uid !== file.uid),
                            )
                          }
                        />
                      </Space>
                    </div>
                  ))}
                </div>
              </div>
            ) : null}

            <div className="glh-meta-box">
              <Space orientation="vertical" size={10} style={{ width: '100%' }}>
                <Text strong style={{ fontSize: 13 }}>
                  可选：批量预设实体关联与初始标签
                </Text>

                <div className="glh-upload-opts-grid">
                  <div>
                    <Text
                      type="secondary"
                      style={{ display: 'block', fontSize: 12, marginBottom: 4 }}
                    >
                      预绑实体（可选）
                    </Text>
                    <Select
                      allowClear
                      showSearch={{
                        filterOption: (input, option) =>
                          String(option?.searchText ?? '').includes(input.trim().toLowerCase()),
                      }}
                      placeholder="暂不绑定，稍后在画廊整理"
                      style={{ width: '100%' }}
                      disabled={uploading}
                      value={selectedEntityId ?? undefined}
                      options={entityOptions}
                      onChange={handleEntityChange}
                    />
                  </div>

                  <div>
                    <Text
                      type="secondary"
                      style={{ display: 'block', fontSize: 12, marginBottom: 4 }}
                    >
                      素材用途标签
                    </Text>
                    <Select
                      style={{ width: '100%' }}
                      disabled={uploading || !selectedEntityId}
                      value={selectedRole}
                      options={roleOptions}
                      onChange={(val) => setSelectedRole(val)}
                    />
                  </div>
                </div>

                {selectedEntityId ? (
                  <div>
                    <Text
                      type="secondary"
                      style={{ display: 'block', fontSize: 12, marginBottom: 4 }}
                    >
                      关联备注（可选）
                    </Text>
                    <Input
                      disabled={uploading}
                      maxLength={500}
                      placeholder="例如：第一章出场造型 / 夜间光影版本"
                      value={note}
                      onChange={(e) => setNote(e.target.value)}
                    />
                  </div>
                ) : null}

                <div>
                  <Text
                    type="secondary"
                    style={{ display: 'block', fontSize: 12, marginBottom: 4 }}
                  >
                    初始标签（仅作用于新上传素材，不覆盖已去重素材的原有标签）
                  </Text>
                  <Select
                    mode="tags"
                    style={{ width: '100%' }}
                    disabled={uploading}
                    tokenSeparators={[',', '，']}
                    placeholder="输入标签后回车，例如：官方设定、夜戏、雨景"
                    value={tags}
                    options={tagOptions}
                    onChange={(next) => setTags(next)}
                  />
                </div>

                <div className="glh-upload-vlm-row">
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <Text strong style={{ fontSize: 13, display: 'block' }}>
                      上传后自动语义打标（VLM）
                    </Text>
                    <Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
                      {vlmConfigured === false ? (
                        <>
                          尚未配置 VLM 视觉理解模型，
                          <Button
                            type="link"
                            size="small"
                            style={{ padding: 0, height: 'auto', fontSize: 12 }}
                            onClick={() => {
                              handleClose()
                              navigate('/settings')
                            }}
                          >
                            前往模型设置
                          </Button>
                        </>
                      ) : (
                        '后台并发生成画面描述与建议标签并写入以文搜图向量（仅对新上传或未打标/失败素材入队）。'
                      )}
                    </Text>
                  </div>
                  <Switch
                    checked={autoVlm}
                    disabled={uploading || vlmConfigured === false}
                    onChange={(checked) => setAutoVlm(checked)}
                    aria-label="上传后自动语义打标"
                  />
                </div>
              </Space>
            </div>
          </>
        )}
      </Space>
    </Modal>
  )
}
