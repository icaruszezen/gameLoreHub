/**
 * Lightweight browser-side JSON structure inspector used to suggest candidate
 * array paths and field names during JSON document import.
 */

const MAX_INSPECT_BYTES = 4 * 1024 * 1024

const COMMON_WRAPPER_KEYS = [
  'items',
  'data',
  'entries',
  'records',
  'list',
  'dialogues',
  'dialogs',
  'documents',
  'chapters',
  'quests',
  'rows',
  'lore',
  'scripts',
]

export interface JsonInspectionResult {
  filename: string
  valid: boolean
  skippedLarge?: boolean
  error?: string
  rawText?: string
  rootKind: 'array' | 'wrapped_array' | 'object' | 'other'
  detectedItemsPath: string | null
  candidateItemsPaths: string[]
  itemCount: number
  candidateFields: string[]
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function collectArrayPaths(
  obj: Record<string, unknown>,
  prefix = '',
  depth = 0,
): Array<{ path: string; items: unknown[] }> {
  const found: Array<{ path: string; items: unknown[] }> = []
  if (depth > 2) return found

  for (const [key, val] of Object.entries(obj)) {
    const nextPath = prefix ? `${prefix}.${key}` : key
    if (Array.isArray(val)) {
      found.push({ path: nextPath, items: val })
    } else if (isPlainRecord(val)) {
      found.push(...collectArrayPaths(val, nextPath, depth + 1))
    }
  }
  return found
}

function collectFieldPathsFromRecords(records: unknown[]): string[] {
  const fields = new Set<string>()
  const sample = records.slice(0, 8)
  for (const record of sample) {
    if (!isPlainRecord(record)) continue
    for (const [key, val] of Object.entries(record)) {
      fields.add(key)
      if (isPlainRecord(val)) {
        for (const subKey of Object.keys(val)) {
          fields.add(`${key}.${subKey}`)
        }
      }
    }
  }
  return Array.from(fields)
}

export async function inspectJsonFile(file: File): Promise<JsonInspectionResult> {
  if (file.size > MAX_INSPECT_BYTES) {
    return {
      filename: file.name,
      valid: true,
      skippedLarge: true,
      rootKind: 'other',
      detectedItemsPath: null,
      candidateItemsPaths: [],
      itemCount: 0,
      candidateFields: [],
    }
  }

  let rawText: string
  let parsed: unknown
  try {
    rawText = await file.text()
    parsed = JSON.parse(rawText)
  } catch (err) {
    const detail = err instanceof Error ? err.message : 'JSON 语法无效'
    return {
      filename: file.name,
      valid: false,
      error: detail,
      rootKind: 'other',
      detectedItemsPath: null,
      candidateItemsPaths: [],
      itemCount: 0,
      candidateFields: [],
    }
  }

  if (Array.isArray(parsed)) {
    return {
      filename: file.name,
      valid: true,
      rawText,
      rootKind: 'array',
      detectedItemsPath: null,
      candidateItemsPaths: [],
      itemCount: parsed.length,
      candidateFields: collectFieldPathsFromRecords(parsed),
    }
  }

  if (isPlainRecord(parsed)) {
    const arrays = collectArrayPaths(parsed)
    const candidateItemsPaths = arrays.map((item) => item.path)

    // Prioritize top-level common wrapper keys matching backend auto-detection.
    let chosen: { path: string; items: unknown[] } | null = null
    for (const key of COMMON_WRAPPER_KEYS) {
      const hit = arrays.find(
        (entry) => entry.path.toLowerCase() === key.toLowerCase(),
      )
      if (hit) {
        chosen = hit
        break
      }
    }
    if (!chosen) {
      const objectArrays = arrays.filter(
        (entry) =>
          entry.items.length > 0 &&
          entry.items.slice(0, 5).every((el) => isPlainRecord(el)),
      )
      if (objectArrays.length === 1) {
        chosen = objectArrays[0]
      }
    }

    if (chosen) {
      return {
        filename: file.name,
        valid: true,
        rawText,
        rootKind: 'wrapped_array',
        detectedItemsPath: chosen.path,
        candidateItemsPaths,
        itemCount: chosen.items.length,
        candidateFields: collectFieldPathsFromRecords(chosen.items),
      }
    }

    return {
      filename: file.name,
      valid: true,
      rawText,
      rootKind: 'object',
      detectedItemsPath: null,
      candidateItemsPaths,
      itemCount: 1,
      candidateFields: collectFieldPathsFromRecords([parsed]),
    }
  }

  return {
    filename: file.name,
    valid: false,
    error: 'JSON 根节点必须为对象或数组',
    rootKind: 'other',
    detectedItemsPath: null,
    candidateItemsPaths: [],
    itemCount: 0,
    candidateFields: [],
  }
}

export function extractFieldsForItemsPath(
  rawText: string,
  itemsPath: string | null,
): { itemCount: number; candidateFields: string[] } | null {
  try {
    const parsed: unknown = JSON.parse(rawText)
    let target: unknown = parsed
    if (itemsPath && itemsPath.trim()) {
      for (const seg of itemsPath.trim().split('.')) {
        if (isPlainRecord(target) && seg in target) {
          target = target[seg]
        } else {
          return null
        }
      }
    }
    if (Array.isArray(target)) {
      return {
        itemCount: target.length,
        candidateFields: collectFieldPathsFromRecords(target),
      }
    }
    if (isPlainRecord(target)) {
      return {
        itemCount: 1,
        candidateFields: collectFieldPathsFromRecords([target]),
      }
    }
    return null
  } catch {
    return null
  }
}
