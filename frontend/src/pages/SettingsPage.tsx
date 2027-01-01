import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router'
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Checkbox,
  Col,
  Descriptions,
  Form,
  Input,
  InputNumber,
  Row,
  Select,
  Skeleton,
  Space,
  Switch,
  Tag,
  Typography,
} from 'antd'
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Copy,
  DatabaseZap,
  PlugZap,
  RefreshCw,
  Save,
  Server,
} from 'lucide-react'
import { ApiError } from '../api/client'
import { formatIndexMismatchTag } from '../api/games'
import { fetchHealth, type HealthResponse } from '../api/health'
import { isJobActive } from '../api/jobs'
import {
  EMBEDDING_PROTOCOL_LABELS,
  getModelSettings,
  RERANK_PROTOCOL_LABELS,
  testModelConnectivity,
  updateModelSettings,
  type EmbeddingProtocol,
  type ModelSettingsResponse,
  type ModelTestConfigOverride,
  type ModelTestResponse,
  type ModelTestTarget,
  type RerankProtocol,
} from '../api/settings'
import { useGames } from '../context/gamesContext'
import { useHeaderActions } from '../context/headerActionsContext'
import { useReindex } from '../context/reindexContext'

const { Title, Paragraph, Text } = Typography

const MCP_READONLY_TOOLS = [
  'list_games',
  'search_lore',
  'get_entities',
  'search_assets',
  'get_asset_preview',
] as const

interface ProviderPreset {
  label: string
  value: string
}

interface EmbeddingPreset {
  key: string
  label: string
  baseUrl: string
  protocol: EmbeddingProtocol
  model?: string
  dimensions?: number
  concurrency?: number
}

interface RerankPreset {
  key: string
  label: string
  baseUrl: string
  protocol: RerankProtocol
  model?: string
}

const OPENAI_COMPAT_PRESETS: ProviderPreset[] = [
  { label: 'OpenAI 官方（api.openai.com）', value: 'https://api.openai.com/v1' },
  {
    label: '硅基流动 SiliconFlow（api.siliconflow.cn）',
    value: 'https://api.siliconflow.cn/v1',
  },
  {
    label: '阿里云百炼 DashScope 兼容模式',
    value: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  },
  { label: '本地 Ollama（127.0.0.1:11434）', value: 'http://127.0.0.1:11434/v1' },
  { label: '本地 vLLM（127.0.0.1:8000）', value: 'http://127.0.0.1:8000/v1' },
]

const EMBEDDING_PRESETS: EmbeddingPreset[] = [
  {
    key: 'vllm-wemm',
    label: '本地 vLLM 多模态（WeMM-Embedding-9B 模板 · 1024 维）',
    baseUrl: 'http://127.0.0.1:8001/v1',
    protocol: 'vllm_multimodal',
    model: 'WeMM-Embedding-9B',
    dimensions: 1024,
    concurrency: 8,
  },
  {
    key: 'openai',
    label: 'OpenAI 官方（api.openai.com）',
    baseUrl: 'https://api.openai.com/v1',
    protocol: 'openai_compatible',
  },
  {
    key: 'siliconflow',
    label: '硅基流动 SiliconFlow（api.siliconflow.cn）',
    baseUrl: 'https://api.siliconflow.cn/v1',
    protocol: 'openai_compatible',
  },
  {
    key: 'dashscope',
    label: '阿里云百炼 DashScope 兼容模式',
    baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    protocol: 'openai_compatible',
  },
  {
    key: 'ollama',
    label: '本地 Ollama（127.0.0.1:11434）',
    baseUrl: 'http://127.0.0.1:11434/v1',
    protocol: 'openai_compatible',
  },
  {
    key: 'vllm-openai',
    label: '本地 vLLM 纯文本兼容（127.0.0.1:8000）',
    baseUrl: 'http://127.0.0.1:8000/v1',
    protocol: 'openai_compatible',
  },
]

const RERANK_PRESETS: RerankPreset[] = [
  {
    key: 'vllm-qwen3-vl-reranker',
    label: '本地 vLLM 多模态（Qwen3-VL-Reranker-8B 模板）',
    baseUrl: 'http://127.0.0.1:8002',
    protocol: 'vllm_multimodal',
    model: 'Qwen3-VL-Reranker-8B',
  },
  {
    key: 'siliconflow',
    label: '硅基流动 SiliconFlow Rerank',
    baseUrl: 'https://api.siliconflow.cn/v1',
    protocol: 'standard',
  },
  {
    key: 'dashscope',
    label: '阿里云百炼 DashScope text-rerank',
    baseUrl:
      'https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank',
    protocol: 'standard',
  },
  {
    key: 'local-standard',
    label: '本地标准纯文本 Rerank（127.0.0.1:8001）',
    baseUrl: 'http://127.0.0.1:8001/v1',
    protocol: 'standard',
  },
]

interface EmbeddingFormValues {
  protocol: EmbeddingProtocol
  baseUrl: string
  apiKey?: string
  model: string
  dimensions?: number | null
  concurrency: number
}

interface VlmFormValues {
  baseUrl: string
  apiKey?: string
  model: string
  concurrency: number
}

interface RerankFormValues {
  enabled: boolean
  protocol: RerankProtocol
  baseUrl: string
  apiKey?: string
  model: string
  concurrency: number
}

function validateOptionalHttpUrl(_: unknown, rawValue?: string): Promise<void> {
  const cleaned = rawValue?.trim() ?? ''
  if (!cleaned) {
    return Promise.resolve()
  }
  try {
    const parsed = new URL(cleaned)
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return Promise.resolve()
    }
  } catch {
    // Fall through to rejection below.
  }
  return Promise.reject(
    new Error('接口地址必须是以 http:// 或 https:// 开头的合法 URL'),
  )
}

function resolveApiKeyInput(
  rawInput: string | undefined,
  clearExisting: boolean,
): string | undefined {
  const trimmed = rawInput?.trim() ?? ''
  if (trimmed.length > 0) {
    return trimmed
  }
  if (clearExisting) {
    return ''
  }
  return undefined
}

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '尚未保存'
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return iso
  return parsed.toLocaleString('zh-CN', { hour12: false })
}

interface ProbeResultAlertProps {
  result: ModelTestResponse | null
  currentDimensions?: number | null
  onApplyDetectedDimensions?: (dim: number) => void
  autoFilledDim?: boolean
}

