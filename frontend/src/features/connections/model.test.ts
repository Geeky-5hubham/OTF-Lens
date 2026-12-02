import { describe, expect, it } from 'vitest'
import type { Connection } from '@/api/types'
import { buildConnectionInput, emptySection, existingRefs, initialState, validateConnection } from './model'

const existing = {
  id: 7, name: 'prod', description: null, is_demo: false, shared: false, owner: 'ann', catalog_type: 'rest', storage_type: 's3',
  catalog_config: { uri: 'https://cat.example.com', token_ref: 'secret://u1-prod-token-ab12cd', verify_ssl: false },
  storage_config: { region: 'eu-west-1', access_key_id_ref: 'secret://u1-prod-ak', secret_access_key_ref: 'secret://u1-prod-sk' },
  allowed_prefixes: ['s3://lake/wh/'], created_at: '', updated_at: '',
} as unknown as Connection

describe('connection form model', () => {
  it('never pre-fills secrets when editing: only references are exposed', () => {
    const s = initialState(existing)
    expect(s.catalog.secrets).toEqual({})
    expect(s.storage.secrets).toEqual({})
    expect(JSON.stringify(s.catalog.values)).not.toContain('secret://')
    expect(existingRefs(existing.storage_config)).toEqual({ access_key_id: 'secret://u1-prod-ak', secret_access_key: 'secret://u1-prod-sk' })
  })

  it('sends typed secrets as raw values under the plain key and keeps untouched config', () => {
    const s = initialState(existing)
    s.storage.secrets.secret_access_key = 'typed-secret'
    const input = buildConnectionInput(s, existing)
    expect(input.storage_config).toMatchObject({ region: 'eu-west-1', secret_access_key: 'typed-secret' })
    expect(input.storage_config).not.toHaveProperty('secret_access_key_ref')
    expect(input.catalog_config).toMatchObject({ uri: 'https://cat.example.com', verify_ssl: false }) // unedited key retained
    expect(input.allowed_prefixes).toEqual(['s3://lake/wh/'])
  })

  it('supports secret references and rejects malformed ones', () => {
    const s = initialState()
    s.name = 'x'
    s.catalog_type = 'glue'
    s.catalog = { ...emptySection(), refs: { access_key_id: 'env://AWS_KEY', secret_access_key: 'plain-text' } }
    const errs = validateConnection(s)
    expect(errs['catalog.secret_access_key_ref']).toMatch(/env:\/\//)
    expect(errs['catalog.access_key_id_ref']).toBeUndefined()
  })

  it('validates required fields and path-only prefixes', () => {
    const s = initialState()
    expect(validateConnection(s).name).toBeTruthy()
    s.name = 'p'
    s.catalog_type = 'path'
    expect(validateConnection(s).prefixes).toMatch(/prefix/i)
    s.prefixes = 's3://b/wh/'
    expect(validateConnection(s)).toEqual({})
  })
})
