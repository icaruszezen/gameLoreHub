import { useState } from 'react'
import { getAssetThumbUrl, type GameItem } from '../api/games'

interface GameCoverProps {
  game: GameItem
}

function buildMonogram(name: string): string {
  const cleaned = name.trim()
  if (!cleaned) return 'GL'
  // Use first 2 characters for Latin/ASCII titles, or first 2 CJK chars nicely bounded.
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

export function GameCover({ game }: GameCoverProps) {
  const [failedAssetId, setFailedAssetId] = useState<string | null>(null)
  const canShowImage =
    Boolean(game.coverAssetId) && failedAssetId !== game.coverAssetId

  const stampText = game.slug ? game.slug : game.id.slice(0, 8)

  return (
    <div className="glh-game-cover">
      {canShowImage && game.coverAssetId ? (
        <img
          className="glh-game-cover-img"
          src={getAssetThumbUrl(game.id, game.coverAssetId)}
          alt={`${game.name} 封面`}
          loading="lazy"
          onError={() => setFailedAssetId(game.coverAssetId)}
        />
      ) : (
        <>
          <span className="glh-game-cover-monogram" aria-hidden="true">
            {buildMonogram(game.name)}
          </span>
          <span className="glh-game-cover-stamp">{stampText}</span>
        </>
      )}
    </div>
  )
}