function ProbeResultAlert({
  result,
  currentDimensions,
  onApplyDetectedDimensions,
  autoFilledDim,
}: ProbeResultAlertProps) {
  if (!result) return null

  const showApplyButton =
    result.ok &&
    result.target === 'embedding' &&
    result.detectedDimensions !== null &&
    onApplyDetectedDimensions !== undefined &&
    currentDimensions !== result.detectedDimensions

  return (
    <Alert
      type={result.ok ? 'success' : 'error'}
      showIcon
      style={{ marginTop: 14 }}
      title={
        <Space size={8} wrap>
          <span>{result.ok ? '连通性探测通过' : '连通性探测失败'}</span>
          <Tag variant="outlined" className="glh-mono" style={{ marginInlineEnd: 0 }}>
            {result.latencyMs} ms
          </Tag>
          {result.detectedDimensions !== null ? (
            <Tag color="success" style={{ marginInlineEnd: 0 }}>
              实测维度 {result.detectedDimensions}
            </Tag>
          ) : null}
        </Space>
      }
      description={
        <Space orientation="vertical" size={4} style={{ width: '100%' }}>
          <Text>{result.message}</Text>
          {autoFilledDim && result.detectedDimensions !== null ? (
            <Text type="secondary" style={{ fontSize: 12.5 }}>
              已自动将实测维度 {result.detectedDimensions} 填入上方「向量维度」字段，点击「保存 Embedding 配置」后生效。
            </Text>
          ) : null}
          <Text type="secondary" className="glh-mono" style={{ fontSize: 12 }}>
            请求地址：{result.endpoint}
            {result.errorCode ? ` · 错误码：${result.errorCode}` : ''}
          </Text>
        </Space>
      }
      action={
        showApplyButton && result.detectedDimensions !== null ? (
          <Button
            size="small"
            type="primary"
            onClick={() => onApplyDetectedDimensions(result.detectedDimensions!)}
          >
            采用实测维度（{result.detectedDimensions}）
          </Button>
        ) : undefined
      }
    />
  )
}

