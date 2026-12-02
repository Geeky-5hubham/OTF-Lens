import { describe, expect, it } from 'vitest'
import { rawNodeFor } from '@/api'

describe('rawNodeFor (file-tree node -> raw viewer node)', () => {
  it('maps every level of the lineage tree', () => {
    expect(rawNodeFor('meta')).toBe('metadata-json')
    expect(rawNodeFor('ml:8812')).toBe('mlist:8812')
    expect(rawNodeFor('mf:8812:3')).toBe('manifest:8812:3')
  })

  it('extracts the file path even when it contains colons', () => {
    expect(rawNodeFor('file:8812:3:s3://bucket/t/data/region=EU/f-1.parquet')).toBe('file:s3://bucket/t/data/region=EU/f-1.parquet')
    expect(rawNodeFor('file:8812:3:file:///C:/wh/t/data/a.parquet')).toBe('file:file:///C:/wh/t/data/a.parquet')
  })

  it('returns null for unknown or malformed ids', () => {
    expect(rawNodeFor('whatever')).toBeNull()
    expect(rawNodeFor('file:broken')).toBeNull()
  })
})
