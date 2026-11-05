import react from '@vitejs/plugin-react'
import { fileURLToPath } from 'node:url'
import { defineConfig, loadEnv } from 'vite'

const backendEnvDir = fileURLToPath(new URL('../backend/', import.meta.url))

export default defineConfig(({ command, mode }) => {
  // This runs in Vite's Node process; the token is never sent to React.
  const { CHAT_LOCAL_TOKEN: chatToken } = loadEnv(mode, backendEnvDir, '')

  if (command === 'serve' && !chatToken) {
    throw new Error('CHAT_LOCAL_TOKEN is missing from backend/.env')
  }

  return {
    plugins: [react()],
    server: {
      host: '127.0.0.1',
      proxy: {
        '/api/v1/chats': {
          target: 'http://127.0.0.1:8000',
          changeOrigin: true,
          headers: { 'X-Local-Chat-Token': chatToken },
        },
      },
    },
  }
})
