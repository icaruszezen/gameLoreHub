/**
 * Multi-game friendly rendering helpers for character `extra` metadata.
 * Maps well-known English schema keys to clean Chinese editorial labels while
 * preserving arbitrary custom game keys verbatim.
 */

export interface CharacterExtraEntry {
  rawKey: string
  label: string
  isMapped: boolean
  displayValue: string
  isTechnical: boolean
  priority: number
}

export interface CharacterHeroHighlight {
  rawKey: string
  label: string
  value: string
}

interface KnownKeyMeta {
  label: string
  priority: number
  isTechnical?: boolean
  isHeroCandidate?: boolean
  formatValue?: (value: unknown) => string
}

function formatScalarValue(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'number') return String(value)
  if (typeof value === 'string') return value.trim()
  if (Array.isArray(value)) {
    return value
      .map((item) => formatScalarValue(item))
      .filter(Boolean)
      .join(' / ')
  }
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

function formatRarity(value: unknown): string {
  if (typeof value === 'number' && Number.isFinite(value) && value >= 1 && value <= 9) {
    return `${value} 星`
  }
  const str = formatScalarValue(value)
  if (/^[1-9]$/.test(str)) {
    return `${str} 星`
  }
  return str
}

const KNOWN_KEY_META: Record<string, KnownKeyMeta> = {
  rarity: {
    label: '稀有度',
    priority: 10,
    isHeroCandidate: true,
    formatValue: formatRarity,
  },
  star: {
    label: '稀有度',
    priority: 11,
    isHeroCandidate: true,
    formatValue: formatRarity,
  },
  profession: {
    label: '职业',
    priority: 20,
    isHeroCandidate: true,
  },
  class: {
    label: '职业',
    priority: 21,
    isHeroCandidate: true,
  },
  job: {
    label: '职业',
    priority: 22,
    isHeroCandidate: true,
  },
  attribute: {
    label: '属性',
    priority: 30,
    isHeroCandidate: true,
  },
  element: {
    label: '元素属性',
    priority: 31,
    isHeroCandidate: true,
  },
  weapon_type: {
    label: '武器类型',
    priority: 40,
    isHeroCandidate: true,
  },
  weapon: {
    label: '武器',
    priority: 41,
    isHeroCandidate: true,
  },
  role: {
    label: '定位',
    priority: 45,
    isHeroCandidate: true,
  },
  race: {
    label: '种族',
    priority: 50,
    isHeroCandidate: true,
  },
  species: {
    label: '种族',
    priority: 51,
    isHeroCandidate: true,
  },
  gender: {
    label: '性别',
    priority: 55,
    isHeroCandidate: true,
  },
  sex: {
    label: '性别',
    priority: 56,
    isHeroCandidate: true,
  },
  eng_name: {
    label: '英文名',
    priority: 60,
  },
  english_name: {
    label: '英文名',
    priority: 61,
  },
  department_raw: {
    label: '所属部门',
    priority: 70,
  },
  department: {
    label: '所属部门',
    priority: 71,
  },
  affiliation: {
    label: '归属机构',
    priority: 72,
  },
  origin: {
    label: '出身地',
    priority: 75,
  },
  birthplace: {
    label: '出身地',
    priority: 76,
  },
  birthday: {
    label: '生日',
    priority: 80,
  },
  height: {
    label: '身高',
    priority: 82,
  },
  age: {
    label: '年龄',
    priority: 84,
  },
  cv_cn: {
    label: '中文配音',
    priority: 90,
  },
  cv_jp: {
    label: '日文配音',
    priority: 91,
  },
  cv_en: {
    label: '英文配音',
    priority: 92,
  },
  cv_kr: {
    label: '韩文配音',
    priority: 93,
  },
  char_id: {
    label: '角色编号',
    priority: 900,
    isTechnical: true,
  },
  boss_id: {
    label: '首领编号',
    priority: 901,
    isTechnical: true,
  },
  archive_count: {
    label: '档案条目数',
    priority: 910,
    isTechnical: true,
  },
  voice_count: {
    label: '语音条数',
    priority: 911,
    isTechnical: true,
  },
  data_version: {
    label: '数据版本',
    priority: 920,
    isTechnical: true,
  },
}

