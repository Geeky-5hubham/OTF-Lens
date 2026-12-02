import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { Building2, KeyRound, LogIn, ShieldCheck } from 'lucide-react'
import { authApi } from '@/api'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Field, Input } from '@/components/ui/input'
import { ErrorPanel } from '@/components/common/feedback'
import { queryClient } from '@/lib/queryClient'
import { useAuthStore } from '@/stores'

export default function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const status = useAuthStore((s) => s.status)
  const setUser = useAuthStore((s) => s.setUser)
  const cfg = useQuery({ queryKey: ['auth-config'], queryFn: authApi.config, retry: 1 })
  const [username, setUsername] = React.useState('')
  const [password, setPassword] = React.useState('')
  const [busy, setBusy] = React.useState(false)
  const [error, setError] = React.useState<unknown>(null)
  const from = (location.state as { from?: string } | null)?.from ?? '/'

  if (status === 'authenticated') return <Navigate to={from} replace />

  const submit = async (provider: 'local' | 'ldap') => {
    setBusy(true)
    setError(null)
    try {
      const res = await authApi.login(username.trim(), password, provider)
      queryClient.clear()
      setUser(res.user)
      setPassword('')
      navigate(from, { replace: true })
    } catch (err) {
      setError(err)
    } finally {
      setBusy(false)
    }
  }

  const c = cfg.data
  const localEnabled = c?.local ?? true

  return (
    <div className="flex min-h-full items-center justify-center bg-gradient-to-br from-sidebar to-primary/40 p-4">
      <div className="w-full max-w-md rounded-xl border bg-card p-7 shadow-2xl">
        <div className="mb-5 flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-primary text-primary-foreground" aria-hidden><ShieldCheck className="h-6 w-6" /></div>
          <div>
            <h1 className="text-xl font-semibold leading-tight">OTF Lens</h1>
            <p className="text-xs text-muted-foreground">Open table format metadata explorer</p>
          </div>
          {c?.demo_mode && <Badge variant="warning" className="ml-auto">Demo mode</Badge>}
        </div>
        {cfg.isError && <ErrorPanel error={cfg.error} className="mb-4" title="Cannot load sign-in options" onRetry={() => void cfg.refetch()} />}
        {(localEnabled || c?.ldap) && (
          <form onSubmit={(e) => { e.preventDefault(); void submit(localEnabled ? 'local' : 'ldap') }} className="space-y-3" aria-label="Sign in">
            <Field label="Username" htmlFor="username"><Input id="username" name="username" autoComplete="username" autoFocus required value={username} onChange={(e) => setUsername(e.target.value)} /></Field>
            <Field label="Password" htmlFor="password"><Input id="password" name="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
            {error != null && <ErrorPanel error={error} />}
            {localEnabled && <Button type="submit" className="w-full" loading={busy}><LogIn className="h-4 w-4" /> Sign in</Button>}
            {c?.ldap && (
              <Button type={localEnabled ? 'button' : 'submit'} variant={localEnabled ? 'outline' : 'default'} className="w-full" loading={busy} disabled={!username || !password}
                onClick={localEnabled ? () => void submit('ldap') : undefined}>
                <Building2 className="h-4 w-4" /> Sign in with LDAP
              </Button>
            )}
          </form>
        )}
        {c?.oidc && (
          <div className="mt-4 border-t pt-4">
            <Button variant="outline" className="w-full" onClick={() => window.location.assign(authApi.oidcLoginUrl)}><KeyRound className="h-4 w-4" /> Sign in with single sign-on (OIDC)</Button>
          </div>
        )}
        {c && !c.local && !c.ldap && !c.oidc && <p role="alert" className="text-sm text-destructive">No sign-in method is enabled on the server.</p>}
        <p className="mt-5 text-center text-[11px] text-muted-foreground">Sessions use an HttpOnly cookie; credentials are never stored in the browser.</p>
      </div>
    </div>
  )
}
