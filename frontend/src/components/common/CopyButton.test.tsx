import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { TooltipProvider } from '@/components/ui/tabs'
import { CopyButton, CopyLinkButton } from './blocks'

vi.mock('@/lib/utils', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/utils')>()
  return { ...actual, copyText: vi.fn().mockResolvedValue(false) }
})

describe('copy fallback', () => {
  it('shows selectable text when automatic copying is blocked', async () => {
    render(<TooltipProvider><CopyButton text="SELECT 1;" label="Copy SQL" /></TooltipProvider>)
    fireEvent.click(screen.getByRole('button', { name: 'Copy SQL' }))
    expect(await screen.findByRole('dialog', { name: 'Copy manually' })).toBeInTheDocument()
    expect(screen.getByLabelText('Text to copy')).toHaveValue('SELECT 1;')
    expect(screen.getByText(/Clipboard access may require HTTPS/)).toBeInTheDocument()
  })

  it('provides a manual fallback for links', async () => {
    render(<CopyLinkButton path="/investigations/1" />)
    fireEvent.click(screen.getByRole('button', { name: 'Copy link' }))
    expect(await screen.findByLabelText('Text to copy')).toHaveValue(`${window.location.origin}/investigations/1`)
  })
})