const TECHNICAL_KEY_PATTERNS = [
  /_id$/i,
  /^id$/i,
  /_version$/i,
  /^version$/i,
  /_count$/i,
  /_hash$/i,
  /^source_/i,
]

function isTechnicalKey(normalizedKey: string): boolean {
  const known = KNOWN_KEY_META[normalizedKey]
  if (known?.isTechnical) return true
  return TECHNICAL_KEY_PATTERNS.some((pattern) => pattern.test(normalizedKey))
}

function isPlaceholderValue(value: string): boolean {
  const trimmed = value.trim()
  return trimmed.length === 0 || trimmed === '-' || trimmed === '无'
}

export function formatCharacterExtraEntries(
  extra: Record<string, unknown> | undefined | null,
): CharacterExtraEntry[] {
  if (!extra) return []

  const entries: CharacterExtraEntry[] = []
  let customIdx = 0

  for (const [rawKey, rawVal] of Object.entries(extra)) {
    const cleanedKey = rawKey.trim()
    if (!cleanedKey) continue
    const normalized = cleanedKey.toLowerCase()
    const known = KNOWN_KEY_META[normalized]
    const displayValue = known?.formatValue
      ? known.formatValue(rawVal)
      : formatScalarValue(rawVal)
    if (!displayValue) continue

    const technical = isTechnicalKey(normalized)
    entries.push({
      rawKey: cleanedKey,
      label: known ? known.label : cleanedKey,
      isMapped: Boolean(known),
      displayValue,
      isTechnical: technical,
      priority: known ? known.priority : technical ? 950 + customIdx : 300 + customIdx,
    })
    customIdx += 1
  }

  entries.sort((a, b) => a.priority - b.priority)
  return entries
}

/**
 * Extracts up to `maxCount` concise highlight pills for the character Hero header.
 * Prioritizes well-known character attributes; for custom games with non-English keys,
 * automatically falls back to concise non-technical custom fields.
 */
export function extractHeroExtraHighlights(
  extra: Record<string, unknown> | undefined | null,
  maxCount = 5,
): CharacterHeroHighlight[] {
  const all = formatCharacterExtraEntries(extra)
  if (all.length === 0) return []

  const selected: CharacterHeroHighlight[] = []
  const usedKeys = new Set<string>()

  // Pass 1: known hero candidates (rarity, profession, attribute, weapon_type, race, gender, role)
  for (const entry of all) {
    if (selected.length >= maxCount) break
    const known = KNOWN_KEY_META[entry.rawKey.toLowerCase()]
    if (!known?.isHeroCandidate) continue
    if (isPlaceholderValue(entry.displayValue) || entry.displayValue.length > 24) continue
    selected.push({
      rawKey: entry.rawKey,
      label: entry.label,
      value: entry.displayValue,
    })
    usedKeys.add(entry.rawKey)
  }

  // Pass 2: if fewer than 3 known attributes found (e.g., another game with custom Chinese keys),
  // pick concise non-technical fields so any game benefits from Hero pills.
  if (selected.length < 3) {
    for (const entry of all) {
      if (selected.length >= Math.min(maxCount, 4)) break
      if (usedKeys.has(entry.rawKey) || entry.isTechnical) continue
      if (entry.rawKey.toLowerCase() === 'eng_name' || entry.rawKey.toLowerCase() === 'english_name') {
        continue
      }
      if (isPlaceholderValue(entry.displayValue) || entry.displayValue.length > 18) continue
      selected.push({
        rawKey: entry.rawKey,
        label: entry.label,
        value: entry.displayValue,
      })
      usedKeys.add(entry.rawKey)
    }
  }

  return selected
}
