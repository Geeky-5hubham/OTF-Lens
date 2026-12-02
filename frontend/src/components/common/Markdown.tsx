import * as React from 'react'

/**
 * Small, safe markdown renderer. It builds React elements only (no innerHTML), supports
 * headings, paragraphs, lists, fenced code, blockquotes, tables, inline code/bold/italic and http(s) links.
 */
type Block =
  | { t: 'h'; level: number; text: string }
  | { t: 'p'; text: string }
  | { t: 'ul' | 'ol'; items: string[] }
  | { t: 'code'; text: string }
  | { t: 'quote'; text: string }
  | { t: 'table'; head: string[]; rows: string[][] }
  | { t: 'hr' }

const splitRow = (l: string) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim())

export function parseMarkdown(src: string): Block[] {
  const lines = src.replace(/\r\n/g, '\n').split('\n')
  const out: Block[] = []
  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    if (/^```/.test(line)) {
      const buf: string[] = []
      i++
      while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++])
      i++
      out.push({ t: 'code', text: buf.join('\n') })
    } else if (/^#{1,6}\s/.test(line)) {
      const m = /^(#{1,6})\s+(.*)$/.exec(line)!
      out.push({ t: 'h', level: m[1].length, text: m[2] })
      i++
    } else if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      out.push({ t: 'hr' })
      i++
    } else if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
      const head = splitRow(line)
      i += 2
      const rows: string[][] = []
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(splitRow(lines[i++]))
      out.push({ t: 'table', head, rows })
    } else if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = []
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*[-*+]\s+/, ''))
      out.push({ t: 'ul', items })
    } else if (/^\s*\d+[.)]\s+/.test(line)) {
      const items: string[] = []
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*\d+[.)]\s+/, ''))
      out.push({ t: 'ol', items })
    } else if (/^>\s?/.test(line)) {
      const buf: string[] = []
      while (i < lines.length && /^>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, ''))
      out.push({ t: 'quote', text: buf.join(' ') })
    } else if (line.trim() === '') {
      i++
    } else {
      const buf: string[] = []
      while (i < lines.length && lines[i].trim() !== '' && !/^(```|#{1,6}\s|\s*[-*+]\s+|\s*\d+[.)]\s+|>)/.test(lines[i]) && !/^\s*\|.*\|\s*$/.test(lines[i])) buf.push(lines[i++])
      if (buf.length === 0) buf.push(lines[i++])
      out.push({ t: 'p', text: buf.join(' ') })
    }
  }
  return out
}

const INLINE = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\*[^*\s][^*]*\*)|(\[[^\]]+\]\([^)\s]+\))/g

function safeHref(href: string): string | null {
  return /^https?:\/\//i.test(href) ? href : null
}

function inline(text: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = []
  let last = 0
  let k = 0
  for (const m of text.matchAll(INLINE)) {
    const idx = m.index ?? 0
    if (idx > last) nodes.push(text.slice(last, idx))
    const tok = m[0]
    if (m[1]) nodes.push(<code key={k++}>{tok.slice(1, -1)}</code>)
    else if (m[2]) nodes.push(<strong key={k++}>{tok.slice(2, -2)}</strong>)
    else if (m[3]) nodes.push(<em key={k++}>{tok.slice(1, -1)}</em>)
    else {
      const lm = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(tok)!
      const href = safeHref(lm[2])
      nodes.push(href ? <a key={k++} href={href} target="_blank" rel="noopener noreferrer">{lm[1]}</a> : <span key={k++}>{lm[1]}</span>)
    }
    last = idx + tok.length
  }
  if (last < text.length) nodes.push(text.slice(last))
  return nodes
}

export function Markdown({ source }: { source: string }) {
  const blocks = React.useMemo(() => parseMarkdown(source), [source])
  return (
    <div className="prose-lite">
      {blocks.map((b, i) => {
        switch (b.t) {
          case 'h': {
            const H = (`h${Math.min(b.level, 3)}`) as 'h1' | 'h2' | 'h3'
            return <H key={i}>{inline(b.text)}</H>
          }
          case 'p': return <p key={i}>{inline(b.text)}</p>
          case 'ul': return <ul key={i}>{b.items.map((x, j) => <li key={j}>{inline(x)}</li>)}</ul>
          case 'ol': return <ol key={i}>{b.items.map((x, j) => <li key={j}>{inline(x)}</li>)}</ol>
          case 'code': return <pre key={i}><code>{b.text}</code></pre>
          case 'quote': return <blockquote key={i}>{inline(b.text)}</blockquote>
          case 'hr': return <hr key={i} className="my-3" />
          case 'table':
            return (
              <table key={i}>
                <thead><tr>{b.head.map((h, j) => <th key={j}>{inline(h)}</th>)}</tr></thead>
                <tbody>{b.rows.map((r, j) => <tr key={j}>{r.map((c, n) => <td key={n}>{inline(c)}</td>)}</tr>)}</tbody>
              </table>
            )
        }
      })}
    </div>
  )
}
