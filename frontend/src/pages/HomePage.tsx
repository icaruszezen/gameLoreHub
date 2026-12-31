import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router'
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Col,
  Empty,
  Input,
  Row,
  Skeleton,
  Space,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import {
  AlertCircle,
  ArrowRight,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Trash2,
} from 'lucide-react'
import type {
  GameCreatePayload,
  GameItem,
  GameUpdatePayload,
} from '../api/games'
import { GameCover } from '../components/GameCover'
import { GameDeleteModal } from '../components/GameDeleteModal'
import { GameFormDrawer } from '../components/GameFormDrawer'
import { useGames } from '../context/gamesContext'
import { useHeaderActions } from '../context/headerActionsContext'

const { Title, Text } = Typography

export function HomePage() {
  const { message } = AntdApp.useApp()
  const navigate = useNavigate()
  const {
    games,
    loading,
    error,
    refreshGames,
    createGame,
    updateGame,
    deleteGame,
    rememberGame,
  } = useGames()

  const [query, setQuery] = useState('')
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [editingGame, setEditingGame] = useState<GameItem | null>(null)
  const [deletingGame, setDeletingGame] = useState<GameItem | null>(null)

  const openCreateDrawer = () => {
    setEditingGame(null)
    setDrawerOpen(true)
  }

  const openEditDrawer = (game: GameItem) => {
    setEditingGame(game)
    setDrawerOpen(true)
  }

  const headerActions = useMemo(
    () => (
      <Space size={8}>
        <Tooltip title="刷新项目列表">
          <Button
            aria-label="刷新项目列表"
            icon={<RefreshCw size={15} strokeWidth={1.75} />}
            loading={loading}
            onClick={() => void refreshGames()}
          />
        </Tooltip>
        <Button
          type="primary"
          icon={<Plus size={16} strokeWidth={1.75} />}
          onClick={openCreateDrawer}
        >
          新建游戏项目
        </Button>
      </Space>
    ),
    [loading, refreshGames],
  )
  useHeaderActions(headerActions)

  const filteredGames = useMemo(() => {
    const keyword = query.trim().toLowerCase()
    if (!keyword) return games
    return games.filter((game) => {
      return (
        game.name.toLowerCase().includes(keyword) ||
        (game.slug ?? '').toLowerCase().includes(keyword) ||
        game.artStyleAnchor.toLowerCase().includes(keyword) ||
        game.description.toLowerCase().includes(keyword)
      )
    })
  }, [games, query])

  const handleOpenGame = (game: GameItem) => {
    rememberGame(game.id)
    navigate(`/games/${encodeURIComponent(game.id)}/characters`)
  }

  const handleCreate = async (payload: GameCreatePayload): Promise<GameItem> => {
    const created = await createGame(payload)
    message.success(`已创建游戏项目「${created.name}」`)
    return created
  }

  const handleUpdate = async (
    gameId: string,
    payload: GameUpdatePayload,
  ): Promise<GameItem> => {
    const updated = await updateGame(gameId, payload)
    message.success(`已更新「${updated.name}」`)
    return updated
  }

  const handleConfirmDelete = async (gameId: string): Promise<void> => {
    const targetName = deletingGame?.name ?? ''
    await deleteGame(gameId)
    message.success(`已永久删除「${targetName}」及其独立存储目录`)
  }

  return (
    <div className="glh-page-container">
      <div className="glh-page-head">
        <div>
          <Title level={3} style={{ marginTop: 0, marginBottom: 4 }}>
            游戏项目大厅
          </Title>
          <Text type="secondary">
            共 {games.length} 个独立知识库 · 每个游戏拥有物理隔离的数据库与素材目录
          </Text>
        </div>

        {games.length > 0 ? (
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索游戏名、slug 或画风关键词..."
            allowClear
            prefix={
              <span className="glh-inline-icon" style={{ color: 'var(--glh-text-tertiary)' }}>
                <Search size={15} strokeWidth={1.75} />
              </span>
            }
            style={{ width: 280 }}
          />
        ) : null}
      </div>

      {error ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 20 }}
          title={`加载游戏项目列表失败（${error.code}）`}
          description={error.message}
          action={
            <Button size="small" onClick={() => void refreshGames()}>
              重试
            </Button>
          }
        />
      ) : null}

      {loading && games.length === 0 ? (
        <Row gutter={[20, 20]}>
          {[1, 2, 3].map((item) => (
            <Col key={item} xs={24} sm={12} lg={8} xxl={6}>
              <Card className="glh-card">
                <Skeleton active paragraph={{ rows: 4 }} />
              </Card>
            </Col>
          ))}
        </Row>
      ) : games.length === 0 ? (
        <Card className="glh-card" style={{ paddingBlock: 28 }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Space orientation="vertical" size={4}>
                <Text strong>还没有创建任何游戏项目</Text>
                <Text type="secondary">
                  新建项目后将在 <Text code>data/games/&lt;gameId&gt;/</Text>{' '}
                  下初始化独立知识库与素材目录。
                </Text>
              </Space>
            }
          >
            <Space size={10} wrap>
              <Button
                type="primary"
                icon={<Plus size={16} strokeWidth={1.75} />}
                onClick={openCreateDrawer}
              >
                新建第一个游戏项目
              </Button>
              <Button
                icon={<SlidersHorizontal size={15} strokeWidth={1.75} />}
                onClick={() => navigate('/settings')}
              >
                配置模型服务
              </Button>
            </Space>
          </Empty>
        </Card>
      ) : filteredGames.length === 0 ? (
        <Card className="glh-card" style={{ paddingBlock: 24 }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={`未找到与“${query.trim()}”匹配的游戏项目`}
          >
            <Button onClick={() => setQuery('')}>清空筛选条件</Button>
          </Empty>
        </Card>
      ) : (
        <Row gutter={[20, 20]}>
          {filteredGames.map((game) => {
            const summaryText =
              game.artStyleAnchor ||
              game.description ||
              '暂未填写画风视觉锚点或项目简介'
            const isFallbackText = !game.artStyleAnchor && !game.description

            return (
              <Col key={game.id} xs={24} sm={12} lg={8} xxl={6}>
                <Card
                  className="glh-game-card"
                  variant="outlined"
                  cover={
                    <div
                      className="glh-game-card-clickable"
                      onClick={() => handleOpenGame(game)}
                      role="button"
                      tabIndex={0}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault()
                          handleOpenGame(game)
                        }
                      }}
                    >
                      <GameCover game={game} />
                    </div>
                  }
                  styles={{ body: { padding: 0 } }}
                >
                  <div
                    className="glh-game-card-clickable"
                    style={{
                      padding: '16px 18px 14px',
                      display: 'flex',
                      flexDirection: 'column',
                      flex: 1,
                    }}
                    onClick={() => handleOpenGame(game)}
                  >
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                      }}
                    >
                      <Tooltip title={game.name}>
                        <Title
                          level={5}
                          ellipsis
                          style={{ margin: 0, flex: 1, minWidth: 0 }}
                        >
                          {game.name}
                        </Title>
                      </Tooltip>

                      {game.stats.indexStatus === 'dim_mismatch' ? (
                        <Tooltip
                          title={`索引维度 ${game.stats.embeddingDim ?? '-'} 与全局 ${game.stats.globalEmbeddingDim ?? '-'} 不一致`}
                        >
                          <Tag
                            color="warning"
                            icon={
                              <span
                                className="glh-inline-icon"
                                style={{ marginInlineEnd: 3 }}
                              >
                                <AlertCircle size={12} strokeWidth={1.75} />
                              </span>
                            }
                            style={{ marginInlineEnd: 0, flexShrink: 0 }}
                          >
                            维度待重建
                          </Tag>
                        </Tooltip>
                      ) : game.stats.indexStatus === 'missing' ? (
                        <Tag
                          color="error"
                          style={{ marginInlineEnd: 0, flexShrink: 0 }}
                        >
                          目录异常
                        </Tag>
                      ) : null}
                    </div>

                    <div
                      className="glh-game-summary"
                      style={{
                        color: isFallbackText
                          ? 'var(--glh-text-tertiary)'
                          : 'var(--glh-text-secondary)',
                      }}
                    >
                      {summaryText}
                    </div>

                    <div className="glh-game-stats-row">
                      <span className="glh-stat-pill">
                        实体 {game.stats.entityCount}
                      </span>
                      <span className="glh-stat-pill">
                        文档 {game.stats.documentCount}
                      </span>
                      <span className="glh-stat-pill">
                        素材 {game.stats.assetCount}
                      </span>
                    </div>
                  </div>

                  <div className="glh-game-card-footer">
                    <Button
                      type="text"
                      size="small"
                      style={{ paddingInline: 6 }}
                      onClick={() => handleOpenGame(game)}
                    >
                      <Space size={4}>
                        <span>进入知识库</span>
                        <ArrowRight size={14} strokeWidth={1.75} />
                      </Space>
                    </Button>

                    <Space size={2}>
                      <Tooltip title="编辑项目信息">
                        <Button
                          type="text"
                          size="small"
                          aria-label={`编辑 ${game.name}`}
                          icon={<Pencil size={14} strokeWidth={1.75} />}
                          onClick={(e) => {
                            e.stopPropagation()
                            openEditDrawer(game)
                          }}
                        />
                      </Tooltip>
                      <Tooltip title="删除项目">
                        <Button
                          type="text"
                          size="small"
                          danger
                          aria-label={`删除 ${game.name}`}
                          icon={<Trash2 size={14} strokeWidth={1.75} />}
                          onClick={(e) => {
                            e.stopPropagation()
                            setDeletingGame(game)
                          }}
                        />
                      </Tooltip>
                    </Space>
                  </div>
                </Card>
              </Col>
            )
          })}
        </Row>
      )}

      <GameFormDrawer
        open={drawerOpen}
        editingGame={editingGame}
        onClose={() => setDrawerOpen(false)}
        onCreate={handleCreate}
        onUpdate={handleUpdate}
      />

      <GameDeleteModal
        game={deletingGame}
        onCancel={() => setDeletingGame(null)}
        onConfirmDelete={handleConfirmDelete}
      />
    </div>
  )
}
