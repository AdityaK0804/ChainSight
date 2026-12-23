import { defineConfig } from '@playwright/test'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { randomUUID } from 'node:crypto'
const db = join(tmpdir(), 'leadlock-web-' + randomUUID() + '.db').replaceAll('\\', '/')
const python = process.platform === 'win32' ? join('.venv', 'Scripts', 'python.exe') : '.venv/bin/python'
export default defineConfig({
  testDir: './tests',
  timeout: 35000,
  workers: 1,
  use: {
    baseURL: 'http://localhost:5198',
    ...(process.env.PW_CHANNEL ? { channel: process.env.PW_CHANNEL } : {}),
  },
  webServer: [
    {
      command: python + ' -m uvicorn api.main:app --port 8028',
      cwd: '..',
      env: {
        LEADLOCK_DATABASE_URL: 'sqlite:///' + db,
        LEADLOCK_CORS_ORIGINS: 'http://localhost:5198',
        LEADLOCK_JWT_SECRET: randomUUID(),
      },
      url: 'http://127.0.0.1:8028/openapi.json',
    },
    {
      command: 'npm run dev -- --port 5198 --strictPort',
      env: { VITE_API_URL: 'http://127.0.0.1:8028' },
      url: 'http://localhost:5198',
    },
  ],
})
