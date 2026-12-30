import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert,
  Button,
  Checkbox,
  Drawer,
  Empty,
  Input,
  Select,
  Skeleton,
  Space,
  Tag,
  Typography,
} from 'antd'
import {
  ArrowUpRight,
  DatabaseZap,
  FileText,
  Search,
} from 'lucide-react'
import { ApiError } from '../api/client'
import {
  DOCUMENT_CATEGORY_LABELS,
  DOCUMENT_CATEGORY_LIST,
  type DocumentCategory,
} from '../api/documents'
import type { EntityListItem } from '../api/entities'
import {
  searchGame,
  type LoreSearchHit,
  type SearchMeta,
} from '../api/search'

const { Text } = Typography

type RerankOverride = 'global' | 'on' | 'off'

interface LoreSearchDrawerProps {
  gameId: string
  gameName: string
  open: boolean
  currentDocumentId: string | null
  currentDocumentTitle: string | null
  entities: EntityListItem[]
  reindexing?: boolean
  onTriggerReindex: () => void
  onLocateChunk: (hit: LoreSearchHit) => void
  onClose: () => void
}

function escapeRegExp(raw: string): string {
  return raw.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function renderHighlightedText(text: string, terms: string[]) {
  const uniqueTerms = Array.from(
    new Set(terms.map((t) => t.trim()).filter((t) => t.length > 0)),
  ).sort((a, b) => b.length - a.length)
  if (uniqueTerms.length === 0 || !text) {
    return text
  }

  const pattern = new RegExp(`(${uniqueTerms.map(escapeRegExp).join('|')})`, 'gi')
  const parts = text.split(pattern)
  const lowerSet = new Set(uniqueTerms.map((t) => t.toLowerCase()))

  return parts.map((part, idx) =>
    lowerSet.has(part.toLowerCase()) ? (
      <mark key={idx} className="glh-search-highlight">
        {part}
      </mark>
    ) : (
      <Fragment key={idx}>{part}</Fragment>
    ),
  )
}

export function LoreSearchDrawer({
  gameId,
  gameName,
  open,
  currentDocumentId,
  currentDocumentTitle,
  entities,
  reindexing = false,
  onTriggerReindex,
  onLocateChunk,
  onClose,
}: LoreSearchDrawerProps) {
  const [queryInput, setQueryInput] = useState('')
  const [category, setCategory] = useState<DocumentCategory | null>(null)
  const [onlyCurrentDoc, setOnlyCurrentDoc] = useState(false)
  const [topK, setTopK] = useState<number>(8)
  const [rerankMode, setRerankMode] = useState<RerankOverride>('global')

  const [loading, setLoading] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [hits, setHits] = useState<LoreSearchHit[]>([])
  const [meta, setMeta] = useState<SearchMeta | null>(null)
  const [lastSearchedQuery, setLastSearchedQuery] = useState<string | null>(null)
  const abortRef = useRef<AbortController | null>(null)

  // Reset search results when switching games.
  const [trackedGameId, setTrackedGameId] = useState(gameId)
  if (trackedGameId !== gameId) {
    setTrackedGameId(gameId)
    setQueryInput('')
    setCategory(null)
    setOnlyCurrentDoc(false)
    setHits([])
    setMeta(null)
    setErrorMsg(null)
    setLastSearchedQuery(null)
  }

  useEffect(() => {
    return () => {
      abortRef.current?.abort()
    }
  }, [])

  const entityNameMap = useMemo(() => {
    const map = new Map<string, string>()
    for (const entity of entities) {
      map.set(entity.id, entity.name)
    }
    return map
  }, [entities])

  const effectiveOnlyCurrentDoc = onlyCurrentDoc && currentDocumentId !== null

  const runSearch = async (overrideQuery?: string) => {
    const cleaned = (overrideQuery ?? queryInput).trim()
    if (!cleaned) return

    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller

    setLoading(true)
    setErrorMsg(null)
    setLastSearchedQuery(cleaned)
    try {
      const res = await searchGame(
        gameId,
        {
          query: cleaned,
          mode: 'lore',
          topK,
          category: effectiveOnlyCurrentDoc ? null : category,
          documentId: effectiveOnlyCurrentDoc ? currentDocumentId : null,
          useRerank:
            rerankMode === 'global' ? null : rerankMode === 'on',
        },
        controller.signal,
      )
      setHits(res.lore)
      setMeta(res.meta)
    } catch (err) {
      if (controller.signal.aborted) return
      setErrorMsg(err instanceof ApiError ? err.message : '执行剧情混合检索失败')
      setHits([])
      setMeta(null)
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false)
      }
    }
  }

  return (
    <Drawer
      open={open}
      size={760}
      destroyOnHidden={false}
      onClose={onClose}
      title={
        <Space size={8} align="center" wrap>
          <Search size={16} strokeWidth={1.75} />
          <span>剧情混合检索</span>
          <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
            {gameName}
          </Tag>
        </Space>
      }
    >
      <Space orientation="vertical" size={14} style={{ width: '100%' }}>
        <div className="glh-lore-search-controls">
          <Space.Compact style={{ width: '100%' }}>
            <Input
              value={queryInput}
              allowClear
              size="middle"
              placeholder="输入中文专有名词或剧情语义问句，例如：赤炎剑、角色为何决裂..."
              prefix={
                <Search
                  size={14}
                  strokeWidth={1.75}
                  style={{ color: 'var(--glh-text-tertiary)' }}
                />
              }
              onChange={(e) => setQueryInput(e.target.value)}
              onPressEnter={() => void runSearch()}
            />
            <Button
              type="primary"
              loading={loading}
              disabled={!queryInput.trim()}
              onClick={() => void runSearch()}
            >
              检索
            </Button>
          </Space.Compact>

          <div className="glh-lore-search-filters">
            <Select
              size="small"
              allowClear
              disabled={effectiveOnlyCurrentDoc}
              style={{ width: 132 }}
              placeholder="全部分类"
              value={category ?? undefined}
              options={DOCUMENT_CATEGORY_LIST.map((cat) => ({
                value: cat,
                label: DOCUMENT_CATEGORY_LABELS[cat],
              }))}
              onChange={(val) => setCategory(val ?? null)}
            />

            <Select
              size="small"
              style={{ width: 112 }}
              value={topK}
              options={[
                { value: 5, label: 'Top 5' },
                { value: 8, label: 'Top 8' },
                { value: 12, label: 'Top 12' },
                { value: 20, label: 'Top 20' },
              ]}
              onChange={setTopK}
            />

            <Select<RerankOverride>
              size="small"
              style={{ width: 138 }}
              value={rerankMode}
              options={[
                { value: 'global', label: 'Rerank：跟随全局' },
                { value: 'on', label: 'Rerank：强制开启' },
                { value: 'off', label: 'Rerank：本次关闭' },
              ]}
              onChange={setRerankMode}
            />

            {currentDocumentId ? (
              <Checkbox
                checked={effectiveOnlyCurrentDoc}
                onChange={(e) => setOnlyCurrentDoc(e.target.checked)}
              >
                <Text
                  type="secondary"
                  style={{ fontSize: 12.5 }}
                  ellipsis={{ tooltip: currentDocumentTitle ?? undefined }}
                >
                  仅当前文档
                </Text>
              </Checkbox>
            ) : null}
          </div>
        </div>

        {errorMsg ? <Alert type="error" showIcon title={errorMsg} /> : null}

        {meta ? (
          <div className="glh-lore-search-meta-bar">
            <Space size={6} wrap>
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                命中 {hits.length} 条切片
              </Text>
              {meta.usedFts ? (
                <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                  中文 FTS5
                </Tag>
              ) : null}
              {meta.usedVector ? (
                <Tag color="success" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                  语义向量（{meta.embeddingDim ?? '?'} 维）
                </Tag>
              ) : null}
              {meta.usedRerank ? (
                <Tag color="processing" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                  已精排 Rerank
                </Tag>
              ) : null}
              {meta.degradedToFts ? (
                <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                  仅关键词降级
                </Tag>
              ) : null}
            </Space>
            <Text type="secondary" style={{ fontSize: 12 }}>
              已向量化 {meta.indexedChunkCount} / {meta.totalChunkCount} 条切片
            </Text>
          </div>
        ) : null}

        {meta?.embeddingMismatch ? (
          <Alert
            type="warning"
            showIcon
            title="向量索引维度与当前全局 Embedding 配置不一致"
            description={meta.warning}
            action={
              <Button
                size="small"
                type="primary"
                loading={reindexing}
                icon={<DatabaseZap size={13} strokeWidth={1.75} />}
                onClick={onTriggerReindex}
              >
                重建向量索引
              </Button>
            }
          />
        ) : meta?.warning ? (
          <Alert
            type={meta.degradedToFts ? 'warning' : 'info'}
            showIcon
            title={meta.warning}
          />
        ) : null}

        {loading ? (
          <Skeleton active paragraph={{ rows: 7 }} />
        ) : lastSearchedQuery === null ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="输入专有名词（中文分词 BM25）或完整问句（语义向量 + RRF 融合）立即验证当前游戏的剧情切片召回效果"
            style={{ padding: '40px 12px' }}
          />
        ) : hits.length === 0 ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={`未在当前游戏知识切片中找到与“${lastSearchedQuery}”相关的内容`}
            style={{ padding: '40px 12px' }}
          />
        ) : (
          <div className="glh-lore-hit-list">
            {hits.map((hit, idx) => (
              <article key={hit.chunkId} className="glh-lore-hit-card">
                <div className="glh-lore-hit-header">
                  <div className="glh-lore-hit-source">
                    <span className="glh-chunk-seq glh-mono">#{idx + 1}</span>
                    <FileText
                      size={13.5}
                      strokeWidth={1.75}
                      style={{ color: 'var(--glh-text-tertiary)', flexShrink: 0 }}
                    />
                    <Text strong style={{ fontSize: 13 }} ellipsis={{ tooltip: hit.documentTitle }}>
                      {hit.documentTitle}
                    </Text>
                    <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                      {DOCUMENT_CATEGORY_LABELS[hit.documentCategory]}
                    </Tag>
                    {hit.isManualEdited ? (
                      <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                        手工精修
                      </Tag>
                    ) : null}
                  </div>

                  <Button
                    size="small"
                    type="text"
                    icon={<ArrowUpRight size={13.5} strokeWidth={1.75} />}
                    iconPlacement="end"
                    onClick={() => onLocateChunk(hit)}
                  >
                    定位切片 #{hit.seqIndex + 1}
                  </Button>
                </div>

                {hit.headingPath ? (
                  <div className="glh-lore-hit-path">
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      章节路径：{renderHighlightedText(hit.headingPath, hit.matchedTerms)}
                    </Text>
                  </div>
                ) : null}

                <div className="glh-lore-hit-body">
                  {renderHighlightedText(hit.content, hit.matchedTerms)}
                </div>

                <div className="glh-lore-hit-footer">
                  <Space size={6} wrap>
                    <span className="glh-stat-pill glh-mono">
                      {hit.rerankScore !== null
                        ? `Rerank ${hit.rerankScore.toFixed(3)}`
                        : `综合分 ${(hit.score * 100).toFixed(0)}%`}
                    </span>
                    <span className="glh-stat-pill glh-mono">
                      RRF {hit.rrfScore.toFixed(4)}
                    </span>
                    {hit.vectorRank !== null && hit.vectorScore !== null ? (
                      <span className="glh-stat-pill glh-mono">
                        向量 #{hit.vectorRank} · {(hit.vectorScore * 100).toFixed(0)}%
                      </span>
                    ) : null}
                    {hit.ftsRank !== null ? (
                      <span className="glh-stat-pill glh-mono">
                        BM25 #{hit.ftsRank}
                      </span>
                    ) : null}
                  </Space>

                  {hit.linkedEntityIds.length > 0 ? (
                    <Space size={4} wrap>
                      {hit.linkedEntityIds.map((eid) => (
                        <Tag key={eid} variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                          {entityNameMap.get(eid) ?? eid.slice(0, 8)}
                        </Tag>
                      ))}
                    </Space>
                  ) : null}
                </div>
              </article>
            ))}
          </div>
        )}
      </Space>
    </Drawer>
  )
}
