import { useCallback, useEffect, useState } from 'react';
import { Menu, Plus } from 'lucide-react';
import type {
  ChannelConfig,
  DocumentaryScript,
  PipelineJob,
  RuntimeStatus,
} from './types/studio.ts';
import { StudioSidebar, type StudioTab } from './components/StudioSidebar.tsx';
import { OverviewView } from './components/OverviewView.tsx';
import { ScriptStudioView } from './components/ScriptStudioView.tsx';
import { PipelineCloudView } from './components/PipelineCloudView.tsx';
import { ArchitectureView } from './components/ArchitectureView.tsx';
import { GenerateScriptModal } from './components/GenerateScriptModal.tsx';
import { RemoteControlView } from './components/RemoteControlView.tsx';

const TAB_TITLES: Record<StudioTab, string> = {
  remote: 'Remote Control',
  overview: 'Studio Overview',
  scripts: 'Script & Storyboard',
  pipeline: 'Render & Cloud',
  architecture: 'Architecture',
};

export default function App() {
  const [activeTab, setActiveTab] = useState<StudioTab>('remote');
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [generateModalOpen, setGenerateModalOpen] = useState(false);

  const [config, setConfig] = useState<ChannelConfig | null>(null);
  const [scripts, setScripts] = useState<DocumentaryScript[]>([]);
  const [selectedScriptId, setSelectedScriptId] = useState<string | null>(null);
  const [jobs, setJobs] = useState<PipelineJob[]>([]);
  const [runtime, setRuntime] = useState<RuntimeStatus | null>(null);

  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [remoteSummary, setRemoteSummary] = useState<{
    videosPerDay: number;
    privacyStatus: string;
  } | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setLoadError('');
    try {
      const [cfgRes, scriptsRes, jobsRes, runtimeRes] = await Promise.all([
        fetch('/api/config'),
        fetch('/api/scripts'),
        fetch('/api/jobs'),
        fetch('/api/runtime-status'),
      ]);

      if (cfgRes.ok && scriptsRes.ok && jobsRes.ok) {
        const [cfgData, scriptsData, jobsData, runtimeData] = await Promise.all([
          cfgRes.json() as Promise<ChannelConfig>,
          scriptsRes.json() as Promise<DocumentaryScript[]>,
          jobsRes.json() as Promise<PipelineJob[]>,
          runtimeRes.ok ? (runtimeRes.json() as Promise<RuntimeStatus>) : Promise.resolve(null),
        ]);

        setConfig(cfgData);
        setScripts(scriptsData);
        setSelectedScriptId((prev) =>
          prev && scriptsData.some((s) => s.id === prev) ? prev : scriptsData[0]?.id ?? null
        );
        setJobs(jobsData);
        setRuntime(runtimeData);
      } else {
        setLoadError('');
      }
    } catch {
      // On Vercel serverless deployments only /api/github/* runs; keep Remote Control usable.
      setLoadError('');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // Poll job list only when a job is actively running
  const hasRunningJob = jobs.some((j) => j.status === 'running' || j.status === 'queued');
  useEffect(() => {
    if (!hasRunningJob) return;
    const timer = window.setInterval(async () => {
      try {
        const res = await fetch('/api/jobs');
        if (res.ok) {
          const updated = (await res.json()) as PipelineJob[];
          setJobs(updated);
        }
      } catch {
        // retry on next tick
      }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [hasRunningJob]);

  const handleSaveConfig = async (next: Partial<ChannelConfig>) => {
    const res = await fetch('/api/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(next),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save channel settings.');
    }
    setConfig(data as ChannelConfig);
  };

  const handleGenerateScript = async (niche: string, topicAngle: string) => {
    const res = await fetch('/api/scripts/generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ niche, topicAngle }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Script generation failed.');
    }
    const created = data as DocumentaryScript;
    setScripts((prev) => [created, ...prev]);
    setSelectedScriptId(created.id);
    setActiveTab('scripts');
  };

  const handleSaveScript = async (updatedScript: DocumentaryScript) => {
    const res = await fetch(`/api/scripts/${encodeURIComponent(updatedScript.id)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(updatedScript),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save script changes.');
    }
    const saved = data as DocumentaryScript;
    setScripts((prev) => prev.map((s) => (s.id === saved.id ? saved : s)));
  };

  const handleDeleteScript = async (scriptId: string) => {
    const res = await fetch(`/api/scripts/${encodeURIComponent(scriptId)}`, {
      method: 'DELETE',
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || 'Failed to delete script.');
    }
    setScripts((prev) => {
      const next = prev.filter((s) => s.id !== scriptId);
      if (selectedScriptId === scriptId) {
        setSelectedScriptId(next[0]?.id ?? null);
      }
      return next;
    });
  };

  const handleStartJob = async (
    scriptId: string,
    mode: 'dry-run' | 'render',
    upload: boolean
  ) => {
    const res = await fetch('/api/pipeline/render', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scriptId, mode, upload }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to start pipeline job.');
    }
    const job = data as PipelineJob;
    setJobs((prev) => [job, ...prev]);
    setActiveTab('pipeline');
  };

  return (
    <div className="min-h-screen flex bg-[#F8FAFC] text-[#0F172A]">
      <StudioSidebar
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        mobileOpen={mobileMenuOpen}
        onCloseMobile={() => setMobileMenuOpen(false)}
        scriptsCount={scripts.length}
        autoScheduleEnabled={activeTab === 'remote' ? true : (config?.autoScheduleEnabled ?? true)}
        videosPerDay={remoteSummary?.videosPerDay ?? config?.videosPerDay ?? 2}
        privacyStatus={remoteSummary?.privacyStatus ?? config?.privacyStatus ?? 'private'}
      />

      <div className="flex-1 flex flex-col min-w-0">
        <header className="sticky top-0 z-30 flex h-16 items-center justify-between gap-8 border-b border-slate-200 bg-white/95 backdrop-blur px-4 sm:px-8 shrink-0">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              onClick={() => setMobileMenuOpen(true)}
              aria-label="Open navigation menu"
              className="lg:hidden rounded-md p-2 text-slate-600 hover:bg-slate-100 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-900"
            >
              <Menu className="h-5 w-5" aria-hidden="true" />
            </button>
            <div className="flex items-center gap-2 text-sm min-w-0">
              <span className="hidden sm:inline text-slate-500 whitespace-nowrap shrink-0">
                DocuStream Studio
              </span>
              <span className="hidden sm:inline text-slate-300" aria-hidden="true">
                /
              </span>
              <span className="font-medium text-slate-900 truncate whitespace-nowrap">
                {TAB_TITLES[activeTab]}
              </span>
            </div>
          </div>

          {activeTab !== 'remote' && config && (
            <button
              type="button"
              onClick={() => setGenerateModalOpen(true)}
              className="inline-flex items-center gap-1.5 rounded-md bg-[#B91C1C] px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-[#991B1B] whitespace-nowrap shrink-0 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#B91C1C]"
            >
              <Plus className="h-4 w-4" aria-hidden="true" />
              Generate Script
            </button>
          )}
        </header>

        <main className="flex-1 w-full max-w-[1200px] mx-auto px-4 sm:px-8 py-6 sm:py-8">
          {activeTab === 'remote' ? (
            <RemoteControlView onStateSync={setRemoteSummary} />
          ) : loading ? (
            <div className="space-y-6" aria-busy="true" aria-label="Loading studio data">
              <div className="h-8 w-64 rounded bg-slate-200 animate-pulse" />
              <div className="h-64 w-full rounded-lg border border-slate-200 bg-white animate-pulse" />
              <div className="h-48 w-full rounded-lg border border-slate-200 bg-white animate-pulse" />
            </div>
          ) : loadError ? (
            <div
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-6 py-8 text-center space-y-3"
            >
              <p className="text-sm font-medium text-red-900">{loadError}</p>
              <button
                type="button"
                onClick={() => void loadAll()}
                className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
              >
                Retry Connection
              </button>
            </div>
          ) : (
            <>
              {activeTab === 'overview' && config && (
                <OverviewView
                  config={config}
                  scripts={scripts}
                  onSaveConfig={handleSaveConfig}
                  onOpenScript={(id) => {
                    setSelectedScriptId(id);
                    setActiveTab('scripts');
                  }}
                  onDeleteScript={handleDeleteScript}
                  onOpenGenerateModal={() => setGenerateModalOpen(true)}
                />
              )}

              {activeTab === 'scripts' && config && (
                <ScriptStudioView
                  scripts={scripts}
                  selectedScriptId={selectedScriptId}
                  onSelectScript={setSelectedScriptId}
                  xfadeDurationSec={config.xfadeDurationSec}
                  onSaveScript={handleSaveScript}
                  onTriggerDryRun={(scriptId) => handleStartJob(scriptId, 'dry-run', false)}
                  onOpenGenerateModal={() => setGenerateModalOpen(true)}
                />
              )}

              {activeTab === 'pipeline' && (
                <PipelineCloudView
                  scripts={scripts}
                  jobs={jobs}
                  runtime={runtime}
                  onStartJob={handleStartJob}
                />
              )}

              {activeTab === 'architecture' && <ArchitectureView />}
            </>
          )}
        </main>
      </div>

      <GenerateScriptModal
        open={generateModalOpen}
        defaultNiche={config?.niche ?? 'Business, Technology & Wealth Psychology'}
        onClose={() => setGenerateModalOpen(false)}
        onGenerate={handleGenerateScript}
      />
    </div>
  );
}
