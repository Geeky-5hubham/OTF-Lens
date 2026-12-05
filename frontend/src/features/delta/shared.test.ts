import { describe, expect, it } from 'vitest'
import type { DeltaSchemaField } from '@/api'
import { buildDeltaPredicates, hours, leafColumns, shortFile } from './shared'

const field = (name: string, type: string, children: DeltaSchemaField[] = []): DeltaSchemaField => ({ id: 1, name, type, required: false, doc: null, children })

describe('Delta display helpers', () => {
  it('shortens real writer file names but keeps the partition directory', () => {
    const name = shortFile('region=EU/part-00000-2731f4bb-870d-4fb6-bb35-96818ddda65c-c000.snappy.parquet')
    expect(name.startsWith('region=EU/')).toBe(true)
    expect(name).toContain('…')
    expect(name.endsWith('.parquet')).toBe(true)
    expect(name.length).toBeLessThan('region=EU/part-00000-2731f4bb-870d-4fb6-bb35-96818ddda65c-c000.snappy.parquet'.length)
  })

  it('leaves short names alone and handles unpartitioned files', () => {
    expect(shortFile('part-1.parquet')).toBe('part-1.parquet')
    expect(shortFile('a/b/c.parquet')).toBe('a/b/c.parquet')
  })

  it('formats retention in days when it is a whole number of days', () => {
    expect(hours(168)).toBe('7 days')
    expect(hours(36)).toBe('36 hours')
    expect(hours(24)).toBe('1 days')
    expect(hours(null)).toBe('not set')
  })

  it('offers only scalar leaf columns to predicates, with dotted paths for nested fields', () => {
    const cols = leafColumns([field('id', 'long'), field('tags', 'array<string>'), field('attrs', 'map<string, string>'), field('addr', 'struct<city: string>', [field('city', 'string')])])
    expect(cols).toEqual(['id', 'addr.city'])
  })

  it('builds predicates without values for null checks and drops rows without a column', () => {
    expect(buildDeltaPredicates([
      { column: 'a', op: 'eq', value: '1' }, { column: 'b', op: 'is_null', value: 'ignored' }, { column: '', op: 'eq', value: '2' }, { column: 'c', op: 'in', value: 'x, y' },
    ])).toEqual([{ column: 'a', op: 'eq', value: '1' }, { column: 'b', op: 'is_null' }, { column: 'c', op: 'in', value: 'x, y' }])
  })
})
