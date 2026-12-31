import { useState } from 'react'
import {
  Alert,
  Button,
  Empty,
  Image,
  Skeleton,
  Space,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  ChevronDown,
  ChevronUp,
  DatabaseZap,
  FileText,
  GitBranch,
  Image as ImageIcon,
  Maximize2,
  Pencil,
  Users,
} from 'lucide-react'
import { VLM_STATUS_LABELS } from '../api/assets'
import { DOCUMENT_CATEGORY_LABELS } from '../api/documents'
import {
  ASSET_ROLE_LABELS,
  ENTITY_TYPE_CONFIG,
} from '../api/entities'
import {
  ENTITY_MATCH_SOURCE_LABELS,
  type AssetSearchHit,
  type EntitySearchHit,
  type LoreSearchHit,
  type SearchMeta,
} from '../api/search'
import { EntityAvatarThumb } from './EntityCover'
import { LoreContentRenderer } from './LoreContentRenderer'
import { renderHighlightedText } from '../utils/highlightText'

const { Text } = Typography

const LORE_COLLAPSE_THRESHOLD = 280
const ENTITY_RELATIONS_PREVIEW_LIMIT = 4

/* ========================================================================== */
/* Left Column: Lore / Worldview Chunks                                        */
/* ========================================================================== */

interface LoreHitsColumnProps {
  gameId: string
  hits: LoreSearchHit[]
  meta: SearchMeta | null
  loading: boolean
  expandedLayout: boolean
  entityNameMap: Map<string, string>
  reindexing: boolean
  onTriggerReindex: () => void
  onEditChunk: (hit: LoreSearchHit) => void
  onLocateChunk: (hit: LoreSearchHit) => void
  onOpenEntity: (entityId: string) => void
  onOpenAsset?: (assetId: string) => void
}

