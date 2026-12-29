import { createReadStream } from 'node:fs'
import { stat } from 'node:fs/promises'
import http from 'node:http'
import https from 'node:https'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../dist')
const port = Number(process.env.PORT || 8080)
const apiOrigin = process.env.API_ORIGIN?.replace(/\/$/, '')
if (!apiOrigin) throw new Error('API_ORIGIN must be set to the Railway API service URL.')
const apiBase = new URL(apiOrigin)
const contentTypes = {
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.ico': 'image/x-icon',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
}

const server = http.createServer(async (request, response) => {
  const requestUrl = new URL(request.url || '/', 'http://localhost')
  if (requestUrl.pathname === '/health') {
    response.writeHead(200, { 'content-type': 'application/json' }).end('{"ok":true}')
    return
  }

  if (requestUrl.pathname === '/api' || requestUrl.pathname.startsWith('/api/')) {
    const target = new URL(`${request.url}`, apiBase)
    const transport = target.protocol === 'https:' ? https : http
    const headers = { ...request.headers, host: target.host, 'x-forwarded-host': request.headers.host || '', 'x-forwarded-proto': 'https' }
    const upstream = transport.request(target, { method: request.method, headers }, (upstreamResponse) => {
      response.writeHead(upstreamResponse.statusCode || 502, upstreamResponse.headers)
      upstreamResponse.pipe(response)
    })
    upstream.on('error', (error) => {
      if (!response.headersSent) response.writeHead(502, { 'content-type': 'application/json' })
      response.end(JSON.stringify({ detail: `API proxy failed: ${error.message}` }))
    })
    request.pipe(upstream)
    return
  }

  let pathname
  try {
    pathname = decodeURIComponent(requestUrl.pathname)
  } catch {
    response.writeHead(400).end('Bad request')
    return
  }
  const file = path.resolve(root, `.${pathname}`)
  if (file !== root && !file.startsWith(`${root}${path.sep}`)) {
    response.writeHead(403).end('Forbidden')
    return
  }
  let targetFile = file
  try {
    const info = await stat(targetFile)
    if (info.isDirectory()) targetFile = path.join(targetFile, 'index.html')
  } catch {
    targetFile = path.join(root, 'index.html')
  }
  response.writeHead(200, { 'content-type': contentTypes[path.extname(targetFile)] || 'application/octet-stream' })
  createReadStream(targetFile).on('error', () => response.destroy()).pipe(response)
})

server.listen(port, '0.0.0.0')
