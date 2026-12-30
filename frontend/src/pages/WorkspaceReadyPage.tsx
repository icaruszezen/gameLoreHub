import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Divider,
  Layout,
  Space,
  Tag,
  Typography,
} from 'antd'
import {
  AlertCircle,
  ArrowRight,
  BookOpen,
  CheckCircle2,
  RefreshCw,
} from 'lucide-react'
import { ApiError } from '../api/client'
import { fetchHealth, type HealthResponse } from '../api/health'

const { Header, Content } = Layout
const { Title, Paragraph, Text } = Typography

export function WorkspaceReadyPage() {
  const [health, setHealth] = useState<HealthResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiError | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let active = true

    fetchHealth(controller.signal)
      .then((data) => {
        if (!active) return
        setHealth(data)
        setError(null)
        setLoading(false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        setHealth(null)
        if (err instanceof ApiError) {
          setError(err)
        } else {
          setError(
            new ApiError({
              status: 0,
              code: 'UNKNOWN_ERROR',
              message: err instanceof Error ? err.message : '未知错误',
            }),
          )
        }
        setLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [reloadNonce])

  const handleRefresh = () => {
    setLoading(true)
    setError(null)
    setReloadNonce((prev) => prev + 1)
  }

  return (
    <Layout className="glh-page-shell">
      <Header className="glh-header">
        <Link to="/" className="glh-brand">
          <BookOpen size={18} strokeWidth={1.75} />
          <span>GameLoreHub</span>
          <Tag variant="outlined" style={{ marginInlineStart: 4 }}>
            P0 Scaffold
          </Tag>
        </Link>

        <Space size="small">
          <Link to="/system/status">
            <Button type="text" icon={<ArrowRight size={16} strokeWidth={1.75} />}>
              路由回退检查
            </Button>
          </Link>
          <Button
            icon={<RefreshCw size={15} strokeWidth={1.75} />}
            loading={loading}
            onClick={handleRefresh}
          >
            刷新检查
          </Button>
        </Space>
      </Header>

      <Content className="glh-content">
        <Space orientation="vertical" size={20} style={{ width: '100%' }}>
          <div>
            <Title level={3} style={{ marginTop: 0, marginBottom: 8 }}>
              本地多游戏世界观知识库与视觉素材平台
            </Title>
            <Paragraph className="glh-prose" style={{ marginBottom: 0 }}>
              前后端工程底座已初始化。当前视图用于验证 API 代理、统一错误处理与单进程静态托管；完整左侧导航壳层、深色切换、游戏项目大厅与模型设置页将在后续任务中接入。
            </Paragraph>
          </div>

          <Card
            className="glh-card"
            title="服务连通性状态"
            extra={
              health ? (
                <Tag
                  color="success"
                  icon={
                    <span className="glh-inline-icon" style={{ marginInlineEnd: 4 }}>
                      <CheckCircle2 size={14} strokeWidth={1.75} />
                    </span>
                  }
                >
                  后端正常
                </Tag>
              ) : error ? (
                <Tag
                  color="error"
                  icon={
                    <span className="glh-inline-icon" style={{ marginInlineEnd: 4 }}>
                      <AlertCircle size={14} strokeWidth={1.75} />
                    </span>
                  }
                >
                  连接异常
                </Tag>
              ) : (
                <Tag>检测中</Tag>
              )
            }
          >
            {error ? (
              <Alert
                type="error"
                showIcon
                title={`无法连接 /api/v1/health（${error.code}）`}
                description={
                  <Space orientation="vertical" size={4}>
                    <Text>{error.message}</Text>
                    {error.requestId ? (
                      <Text type="secondary">Request ID: {error.requestId}</Text>
                    ) : null}
                  </Space>
                }
              />
            ) : (
              <Descriptions
                bordered
                size="small"
                column={{ xs: 1, sm: 2 }}
                items={[
                  {
                    key: 'app',
                    label: '应用名称',
                    children: health?.app ?? '-',
                  },
                  {
                    key: 'version',
                    label: '服务版本',
                    children: health?.version ?? '-',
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
                        : '未构建（当前为开发代理模式）'
                      : '-',
                  },
                  {
                    key: 'timestamp',
                    label: '服务端时间 (UTC)',
                    span: 2,
                    children: <Text code>{health?.timestamp ?? '-'}</Text>,
                  },
                ]}
              />
            )}

            <Divider style={{ margin: '20px 0 16px' }} />

            <Space size="middle" wrap>
              <Text type="secondary">REST 前缀：</Text>
              <Text code>/api/v1</Text>
              <Text type="secondary">只读 MCP 挂载点：</Text>
              <Text code>/mcp</Text>
            </Space>
          </Card>
        </Space>
      </Content>
    </Layout>
  )
}