export function LoreHitsColumn({
  gameId,
  hits,
  meta,
  loading,
  expandedLayout,
  entityNameMap,
  reindexing,
  onTriggerReindex,
  onEditChunk,
  onLocateChunk,
  onOpenEntity,
  onOpenAsset,
}: LoreHitsColumnProps) {
  const [expandedChunkIds, setExpandedChunkIds] = useState<Record<string, boolean>>({})

  const toggleExpand = (chunkId: string) => {
    setExpandedChunkIds((prev) => ({ ...prev, [chunkId]: !prev[chunkId] }))
  }

  return (
    <section
      className={`glh-sp-col${expandedLayout ? ' glh-sp-col--wide' : ''}`}
      aria-label="剧情与世界观切片结果"
    >
      <header className="glh-sp-col-header">
        <Space size={7} align="center" wrap>
          <span className="glh-inline-icon" style={{ color: 'var(--glh-text-secondary)' }}>
            <FileText size={15.5} strokeWidth={1.75} />
          </span>
          <Text strong style={{ fontSize: 14 }}>
            剧情切片
          </Text>
          <span className="glh-stat-pill glh-mono">{hits.length}</span>
        </Space>

        <Space size={4} wrap>
          {meta?.usedRerank ? (
            <Tag color="processing" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
              Rerank
            </Tag>
          ) : null}
          {meta?.usedVector ? (
            <Tag color="success" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
              混合召回
            </Tag>
          ) : meta?.degradedToFts ? (
            <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
              FTS5 降级
            </Tag>
          ) : null}
        </Space>
      </header>

      <div className="glh-sp-col-body">
        {meta?.loreWarning ? (
          <Alert
            type={meta.degradedToFts || meta.embeddingMismatch ? 'warning' : 'info'}
            showIcon
            style={{ marginBottom: 12 }}
            title={meta.loreWarning}
            action={
              meta.embeddingMismatch ||
              (meta.totalChunkCount > 0 && meta.indexedChunkCount < meta.totalChunkCount) ? (
                <Button
                  size="small"
                  loading={reindexing}
                  icon={<DatabaseZap size={12.5} strokeWidth={1.75} />}
                  onClick={onTriggerReindex}
                >
                  重建索引
                </Button>
              ) : undefined
            }
          />
        ) : null}

        {loading ? (
          <Space orientation="vertical" size={12} style={{ width: '100%' }}>
            <Skeleton active paragraph={{ rows: 4 }} />
            <Skeleton active paragraph={{ rows: 4 }} />
          </Space>
        ) : hits.length === 0 ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="未命中相关剧情或世界观切片"
            style={{ padding: '36px 8px' }}
          />
        ) : (
          <div className="glh-sp-lore-list">
            {hits.map((hit, idx) => {
              const isLong = hit.content.length > LORE_COLLAPSE_THRESHOLD
              const isExpanded = Boolean(expandedChunkIds[hit.chunkId])
              const displayContent =
                isLong && !isExpanded
                  ? `${hit.content.slice(0, LORE_COLLAPSE_THRESHOLD)}...`
                  : hit.content

              return (
                <article key={hit.chunkId} className="glh-sp-lore-card">
                  <div className="glh-sp-lore-card-top">
                    <div className="glh-sp-lore-source">
                      <span className="glh-chunk-seq glh-mono">#{idx + 1}</span>
                      <Text
                        strong
                        style={{ fontSize: 13 }}
                        ellipsis={{ tooltip: hit.documentTitle }}
                      >
                        {hit.documentTitle}
                      </Text>
                      <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                        {DOCUMENT_CATEGORY_LABELS[hit.documentCategory]}
                      </Tag>
                      {hit.isManualEdited ? (
                        <Tag
                          color="warning"
                          variant="outlined"
                          style={{ marginInlineEnd: 0, fontSize: 11 }}
                        >
                          精修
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
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        {renderHighlightedText(hit.headingPath, hit.matchedTerms)}
                      </Text>
                    </div>
                  ) : null}

                  <div className="glh-sp-lore-body">
                    <LoreContentRenderer
                      gameId={gameId}
                      content={displayContent}
                      matchedTerms={hit.matchedTerms}
                      entityNameMap={entityNameMap}
                      onOpenEntity={onOpenEntity}
                      onOpenAsset={onOpenAsset}
                    />
                  </div>

                  {isLong ? (
                    <div className="glh-sp-lore-expand-row">
                      <Button
                        type="link"
                        size="small"
                        style={{ padding: 0, height: 'auto', fontSize: 12 }}
                        icon={
                          isExpanded ? (
                            <ChevronUp size={13} strokeWidth={1.75} />
                          ) : (
                            <ChevronDown size={13} strokeWidth={1.75} />
                          )
                        }
                        onClick={() => toggleExpand(hit.chunkId)}
                      >
                        {isExpanded ? '收起正文' : `展开全文（${hit.charCount} 字）`}
                      </Button>
                    </div>
                  ) : null}

                  {hit.linkedEntityIds.length > 0 ? (
                    <div className="glh-sp-lore-entities">
                      {hit.linkedEntityIds.map((eid) => (
                        <Tag
                          key={eid}
                          variant="outlined"
                          className="glh-sp-clickable-tag"
                          style={{ marginInlineEnd: 0, fontSize: 11 }}
                          onClick={() => onOpenEntity(eid)}
                        >
                          {entityNameMap.get(eid) ?? eid.slice(0, 8)}
                        </Tag>
                      ))}
                    </div>
                  ) : null}

                  <div className="glh-sp-lore-footer">
                    <Space size={5} wrap>
                      <span className="glh-stat-pill glh-mono">
                        RRF {hit.rrfScore.toFixed(4)}
                      </span>
                      {hit.vectorRank !== null && hit.vectorScore !== null ? (
                        <span className="glh-stat-pill glh-mono">
                          向量 #{hit.vectorRank} · {(hit.vectorScore * 100).toFixed(0)}%
                        </span>
                      ) : null}
                      {hit.ftsRank !== null ? (
                        <span className="glh-stat-pill glh-mono">BM25 #{hit.ftsRank}</span>
                      ) : null}
                    </Space>

                    <Space size={2} wrap>
                      <Button
                        size="small"
                        type="text"
                        icon={<Pencil size={12.5} strokeWidth={1.75} />}
                        onClick={() => onEditChunk(hit)}
                      >
                        精修
                      </Button>
                      <Button
                        size="small"
                        type="text"
                        icon={<ArrowUpRight size={13} strokeWidth={1.75} />}
                        iconPlacement="end"
                        onClick={() => onLocateChunk(hit)}
                      >
                        定位 #{hit.seqIndex + 1}
                      </Button>
                    </Space>
                  </div>
                </article>
              )
            })}
          </div>
        )}
      </div>
    </section>
  )
}

