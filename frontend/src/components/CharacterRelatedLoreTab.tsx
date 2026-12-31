import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router'
import {
  Alert,
  Button,
  Card,
  Col,
  Empty,
  Row,
  Skeleton,
  Space,
  Tag,
  Typography,
} from 'antd'
import {
  ArrowUpRight,
  ChevronDown,
  ChevronUp,
  FileText,
  RefreshCw,
  Search,
} from 'lucide-react'
import { ApiError } from '../api/client'
import {
  DOCUMENT_CATEGORY_LABELS,
  DOCUMENT_FORMAT_LABELS,
  listDocuments,
  type DocumentItem,
} from '../api/documents'
import { searchGame, type LoreSearchHit, type SearchMeta } from '../api/search'
import { LoreContentRenderer } from './LoreContentRenderer'
import { renderHighlightedText } from '../utils/highlightText'

const { Text, Title } = Typography

const CHUNK_COLLAPSE_THRESHOLD = 320

function formatShortDate(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  })
}

export interface CharacterRelatedLoreTabProps {
  gameId: string
  characterName: string
  entityNameMap: Map<string, string>
  onOpenEntity: (entityId: string) => void
  onOpenAsset: (assetId: string) => void
}

export function CharacterRelatedLoreTab({
  gameId,
  characterName,
  entityNameMap,
  onOpenEntity,
  onOpenAsset,
}: CharacterRelatedLoreTabProps) {
  const navigate = useNavigate()

  const trimmedName = characterName.trim()
  const queryKey = `${gameId}:${trimmedName}`
  const [trackedKey, setTrackedKey] = useState(queryKey)

  const [documents, setDocuments] = useState<DocumentItem[]>([])
  const [loreHits, setLoreHits] = useState<LoreSearchHit[]>([])
  const [searchMeta, setSearchMeta] = useState<SearchMeta | null>(null)
  const [loading, setLoading] = useState(Boolean(gameId && trimmedName))
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [expandedChunks, setExpandedChunks] = useState<Record<string, boolean>>({})
  const [reloadTick, setReloadTick] = useState(0)

  if (trackedKey !== queryKey) {
    setTrackedKey(queryKey)
    setDocuments([])
    setLoreHits([])
    setSearchMeta(null)
    setErrorMsg(null)
    setExpandedChunks({})
    setLoading(Boolean(gameId && trimmedName))
  }

  const triggerReload = useCallback(() => {
    setLoading(true)
    setReloadTick((prev) => prev + 1)
  }, [])

  useEffect(() => {
    if (!gameId || !trimmedName) {
      return
    }

    const controller = new AbortController()
    let active = true

    Promise.all([
      listDocuments(
        gameId,
        { q: trimmedName, pageSize: 24 },
        controller.signal,
      ),
      searchGame(
        gameId,
        {
          query: trimmedName,
          mode: 'lore',
          topK: 12,
        },
        controller.signal,
      ),
    ])
      .then(([docsRes, searchRes]) => {
        if (!active) return
        setDocuments(docsRes.items)
        setLoreHits(searchRes.lore)
        setSearchMeta(searchRes.meta)
        setErrorMsg(null)
        setLoading(false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        setErrorMsg(
          err instanceof ApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : '检索关联剧情与文档失败',
        )
        setLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [gameId, reloadTick, trimmedName])

  const openDocument = (docId: string) => {
    navigate(
      `/games/${encodeURIComponent(gameId)}/knowledge?docId=${encodeURIComponent(docId)}`,
    )
  }

  const locateChunk = (hit: LoreSearchHit) => {
    const params = new URLSearchParams()
    params.set('docId', hit.documentId)
    params.set('chunkId', hit.chunkId)
    params.set('seqIndex', String(hit.seqIndex))
    navigate(`/games/${encodeURIComponent(gameId)}/knowledge?${params.toString()}`)
  }

  const openSearchPlayground = () => {
    const params = new URLSearchParams()
    params.set('q', characterName)
    navigate(`/games/${encodeURIComponent(gameId)}/search?${params.toString()}`)
  }

  const toggleExpand = (chunkId: string) => {
    setExpandedChunks((prev) => ({ ...prev, [chunkId]: !prev[chunkId] }))
  }

  return (
    <div className="glh-char-lore-tab">
      <div className="glh-char-lore-toolbar">
        <Space size={8} align="center" wrap>
          <Text type="secondary" style={{ fontSize: 13 }}>
            围绕「{characterName}」自动匹配 {documents.length} 篇关联文档与{' '}
            {loreHits.length} 条剧情切片
          </Text>
          {searchMeta?.usedRerank ? (
            <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
              Rerank 精排
            </Tag>
          ) : null}
          {searchMeta?.usedVector ? (
            <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
              混合检索
            </Tag>
          ) : searchMeta?.degradedToFts ? (
            <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
              FTS5 词法匹配
            </Tag>
          ) : null}
        </Space>

        <Space size={8}>
          <Button
            icon={<RefreshCw size={14} strokeWidth={1.75} />}
            loading={loading}
            onClick={triggerReload}
          >
            刷新
          </Button>
          <Button
            icon={<Search size={14} strokeWidth={1.75} />}
            onClick={openSearchPlayground}
          >
            在检索测试台深度检索
          </Button>
        </Space>
      </div>

      {errorMsg ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 16 }}
          title="加载相关剧情与文档失败"
          description={errorMsg}
          action={
            <Button size="small" onClick={triggerReload}>
              重试
            </Button>
          }
        />
      ) : null}

      {searchMeta?.loreWarning ? (
        <Alert
          type={searchMeta.degradedToFts || searchMeta.embeddingMismatch ? 'warning' : 'info'}
          showIcon
          style={{ marginBottom: 16 }}
          title={searchMeta.loreWarning}
        />
      ) : null}

      {loading ? (
        <Space orientation="vertical" size={16} style={{ width: '100%' }}>
          <Card className="glh-card">
            <Skeleton active paragraph={{ rows: 3 }} />
          </Card>
          <Card className="glh-card">
            <Skeleton active paragraph={{ rows: 4 }} />
          </Card>
        </Space>
      ) : documents.length === 0 && loreHits.length === 0 ? (
        <Card className="glh-card" style={{ paddingBlock: 36 }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Space orientation="vertical" size={4}>
                <Text strong>暂未检索到与「{characterName}」相关的文档或剧情切片</Text>
                <Text type="secondary">
                  可在「文档与切片」中导入角色档案、对话记录或主线脚本文档后自动关联检索。
                </Text>
              </Space>
            }
          >
            <Button
              onClick={() =>
                navigate(`/games/${encodeURIComponent(gameId)}/knowledge`)
              }
            >
              前往文档与切片库
            </Button>
          </Empty>
        </Card>
      ) : (
        <Space orientation="vertical" size={24} style={{ width: '100%' }}>
          {/* Section 1: Dedicated / title-matched documents */}
          {documents.length > 0 ? (
            <section>
              <div className="glh-panel-section-head">
                <Space size={7} align="center">
                  <span
                    className="glh-inline-icon"
                    style={{ color: 'var(--glh-text-secondary)' }}
                  >
                    <FileText size={15} strokeWidth={1.75} />
                  </span>
                  <Title level={5} style={{ margin: 0 }}>
                    关联文档
                  </Title>
                  <span className="glh-stat-pill glh-mono">{documents.length}</span>
                </Space>
              </div>

              <Row gutter={[14, 14]}>
                {documents.map((doc) => (
                  <Col key={doc.id} xs={24} md={12} lg={8}>
                    <div
                      className="glh-char-doc-card"
                      role="button"
                      tabIndex={0}
                      onClick={() => openDocument(doc.id)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault()
                          openDocument(doc.id)
                        }
                      }}
                    >
                      <div className="glh-char-doc-card-head">
                        <Text
                          strong
                          ellipsis={{ tooltip: doc.title }}
                          style={{ fontSize: 14, flex: 1, minWidth: 0 }}
                        >
                          {doc.title}
                        </Text>
                        <ArrowUpRight
                          size={15}
                          strokeWidth={1.75}
                          style={{ color: 'var(--glh-text-tertiary)', flexShrink: 0 }}
                        />
                      </div>

                      <div className="glh-char-doc-card-meta">
                        <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
                          {DOCUMENT_CATEGORY_LABELS[doc.category]}
                        </Tag>
                        <span className="glh-stat-pill glh-mono">
                          {DOCUMENT_FORMAT_LABELS[doc.sourceFormat]}
                        </span>
                        <span className="glh-stat-pill">
                          {doc.chunkCount} 切片
                        </span>
                        {doc.manualEditedCount > 0 ? (
                          <span className="glh-stat-pill">
                            精修 {doc.manualEditedCount}
                          </span>
                        ) : null}
                      </div>

                      <Text type="secondary" style={{ fontSize: 12, marginTop: 8, display: 'block' }}>
                        {doc.folderPath ? `${doc.folderPath} · ` : ''}
                        更新于 {formatShortDate(doc.updatedAt)}
                      </Text>
                    </div>
                  </Col>
                ))}
              </Row>
            </section>
          ) : null}

          {/* Section 2: Matched lore chunks */}
          {loreHits.length > 0 ? (
            <section>
              <div className="glh-panel-section-head">
                <Space size={7} align="center">
                  <span
                    className="glh-inline-icon"
                    style={{ color: 'var(--glh-text-secondary)' }}
                  >
                    <Search size={15} strokeWidth={1.75} />
                  </span>
                  <Title level={5} style={{ margin: 0 }}>
                    相关剧情与档案切片
                  </Title>
                  <span className="glh-stat-pill glh-mono">{loreHits.length}</span>
                </Space>
              </div>

              <div className="glh-char-lore-chunks">
                {loreHits.map((hit, idx) => {
                  const isLong = hit.content.length > CHUNK_COLLAPSE_THRESHOLD
                  const isExpanded = Boolean(expandedChunks[hit.chunkId])
                  const displayContent =
                    isLong && !isExpanded
                      ? `${hit.content.slice(0, CHUNK_COLLAPSE_THRESHOLD)}...`
                      : hit.content

                  return (
                    <article key={hit.chunkId} className="glh-char-lore-chunk-card">
                      <div className="glh-sp-lore-card-top">
                        <div className="glh-sp-lore-source">
                          <span className="glh-chunk-seq glh-mono">#{idx + 1}</span>
                          <Text
                            strong
                            style={{ fontSize: 13.5 }}
                            ellipsis={{ tooltip: hit.documentTitle }}
                          >
                            {hit.documentTitle}
                          </Text>
                          <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
                            {DOCUMENT_CATEGORY_LABELS[hit.documentCategory]}
                          </Tag>
                          {hit.isManualEdited ? (
                            <Tag
                              color="warning"
                              variant="outlined"
                              style={{ marginInlineEnd: 0, fontSize: 11.5 }}
                            >
                              已精修
                            </Tag>
                          ) : null}
                        </div>

                        <span className="glh-sp-score-pill glh-mono">
                          {hit.rerankScore !== null
                            ? `Rerank ${hit.rerankScore.toFixed(3)}`
                            : `${(hit.score * 100).toFixed(0)}%`}
                        </span>
                      </div>

                      {hit.headingPath ? (
                        <div className="glh-sp-lore-path">
                          <Text type="secondary" style={{ fontSize: 12.5 }}>
                            {renderHighlightedText(hit.headingPath, hit.matchedTerms)}
                          </Text>
                        </div>
                      ) : null}

                      <div className="glh-char-lore-chunk-body">
                        <LoreContentRenderer
                          gameId={gameId}
                          content={displayContent}
                          matchedTerms={hit.matchedTerms}
                          entityNameMap={entityNameMap}
                          onOpenEntity={onOpenEntity}
                          onOpenAsset={onOpenAsset}
                          onOpenDocument={openDocument}
                        />
                      </div>

                      <div className="glh-char-lore-chunk-footer">
                        <div>
                          {isLong ? (
                            <Button
                              type="link"
                              size="small"
                              style={{ padding: 0, height: 'auto', fontSize: 12.5 }}
                              icon={
                                isExpanded ? (
                                  <ChevronUp size={13} strokeWidth={1.75} />
                                ) : (
                                  <ChevronDown size={13} strokeWidth={1.75} />
                                )
                              }
                              onClick={() => toggleExpand(hit.chunkId)}
                            >
                              {isExpanded
                                ? '收起正文'
                                : `展开全文（${hit.charCount} 字）`}
                            </Button>
                          ) : (
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              切片 #{hit.seqIndex + 1} · {hit.charCount} 字
                            </Text>
                          )}
                        </div>

                        <Button
                          size="small"
                          type="text"
                          icon={<ArrowUpRight size={13} strokeWidth={1.75} />}
                          iconPlacement="end"
                          onClick={() => locateChunk(hit)}
                        >
                          在文档库中定位
                        </Button>
                      </div>
                    </article>
                  )
                })}
              </div>
            </section>
          ) : null}
        </Space>
      )}
    </div>
  )
}
