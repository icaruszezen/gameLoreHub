import { useState } from 'react'
import {
  BookMarked,
  Box,
  Flag,
  MapPin,
  User,
} from 'lucide-react'
import { ENTITY_TYPE_CONFIG, type EntityType } from '../api/entities'

function buildEntityMonogram(name: string): string {
  const cleaned = name.trim()
  if (!cleaned) return 'EN'
  const chars = Array.from(cleaned)
  if (chars.length === 1) {
    return chars[0].toUpperCase()
  }
  const first = chars[0]
  const second = chars[1]
  if (/^[a-zA-Z0-9]$/.test(first)) {
    const words = cleaned.split(/\s+/).filter(Boolean)
    if (words.length >= 2) {
      return `${words[0][0]}${words[1][0]}`.toUpperCase()
    }
    return `${first}${second}`.toUpperCase()
  }
  return `${first}${second}`
}

export function EntityTypeIcon({
  type,
  size = 14,
}: {
  type: EntityType
  size?: number
}) {
  switch (type) {
    case 'character':
      return <User size={size} strokeWidth={1.75} />
    case 'scene':
      return <MapPin size={size} strokeWidth={1.75} />
    case 'prop':
      return <Box size={size} strokeWidth={1.75} />
    case 'faction':
      return <Flag size={size} strokeWidth={1.75} />
    case 'concept':
      return <BookMarked size={size} strokeWidth={1.75} />
  }
}

interface EntityCoverProps {
  name: string
  type: EntityType
  coverThumbUrl: string | null
  faction?: string
}

export function EntityCover({
  name,
  type,
  coverThumbUrl,
  faction,
}: EntityCoverProps) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  const canShowImage = Boolean(coverThumbUrl) && failedUrl !== coverThumbUrl
  const typeLabel = ENTITY_TYPE_CONFIG[type].label

  return (
    <div className="glh-entity-cover">
      {canShowImage && coverThumbUrl ? (
        <img
          className="glh-game-cover-img"
          src={coverThumbUrl}
          alt={`${name} 封面`}
          loading="lazy"
          onError={() => setFailedUrl(coverThumbUrl)}
        />
      ) : (
        <span className="glh-entity-cover-monogram" aria-hidden="true">
          {buildEntityMonogram(name)}
        </span>
      )}

      <span className="glh-entity-type-stamp">
        <span className="glh-inline-icon">
          <EntityTypeIcon type={type} size={12} />
        </span>
        <span>{typeLabel}</span>
      </span>

      {faction ? (
        <span className="glh-entity-faction-stamp" title={faction}>
          {faction}
        </span>
      ) : null}
    </div>
  )
}

interface EntityAvatarThumbProps {
  name: string
  type: EntityType
  coverThumbUrl: string | null
  size?: number
}

export function EntityAvatarThumb({
  name,
  type,
  coverThumbUrl,
  size = 36,
}: EntityAvatarThumbProps) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  const canShowImage = Boolean(coverThumbUrl) && failedUrl !== coverThumbUrl

  return (
    <div
      className="glh-entity-thumb"
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      {canShowImage && coverThumbUrl ? (
        <img
          src={coverThumbUrl}
          alt={name}
          loading="lazy"
          onError={() => setFailedUrl(coverThumbUrl)}
        />
      ) : (
        <EntityTypeIcon type={type} size={Math.max(14, Math.round(size * 0.44))} />
      )}
    </div>
  )
}