/* ========================================================================== */
/* Middle Column: Entity Cards & Relation Web                                  */
/* ========================================================================== */

interface EntityHitsColumnProps {
  hits: EntitySearchHit[]
  meta: SearchMeta | null
  loading: boolean
  expandedLayout: boolean
  onOpenEntity: (entityId: string) => void
  onOpenAsset: (assetId: string) => void
}

export function EntityHitsColumn({
  hits,
  meta,
  loading,
  expandedLayout,
  onOpenEntity,
  onOpenAsset,
}: EntityHitsColumnProps) {
  const [expandedRelIds, setExpandedRelIds] = useState<Record<string, boolean>>({})

  const toggleRelations = (entityId: string) => {
    setExpandedRelIds((prev) => ({ ...prev, [entityId]: !prev[entityId] }))
  }

  return (
    <section
      className={`glh-sp-col${expandedLayout ? ' glh-sp-col--wide' : ''}`}
      aria-label="实体卡片与关系摘要结果"
    >
      <header className="glh-sp-col-header">
        <Space size={7} align="center" wrap>
          <span className="glh-inline-icon" style={{ color: 'var(--glh-text-secondary)' }}>
            <Users size={15.5} strokeWidth={1.75} />
          </span>
          <Text strong style={{ fontSize: 14 }}>
            实体与关系
          </Text>
          <span className="glh-stat-pill glh-mono">{hits.length}</span>
        </Space>

        {meta ? (
          <Text type="secondary" style={{ fontSize: 12 }}>
            库内共 {meta.totalEntityCount} 项
          </Text>
        ) : null}
      </header>

      <div className="glh-sp-col-body">
        {loading ? (
          <Space orientation="vertical" size={12} style={{ width: '100%' }}>
            <Skeleton active avatar paragraph={{ rows: 3 }} />
            <Skeleton active avatar paragraph={{ rows: 3 }} />
          </Space>
        ) : hits.length === 0 ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="未命中匹配的实体卡片或关系"
            style={{ padding: '36px 8px' }}
          />
        ) : (
          <div
            className={
              expandedLayout
                ? 'glh-sp-entity-list glh-sp-entity-list--grid'
                : 'glh-sp-entity-list'
            }
          >
            {hits.map((hit) => {
              const { entity, relations, assets, matchSources, matchedTerms, score } = hit
              const typeCfg = ENTITY_TYPE_CONFIG[entity.type]
              const showAllRels = Boolean(expandedRelIds[entity.id])
              const visibleRels = showAllRels
                ? relations
                : relations.slice(0, ENTITY_RELATIONS_PREVIEW_LIMIT)
              const hasMoreRels = relations.length > ENTITY_RELATIONS_PREVIEW_LIMIT

              return (
                <article key={entity.id} className="glh-sp-entity-card">
                  <div
                    className="glh-sp-entity-head"
                    role="button"
                    tabIndex={0}
                    onClick={() => onOpenEntity(entity.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        onOpenEntity(entity.id)
                      }
                    }}
                  >
                    <EntityAvatarThumb
                      type={entity.type}
                      name={entity.name}
                      coverThumbUrl={entity.coverThumbUrl}
                      size={44}
                    />

                    <div className="glh-sp-entity-identity">
                      <div className="glh-sp-entity-title-row">
                        <Text strong style={{ fontSize: 14 }}>
                          {renderHighlightedText(entity.name, matchedTerms)}
                        </Text>
                        <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                          {typeCfg.label}
                        </Tag>
                        {entity.faction ? (
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            {renderHighlightedText(entity.faction, matchedTerms)}
                          </Text>
                        ) : null}
                      </div>

                      {entity.aliases.length > 0 ? (
                        <Text
                          type="secondary"
                          style={{ fontSize: 12, display: 'block', marginTop: 2 }}
                          ellipsis={{ tooltip: entity.aliases.join(' / ') }}
                        >
                          别名：
                          {renderHighlightedText(entity.aliases.join(' · '), matchedTerms)}
                        </Text>
                      ) : null}
                    </div>

                    <span className="glh-sp-score-pill glh-mono">
                      {(score * 100).toFixed(0)}%
                    </span>
                  </div>

                  {matchSources.length > 0 ? (
                    <div className="glh-sp-entity-sources">
                      {matchSources.slice(0, 5).map((src) => (
                        <span key={src} className="glh-sp-source-chip">
                          {ENTITY_MATCH_SOURCE_LABELS[src]}
                        </span>
                      ))}
                    </div>
                  ) : null}

                  {entity.summary || entity.visualAnchor || entity.personalitySpeech ? (
                    <div className="glh-sp-entity-fields">
                      {entity.summary ? (
                        <div className="glh-sp-entity-field">
                          <span className="glh-sp-field-label">简介</span>
                          <span className="glh-sp-field-text glh-clamp-2">
                            {renderHighlightedText(entity.summary, matchedTerms)}
                          </span>
                        </div>
                      ) : null}

                      {entity.visualAnchor ? (
                        <div className="glh-sp-entity-field">
                          <span className="glh-sp-field-label">视觉</span>
                          <span className="glh-sp-field-text glh-clamp-2">
                            {renderHighlightedText(entity.visualAnchor, matchedTerms)}
                          </span>
                        </div>
                      ) : null}

                      {!entity.summary && !entity.visualAnchor && entity.personalitySpeech ? (
                        <div className="glh-sp-entity-field">
                          <span className="glh-sp-field-label">性格</span>
                          <span className="glh-sp-field-text glh-clamp-2">
                            {renderHighlightedText(entity.personalitySpeech, matchedTerms)}
                          </span>
                        </div>
                      ) : null}
                    </div>
                  ) : null}

                  {relations.length > 0 ? (
                    <div className="glh-sp-entity-relations">
                      <div className="glh-sp-subsection-head">
                        <Space size={5} align="center">
                          <GitBranch size={12.5} strokeWidth={1.75} />
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            关系网（{entity.relationCount}）
                          </Text>
                        </Space>
                        {hasMoreRels ? (
                          <Button
                            type="link"
                            size="small"
                            style={{ padding: 0, height: 'auto', fontSize: 11.5 }}
                            onClick={() => toggleRelations(entity.id)}
                          >
                            {showAllRels ? '收起' : `查看全部 ${relations.length} 条`}
                          </Button>
                        ) : null}
                      </div>

                      <div className="glh-sp-rel-list">
                        {visibleRels.map((rel) => (
                          <div key={rel.id} className="glh-sp-rel-row">
                            <span
                              className="glh-inline-icon"
                              style={{ color: 'var(--glh-text-tertiary)', flexShrink: 0 }}
                            >
                              {rel.direction === 'outgoing' ? (
                                <ArrowRight size={12} strokeWidth={1.75} />
                              ) : (
                                <ArrowLeft size={12} strokeWidth={1.75} />
                              )}
                            </span>
                            <Tag
                              variant="outlined"
                              style={{ marginInlineEnd: 0, fontSize: 11, flexShrink: 0 }}
                            >
                              {renderHighlightedText(rel.relationType, matchedTerms)}
                            </Tag>
                            <button
                              type="button"
                              className="glh-sp-rel-target-btn"
                              onClick={() => onOpenEntity(rel.otherEntity.id)}
                            >
                              {renderHighlightedText(rel.otherEntity.name, matchedTerms)}
                            </button>
                            {rel.stage ? (
                              <Text type="secondary" style={{ fontSize: 11.5, flexShrink: 0 }}>
                                · {renderHighlightedText(rel.stage, matchedTerms)}
                              </Text>
                            ) : null}
                            {rel.description ? (
                              <Text
                                type="secondary"
                                style={{ fontSize: 11.5 }}
                                ellipsis={{ tooltip: rel.description }}
                              >
                                {renderHighlightedText(rel.description, matchedTerms)}
                              </Text>
                            ) : null}
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {assets.length > 0 ? (
                    <div className="glh-sp-entity-thumbs">
                      {assets.map((bound) => (
                        <Tooltip
                          key={`${bound.assetId}-${bound.assetRole}`}
                          title={`${ASSET_ROLE_LABELS[bound.assetRole]} · ${bound.originalName}`}
                        >
                          <button
                            type="button"
                            className="glh-sp-mini-thumb-btn"
                            onClick={() => onOpenAsset(bound.assetId)}
                            aria-label={`查看关联素材 ${bound.originalName}`}
                          >
                            <img
                              src={bound.thumbUrl}
                              alt={bound.originalName}
                              loading="lazy"
                              className="glh-sp-mini-thumb-img"
                            />
                            <span className="glh-sp-mini-thumb-role">
                              {ASSET_ROLE_LABELS[bound.assetRole]}
                            </span>
                          </button>
                        </Tooltip>
                      ))}
                      {entity.assetCount > assets.length ? (
                        <button
                          type="button"
                          className="glh-sp-mini-thumb-more"
                          onClick={() => onOpenEntity(entity.id)}
                        >
                          +{entity.assetCount - assets.length}
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                </article>
              )
            })}
          </div>
        )}
      </div>
    </section>
  )
}

/* ========================================================================== */
/* Right Column: Reference Visual Assets Gallery                               */
/* ========================================================================== */

interface AssetHitsColumnProps {
  hits: AssetSearchHit[]
  meta: SearchMeta | null
  loading: boolean
  expandedLayout: boolean
  reindexing: boolean
  onTriggerReindex: () => void
  onOpenAsset: (assetId: string) => void
  onOpenEntity: (entityId: string) => void
  onOpenLightbox: (index: number) => void
}

export function AssetHitsColumn({
  hits,
  meta,
  loading,
  expandedLayout,
  reindexing,
  onTriggerReindex,
  onOpenAsset,
  onOpenEntity,
  onOpenLightbox,
}: AssetHitsColumnProps) {
  return (
    <section
      className={`glh-sp-col${expandedLayout ? ' glh-sp-col--wide' : ''}`}
      aria-label="以文搜图参考素材结果"
    >
      <header className="glh-sp-col-header">
        <Space size={7} align="center" wrap>
          <span className="glh-inline-icon" style={{ color: 'var(--glh-text-secondary)' }}>
            <ImageIcon size={15.5} strokeWidth={1.75} />
          </span>
          <Text strong style={{ fontSize: 14 }}>
            视觉参考图
          </Text>
          <span className="glh-stat-pill glh-mono">{hits.length}</span>
        </Space>

        <Space size={4} wrap>
          {meta?.usedAssetRerank ? (
            <Tag color="processing" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
              图文 Rerank
            </Tag>
          ) : null}
          {meta?.usedAssetVector ? (
            <Tag color="success" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
              语义搜图
            </Tag>
          ) : meta?.assetsDegradedToLexical ? (
            <Tag color="warning" variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11 }}>
              仅文本降级
            </Tag>
          ) : null}
        </Space>
      </header>

      <div className="glh-sp-col-body">
        {meta?.assetWarning ? (
          <Alert
            type={meta.assetsDegradedToLexical || meta.embeddingMismatch ? 'warning' : 'info'}
            showIcon
            style={{ marginBottom: 12 }}
            title={meta.assetWarning}
            action={
              meta.embeddingMismatch ||
              (meta.totalAssetCount > 0 && meta.indexedAssetCount === 0) ? (
                <Button
                  size="small"
                  loading={reindexing}
                  icon={<DatabaseZap size={12.5} strokeWidth={1.75} />}
                  onClick={onTriggerReindex}
                >
                  重建索引
                </Button>
              ) : undefined
            }
          />
        ) : null}

        {loading ? (
          <Space orientation="vertical" size={12} style={{ width: '100%' }}>
            <Skeleton.Image active style={{ width: '100%', height: 150 }} />
            <Skeleton active paragraph={{ rows: 2 }} />
            <Skeleton.Image active style={{ width: '100%', height: 150 }} />
          </Space>
        ) : hits.length === 0 ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="未命中相关视觉参考素材"
            style={{ padding: '36px 8px' }}
          />
        ) : (
          <div
            className={
              expandedLayout
                ? 'glh-sp-asset-list glh-sp-asset-list--grid'
                : 'glh-sp-asset-list'
            }
          >
            {hits.map((hit, idx) => {
              const { asset, score, rerankScore, matchMode, matchedTerms } = hit
              const isLexical = matchMode === 'lexical'

              return (
                <article key={asset.id} className="glh-sp-asset-card">
                  <div
                    className="glh-sp-asset-thumb-wrap"
                    role="button"
                    tabIndex={0}
                    onClick={() => onOpenAsset(asset.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        onOpenAsset(asset.id)
                      }
                    }}
                  >
                    <img
                      src={asset.thumbUrl}
                      alt={asset.originalName}
                      loading="lazy"
                      className="glh-sp-asset-thumb"
                    />

                    <span className="glh-sp-asset-score-badge glh-mono">
                      {rerankScore != null
                        ? `Rerank ${rerankScore.toFixed(3)}`
                        : isLexical
                          ? `文本 ${(score * 100).toFixed(0)}%`
                          : `${(score * 100).toFixed(0)}%`}
                    </span>

                    <Tooltip title="无损大图灯箱预览">
                      <button
                        type="button"
                        className="glh-sp-asset-lightbox-btn"
                        aria-label={`灯箱预览 ${asset.originalName}`}
                        onClick={(e) => {
                          e.stopPropagation()
                          onOpenLightbox(idx)
                        }}
                      >
                        <Maximize2 size={13.5} strokeWidth={1.75} />
                      </button>
                    </Tooltip>
                  </div>

                  <div
                    className="glh-sp-asset-info"
                    onClick={() => onOpenAsset(asset.id)}
                  >
                    <div className="glh-sp-asset-name-row">
                      <Text
                        strong
                        style={{ fontSize: 13 }}
                        ellipsis={{ tooltip: asset.originalName }}
                      >
                        {renderHighlightedText(asset.originalName, matchedTerms)}
                      </Text>
                      <Text
                        type="secondary"
                        className="glh-mono"
                        style={{ fontSize: 11.5, flexShrink: 0 }}
                      >
                        {asset.width}×{asset.height}
                      </Text>
                    </div>

                    {asset.vlmCaption ? (
                      <p className="glh-sp-asset-caption">
                        {renderHighlightedText(asset.vlmCaption, matchedTerms)}
                      </p>
                    ) : (
                      <Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 4 }}>
                        暂无画面语义描述（状态：{VLM_STATUS_LABELS[asset.vlmStatus]}）
                      </Text>
                    )}

                    {asset.entities.length > 0 || asset.tags.length > 0 ? (
                      <div className="glh-sp-asset-tags">
                        {asset.entities.slice(0, 3).map((binding) => (
                          <Tag
                            key={`${binding.entityId}-${binding.assetRole}`}
                            variant="outlined"
                            className="glh-sp-clickable-tag"
                            style={{ marginInlineEnd: 0, fontSize: 11 }}
                            onClick={(e) => {
                              e.stopPropagation()
                              onOpenEntity(binding.entityId)
                            }}
                          >
                            {binding.entity.name} · {ASSET_ROLE_LABELS[binding.assetRole]}
                          </Tag>
                        ))}
                        {asset.tags.slice(0, 4).map((tag) => (
                          <span key={tag} className="glh-sp-source-chip">
                            {renderHighlightedText(tag, matchedTerms)}
                          </span>
                        ))}
                      </div>
                    ) : null}
                  </div>
                </article>
              )
            })}
          </div>
        )}
      </div>
    </section>
  )
}

/* ========================================================================== */
/* Hidden PreviewGroup Lightbox for Reference Assets                           */
/* ========================================================================== */

interface AssetHitsLightboxProps {
  hits: AssetSearchHit[]
  open: boolean
  currentIndex: number
  onChangeIndex: (index: number) => void
  onClose: () => void
}

export function AssetHitsLightbox({
  hits,
  open,
  currentIndex,
  onChangeIndex,
  onClose,
}: AssetHitsLightboxProps) {
  if (hits.length === 0) return null

  return (
    <div style={{ display: 'none' }} aria-hidden="true">
      <Image.PreviewGroup
        items={hits.map((hit) => ({
          src: hit.asset.fileUrl,
          alt: hit.asset.originalName,
        }))}
        preview={{
          open,
          current: currentIndex,
          onChange: (next) => onChangeIndex(next),
          onOpenChange: (vis) => {
            if (!vis) onClose()
          },
        }}
      />
    </div>
  )
}
