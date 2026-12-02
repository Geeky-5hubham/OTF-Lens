import { describe, expect, it } from 'vitest'
import { DEFAULT_FILE_FILTERS, activeFilterCount, filtersFromParams, filtersToParams, filtersToPayload, filtersToQuery, payloadToFilters } from './filters'

describe('file filters <-> URL <-> API query', () => {
  it('round-trips through URL params and only writes non-defaults', () => {
    expect(filtersToParams(DEFAULT_FILE_FILTERS).toString()).toBe('')
    const f = { ...DEFAULT_FILE_FILTERS, content_type: ['data', 'position_delete'], partition: 'region=EU', sort: 'size', desc: true, offset: 200 }
    const sp = filtersToParams(f)
    expect(sp.getAll('content_type')).toEqual(['data', 'position_delete'])
    expect(filtersFromParams(new URLSearchParams(sp.toString()))).toEqual(f)
  })

  it('maps to the GET /files query and drops empty values', () => {
    const q = filtersToQuery({ ...DEFAULT_FILE_FILTERS, path: 'orders', min_size: '1024', max_size: 'abc', group_by: 'partition' }, '42')
    expect(q).toMatchObject({ snapshot_id: '42', path: 'orders', min_size: 1024, group_by: 'partition', limit: 100, sort: 'path' })
    expect(q.max_size).toBeUndefined()
    expect(q.content_type).toBeUndefined()
  })

  it('needs both column and value for a bounds filter', () => {
    expect(filtersToQuery({ ...DEFAULT_FILE_FILTERS, bounds_column: 'id' }).bounds_column).toBeUndefined()
    expect(filtersToQuery({ ...DEFAULT_FILE_FILTERS, bounds_column: 'id', bounds_value: '1500' })).toMatchObject({ bounds_column: 'id', bounds_value: '1500' })
  })

  it('clamps paging, counts active filters and saves without paging', () => {
    expect(filtersFromParams(new URLSearchParams('limit=999999&offset=-5')).limit).toBe(1000)
    expect(filtersFromParams(new URLSearchParams('limit=999999&offset=-5')).offset).toBe(0)
    expect(activeFilterCount({ ...DEFAULT_FILE_FILTERS, path: 'a', status: ['added'] })).toBe(2)
    const payload = filtersToPayload({ ...DEFAULT_FILE_FILTERS, path: 'x', offset: 300 })
    expect(payload).not.toHaveProperty('offset')
    expect(payloadToFilters(payload).path).toBe('x')
  })
})
