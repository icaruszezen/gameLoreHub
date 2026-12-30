export interface ExtraEntryRow {
  uid: string
  key: string
  valueText: string
  isJsonValue: boolean
}

let rowCounter = 0

export function nextExtraRowUid(): string {
  rowCounter += 1
  return `extra-row-${rowCounter}`
}

export function recordToExtraRows(extra: Record<string, unknown>): ExtraEntryRow[] {
  return Object.entries(extra).map(([key, value]) => {
    if (typeof value === 'string') {
      return {
        uid: nextExtraRowUid(),
        key,
        valueText: value,
        isJsonValue: false,
      }
    }
    return {
      uid: nextExtraRowUid(),
      key,
      valueText: JSON.stringify(value),
      isJsonValue: true,
    }
  })
}

export function extraRowsToRecord(rows: ExtraEntryRow[]): {
  record: Record<string, unknown>
  error: string | null
} {
  const record: Record<string, unknown> = {}
  const seenKeys = new Set<string>()

  for (const row of rows) {
    const trimmedKey = row.key.trim()
    const trimmedValue = row.valueText.trim()
    if (!trimmedKey && !trimmedValue) {
      continue
    }
    if (!trimmedKey) {
      return { record: {}, error: '扩展属性中存在未填写属性名的行，请补充或删除' }
    }
    if (trimmedKey.length > 80) {
      return { record: {}, error: `扩展属性名「${trimmedKey}」超过 80 字符上限` }
    }
    if (seenKeys.has(trimmedKey)) {
      return { record: {}, error: `扩展属性名「${trimmedKey}」重复，请合并或改名` }
    }
    seenKeys.add(trimmedKey)

    if (row.isJsonValue) {
      try {
        record[trimmedKey] = JSON.parse(trimmedValue)
      } catch {
        record[trimmedKey] = trimmedValue
      }
    } else {
      record[trimmedKey] = trimmedValue
    }
  }

  return { record, error: null }
}
