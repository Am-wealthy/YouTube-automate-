import { getRemoteDashboardState, saveRemoteDashboardState } from '../../server/githubControl.ts';

interface ReqLike {
  method?: string;
  body?: unknown;
}

interface ResLike {
  status(code: number): ResLike;
  json(body: unknown): void;
  setHeader(name: string, value: string): void;
}

export default async function handler(req: ReqLike, res: ResLike): Promise<void> {
  res.setHeader('Cache-Control', 'no-store');
  try {
    if (req.method === 'GET') {
      const data = await getRemoteDashboardState();
      res.status(200).json(data);
      return;
    }
    if (req.method === 'PUT' || req.method === 'POST') {
      const rawBody =
        typeof req.body === 'string' ? (JSON.parse(req.body || '{}') as Record<string, unknown>) : req.body;
      const result = await saveRemoteDashboardState((rawBody || {}) as Record<string, unknown>);
      res.status(result.status).json(result.payload);
      return;
    }
    res.setHeader('Allow', 'GET, PUT, POST');
    res.status(405).json({ error: 'Method not allowed.' });
  } catch (err) {
    res.status(500).json({
      error: err instanceof Error ? err.message : 'Failed to access GitHub dashboard state.',
    });
  }
}
