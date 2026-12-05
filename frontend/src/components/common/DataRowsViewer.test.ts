import { cellText, toCsv } from './DataRowsViewer'

describe('data rows CSV export', () => {
  it('escapes quotes, commas and newlines, renders nested values as JSON and NULL as empty', () => {
    const csv = toCsv(['id', 'note', 'tags'], [{ id: 1, note: 'a,"b"\nc', tags: { x: [1, 2] } }, { id: 2, note: null, tags: null }], [7, 9])
    expect(csv.split('\r\n')).toEqual(['row_position,id,note,tags', '7,1,"a,""b""\nc","{""x"":[1,2]}"', '9,2,,'])
  })

  it('omits the position column when positions are not given', () => {
    expect(toCsv(['a'], [{ a: true }])).toBe('a\r\ntrue')
    expect(cellText(undefined)).toBe('')
  })
})
