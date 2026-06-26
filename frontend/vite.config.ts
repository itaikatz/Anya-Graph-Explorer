import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  // host: true listens on 0.0.0.0 so the dev server is reachable from other
  // devices on the LAN (e.g. a phone) at http://<this-machine-ip>:5173
  server: { host: true },
  // allowedHosts: true lets the built app be served behind any host (e.g. the
  // Railway *.up.railway.app domain) via `npm start` / `vite preview`.
  preview: { allowedHosts: true },
})
