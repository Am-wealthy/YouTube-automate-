import { getGitHubWorkflowRuns } from '../../server/githubControl.ts';

interface ReqLike {
  method?: string;
}

interface ResLike {
  status(code: number): ResLike;
  json(body: unknown): void;
  setHeader(name: string, value: string): void;
}

export default async function handler(req: ReqLike, res: ResLike): Promise<void> {
  res.setHeader('Cache-Control', 'no-store');
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET');
    res.status(405).json({ error: 'Method not allowed.' });
    return;
  }
  try {
    const data = await getGitHubWorkflowRuns();
    res.status(200).json(data);
  } catch (err) {
    res.status(500).json({
      error: err instanceof Error ? err.message : 'Failed to load workflow runs.',
    });
  }
}
