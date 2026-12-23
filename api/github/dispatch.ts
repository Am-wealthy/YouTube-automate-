import { dispatchGitHubWorkflow } from '../../server/githubControl.ts';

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
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST');
    res.status(405).json({ error: 'Method not allowed.' });
    return;
  }
  try {
    const rawBody =
      typeof req.body === 'string' ? (JSON.parse(req.body || '{}') as Record<string, unknown>) : req.body;
    const obj = (rawBody && typeof rawBody === 'object' ? rawBody : {}) as Record<string, unknown>;
    const result = await dispatchGitHubWorkflow({
      topicOverride: typeof obj.topicOverride === 'string' ? obj.topicOverride : undefined,
      notifySubscribersOverride:
        typeof obj.notifySubscribersOverride === 'string'
          ? obj.notifySubscribersOverride
          : undefined,
    });
    res.status(result.status).json(result.payload);
  } catch (err) {
    res.status(500).json({
      error: err instanceof Error ? err.message : 'Failed to dispatch GitHub workflow.',
    });
  }
}