export function SettingsPage() {
  const { message } = AntdApp.useApp()
  const navigate = useNavigate()
  const { games, refreshGames } = useGames()
  const { jobsByGame, triggeringByGame, triggerGameReindex } = useReindex()
  const [batchReindexing, setBatchReindexing] = useState(false)

  const mismatchedGames = useMemo(
    () => games.filter((g) => g.stats.indexStatus === 'dim_mismatch'),
    [games],
  )

  const handleRebuildAllMismatched = async () => {
    if (mismatchedGames.length === 0) return
    setBatchReindexing(true)
    try {
      for (const game of mismatchedGames) {
        const curJob = jobsByGame[game.id]
        if (curJob && isJobActive(curJob.status)) continue
        await triggerGameReindex(game.id)
      }
    } finally {
      setBatchReindexing(false)
    }
  }

  const [embeddingForm] = Form.useForm<EmbeddingFormValues>()
  const [vlmForm] = Form.useForm<VlmFormValues>()
  const [rerankForm] = Form.useForm<RerankFormValues>()

  const rerankEnabled = Form.useWatch('enabled', rerankForm) ?? false
  const watchedEmbeddingProtocol: EmbeddingProtocol =
    Form.useWatch('protocol', embeddingForm) ?? 'openai_compatible'
  const watchedEmbeddingDimensions = Form.useWatch('dimensions', embeddingForm)
  const watchedRerankProtocol: RerankProtocol =
    Form.useWatch('protocol', rerankForm) ?? 'standard'

  const [settings, setSettings] = useState<ModelSettingsResponse | null>(null)
  const [loadingSettings, setLoadingSettings] = useState(true)
  const [loadError, setLoadError] = useState<ApiError | null>(null)

  const [clearKeyFlags, setClearKeyFlags] = useState<Record<ModelTestTarget, boolean>>({
    embedding: false,
    vlm: false,
    rerank: false,
  })
  const [savingTarget, setSavingTarget] = useState<ModelTestTarget | null>(null)
  const [testingTarget, setTestingTarget] = useState<ModelTestTarget | null>(null)
  const [probeResults, setProbeResults] = useState<
    Record<ModelTestTarget, ModelTestResponse | null>
  >({
    embedding: null,
    vlm: null,
    rerank: null,
  })
  const [autoFilledEmbeddingDim, setAutoFilledEmbeddingDim] = useState(false)

  const [health, setHealth] = useState<HealthResponse | null>(null)
  const [healthLoading, setHealthLoading] = useState(true)
  const [healthError, setHealthError] = useState<ApiError | null>(null)

  const mcpEndpointUrl = useMemo(() => {
    const path = health?.mcpPath ?? '/mcp'
    if (typeof window === 'undefined') {
      return `http://127.0.0.1:8000${path}`
    }
    return `${window.location.origin}${path}`
  }, [health?.mcpPath])

  const mcpConfigSnippet = useMemo(
    () =>
      JSON.stringify(
        {
          mcpServers: {
            gamelorehub: {
              type: 'streamable-http',
              url: mcpEndpointUrl,
            },
          },
        },
        null,
        2,
      ),
    [mcpEndpointUrl],
  )

  const handleCopyMcpConfig = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(mcpConfigSnippet)
      message.success('已复制 MCP 客户端接入配置')
    } catch {
      message.error('复制失败，请手动选中下方 JSON 内容复制')
    }
  }, [mcpConfigSnippet, message])

  const loadSettings = useCallback(async () => {
    setLoadingSettings(true)
    try {
      const data = await getModelSettings()
      setSettings(data)
      setLoadError(null)
      setClearKeyFlags({ embedding: false, vlm: false, rerank: false })
    } catch (err: unknown) {
      setLoadError(
        err instanceof ApiError
          ? err
          : new ApiError({
              status: 0,
              code: 'UNKNOWN_ERROR',
              message: err instanceof Error ? err.message : '加载模型配置失败',
            }),
      )
    } finally {
      setLoadingSettings(false)
    }
  }, [])

  const embeddingSettings = settings?.embedding
  const vlmSettings = settings?.vlm
  const rerankSettings = settings?.rerank

  useEffect(() => {
    if (!embeddingSettings) return
    embeddingForm.setFieldsValue({
      protocol: embeddingSettings.protocol ?? 'openai_compatible',
      baseUrl: embeddingSettings.baseUrl,
      apiKey: '',
      model: embeddingSettings.model,
      dimensions: embeddingSettings.dimensions,
      concurrency: embeddingSettings.concurrency ?? 8,
    })
  }, [embeddingSettings, embeddingForm])

  useEffect(() => {
    if (!vlmSettings) return
    vlmForm.setFieldsValue({
      baseUrl: vlmSettings.baseUrl,
      apiKey: '',
      model: vlmSettings.model,
      concurrency: vlmSettings.concurrency,
    })
  }, [vlmSettings, vlmForm])

  useEffect(() => {
    if (!rerankSettings) return
    rerankForm.setFieldsValue({
      enabled: rerankSettings.enabled,
      protocol: rerankSettings.protocol ?? 'standard',
      baseUrl: rerankSettings.baseUrl,
      apiKey: '',
      model: rerankSettings.model,
      concurrency: rerankSettings.concurrency ?? 2,
    })
  }, [rerankSettings, rerankForm])

  const loadHealth = useCallback(async () => {
    setHealthLoading(true)
    try {
      const data = await fetchHealth()
      setHealth(data)
      setHealthError(null)
    } catch (err: unknown) {
      setHealth(null)
      setHealthError(
        err instanceof ApiError
          ? err
          : new ApiError({
              status: 0,
              code: 'UNKNOWN_ERROR',
              message: err instanceof Error ? err.message : '健康检查失败',
            }),
      )
    } finally {
      setHealthLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadSettings()
    void loadHealth()
  }, [loadSettings, loadHealth])

  const headerActions = useMemo(
    () => (
      <Button
        icon={<RefreshCw size={15} strokeWidth={1.75} />}
        loading={loadingSettings}
        onClick={() => {
          void loadSettings()
          void loadHealth()
        }}
      >
        刷新配置
      </Button>
    ),
    [loadingSettings, loadSettings, loadHealth],
  )
  useHeaderActions(headerActions)

  const handleSaveEmbedding = async () => {
    let values: EmbeddingFormValues
    try {
      values = await embeddingForm.validateFields()
    } catch {
      return
    }

    const apiKey = resolveApiKeyInput(values.apiKey, clearKeyFlags.embedding)
    setSavingTarget('embedding')
    try {
      const updated = await updateModelSettings({
        embedding: {
          protocol: values.protocol ?? 'openai_compatible',
          baseUrl: values.baseUrl.trim(),
          model: values.model.trim(),
          dimensions: values.dimensions ?? null,
          concurrency: values.concurrency ?? 8,
          ...(apiKey !== undefined ? { apiKey } : {}),
        },
      })
      setSettings((prev) =>
        prev
          ? {
              ...prev,
              embedding: updated.embedding,
              updatedAt: updated.updatedAt,
            }
          : updated,
      )
      setClearKeyFlags((prev) => ({ ...prev, embedding: false }))
      setAutoFilledEmbeddingDim(false)
      message.success('已保存 Embedding 向量模型配置')
      // Refresh games so any dimension mismatch indicators update immediately.
      void refreshGames()
    } catch (err: unknown) {
      message.error(
        err instanceof ApiError ? err.message : '保存 Embedding 配置失败',
      )
    } finally {
      setSavingTarget(null)
    }
  }

  const handleSaveVlm = async () => {
    let values: VlmFormValues
    try {
      values = await vlmForm.validateFields()
    } catch {
      return
    }

    const apiKey = resolveApiKeyInput(values.apiKey, clearKeyFlags.vlm)
    setSavingTarget('vlm')
    try {
      const updated = await updateModelSettings({
        vlm: {
          baseUrl: values.baseUrl.trim(),
          model: values.model.trim(),
          concurrency: values.concurrency ?? 2,
          ...(apiKey !== undefined ? { apiKey } : {}),
        },
      })
      setSettings((prev) =>
        prev
          ? {
              ...prev,
              vlm: updated.vlm,
              updatedAt: updated.updatedAt,
            }
          : updated,
      )
      setClearKeyFlags((prev) => ({ ...prev, vlm: false }))
      message.success('已保存 VLM 视觉理解模型配置')
    } catch (err: unknown) {
      message.error(err instanceof ApiError ? err.message : '保存 VLM 配置失败')
    } finally {
      setSavingTarget(null)
    }
  }

  const handleSaveRerank = async () => {
    let values: RerankFormValues
    try {
      values = await rerankForm.validateFields()
    } catch {
      return
    }

    const apiKey = resolveApiKeyInput(values.apiKey, clearKeyFlags.rerank)
    setSavingTarget('rerank')
    try {
      const updated = await updateModelSettings({
        rerank: {
          enabled: Boolean(values.enabled),
          protocol: values.protocol ?? 'standard',
          baseUrl: values.baseUrl?.trim() ?? '',
          model: values.model?.trim() ?? '',
          concurrency: values.concurrency ?? 2,
          ...(apiKey !== undefined ? { apiKey } : {}),
        },
      })
      setSettings((prev) =>
        prev
          ? {
              ...prev,
              rerank: updated.rerank,
              updatedAt: updated.updatedAt,
            }
          : updated,
      )
      setClearKeyFlags((prev) => ({ ...prev, rerank: false }))
      message.success('已保存 Rerank 重排模型配置')
    } catch (err: unknown) {
      message.error(err instanceof ApiError ? err.message : '保存 Rerank 配置失败')
    } finally {
      setSavingTarget(null)
    }
  }

  const handleTestModel = async (target: ModelTestTarget) => {
    let configOverride: ModelTestConfigOverride

    if (target === 'embedding') {
      try {
        await embeddingForm.validateFields(['baseUrl', 'model', 'dimensions'])
      } catch {
        return
      }
      const values = embeddingForm.getFieldsValue()
      const apiKey = resolveApiKeyInput(values.apiKey, clearKeyFlags.embedding)
      configOverride = {
        protocol: values.protocol ?? 'openai_compatible',
        baseUrl: values.baseUrl?.trim() ?? '',
        model: values.model?.trim() ?? '',
        dimensions: values.dimensions ?? null,
        ...(apiKey !== undefined ? { apiKey } : {}),
      }
    } else if (target === 'vlm') {
      try {
        await vlmForm.validateFields(['baseUrl', 'model'])
      } catch {
        return
      }
      const values = vlmForm.getFieldsValue()
      const apiKey = resolveApiKeyInput(values.apiKey, clearKeyFlags.vlm)
      configOverride = {
        baseUrl: values.baseUrl?.trim() ?? '',
        model: values.model?.trim() ?? '',
        ...(apiKey !== undefined ? { apiKey } : {}),
      }
    } else {
      const values = rerankForm.getFieldsValue()
      if (!values.baseUrl?.trim() || !values.model?.trim()) {
        message.warning('测试 Rerank 连接前请先填写接口地址（baseUrl）和模型名称')
        return
      }
      try {
        await rerankForm.validateFields(['baseUrl'])
      } catch {
        return
      }
      const apiKey = resolveApiKeyInput(values.apiKey, clearKeyFlags.rerank)
      configOverride = {
        protocol: values.protocol ?? 'standard',
        baseUrl: values.baseUrl.trim(),
        model: values.model.trim(),
        ...(apiKey !== undefined ? { apiKey } : {}),
      }
    }

    setTestingTarget(target)
    if (target === 'embedding') {
      setAutoFilledEmbeddingDim(false)
    }

    try {
      const result = await testModelConnectivity({
        target,
        config: configOverride,
      })
      setProbeResults((prev) => ({ ...prev, [target]: result }))

      if (result.ok) {
        if (
          target === 'embedding' &&
          result.detectedDimensions !== null &&
          embeddingForm.getFieldValue('dimensions') == null
        ) {
          embeddingForm.setFieldValue('dimensions', result.detectedDimensions)
          setAutoFilledEmbeddingDim(true)
        }
        message.success(result.message)
      } else {
        message.error(result.message)
      }
    } catch (err: unknown) {
      const errMsg =
        err instanceof ApiError ? err.message : '模型连通性测试请求失败'
      setProbeResults((prev) => ({
        ...prev,
        [target]: {
          target,
          ok: false,
          latencyMs: 0,
          message: errMsg,
          model: configOverride.model ?? '',
          endpoint: configOverride.baseUrl ?? '',
          detectedDimensions: null,
          upstreamStatus: err instanceof ApiError ? err.status : null,
          errorCode: err instanceof ApiError ? err.code : 'TEST_ERROR',
        },
      }))
      message.error(errMsg)
    } finally {
      setTestingTarget(null)
    }
  }

  return (
    <div className="glh-page-container--narrow">
      <div className="glh-page-head">
        <div>
          <Title level={3} style={{ marginTop: 0, marginBottom: 4 }}>
            模型与系统设置
          </Title>
          <Paragraph className="glh-prose" style={{ marginBottom: 0 }}>
            统一配置跨游戏共享的 OpenAI 兼容模型接口（支持云端服务商及本地 Ollama / vLLM），配置存储于{' '}
            <Text code>data/global.db</Text>。
            {settings?.updatedAt ? (
              <Text type="secondary" style={{ marginLeft: 8, fontSize: 12.5 }}>
                最近更新：{formatDateTime(settings.updatedAt)}
              </Text>
            ) : null}
          </Paragraph>
        </div>
      </div>

      {loadError ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 20 }}
          title={`加载模型配置失败（${loadError.code}）`}
          description={loadError.message}
          action={
            <Button size="small" onClick={() => void loadSettings()}>
              重试
            </Button>
          }
        />
      ) : null}

      <Space orientation="vertical" size={20} style={{ width: '100%' }}>
        {loadingSettings && !settings ? (
          <Card className="glh-card">
            <Skeleton active paragraph={{ rows: 6 }} />
          </Card>
        ) : settings ? (
          <>
            {/* 1. Embedding Card */}
            <Card
              className="glh-card"
              title="Embedding 向量模型（必填）"
              extra={
                settings?.embedding.isConfigured ? (
                  <Tag color="success" style={{ marginInlineEnd: 0 }}>
                    已配置
                    {settings.embedding.protocol === 'vllm_multimodal' ? ' · 多模态' : ''}
                    {settings.embedding.dimensions
                      ? ` · ${settings.embedding.dimensions} 维`
                      : ''}
                  </Tag>
                ) : (
                  <Tag style={{ marginInlineEnd: 0 }}>未配置</Tag>
                )
              }
            >
              <Paragraph className="glh-prose" style={{ marginTop: 0, marginBottom: 16 }}>
                用于剧情切片与视觉素材的向量化写入与检索。支持 OpenAI 兼容纯文本接口与本地 vLLM 多模态 <Text code>messages</Text> 接口；可先点击「测试连接与维度探测」再保存落盘。
              </Paragraph>

              <Form
                form={embeddingForm}
                layout="vertical"
                requiredMark="optional"
              >
                <Row gutter={16}>
                  <Col xs={24} md={12}>
                    <Form.Item label="快捷填入端点模板（可选）">
                      <Select
                        allowClear
                        placeholder="选择预设自动填充协议、地址与推荐参数，仍可自由修改"
                        options={EMBEDDING_PRESETS.map((p) => ({
                          value: p.key,
                          label: p.label,
                        }))}
                        onChange={(presetKey?: string) => {
                          if (!presetKey) return
                          const preset = EMBEDDING_PRESETS.find((p) => p.key === presetKey)
                          if (!preset) return
                          embeddingForm.setFieldsValue({
                            protocol: preset.protocol,
                            baseUrl: preset.baseUrl,
                            ...(preset.model ? { model: preset.model } : {}),
                            ...(preset.dimensions !== undefined
                              ? { dimensions: preset.dimensions }
                              : {}),
                            ...(preset.concurrency !== undefined
                              ? { concurrency: preset.concurrency }
                              : {}),
                          })
                        }}
                      />
                    </Form.Item>
                  </Col>
                  <Col xs={24} md={12}>
                    <Form.Item
                      name="protocol"
                      label="调用协议模式"
                      extra={
                        watchedEmbeddingProtocol === 'vllm_multimodal'
                          ? '纯文本与图片严格统一走 messages；上传新图无需 VLM 即可直接入库多模态向量。'
                          : '标准 OpenAI /v1/embeddings 批量 input 纯文本协议。'
                      }
                    >
                      <Select<EmbeddingProtocol>
                        options={[
                          {
                            value: 'openai_compatible',
                            label: EMBEDDING_PROTOCOL_LABELS.openai_compatible,
                          },
                          {
                            value: 'vllm_multimodal',
                            label: EMBEDDING_PROTOCOL_LABELS.vllm_multimodal,
                          },
                        ]}
                      />
                    </Form.Item>
                  </Col>
                </Row>

                <Row gutter={16}>
                  <Col xs={24} md={14}>
                    <Form.Item
                      name="baseUrl"
                      label="接口地址（Base URL）"
                      rules={[
                        { required: true, whitespace: true, message: '请填写 Base URL' },
                        { validator: validateOptionalHttpUrl },
                      ]}
                    >
                      <Input
                        placeholder={
                          watchedEmbeddingProtocol === 'vllm_multimodal'
                            ? 'http://127.0.0.1:8001 或 http://127.0.0.1:8001/v1'
                            : 'https://api.openai.com/v1'
                        }
                        className="glh-mono"
                      />
                    </Form.Item>
                  </Col>
                  <Col xs={24} md={10}>
                    <Form.Item
                      name="model"
                      label="模型名称（Model）"
                      rules={[
                        { required: true, whitespace: true, message: '请填写模型名称' },
                      ]}
                    >
                      <Input
                        placeholder={
                          watchedEmbeddingProtocol === 'vllm_multimodal'
                            ? '例如：WeMM-Embedding-9B'
                            : '例如：text-embedding-3-small / BAAI/bge-m3'
                        }
                        className="glh-mono"
                      />
                    </Form.Item>
                  </Col>
                </Row>

                <Row gutter={16}>
                  <Col xs={24} md={watchedEmbeddingProtocol === 'vllm_multimodal' ? 10 : 14}>
                    <Form.Item
                      name="apiKey"
                      label="API Key"
                      extra={
                        settings?.embedding.hasApiKey ? (
                          <Space size={12} wrap style={{ marginTop: 4 }}>
                            <Text type="secondary" style={{ fontSize: 12.5 }}>
                              当前已保存密钥：
                              <Text code>{settings.embedding.apiKeyMasked}</Text>
                              （留空则保持不变）
                            </Text>
                            <Checkbox
                              checked={clearKeyFlags.embedding}
                              onChange={(e) => {
                                const checked = e.target.checked
                                setClearKeyFlags((prev) => ({
                                  ...prev,
                                  embedding: checked,
                                }))
                                if (checked) {
                                  embeddingForm.setFieldValue('apiKey', '')
                                }
                              }}
                            >
                              清空已保存密钥
                            </Checkbox>
                          </Space>
                        ) : (
                          '本地 Ollama / vLLM 如未启用鉴权可留空。'
                        )
                      }
                    >
                      <Input.Password
                        placeholder={
                          settings?.embedding.hasApiKey
                            ? `已保存：${settings.embedding.apiKeyMasked}（输入新密钥可覆盖）`
                            : 'sk-...'
                        }
                        autoComplete="off"
                        onChange={(e) => {
                          if (e.target.value.trim().length > 0 && clearKeyFlags.embedding) {
                            setClearKeyFlags((prev) => ({ ...prev, embedding: false }))
                          }
                        }}
                      />
                    </Form.Item>
                  </Col>

                  <Col xs={24} md={watchedEmbeddingProtocol === 'vllm_multimodal' ? 7 : 10}>
                    <Form.Item
                      name="dimensions"
                      label="向量维度（Dimensions，可选）"
                      extra={
                        watchedEmbeddingProtocol === 'vllm_multimodal'
                          ? '支持 MRL 降维（推荐 1024），留空则探测自动回填。'
                          : '留空时点击「测试连接」将自动探测并回填。'
                      }
                      rules={[
                        {
                          type: 'number',
                          min: 1,
                          max: 65536,
                          message: '维度需在 1 ~ 65536 之间',
                        },
                      ]}
                    >
                      <InputNumber
                        style={{ width: '100%' }}
                        min={1}
                        max={65536}
                        precision={0}
                        placeholder="例如：1024 或 1536"
                      />
                    </Form.Item>
                  </Col>

                  {watchedEmbeddingProtocol === 'vllm_multimodal' ? (
                    <Col xs={24} md={7}>
                      <Form.Item
                        name="concurrency"
                        label="批量建库并发数（1 ~ 16）"
                        extra="推荐 8 ~ 16，配合 vLLM Continuous Batching 提速。"
                        rules={[
                          { required: true, message: '请设置并发数' },
                          {
                            type: 'number',
                            min: 1,
                            max: 16,
                            message: '并发数需在 1 ~ 16 之间',
                          },
                        ]}
                      >
                        <InputNumber
                          style={{ width: '100%' }}
                          min={1}
                          max={16}
                          precision={0}
                        />
                      </Form.Item>
                    </Col>
                  ) : null}
                </Row>

                <Space size={10} wrap>
                  <Button
                    icon={<PlugZap size={15} strokeWidth={1.75} />}
                    loading={testingTarget === 'embedding'}
                    onClick={() => void handleTestModel('embedding')}
                  >
                    测试连接与维度探测
                  </Button>
                  <Button
                    type="primary"
                    icon={<Save size={15} strokeWidth={1.75} />}
                    loading={savingTarget === 'embedding'}
                    onClick={() => void handleSaveEmbedding()}
                  >
                    保存 Embedding 配置
                  </Button>
                </Space>

                <ProbeResultAlert
                  result={probeResults.embedding}
                  currentDimensions={watchedEmbeddingDimensions}
                  autoFilledDim={autoFilledEmbeddingDim}
                  onApplyDetectedDimensions={(dim) => {
                    embeddingForm.setFieldValue('dimensions', dim)
                    setAutoFilledEmbeddingDim(false)
                    message.info(`已填入实测维度 ${dim}，请点击「保存 Embedding 配置」生效`)
                  }}
                />

                {mismatchedGames.length > 0 ? (
                  <Alert
                    type="warning"
                    showIcon
                    style={{ marginTop: 14 }}
                    title={
                      <Space size={8} wrap>
                        <span>
                          检测到 {mismatchedGames.length} 个游戏项目的向量索引与当前全局 Embedding 配置不一致
                        </span>
                      </Space>
                    }
                    description={
                      <div className="glh-settings-mismatch-box">
                        <Text type="secondary" style={{ fontSize: 12.5, display: 'block', marginBottom: 8 }}>
                          修改 Embedding 模型、协议或向量维度后，为避免不同向量空间混写，受影响游戏需重建向量索引（剧情切片 + 视觉素材）以恢复一致。
                        </Text>
                        <div className="glh-settings-mismatch-list">
                          {mismatchedGames.map((gameItem) => {
                            const job = jobsByGame[gameItem.id]
                            const isRunning = Boolean(job && isJobActive(job.status))
                            const isTriggering = Boolean(triggeringByGame[gameItem.id])
                            return (
                              <div key={gameItem.id} className="glh-settings-mismatch-row">
                                <Space size={8} wrap style={{ minWidth: 0 }}>
                                  <Text strong style={{ fontSize: 13 }}>
                                    {gameItem.name}
                                  </Text>
                                  <Tag variant="outlined" className="glh-mono" style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
                                    {formatIndexMismatchTag(gameItem.stats)}
                                  </Tag>
                                  <Text type="secondary" style={{ fontSize: 12 }}>
                                    {gameItem.stats.chunkCount} 切片 · {gameItem.stats.assetCount} 素材
                                  </Text>
                                  {isRunning && job ? (
                                    <Tag color="processing" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                                      重建中 {job.progress}%
                                    </Tag>
                                  ) : null}
                                </Space>
                                <Space size={6} wrap>
                                  <Button
                                    size="small"
                                    type="primary"
                                    loading={isTriggering || isRunning}
                                    icon={<DatabaseZap size={13} strokeWidth={1.75} />}
                                    onClick={() => void triggerGameReindex(gameItem.id)}
                                  >
                                    {isRunning ? '重建中' : '重建向量索引'}
                                  </Button>
                                  <Button
                                    size="small"
                                    type="text"
                                    icon={<ArrowRight size={13} strokeWidth={1.75} />}
                                    iconPlacement="end"
                                    onClick={() =>
                                      navigate(`/games/${encodeURIComponent(gameItem.id)}/knowledge`)
                                    }
                                  >
                                    查看文档库
                                  </Button>
                                </Space>
                              </div>
                            )
                          })}
                        </div>
                      </div>
                    }
                    action={
                      mismatchedGames.length > 1 ? (
                        <Button
                          size="small"
                          type="primary"
                          loading={batchReindexing}
                          icon={<DatabaseZap size={13} strokeWidth={1.75} />}
                          onClick={() => void handleRebuildAllMismatched()}
                        >
                          全部发起重建
                        </Button>
                      ) : undefined
                    }
                  />
                ) : null}
              </Form>
            </Card>

            {/* 2. VLM Card */}
            <Card
              className="glh-card"
              title="VLM 视觉理解模型（必填）"
              extra={
                settings?.vlm.isConfigured ? (
                  <Tag color="success" style={{ marginInlineEnd: 0 }}>
                    已配置 · 并发 {settings.vlm.concurrency}
                  </Tag>
                ) : (
                  <Tag style={{ marginInlineEnd: 0 }}>未配置</Tag>
                )
              }
            >
              <Paragraph className="glh-prose" style={{ marginTop: 0, marginBottom: 16 }}>
                用于对游戏立绘、场景原画与过场截图进行异步语义打标（提取画风、人物特征、光影与构图）。测试连接会发送一张最小 PNG 验证多模态图像输入支持。
              </Paragraph>

              <Form form={vlmForm} layout="vertical" requiredMark="optional">
                <Form.Item label="快捷填入常见兼容端点（可选）">
                  <Select
                    allowClear
                    placeholder="选择服务商自动填充下方 Base URL，仍可自由修改"
                    options={OPENAI_COMPAT_PRESETS}
                    onChange={(val?: string) => {
                      if (val) {
                        vlmForm.setFieldValue('baseUrl', val)
                      }
                    }}
                  />
                </Form.Item>

                <Row gutter={16}>
                  <Col xs={24} md={14}>
                    <Form.Item
                      name="baseUrl"
                      label="接口地址（Base URL）"
                      rules={[
                        { required: true, whitespace: true, message: '请填写 Base URL' },
                        { validator: validateOptionalHttpUrl },
                      ]}
                    >
                      <Input
                        placeholder="https://api.openai.com/v1"
                        className="glh-mono"
                      />
                    </Form.Item>
                  </Col>
                  <Col xs={24} md={10}>
                    <Form.Item
                      name="model"
                      label="模型名称（Model）"
                      rules={[
                        { required: true, whitespace: true, message: '请填写模型名称' },
                      ]}
                    >
                      <Input
                        placeholder="例如：gpt-4o-mini / Qwen/Qwen2.5-VL-72B-Instruct"
                        className="glh-mono"
                      />
                    </Form.Item>
                  </Col>
                </Row>

                <Row gutter={16}>
                  <Col xs={24} md={14}>
                    <Form.Item
                      name="apiKey"
                      label="API Key"
                      extra={
                        settings?.vlm.hasApiKey ? (
                          <Space size={12} wrap style={{ marginTop: 4 }}>
                            <Text type="secondary" style={{ fontSize: 12.5 }}>
                              当前已保存密钥：
                              <Text code>{settings.vlm.apiKeyMasked}</Text>
                              （留空则保持不变）
                            </Text>
                            <Checkbox
                              checked={clearKeyFlags.vlm}
                              onChange={(e) => {
                                const checked = e.target.checked
                                setClearKeyFlags((prev) => ({ ...prev, vlm: checked }))
                                if (checked) {
                                  vlmForm.setFieldValue('apiKey', '')
                                }
                              }}
                            >
                              清空已保存密钥
                            </Checkbox>
                          </Space>
                        ) : (
                          '本地 Ollama / vLLM 如未启用鉴权可留空。'
                        )
                      }
                    >
                      <Input.Password
                        placeholder={
                          settings?.vlm.hasApiKey
                            ? `已保存：${settings.vlm.apiKeyMasked}（输入新密钥可覆盖）`
                            : 'sk-...'
                        }
                        autoComplete="off"
                        onChange={(e) => {
                          if (e.target.value.trim().length > 0 && clearKeyFlags.vlm) {
                            setClearKeyFlags((prev) => ({ ...prev, vlm: false }))
                          }
                        }}
                      />
                    </Form.Item>
                  </Col>

                  <Col xs={24} md={10}>
                    <Form.Item
                      name="concurrency"
                      label="异步打标并发数（1 ~ 16）"
                      extra="默认 2，请根据上游限流额度或本地显存调整。"
                      rules={[
                        { required: true, message: '请设置并发数' },
                        {
                          type: 'number',
                          min: 1,
                          max: 16,
                          message: '并发数需在 1 ~ 16 之间',
                        },
                      ]}
                    >
                      <InputNumber
                        style={{ width: '100%' }}
                        min={1}
                        max={16}
                        precision={0}
                      />
                    </Form.Item>
                  </Col>
                </Row>

                <Space size={10} wrap>
                  <Button
                    icon={<PlugZap size={15} strokeWidth={1.75} />}
                    loading={testingTarget === 'vlm'}
                    onClick={() => void handleTestModel('vlm')}
                  >
                    测试多模态连接
                  </Button>
                  <Button
                    type="primary"
                    icon={<Save size={15} strokeWidth={1.75} />}
                    loading={savingTarget === 'vlm'}
                    onClick={() => void handleSaveVlm()}
                  >
                    保存 VLM 配置
                  </Button>
                </Space>

                <ProbeResultAlert result={probeResults.vlm} />
              </Form>
            </Card>

            {/* 3. Rerank Card */}
            <Card
              className="glh-card"
              title="Rerank 重排模型（可选）"
              extra={
                <Space size={10} align="center">
                  <Tag
                    color={
                      rerankEnabled
                        ? settings?.rerank.isConfigured
                          ? 'success'
                          : 'warning'
                        : undefined
                    }
                    style={{ marginInlineEnd: 0 }}
                  >
                    {rerankEnabled
                      ? settings?.rerank.isConfigured
                        ? settings.rerank.protocol === 'vllm_multimodal'
                          ? '已启用 · 多模态'
                          : '已启用'
                        : '待完善配置'
                      : '已关闭'}
                  </Tag>
                  <Switch
                    checked={rerankEnabled}
                    checkedChildren="启用"
                    unCheckedChildren="关闭"
                    aria-label="启用 Rerank 重排模型"
                    onChange={(checked) => {
                      rerankForm.setFieldValue('enabled', checked)
                      if (!checked) {
                        rerankForm.setFields([
                          { name: 'baseUrl', errors: [] },
                          { name: 'model', errors: [] },
                        ])
                      }
                    }}
                  />
                </Space>
              }
            >
              <Paragraph className="glh-prose" style={{ marginTop: 0, marginBottom: 16 }}>
                启用后，文本混合检索会在 FTS5 + 向量 RRF 融合后的 Top-20 候选切片上追加精排；选择「vLLM 多模态图文重排」时，还会同步对前 12～16 张视觉参考素材执行图文精排（多模态预处理图自动持久化缓存，修改接口域名时不会继承旧密钥）。
              </Paragraph>

              <Form form={rerankForm} layout="vertical" requiredMark="optional">
                <Form.Item name="enabled" valuePropName="checked" hidden>
                  <Switch />
                </Form.Item>

                <Row gutter={16}>
                  <Col xs={24} md={12}>
                    <Form.Item label="快捷填入端点模板（可选）">
                      <Select
                        allowClear
                        placeholder="选择预设自动填充协议、地址与模型名，仍可自由修改"
                        options={RERANK_PRESETS.map((p) => ({
                          value: p.key,
                          label: p.label,
                        }))}
                        onChange={(presetKey?: string) => {
                          if (!presetKey) return
                          const preset = RERANK_PRESETS.find((p) => p.key === presetKey)
                          if (!preset) return
                          rerankForm.setFieldsValue({
                            protocol: preset.protocol,
                            baseUrl: preset.baseUrl,
                            ...(preset.model ? { model: preset.model } : {}),
                          })
                        }}
                      />
                    </Form.Item>
                  </Col>
                  <Col xs={24} md={12}>
                    <Form.Item
                      name="protocol"
                      label="重排协议模式"
                      extra={
                        watchedRerankProtocol === 'vllm_multimodal'
                          ? '支持剧情文本与前 12～16 张图文素材联合精排（自动控图 ≤1024px / 100 万像素并持久化缓存，return_documents=false）。'
                          : '标准纯文本重排（仅作用于剧情切片，兼容 Jina / Cohere / SiliconFlow / 百炼）。'
                      }
                    >
                      <Select<RerankProtocol>
                        options={[
                          {
                            value: 'standard',
                            label: RERANK_PROTOCOL_LABELS.standard,
                          },
                          {
                            value: 'vllm_multimodal',
                            label: RERANK_PROTOCOL_LABELS.vllm_multimodal,
                          },
                        ]}
                      />
                    </Form.Item>
                  </Col>
                </Row>

                <Row gutter={16}>
                  <Col xs={24} md={14}>
                    <Form.Item
                      name="baseUrl"
                      label="接口地址（Base URL）"
                      rules={[
                        {
                          required: rerankEnabled,
                          whitespace: true,
                          message: '启用 Rerank 时必须填写 Base URL',
                        },
                        { validator: validateOptionalHttpUrl },
                      ]}
                    >
                      <Input
                        placeholder={
                          watchedRerankProtocol === 'vllm_multimodal'
                            ? 'http://127.0.0.1:8002'
                            : 'https://api.siliconflow.cn/v1'
                        }
                        className="glh-mono"
                      />
                    </Form.Item>
                  </Col>
                  <Col xs={24} md={10}>
                    <Form.Item
                      name="model"
                      label="模型名称（Model）"
                      rules={[
                        {
                          required: rerankEnabled,
                          whitespace: true,
                          message: '启用 Rerank 时必须填写模型名称',
                        },
                      ]}
                    >
                      <Input
                        placeholder={
                          watchedRerankProtocol === 'vllm_multimodal'
                            ? '例如：Qwen3-VL-Reranker-8B'
                            : '例如：BAAI/bge-reranker-v2-m3'
                        }
                        className="glh-mono"
                      />
                    </Form.Item>
                  </Col>
                </Row>

                <Row gutter={16}>
                  <Col xs={24} md={14}>
                    <Form.Item
                      name="apiKey"
                      label="API Key"
                      extra={
                        settings?.rerank.hasApiKey ? (
                          <Space size={12} wrap style={{ marginTop: 4 }}>
                            <Text type="secondary" style={{ fontSize: 12.5 }}>
                              当前已保存密钥：
                              <Text code>{settings.rerank.apiKeyMasked}</Text>
                              （同域名留空不变；更换接口域名需重新填写）
                            </Text>
                            <Checkbox
                              checked={clearKeyFlags.rerank}
                              onChange={(e) => {
                                const checked = e.target.checked
                                setClearKeyFlags((prev) => ({
                                  ...prev,
                                  rerank: checked,
                                }))
                                if (checked) {
                                  rerankForm.setFieldValue('apiKey', '')
                                }
                              }}
                            >
                              清空已保存密钥
                            </Checkbox>
                          </Space>
                        ) : (
                          '如使用无需鉴权的本地重排服务可留空。'
                        )
                      }
                    >
                      <Input.Password
                        placeholder={
                          settings?.rerank.hasApiKey
                            ? `已保存：${settings.rerank.apiKeyMasked}（输入新密钥可覆盖）`
                            : 'sk-...'
                        }
                        autoComplete="off"
                        onChange={(e) => {
                          if (e.target.value.trim().length > 0 && clearKeyFlags.rerank) {
                            setClearKeyFlags((prev) => ({ ...prev, rerank: false }))
                          }
                        }}
                      />
                    </Form.Item>
                  </Col>

                  <Col xs={24} md={10}>
                    <Form.Item
                      name="concurrency"
                      label="重排并发上限（1 ~ 16）"
                      extra="默认 2，高并发检索时按此上限排队保护单卡 vLLM 显存与超时。"
                      rules={[
                        { required: true, message: '请设置并发上限' },
                        {
                          type: 'number',
                          min: 1,
                          max: 16,
                          message: '并发上限需在 1 ~ 16 之间',
                        },
                      ]}
                    >
                      <InputNumber
                        style={{ width: '100%' }}
                        min={1}
                        max={16}
                        precision={0}
                      />
                    </Form.Item>
                  </Col>
                </Row>

                <Space size={10} wrap>
                  <Button
                    icon={<PlugZap size={15} strokeWidth={1.75} />}
                    loading={testingTarget === 'rerank'}
                    onClick={() => void handleTestModel('rerank')}
                  >
                    测试重排连接
                  </Button>
                  <Button
                    type="primary"
                    icon={<Save size={15} strokeWidth={1.75} />}
                    loading={savingTarget === 'rerank'}
                    onClick={() => void handleSaveRerank()}
                  >
                    保存 Rerank 配置
                  </Button>
                </Space>

                <ProbeResultAlert result={probeResults.rerank} />
              </Form>
            </Card>
          </>
        ) : null}

        {/* 4. Compact System Status Card */}
        <Card
          className="glh-card"
          title={
            <Space size={8} align="center">
              <span className="glh-inline-icon">
                <Server size={16} strokeWidth={1.75} />
              </span>
              <span>系统运行状态</span>
            </Space>
          }
          extra={
            <Space size={8}>
              {health ? (
                <Tag
                  color="success"
                  icon={
                    <span className="glh-inline-icon" style={{ marginInlineEnd: 4 }}>
                      <CheckCircle2 size={13} strokeWidth={1.75} />
                    </span>
                  }
                  style={{ marginInlineEnd: 0 }}
                >
                  服务正常
                </Tag>
              ) : healthError ? (
                <Tag
                  color="error"
                  icon={
                    <span className="glh-inline-icon" style={{ marginInlineEnd: 4 }}>
                      <AlertCircle size={13} strokeWidth={1.75} />
                    </span>
                  }
                  style={{ marginInlineEnd: 0 }}
                >
                  连接异常
                </Tag>
              ) : (
                <Tag style={{ marginInlineEnd: 0 }}>检测中</Tag>
              )}
              <Button
                size="small"
                icon={<RefreshCw size={13} strokeWidth={1.75} />}
                loading={healthLoading}
                onClick={() => void loadHealth()}
              >
                刷新
              </Button>
            </Space>
          }
        >
          {healthError ? (
            <Alert
              type="error"
              showIcon
              title={`无法连接 /api/v1/health（${healthError.code}）`}
              description={healthError.message}
            />
          ) : (
            <Space orientation="vertical" size={16} style={{ width: '100%' }}>
              <Descriptions
                bordered
                size="small"
                column={{ xs: 1, sm: 2 }}
                items={[
                  {
                    key: 'app',
                    label: '应用服务',
                    children: health ? `${health.app} v${health.version}` : '-',
                  },
                  {
                    key: 'env',
                    label: '运行环境',
                    children: health?.environment ?? '-',
                  },
                  {
                    key: 'dist',
                    label: '单进程前端产物',
                    children: health
                      ? health.frontendDistReady
                        ? '已就绪（frontend/dist）'
                        : '未构建（开发代理模式）'
                      : '-',
                  },
                  {
                    key: 'mcpStatus',
                    label: '只读 MCP 服务',
                    children: health ? (
                      <Space size={6} wrap>
                        <Tag
                          color={health.mcpReady ? 'success' : 'default'}
                          style={{ marginInlineEnd: 0 }}
                        >
                          {health.mcpReady ? '已就绪' : '未就绪'}
                        </Tag>
                        <Text type="secondary">Streamable HTTP</Text>
                      </Space>
                    ) : (
                      '-'
                    ),
                  },
                  {
                    key: 'endpoints',
                    label: '接口挂载点',
                    children: (
                      <Space size={6} wrap>
                        <Text code>/api/v1</Text>
                        <Text code>{health?.mcpPath ?? '/mcp'}</Text>
                      </Space>
                    ),
                  },
                  {
                    key: 'mcpUrl',
                    label: 'MCP 接入地址',
                    children: (
                      <Text code copyable={{ text: mcpEndpointUrl }} className="glh-mono">
                        {mcpEndpointUrl}
                      </Text>
                    ),
                  },
                  {
                    key: 'timestamp',
                    label: '服务端时间 (UTC)',
                    span: 2,
                    children: (
                      <Text code className="glh-mono">
                        {health?.timestamp ?? '-'}
                      </Text>
                    ),
                  },
                ]}
              />

              <div
                style={{
                  border: '1px solid var(--glh-border)',
                  borderRadius: 8,
                  padding: 14,
                  background: 'var(--glh-canvas)',
                }}
              >
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 12,
                    marginBottom: 10,
                    flexWrap: 'wrap',
                  }}
                >
                  <Space size={8} wrap>
                    <Text strong>外部 MCP 客户端接入配置</Text>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      只读工具集（按 gameId 物理隔离）
                    </Text>
                  </Space>
                  <Button
                    size="small"
                    icon={<Copy size={13} strokeWidth={1.75} />}
                    onClick={() => void handleCopyMcpConfig()}
                  >
                    复制配置
                  </Button>
                </div>

                <Space size={[6, 6]} wrap style={{ marginBottom: 10 }}>
                  {MCP_READONLY_TOOLS.map((toolName) => (
                    <Tag key={toolName} className="glh-mono" style={{ marginInlineEnd: 0 }}>
                      {toolName}
                    </Tag>
                  ))}
                </Space>

                <pre
                  className="glh-mono"
                  style={{
                    margin: 0,
                    padding: '10px 12px',
                    borderRadius: 6,
                    border: '1px solid var(--glh-border)',
                    background: 'var(--glh-surface)',
                    color: 'var(--glh-text)',
                    fontSize: 12,
                    lineHeight: 1.6,
                    overflowX: 'auto',
                  }}
                >
                  {mcpConfigSnippet}
                </pre>
              </div>
            </Space>
          )}
        </Card>
      </Space>
    </div>
  )
}
