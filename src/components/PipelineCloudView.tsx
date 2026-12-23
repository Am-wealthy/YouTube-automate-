import { useEffect, useState } from 'react';
import { Check, Copy, Download, Play } from 'lucide-react';
import type { DocumentaryScript, PipelineJob, RuntimeStatus } from '../types/studio.ts';

interface PipelineCloudViewProps {
  scripts: DocumentaryScript[];
  jobs: PipelineJob[];
  runtime: RuntimeStatus | null;
  onStartJob: (scriptId: string, mode: 'dry-run' | 'render', upload: boolean) => Promise<void>;
}

const ARTIFACT_TABS = [
  { id: 'daily_video', label: 'daily_video.yml' },
  { id: 'main_py', label: 'main.py' },
  { id: 'dashboard_state', label: 'dashboard_state.json' },
  { id: 'vercel_json', label: 'vercel.json' },
  { id: 'workflow', label: 'daily-youtube-automation.yml' },
  { id: 'render', label: 'render_video.py' },
  { id: 'generator', label: 'generate_script.py' },
  { id: 'requirements', label: 'requirements.txt' },
  { id: 'config', label: 'channel_config.json' },
] as const;

type ArtifactId = (typeof ARTIFACT_TABS)[number]['id'];

export function PipelineCloudView({
  scripts,
  jobs,
  runtime,
  onStartJob,
}: PipelineCloudViewProps) {
  const [selectedScriptId, setSelectedScriptId] = useState(scripts[0]?.id ?? '');
  const [uploadToYoutube, setUploadToYoutube] = useState(true);
  const [running, setRunning] = useState(false);
  const [actionError, setActionError] = useState('');
  const [actionStatus, setActionStatus] = useState('');

  const [artifactTab, setArtifactTab] = useState<ArtifactId>('daily_video');
  const [artifactContent, setArtifactContent] = useState('');
  const [artifactFilename, setArtifactFilename] = useState('');
  const [artifactLoading, setArtifactLoading] = useState(false);
  const [copied, setCopied] = useState(false);
  const [expandedJobId, setExpandedJobId] = useState<string | null>(jobs[0]?.id ?? null);

  useEffect(() => {
    if (!selectedScriptId && scripts[0]) {
      setSelectedScriptId(scripts[0].id);
    }
  }, [scripts, selectedScriptId]);

  useEffect(() => {
    if (jobs[0]?.id) {
      setExpandedJobId(jobs[0].id);
    }
  }, [jobs[0]?.id]);

  useEffect(() => {
    let cancelled = false;
    setArtifactLoading(true);
    fetch(`/api/artifacts/${artifactTab}`)
      .then((res) => res.json())
      .then((data) => {
        if (cancelled) return;
        setArtifactFilename(data.filename || '');
        setArtifactContent(data.content || '');
      })
      .catch(() => {
        if (!cancelled) setArtifactContent('Unable to load file from server.');
      })
      .finally(() => {
        if (!cancelled) setArtifactLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [artifactTab]);

  const handleRun = async (mode: 'dry-run' | 'render') => {
    if (!selectedScriptId) {
      setActionError('Select a documentary script first.');
      return;
    }
    setActionError('');
    setActionStatus('');
    setRunning(true);
    try {
      await onStartJob(selectedScriptId, mode, mode === 'render' && uploadToYoutube);
      setActionStatus(
        mode === 'dry-run'
          ? 'Dry-run validation started in Python.'
          : 'Full rendering job started.'
      );
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Unable to start pipeline job.');
    } finally {
      setRunning(false);
    }
  };

  const handleCopyArtifact = async () => {
    try {
      await navigator.clipboard.writeText(artifactContent);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setActionError('Clipboard access was denied.');
    }
  };

  const handleDownloadArtifact = () => {
    const blob = new Blob([artifactContent], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = artifactFilename.split('/').pop() || `${artifactTab}.txt`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const canFullRender = Boolean(
    runtime?.pythonAvailable &&
      runtime?.ffmpegAvailable &&
      runtime?.edgeTtsAvailable &&
      runtime?.pexelsKeyConfigured &&
      (!uploadToYoutube || runtime?.youtubeOAuthConfigured)
  );

  return (
    <div className="space-y-8">
      <div>
        <h1 className="font-display text-2xl font-bold tracking-tight text-slate-900">
          Render Pipeline & Cloud Scheduling
        </h1>
        <p className="mt-1.5 text-sm text-slate-600 max-w-2xl leading-relaxed">
          Execute the Python/FFmpeg rendering pipeline (Edge-TTS voiceover, Pexels 16:9 HD clips, smooth zoompan motion, xfade transitions, low-volume music) and inspect your automated GitHub Actions cron workflow.
        </p>
      </div>

      <section className="rounded-lg border border-slate-200 bg-white">
        <div className="p-6 space-y-5">
          <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
            <div className="flex-1 max-w-xl space-y-1.5">
              <label htmlFor="pipeline-script-select" className="block text-sm font-medium text-slate-900">
                Target documentary script
              </label>
              <select
                id="pipeline-script-select"
                value={selectedScriptId}
                onChange={(e) => setSelectedScriptId(e.target.value)}
                className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
              >
                {scripts.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.video_title}
                  </option>
                ))}
              </select>
            </div>

            <div className="flex flex-wrap items-center gap-3 shrink-0">
              <label className="inline-flex items-center gap-2 text-xs text-slate-700 select-none">
                <input
                  type="checkbox"
                  checked={uploadToYoutube}
                  onChange={(e) => setUploadToYoutube(e.target.checked)}
                  className="h-4 w-4 rounded border-slate-300 accent-slate-900"
                />
                Upload as <span className="font-mono font-medium">private</span>
              </label>

              <button
                type="button"
                disabled={running || !selectedScriptId}
                onClick={() => handleRun('dry-run')}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-900 hover:bg-slate-50 disabled:opacity-60 whitespace-nowrap shrink-0"
              >
                <Play className="h-3.5 w-3.5" aria-hidden="true" />
                Run Dry-Run Check
              </button>

              <button
                type="button"
                disabled={running || !selectedScriptId}
                onClick={() => handleRun('render')}
                className="rounded-md bg-[#B91C1C] px-4 py-2 text-sm font-medium text-white hover:bg-[#991B1B] disabled:opacity-60 whitespace-nowrap shrink-0"
              >
                Render MP4
              </button>
            </div>
          </div>

          {actionError && (
            <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-4 py-2.5 text-sm text-red-800">
              {actionError}
            </div>
          )}
          {actionStatus && (
            <div role="status" className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-sm text-[#15803D]">
              {actionStatus}
            </div>
          )}

          {runtime && (
            <div className="border-t border-slate-100 pt-5">
              <div className="text-xs font-medium text-slate-700 mb-3">
                Server host readiness (cloud workflow installs Python deps automatically)
              </div>
              <div className="grid grid-cols-2 gap-x-6 gap-y-2 text-xs sm:grid-cols-3 lg:grid-cols-6">
                {[
                  { label: 'python3', ready: runtime.pythonAvailable },
                  { label: 'ffmpeg', ready: runtime.ffmpegAvailable },
                  { label: 'edge-tts', ready: runtime.edgeTtsAvailable },
                  { label: 'GEMINI_API_KEY', ready: runtime.geminiKeyConfigured },
                  { label: 'PEXELS_API_KEY', ready: runtime.pexelsKeyConfigured },
                  { label: 'YouTube OAuth', ready: runtime.youtubeOAuthConfigured },
                ].map((item) => (
                  <div key={item.label} className="flex items-center justify-between gap-2 border-b border-slate-100 pb-1.5">
                    <span className="font-mono text-slate-600 truncate">{item.label}</span>
                    <span className={item.ready ? 'font-medium text-[#15803D]' : 'font-medium text-[#B45309]'}>
                      {item.ready ? 'Ready' : 'Not set'}
                    </span>
                  </div>
                ))}
              </div>
              {!canFullRender && (
                <p className="mt-3 text-xs text-slate-500">
                  Dry-run validation works immediately on this host. Full MP4 rendering and private YouTube upload run seamlessly via the GitHub Actions workflow below once repository secrets are set.
                </p>
              )}
            </div>
          )}
        </div>
      </section>

      <section className="space-y-3">
        <h2 className="font-display text-lg font-semibold text-slate-900">Job History</h2>
        {jobs.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-300 bg-white px-6 py-10 text-center text-sm text-slate-500">
            No render or validation jobs yet. Run a dry-run check above to inspect Python pipeline output.
          </div>
        ) : (
          <div className="divide-y divide-slate-200 rounded-lg border border-slate-200 bg-white overflow-hidden">
            {jobs.map((job) => {
              const expanded = expandedJobId === job.id;
              return (
                <div key={job.id}>
                  <button
                    type="button"
                    onClick={() => setExpandedJobId(expanded ? null : job.id)}
                    aria-expanded={expanded}
                    className="flex w-full items-center justify-between gap-4 px-5 py-3.5 text-left hover:bg-slate-50 transition-colors"
                  >
                    <div className="min-w-0">
                      <div className="text-sm font-medium text-slate-900 truncate">
                        {job.scriptTitle}
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-xs text-slate-500">
                        <span className="font-mono">{job.id}</span>
                        <span aria-hidden="true">·</span>
                        <span>{job.mode === 'dry-run' ? 'Dry-run validation' : 'Full MP4 render'}</span>
                        <span aria-hidden="true">·</span>
                        <span className="font-mono">privacy: {job.privacyStatus}</span>
                        <span aria-hidden="true">·</span>
                        <span className="tabular-nums">
                          {new Date(job.startedAt).toLocaleString()}
                        </span>
                      </div>
                    </div>

                    <span
                      className={`text-xs font-medium shrink-0 ${
                        job.status === 'completed'
                          ? 'text-[#15803D]'
                          : job.status === 'failed'
                            ? 'text-red-700'
                            : 'text-[#B45309]'
                      }`}
                    >
                      {job.status === 'completed'
                        ? 'Completed'
                        : job.status === 'failed'
                          ? 'Failed'
                          : 'Running'}
                    </span>
                  </button>

                  {expanded && (
                    <div className="border-t border-slate-100 bg-slate-950 px-5 py-4 text-xs font-mono text-slate-200 space-y-1">
                      {job.error && <div className="text-red-400">Error: {job.error}</div>}
                      {job.outputSummary && <div className="text-emerald-300">{job.outputSummary}</div>}
                      {job.logs.map((line, i) => (
                        <div key={i} className="leading-relaxed break-words">
                          {line}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      <section className="space-y-3">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h2 className="font-display text-lg font-semibold text-slate-900">
              Automation Files & GitHub Actions Workflow
            </h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Live source files read directly from your workspace repository.
            </p>
          </div>
        </div>

        <div className="rounded-lg border border-slate-200 bg-white overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-4 pt-3 bg-slate-50/70">
            <div className="flex items-center gap-4 overflow-x-auto">
              {ARTIFACT_TABS.map((tab) => {
                const active = artifactTab === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setArtifactTab(tab.id)}
                    className={`relative pb-3 text-xs font-medium whitespace-nowrap shrink-0 transition-colors ${
                      active ? 'text-slate-900' : 'text-slate-500 hover:text-slate-900'
                    }`}
                  >
                    {tab.label}
                    {active && (
                      <span className="absolute inset-x-0 bottom-0 h-[2px] bg-[#B91C1C]" aria-hidden="true" />
                    )}
                  </button>
                );
              })}
            </div>

            <div className="flex items-center gap-2 pb-2.5 shrink-0">
              <button
                type="button"
                onClick={handleCopyArtifact}
                className="inline-flex items-center gap-1.5 rounded border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
              >
                {copied ? (
                  <>
                    <Check className="h-3.5 w-3.5 text-[#15803D]" aria-hidden="true" />
                    Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                    Copy
                  </>
                )}
              </button>
              <button
                type="button"
                onClick={handleDownloadArtifact}
                className="inline-flex items-center gap-1.5 rounded bg-slate-900 px-2.5 py-1 text-xs font-medium text-white hover:bg-slate-800 whitespace-nowrap"
              >
                <Download className="h-3.5 w-3.5" aria-hidden="true" />
                Download
              </button>
            </div>
          </div>

          <div className="border-b border-slate-800 bg-slate-900 px-5 py-2 font-mono text-[11px] text-slate-400">
            {artifactFilename || 'Loading...'}
          </div>

          <pre className="max-h-[460px] overflow-auto bg-slate-950 p-5 font-mono text-xs leading-relaxed text-slate-200">
            {artifactLoading ? 'Loading file...' : artifactContent}
          </pre>
        </div>
      </section>
    </div>
  );
}
