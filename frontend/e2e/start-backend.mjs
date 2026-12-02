// Starts the OTF Lens backend in demo mode with freshly generated sample tables (used by Playwright's webServer).
import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, rmSync } from 'node:fs'
import { randomBytes } from 'node:crypto'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const root = resolve(here, '..', '..')
const backend = join(root, 'backend')
const data = process.env.E2E_DATA_DIR ?? join(here, '..', '.e2e-data')
const venvPy = process.platform === 'win32' ? join(root, '.venv', 'Scripts', 'python.exe') : join(root, '.venv', 'bin', 'python')
const python = process.env.OTFLENS_PYTHON ?? (existsSync(venvPy) ? venvPy : 'python')

rmSync(data, { recursive: true, force: true })
mkdirSync(join(data, 'warehouse'), { recursive: true })
mkdirSync(join(data, 'cache'), { recursive: true })

const env = {
  ...process.env,
  OTFLENS_ENV: 'development',
  OTFLENS_DEMO_MODE: 'true',
  OTFLENS_DEMO_WAREHOUSE: join(data, 'warehouse'),
  OTFLENS_DATABASE_URL: `sqlite:///${join(data, 't.db').replaceAll('\\', '/')}`,
  OTFLENS_BOOTSTRAP_ADMIN_PASSWORD: process.env.E2E_PASSWORD ?? 'admin-dev-pass-1',
  OTFLENS_SECRET_KEY: process.env.OTFLENS_SECRET_KEY ?? randomBytes(32).toString('hex'),
  OTFLENS_CACHE_DIR: join(data, 'cache'),
}

const seed = spawnSync(python, ['-m', 'otflens.demo.seed'], { cwd: backend, env, stdio: 'inherit' })
if (seed.status !== 0) process.exit(seed.status ?? 1)

const server = spawn(python, ['-m', 'uvicorn', 'otflens.api.app:app', '--port', '8000'], { cwd: backend, env, stdio: 'inherit' })
for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => server.kill())
server.on('exit', (code) => process.exit(code ?? 0))
