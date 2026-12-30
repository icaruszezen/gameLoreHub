import { useMemo } from 'react'
import { useNavigate, useParams } from 'react-router'
import {
  Alert,
  Button,
  Card,
  Divider,
  Empty,
  Skeleton,
  Space,
  Tag,
  Typography,
} from 'antd'
import {
  ArrowLeft,
  FileText,
  Image as ImageIcon,
  Search,
  SlidersHorizontal,
  Users,
} from 'lucide-react'
import { useGames } from '../context/gamesContext'
import { useHeaderActions } from '../context/headerActionsContext'
import {
  GAME_MODULE_MAP,
  type GameModuleKey,
} from '../navigation/gameModules'

const { Title, Paragraph, Text } = Typography

interface GameModulePlaceholderPageProps {
  moduleKey: GameModuleKey
}

function ModuleIcon({ moduleKey }: { moduleKey: GameModuleKey }) {
  switch (moduleKey) {
    case 'entities':
      return <Users size={28} strokeWidth={1.6} />
    case 'knowledge':
      return <FileText size={28} strokeWidth={1.6} />
    case 'assets':
      return <ImageIcon size={28} strokeWidth={1.6} />
    case 'search':
      return <Search size={28} strokeWidth={1.6} />
  }
}

export function GameModulePlaceholderPage({
  moduleKey,
}: GameModulePlaceholderPageProps) {
  const { gameId } = useParams<{ gameId: string }>()
  const navigate = useNavigate()
  const { games, loading } = useGames()

  const moduleMeta = GAME_MODULE_MAP[moduleKey]
  const game = useMemo(
    () => (gameId ? games.find((item) => item.id === gameId) ?? null : null),
    [games, gameId],
  )

  const headerActions = useMemo(
    () => (
      <Space size={8}>
        <Button
          icon={<SlidersHorizontal size={15} strokeWidth={1.75} />}
          onClick={() => navigate('/settings')}
        >
          模型设置
        </Button>
        <Button
          icon={<ArrowLeft size={15} strokeWidth={1.75} />}
          onClick={() => navigate('/')}
        >
          返回大厅
        </Button>
      </Space>
    ),
    [navigate],
  )
  useHeaderActions(headerActions)

  if (loading) {
    return (
      <div className="glh-page-container--narrow">
        <Card className="glh-card">
          <Skeleton active paragraph={{ rows: 5 }} />
        </Card>
      </div>
    )
  }

  if (!game) {
    return (
      <div className="glh-page-container--narrow">
        <Card className="glh-card">
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Space orientation="vertical" size={4}>
                <Text strong>未找到对应的游戏项目</Text>
                <Text type="secondary">
                  该项目可能已被删除，或当前尚未创建任何游戏知识库。
                </Text>
              </Space>
            }
          >
            <Button type="primary" onClick={() => navigate('/')}>
              前往游戏项目大厅
            </Button>
          </Empty>
        </Card>
      </div>
    )
  }

  return (
    <div className="glh-page-container--narrow">
      <Space orientation="vertical" size={20} style={{ width: '100%' }}>
        <Card className="glh-card">
          <Space orientation="vertical" size={14} style={{ width: '100%' }}>
            <div
              style={{
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
              }}
            >
              <Space size={10} align="center" wrap>
                <Title level={4} style={{ margin: 0 }}>
                  {game.name}
                </Title>
                {game.slug ? (
                  <Tag variant="outlined" className="glh-mono">
                    {game.slug}
                  </Tag>
                ) : null}
                <Tag variant="outlined">{moduleMeta.milestone}</Tag>
              </Space>

              <Space size={6} wrap>
                <span className="glh-stat-pill">实体 {game.stats.entityCount}</span>
                <span className="glh-stat-pill">文档 {game.stats.documentCount}</span>
                <span className="glh-stat-pill">切片 {game.stats.chunkCount}</span>
                <span className="glh-stat-pill">素材 {game.stats.assetCount}</span>
              </Space>
            </div>

            {game.artStyleAnchor ? (
              <Paragraph className="glh-prose" style={{ marginBottom: 0 }}>
                <Text type="secondary">画风锚点：</Text>
                {game.artStyleAnchor}
              </Paragraph>
            ) : null}

            {game.stats.indexStatus === 'dim_mismatch' ? (
              <Alert
                type="warning"
                showIcon
                title="检测到向量维度与全局 Embedding 配置不一致"
                description={`当前项目索引维度为 ${game.stats.embeddingDim ?? '未知'}，全局配置为 ${game.stats.globalEmbeddingDim ?? '未知'}。可在模型设置确认配置，后续接入索引重建功能后一键对齐。`}
              />
            ) : null}

            <Divider style={{ margin: '4px 0' }} />

            <div style={{ padding: '16px 0 8px', textAlign: 'center' }}>
              <div
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  width: 52,
                  height: 52,
                  borderRadius: 10,
                  border: '1px solid var(--glh-border)',
                  background: 'var(--glh-surface-subtle)',
                  color: 'var(--glh-text-secondary)',
                  marginBottom: 14,
                }}
              >
                <ModuleIcon moduleKey={moduleKey} />
              </div>

              <Title level={4} style={{ marginTop: 0, marginBottom: 8 }}>
                {moduleMeta.label} · 待接入模块
              </Title>
              <Paragraph
                className="glh-prose"
                style={{ maxWidth: 620, margin: '0 auto 20px' }}
              >
                {moduleMeta.summary}
              </Paragraph>

              <div
                className="glh-meta-box"
                style={{ maxWidth: 620, margin: '0 auto 20px', textAlign: 'left' }}
              >
                <Text
                  type="secondary"
                  style={{ display: 'block', marginBottom: 8, fontSize: 12.5 }}
                >
                  规划功能范围（{moduleMeta.milestone}）
                </Text>
                <ul
                  style={{
                    margin: 0,
                    paddingLeft: 18,
                    color: 'var(--glh-text-secondary)',
                    lineHeight: 1.75,
                  }}
                >
                  {moduleMeta.capabilities.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </div>

              <Space size={10} wrap>
                <Button type="primary" onClick={() => navigate('/')}>
                  返回游戏项目大厅
                </Button>
                <Button onClick={() => navigate('/settings')}>
                  前往模型与系统设置
                </Button>
              </Space>
            </div>
          </Space>
        </Card>
      </Space>
    </div>
  )
}
