import fs from 'node:fs';
import path from 'node:path';
import {
  DEFAULT_DASHBOARD_STATE,
  decodeUtf8Base64,
  encodeUtf8Base64,
  isValidGitHubRepo,
  normalizeDashboardState,
  validateDashboardState,
  type DashboardState,
  type GitHubSyncMeta,
  type WorkflowRunItem,
} from '../src/utils/githubState.ts';

export interface GitHubConfig {
  token: string;
  repo: string;
  branch: string;
  workflowFile: string;
  stateFilePath: string;
  historyFilePath: string;
}

export function getGitHubConfig(): GitHubConfig {
  return {
    token: (process.env.GITHUB_TOKEN || '').trim(),
    repo: (process.env.GITHUB_REPO || '').trim(),
    branch: (process.env.GITHUB_BRANCH || 'main').trim() || 'main',
    workflowFile: (process.env.GITHUB_WORKFLOW_FILE || 'daily_video.yml').trim() || 'daily_video.yml',
    stateFilePath: 'dashboard_state.json',
    historyFilePath: 'history.json',
  };
}

export function isGitHubConnected(cfg: GitHubConfig): boolean {
  return Boolean(cfg.token && cfg.repo && isValidGitHubRepo(cfg.repo));
}

function githubHeaders(token: string): Record<string, string> {
  return {
    Authorization: `Bearer ${token}`,
    Accept: 'application/vnd.github+json',
    'X-GitHub-Api-Version': '2022-11-28',
    'Content-Type': 'application/json',
    'User-Agent': 'docustream-control-panel',
  };
}

function readLocalJson(filePath: string): unknown | null {
  try {
    if (!fs.existsSync(filePath)) return null;
    return JSON.parse(fs.readFileSync(filePath, 'utf-8'));
  } catch {
    return null;
  }
}

function resolveLocalPath(relPath: string): string {
  return path.resolve(process.cwd(), relPath);
}

function parseHistoryTitles(raw: unknown): string[] {
  const list = Array.isArray(raw)
    ? raw
    : raw && typeof raw === 'object' && Array.isArray((raw as Record<string, unknown>).titles)
      ? ((raw as Record<string, unknown>).titles as unknown[])
      : [];
  return list.map((item) => String(item ?? '').trim()).filter(Boolean);
}

async function fetchGitHubFile(
  cfg: GitHubConfig,
  filePath: string
): Promise<{ content: string; sha: string } | null> {
  const url = `https://api.github.com/repos/${cfg.repo}/contents/${filePath}?ref=${encodeURIComponent(cfg.branch)}`;
  const resp = await fetch(url, { headers: githubHeaders(cfg.token) });
  if (resp.status === 404) return null;
  if (!resp.ok) {
    const body = await resp.text().catch(() => '');
    throw new Error(`GitHub API error (${resp.status}) reading ${filePath}: ${body.slice(0, 180)}`);
  }
  const data = (await resp.json()) as { content?: string; sha?: string };
  if (typeof data.content !== 'string' || typeof data.sha !== 'string') {
    throw new Error(`Unexpected GitHub Contents response for ${filePath}.`);
  }
  return { content: decodeUtf8Base64(data.content), sha: data.sha };
}

