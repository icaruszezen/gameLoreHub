import { Fragment, type ReactNode } from 'react'
import { Image, Tag } from 'antd'
import { FileText, Image as ImageIcon, User } from 'lucide-react'
import { renderHighlightedText } from '../utils/highlightText'

const GAMELORE_TOKEN_SOURCE =
  String.raw`!\[([^\]]*)\]\((gamelore:\/\/asset\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:[?#][^)\s]*)?)\)|\[([^\]]+)\]\((gamelore:\/\/(asset|entity|document|doc)\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:[?#][^)\s]*)?)\)|gamelore:\/\/(asset|entity|document|doc)\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:[?#][^\s)"'>]*)?`

interface LoreContentRendererProps {
  gameId: string
  content: string
  matchedTerms?: string[]
  entityNameMap?: Map<string, string>
  onOpenEntity?: (entityId: string) => void
  onOpenAsset?: (assetId: string) => void
  onOpenDocument?: (docId: string) => void
}

function renderTextSegment(text: string, matchedTerms?: string[]): ReactNode {
  if (!text) return null
  if (matchedTerms && matchedTerms.length > 0) {
    return renderHighlightedText(text, matchedTerms)
  }
  return text
}

export function LoreContentRenderer({
  gameId,
  content,
  matchedTerms,
  entityNameMap,
  onOpenEntity,
  onOpenAsset,
  onOpenDocument,
}: LoreContentRendererProps) {
  if (!content) return null
  if (!content.toLowerCase().includes('gamelore://')) {
    return <>{renderTextSegment(content, matchedTerms)}</>
  }

  const nodes: ReactNode[] = []
  let lastIndex = 0
  let tokenIndex = 0
  const tokenRegex = new RegExp(GAMELORE_TOKEN_SOURCE, 'gi')

  let match: RegExpExecArray | null
  while ((match = tokenRegex.exec(content)) !== null) {
    const start = match.index
    if (start > lastIndex) {
      nodes.push(
        <Fragment key={`txt-${tokenIndex++}`}>
          {renderTextSegment(content.slice(lastIndex, start), matchedTerms)}
        </Fragment>,
      )
    }

    const imgAlt = match[1]
    const imgAssetId = match[3]?.toLowerCase()
    const linkLabel = match[4]
    const linkKind = match[6]?.toLowerCase()
    const linkId = match[7]?.toLowerCase()
    const bareKind = match[8]?.toLowerCase()
    const bareId = match[9]?.toLowerCase()

    if (imgAssetId) {
      const thumbUrl = `/api/v1/games/${encodeURIComponent(gameId)}/assets/${encodeURIComponent(imgAssetId)}/thumb`
      const fileUrl = `/api/v1/games/${encodeURIComponent(gameId)}/assets/${encodeURIComponent(imgAssetId)}/file`
      const caption = (imgAlt || '').trim() || `引用素材 ${imgAssetId.slice(0, 8)}`
      nodes.push(
        <span
          key={`img-${tokenIndex++}`}
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 8,
            padding: '4px 8px 4px 4px',
            margin: '4px 6px 4px 0',
            borderRadius: 6,
            border: '1px solid var(--glh-border, #e5e7eb)',
            background: 'var(--glh-surface-subtle, rgba(0, 0, 0, 0.02))',
            verticalAlign: 'middle',
          }}
        >
          <Image
            src={thumbUrl}
            alt={caption}
            width={44}
            height={44}
            style={{ objectFit: 'cover', borderRadius: 4, display: 'block' }}
            preview={{ src: fileUrl }}
          />
          <span
            role={onOpenAsset ? 'button' : undefined}
            tabIndex={onOpenAsset ? 0 : undefined}
            style={{
              fontSize: 12,
              color: 'var(--glh-text-secondary)',
              cursor: onOpenAsset ? 'pointer' : 'default',
            }}
            onClick={() => onOpenAsset?.(imgAssetId)}
            onKeyDown={(e) => {
              if (onOpenAsset && (e.key === 'Enter' || e.key === ' ')) {
                e.preventDefault()
                onOpenAsset(imgAssetId)
              }
            }}
          >
            {caption}
          </span>
        </span>,
      )
    } else {
      const rawKind = linkKind || bareKind
      const targetId = linkId || bareId
      const normalizedKind = rawKind === 'doc' ? 'document' : rawKind

      if (normalizedKind === 'entity' && targetId) {
        const displayLabel =
          (linkLabel || '').trim() ||
          entityNameMap?.get(targetId) ||
          `实体 ${targetId.slice(0, 8)}`
        nodes.push(
          <Tag
            key={`ent-${tokenIndex++}`}
            variant="outlined"
            icon={
              <span className="glh-inline-icon" style={{ marginInlineEnd: 3 }}>
                <User size={11} strokeWidth={1.75} />
              </span>
            }
            style={{
              marginInline: 2,
              fontSize: 12,
              cursor: onOpenEntity ? 'pointer' : 'default',
              verticalAlign: 'baseline',
            }}
            onClick={() => onOpenEntity?.(targetId)}
          >
            {displayLabel}
          </Tag>,
        )
      } else if (normalizedKind === 'asset' && targetId) {
        const displayLabel = (linkLabel || '').trim() || `素材 ${targetId.slice(0, 8)}`
        nodes.push(
          <Tag
            key={`ast-${tokenIndex++}`}
            variant="outlined"
            icon={
              <span className="glh-inline-icon" style={{ marginInlineEnd: 3 }}>
                <ImageIcon size={11} strokeWidth={1.75} />
              </span>
            }
            style={{
              marginInline: 2,
              fontSize: 12,
              cursor: onOpenAsset ? 'pointer' : 'default',
              verticalAlign: 'baseline',
            }}
            onClick={() => onOpenAsset?.(targetId)}
          >
            {displayLabel}
          </Tag>,
        )
      } else if (normalizedKind === 'document' && targetId) {
        const displayLabel = (linkLabel || '').trim() || `文档 ${targetId.slice(0, 8)}`
        nodes.push(
          <Tag
            key={`doc-${tokenIndex++}`}
            variant="outlined"
            icon={
              <span className="glh-inline-icon" style={{ marginInlineEnd: 3 }}>
                <FileText size={11} strokeWidth={1.75} />
              </span>
            }
            style={{
              marginInline: 2,
              fontSize: 12,
              cursor: onOpenDocument ? 'pointer' : 'default',
              verticalAlign: 'baseline',
            }}
            onClick={() => onOpenDocument?.(targetId)}
          >
            {displayLabel}
          </Tag>,
        )
      }
    }

    lastIndex = match.index + match[0].length
  }

  if (lastIndex < content.length) {
    nodes.push(
      <Fragment key={`txt-tail-${tokenIndex}`}>
        {renderTextSegment(content.slice(lastIndex), matchedTerms)}
      </Fragment>,
    )
  }

  return <>{nodes}</>
}
