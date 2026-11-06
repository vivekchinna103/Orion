// Runs on Vercel's server, never in the React bundle.
export default async function handler(request, response) {
  response.setHeader('Cache-Control', 'no-store');
  const token = process.env.CHAT_LOCAL_TOKEN;
  if (!token || token.length < 32) {
    return response.status(503).json({ detail: 'Chat access is not configured on the frontend server.' });
  }

  const incoming = new URL(request.url, 'https://frontend.invalid');
  const route = incoming.searchParams.get('route');
  if (!route || !/^\/api\/v1\/chats(?:\/[a-zA-Z0-9_-]+)*\/?$/.test(route)) {
    return response.status(404).json({ detail: 'API route not found.' });
  }
  if (!['GET', 'POST', 'PATCH', 'PUT', 'DELETE'].includes(request.method)) {
    return response.status(405).json({ detail: 'Method not allowed.' });
  }

  try {
    const base = new URL(process.env.BACKEND_URL || 'https://orion-backend-w4iw.onrender.com');
    const target = new URL(route, base.origin);
    incoming.searchParams.delete('route');
    target.search = incoming.searchParams.toString();
    const headers = { 'X-Local-Chat-Token': token, Accept: 'application/json' };
    const githubToken = request.headers['x-github-token'];
    if (typeof githubToken === 'string') headers['X-GitHub-Token'] = githubToken;
    let body;
    if (request.method !== 'GET' && request.body != null) {
      headers['Content-Type'] = 'application/json';
      body = typeof request.body === 'string' ? request.body : JSON.stringify(request.body);
    }
    const upstream = await fetch(target, {
      method: request.method, headers, body,
      redirect: 'error', signal: AbortSignal.timeout(270_000),
    });
    const content = await upstream.text();
    response.setHeader('Content-Type', upstream.headers.get('content-type') || 'application/json');
    const requestId = upstream.headers.get('x-request-id');
    if (requestId) response.setHeader('X-Request-ID', requestId);
    return response.status(upstream.status).send(content);
  } catch (error) {
    const timeout = error.name === 'TimeoutError' || error.name === 'AbortError';
    return response.status(timeout ? 504 : 502).json({
      detail: timeout
        ? 'The backend took too long to respond. Please try again.'
        : 'Cannot reach the backend. Please try again shortly.',
    });
  }
}
