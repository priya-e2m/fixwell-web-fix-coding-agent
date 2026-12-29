// Same-origin API proxy: session cookies stay attached to the Vercel site.
export default async function handler(req, res) {
  const upstream = process.env.API_ORIGIN?.replace(/\/$/, '')
  if (!upstream) return res.status(503).json({ detail: 'Set API_ORIGIN to the public FastAPI URL in the Vercel project environment.' })
  const path = Array.isArray(req.query.path) ? req.query.path.join('/') : String(req.query.path || '')
  const url = new URL(`/api/${path}`, `${upstream}/`)
  for (const [key, value] of Object.entries(req.query)) {
    if (key !== 'path' && value !== undefined) for (const item of Array.isArray(value) ? value : [value]) url.searchParams.append(key, item)
  }
  const headers = new Headers()
  for (const key of ['accept', 'content-type', 'cookie', 'authorization']) {
    const value = req.headers[key]
    if (typeof value === 'string') headers.set(key, value)
  }
  const body = ['GET', 'HEAD'].includes(req.method || 'GET') ? undefined : JSON.stringify(req.body)
  try {
    const response = await fetch(url, { method: req.method, headers, body, redirect: 'manual' })
    res.status(response.status)
    response.headers.forEach((value, key) => {
      if (['content-type', 'set-cookie', 'location', 'cache-control'].includes(key.toLowerCase())) res.setHeader(key, value)
    })
    return res.send(Buffer.from(await response.arrayBuffer()))
  } catch {
    return res.status(502).json({ detail: 'Could not reach the configured FastAPI backend.' })
  }
}