export async function getRemoteDashboardState(): Promise<{
  state: DashboardState;
  meta: GitHubSyncMeta;
}> {
  const cfg = getGitHubConfig();

  if (isGitHubConnected(cfg)) {
    const [stateFile, historyFile] = await Promise.all([
      fetchGitHubFile(cfg, cfg.stateFilePath),
      fetchGitHubFile(cfg, cfg.historyFilePath).catch(() => null),
    ]);

    let parsedState: Record<string, unknown> = {};
    if (stateFile) {
      try {
        const obj = JSON.parse(stateFile.content);
        if (obj && typeof obj === 'object') parsedState = obj as Record<string, unknown>;
      } catch {
        parsedState = {};
      }
    }

    let titles: string[] = [];
    if (historyFile) {
      try {
        titles = parseHistoryTitles(JSON.parse(historyFile.content));
      } catch {
        titles = [];
      }
    }

    return {
      state: normalizeDashboardState(parsedState),
      meta: {
        syncMode: 'github',
        repo: cfg.repo,
        branch: cfg.branch,
        workflowFile: cfg.workflowFile,
        tokenConfigured: true,
        historyCount: titles.length,
        recentTitles: titles.slice(-8).reverse(),
        sha: stateFile?.sha,
        stateFilePath: cfg.stateFilePath,
      },
    };
  }

  // Local workspace fallback (for AI Studio preview before Vercel/GitHub env vars are set)
  const localState = readLocalJson(resolveLocalPath(cfg.stateFilePath));
  const localHistory = readLocalJson(resolveLocalPath(cfg.historyFilePath));
  const titles = parseHistoryTitles(localHistory);

  return {
    state: normalizeDashboardState(
      (localState && typeof localState === 'object' ? localState : DEFAULT_DASHBOARD_STATE) as Record<string, unknown>
    ),
    meta: {
      syncMode: 'local',
      repo: cfg.repo || 'owner/YouTube-automate-',
      branch: cfg.branch,
      workflowFile: cfg.workflowFile,
      tokenConfigured: Boolean(cfg.token),
      historyCount: titles.length,
      recentTitles: titles.slice(-8).reverse(),
      stateFilePath: cfg.stateFilePath,
    },
  };
}

export async function saveRemoteDashboardState(
  incoming: Partial<DashboardState>
): Promise<{ status: number; payload: Record<string, unknown> }> {
  const check = validateDashboardState(incoming);
  if (!check.valid || !check.normalized) {
    return {
      status: 400,
      payload: { error: 'Invalid dashboard_state.json settings.', fields: check.errors },
    };
  }

  const cfg = getGitHubConfig();
  const nextState = check.normalized;
  const serialized = `${JSON.stringify(nextState, null, 2)}\n`;

  if (isGitHubConnected(cfg)) {
    const existing = await fetchGitHubFile(cfg, cfg.stateFilePath);
    const url = `https://api.github.com/repos/${cfg.repo}/contents/${cfg.stateFilePath}`;
    const bodyPayload: Record<string, unknown> = {
      message: `chore: update dashboard_state.json (${nextState.videos_per_day}/day, notify=${nextState.notify_subscribers})`,
      content: encodeUtf8Base64(serialized),
      branch: cfg.branch,
    };
    if (existing?.sha) {
      bodyPayload.sha = existing.sha;
    }

    const resp = await fetch(url, {
      method: 'PUT',
      headers: githubHeaders(cfg.token),
      body: JSON.stringify(bodyPayload),
    });
    if (!resp.ok) {
      const errText = await resp.text().catch(() => '');
      return {
        status: resp.status >= 400 && resp.status < 600 ? resp.status : 502,
        payload: { error: `GitHub commit failed (${resp.status}): ${errText.slice(0, 220)}` },
      };
    }
    const result = (await resp.json()) as { content?: { sha?: string } };
    return {
      status: 200,
      payload: {
        state: nextState,
        syncMode: 'github',
        sha: result.content?.sha,
        message: `Committed dashboard_state.json to ${cfg.repo}@${cfg.branch}.`,
      },
    };
  }

  // Local fallback writes workspace dashboard_state.json so controls persist during local preview
  try {
    const target = resolveLocalPath(cfg.stateFilePath);
    fs.writeFileSync(target, serialized, 'utf-8');
  } catch (err) {
    return {
      status: 500,
      payload: {
        error:
          err instanceof Error
            ? `Unable to write local dashboard_state.json: ${err.message}`
            : 'Unable to write local dashboard_state.json.',
      },
    };
  }

  return {
    status: 200,
    payload: {
      state: nextState,
      syncMode: 'local',
      message:
        'Saved locally to dashboard_state.json. Add GITHUB_TOKEN & GITHUB_REPO on Vercel to commit directly to GitHub.',
    },
  };
}

