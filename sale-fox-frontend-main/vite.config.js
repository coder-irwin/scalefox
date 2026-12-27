import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { existsSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

// Dev server only (production = Flask serving dist/). Bound to this machine; the /api proxy adds the API
// token from SALEFOX_API_TOKEN, else the data root's api_token (same rule as backend app_paths.py:
// SALEFOX_TOKEN_FILE, else $SALEFOX_DATA_DIR/api_token, else <repo>/.local-data/api_token).
const repoDir = join(dirname(fileURLToPath(import.meta.url)), '..')
const dataDir = process.env.SALEFOX_DATA_DIR || process.env.SCALEFOX_DATA_DIR || join(repoDir, '.local-data')
const tokenFile = process.env.SALEFOX_TOKEN_FILE || join(dataDir, 'api_token')
const apiToken = process.env.SALEFOX_API_TOKEN || (existsSync(tokenFile) ? readFileSync(tokenFile, 'utf8').trim() : '')
const apiPort = process.env.SALEFOX_API_PORT || '5077'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: `http://127.0.0.1:${apiPort}`,
        changeOrigin: true,
        headers: apiToken ? { 'X-SaleFox-Token': apiToken } : {},
      },
    },
  },
})
