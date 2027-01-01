import { availableParallelism, release } from 'node:os'
import { defineConfig, type Plugin, version as viteVersion } from 'vite'
import react from '@vitejs/plugin-react'

const exactAllowedHosts = ['izo.alikinas.ru'] as const
const configuredRelease = process.env.FRONTEND_BUILD_LABEL || process.env.GITHUB_SHA || ''
const isProductionBuild = process.argv.includes('build')
if (isProductionBuild && (!configuredRelease || /^(dev|unknown)$/i.test(configuredRelease))) {
  throw new Error('FRONTEND_BUILD_LABEL must identify the immutable release for production builds')
}
const appRelease = configuredRelease || 'dev'
const devPort = Number(process.env.VITE_DEV_PORT || 5173)
const apiProxyTarget = process.env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8000'
const releaseMetaPlugin = {
  name: 'izo-release-meta',
  transformIndexHtml() {
    return [
      {
        tag: 'meta',
        attrs: { name: 'izo-release', content: appRelease },
        injectTo: 'head' as const,
      },
    ]
  },
}

// Measure the existing production build. Do not write receipts into dist.
function performanceReceipt(): Plugin {
  let started = 0n
  return {
    name: 'izo-performance-receipt',
    apply: 'build',
    buildStart() {
      started = process.hrtime.bigint()
    },
    writeBundle(_options, bundle) {
      const elapsed = Number(process.hrtime.bigint() - started)
      let total = 0
      let javascript = 0
      let css = 0
      for (const output of Object.values(bundle)) {
        const bytes = Buffer.byteLength(output.type === 'chunk' ? output.code : output.source)
        total += bytes
        if (output.type === 'chunk') javascript += bytes
        else if (output.fileName.endsWith('.css')) css += bytes
      }
      console.log('IZO_PERFORMANCE ' + JSON.stringify({
        version: 1, suite: 'frontend',
        head: process.env.IZO_EXPECTED_HEAD_SHA || 'local',
        run: process.env.GITHUB_RUN_ID || 'local',
        attempt: process.env.GITHUB_RUN_ATTEMPT || '1',
        environment: {
          os: process.platform, release: release(), arch: process.arch, cpus: availableParallelism(),
          node: process.version, vite: viteVersion,
        },
        samples: {
          vite_ns: [elapsed], bundle_bytes: [total], javascript_bytes: [javascript], css_bytes: [css],
        },
      }))
    },
  }
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), releaseMetaPlugin, performanceReceipt()],
  define: {
    __APP_RELEASE__: JSON.stringify(appRelease),
  },
  server: {
    port: devPort,
    allowedHosts: [...exactAllowedHosts],
    hmr: false,
    proxy: {
      '/api': {
        target: apiProxyTarget,
        changeOrigin: true,
        configure(proxy) {
          // The backend accepts the canonical local development origin for
          // cookie-authenticated mutations. Keep arbitrary browser origins out
          // of the CSRF allowlist while making custom Vite ports work locally.
          proxy.on('proxyReq', (proxyRequest) => proxyRequest.setHeader('origin', 'http://127.0.0.1:5173'))
        },
      },
      '/media': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
      '/feed': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
      '/gallery': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
      '/static': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
    },
  },
  // Phase 16.4B: `vite preview` serves the built dist (no /@vite/client, no raw
  // /src). It uses preview.* (not server.*), so mirror the API/media proxy here.
  preview: {
    port: devPort,
    allowedHosts: [...exactAllowedHosts],
    proxy: {
      '/api': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
      '/media': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
      '/feed': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
      '/gallery': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
      '/static': {
        target: apiProxyTarget,
        changeOrigin: true,
      },
    },
  },
})