export async function dispatchGitHubWorkflow(input: {
  topicOverride?: string;
  notifySubscribersOverride?: string;
}): Promise<{ status: number; payload: Record<string, unknown> }> {
  const cfg = getGitHubConfig();
  if (!isGitHubConnected(cfg)) {
    return {
      status: 503,
      payload: {
        error:
          'Set GITHUB_TOKEN (with actions:write & contents:write) and GITHUB_REPO (e.g. yourname/YouTube-automate-) in Vercel environment variables to trigger GitHub Actions from your phone.',
      },
    };
  }

  const inputs: Record<string, string> = {};
  const topic = (input.topicOverride || '').trim().slice(0, 160);
  if (topic) {
    inputs.topic_override = topic;
  }
  const notifyRaw = (input.notifySubscribersOverride || '').trim().toLowerCase();
  if (notifyRaw === 'true' || notifyRaw === 'false') {
    inputs.notify_subscribers = notifyRaw;
  }

  const url = `https://api.github.com/repos/${cfg.repo}/actions/workflows/${encodeURIComponent(cfg.workflowFile)}/dispatches`;
  const resp = await fetch(url, {
    method: 'POST',
    headers: githubHeaders(cfg.token),
    body: JSON.stringify({
      ref: cfg.branch,
      inputs,
    }),
  });

  if (resp.status === 204 || resp.ok) {
    return {
      status: 200,
      payload: {
        ok: true,
        repo: cfg.repo,
        workflowFile: cfg.workflowFile,
        branch: cfg.branch,
        actionsUrl: `https://github.com/${cfg.repo}/actions/workflows/${cfg.workflowFile}`,
        message: topic
          ? `Triggered ${cfg.workflowFile} with topic "${topic}".`
          : `Triggered ${cfg.workflowFile} on ${cfg.repo}@${cfg.branch}.`,
      },
    };
  }

  const errText = await resp.text().catch(() => '');
  return {
    status: resp.status >= 400 && resp.status < 600 ? resp.status : 502,
    payload: { error: `GitHub workflow dispatch failed (${resp.status}): ${errText.slice(0, 220)}` },
  };
}

export async function getGitHubWorkflowRuns(): Promise<{
  syncMode: 'github' | 'local';
  runs: WorkflowRunItem[];
  actionsUrl?: string;
  error?: string;
}> {
  const cfg = getGitHubConfig();
  if (!isGitHubConnected(cfg)) {
    return { syncMode: 'local', runs: [] };
  }

  const url = `https://api.github.com/repos/${cfg.repo}/actions/workflows/${encodeURIComponent(cfg.workflowFile)}/runs?per_page=8`;
  const resp = await fetch(url, { headers: githubHeaders(cfg.token) });
  if (!resp.ok) {
    return {
      syncMode: 'github',
      runs: [],
      actionsUrl: `https://github.com/${cfg.repo}/actions/workflows/${cfg.workflowFile}`,
      error: `Could not load workflow runs (${resp.status}).`,
    };
  }

  const data = (await resp.json()) as {
    workflow_runs?: Array<{
      id: number;
      name?: string;
      status?: string;
      conclusion?: string | null;
      event?: string;
      created_at?: string;
      updated_at?: string;
      html_url?: string;
      run_number?: number;
    }>;
  };

  const runs: WorkflowRunItem[] = (data.workflow_runs || []).map((run) => ({
    id: run.id,
    name: run.name || cfg.workflowFile,
    status: run.status || 'unknown',
    conclusion: run.conclusion ?? null,
    event: run.event || 'schedule',
    createdAt: run.created_at || '',
    updatedAt: run.updated_at || '',
    htmlUrl: run.html_url || `https://github.com/${cfg.repo}/actions`,
    runNumber: run.run_number || 0,
  }));

  return {
    syncMode: 'github',
    runs,
    actionsUrl: `https://github.com/${cfg.repo}/actions/workflows/${cfg.workflowFile}`,
  };
}
