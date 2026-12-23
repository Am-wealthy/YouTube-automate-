import { useCallback, useEffect, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  Plus,
  RefreshCw,
  Rocket,
  Save,
  Trash2,
} from 'lucide-react';
import {
  DAILY_CRON_SLOTS,
  DEFAULT_DASHBOARD_STATE,
  NARRATOR_VOICE_OPTIONS,
  NICHE_STYLE_PRESETS,
  RAMP_UP_PRESETS,
  addTopicToQueue,
  estimateDaysToTarget,
  moveTopicInQueue,
  removeTopicAtIndex,
  validateDashboardState,
  type DashboardState,
  type GitHubSyncMeta,
  type PrivacyStatus,
  type WorkflowRunItem,
} from '../utils/githubState.ts';

interface RemoteControlViewProps {
  onStateSync?: (summary: { videosPerDay: number; privacyStatus: PrivacyStatus }) => void;
}

export function RemoteControlView({ onStateSync }: RemoteControlViewProps) {
  const [draft, setDraft] = useState<DashboardState>(DEFAULT_DASHBOARD_STATE);
  const [savedSnapshot, setSavedSnapshot] = useState<string>('');
  const [meta, setMeta] = useState<GitHubSyncMeta | null>(null);
  const [runs, setRuns] = useState<WorkflowRunItem[]>([]);
  const [actionsUrl, setActionsUrl] = useState<string>('');

  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [dispatching, setDispatching] = useState(false);
  const [showSetupGuide, setShowSetupGuide] = useState(false);

  const [topicInput, setTopicInput] = useState('');
  const [topicOverride, setTopicOverride] = useState('');
  const [notifyOverride, setNotifyOverride] = useState<'' | 'true' | 'false'>('');

  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [errorMessage, setErrorMessage] = useState('');
  const [statusMessage, setStatusMessage] = useState('');
  const [dispatchMessage, setDispatchMessage] = useState('');
  const [dispatchError, setDispatchError] = useState('');

  const loadRemote = useCallback(async (isRefresh = false) => {
    if (isRefresh) setRefreshing(true);
    else setLoading(true);
    setErrorMessage('');
    try {
      const [stateRes, runsRes] = await Promise.all([
        fetch('/api/github/state', { cache: 'no-store' }),
        fetch('/api/github/runs', { cache: 'no-store' }),
      ]);
      const stateJson = (await stateRes.json()) as {
        state?: DashboardState;
        meta?: GitHubSyncMeta;
        error?: string;
      };
      if (!stateRes.ok || !stateJson.state || !stateJson.meta) {
        throw new Error(stateJson.error || 'Could not load dashboard_state.json.');
      }
      setDraft(stateJson.state);
      setSavedSnapshot(JSON.stringify({ ...stateJson.state, updated_at: undefined }));
      setMeta(stateJson.meta);
      onStateSync?.({
        videosPerDay: stateJson.state.videos_per_day,
        privacyStatus: stateJson.state.privacy_status,
      });
      if (stateJson.meta.syncMode === 'local' && !isRefresh) {
        setShowSetupGuide(true);
      }

      if (runsRes.ok) {
        const runsJson = (await runsRes.json()) as {
          runs?: WorkflowRunItem[];
          actionsUrl?: string;
        };
        setRuns(Array.isArray(runsJson.runs) ? runsJson.runs : []);
        if (runsJson.actionsUrl) setActionsUrl(runsJson.actionsUrl);
      }
    } catch (err) {
      setErrorMessage(
        err instanceof Error ? err.message : 'Unable to reach the control API.'
      );
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void loadRemote(false);
  }, [loadRemote]);

  const currentComparable = JSON.stringify({ ...draft, updated_at: undefined });
  const hasUnsavedChanges = Boolean(savedSnapshot) && currentComparable !== savedSnapshot;

  const handleSave = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    setStatusMessage('');
    setErrorMessage('');
    const check = validateDashboardState(draft);
    if (!check.valid || !check.normalized) {
      setFieldErrors(check.errors);
      return;
    }
    setFieldErrors({});
    setSaving(true);
    try {
      const res = await fetch('/api/github/state', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(check.normalized),
      });
      const data = (await res.json()) as {
        state?: DashboardState;
        syncMode?: 'github' | 'local';
        sha?: string;
        message?: string;
        error?: string;
        fields?: Record<string, string>;
      };
      if (!res.ok) {
        if (data.fields) setFieldErrors(data.fields);
        throw new Error(data.error || 'Failed to save dashboard_state.json.');
      }
      if (data.state) {
        setDraft(data.state);
        setSavedSnapshot(JSON.stringify({ ...data.state, updated_at: undefined }));
        onStateSync?.({
          videosPerDay: data.state.videos_per_day,
          privacyStatus: data.state.privacy_status,
        });
      }
      if (data.sha && meta) {
        setMeta({ ...meta, sha: data.sha });
      }
      setStatusMessage(
        data.message ||
          (meta?.syncMode === 'github'
            ? 'Committed dashboard_state.json to GitHub.'
            : 'Saved locally to dashboard_state.json.')
      );
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : 'Save failed.');
    } finally {
      setSaving(false);
    }
  };

  const handleAddTopic = () => {
    const clean = topicInput.trim();
    if (!clean) return;
    setDraft((prev) => ({
      ...prev,
      topic_queue: addTopicToQueue(prev.topic_queue, clean),
    }));
    setTopicInput('');
    setStatusMessage('');
  };

  const handleDispatch = async () => {
    setDispatchMessage('');
    setDispatchError('');
    setDispatching(true);
    try {
      const res = await fetch('/api/github/dispatch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          topicOverride: topicOverride.trim() || undefined,
          notifySubscribersOverride: notifyOverride || undefined,
        }),
      });
      const data = (await res.json()) as {
        message?: string;
        actionsUrl?: string;
        error?: string;
      };
      if (!res.ok) {
        throw new Error(data.error || 'Unable to trigger GitHub Actions.');
      }
      setDispatchMessage(data.message || 'Manual video generation triggered.');
      if (data.actionsUrl) setActionsUrl(data.actionsUrl);
      setTopicOverride('');
      window.setTimeout(() => {
        void loadRemote(true);
      }, 2500);
    } catch (err) {
      setDispatchError(err instanceof Error ? err.message : 'Dispatch failed.');
    } finally {
      setDispatching(false);
    }
  };

  if (loading) {
    return (
      <div className="space-y-6" aria-busy="true" aria-label="Loading remote control panel">
        <div className="h-8 w-56 rounded bg-slate-200 animate-pulse" />
        <div className="h-60 w-full rounded-lg border border-slate-200 bg-white animate-pulse" />
        <div className="h-48 w-full rounded-lg border border-slate-200 bg-white animate-pulse" />
      </div>
    );
  }

  const daysTo120 = estimateDaysToTarget(draft.videos_per_day, 120);
  const activeCount = draft.videos_per_day;

  return (
    <div className="space-y-6 pb-10">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="font-display text-2xl font-bold tracking-tight text-slate-900">
            Remote Control
          </h1>
          <p className="mt-1 text-sm text-slate-600 max-w-2xl leading-relaxed">
            Manage daily upload slots, niche presets, topic queue, subscriber notifications, and manual runs for <span className="font-mono text-slate-800">dashboard_state.json</span> straight from your phone.
          </p>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <span
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium whitespace-nowrap ${
              meta?.syncMode === 'github'
                ? 'border-emerald-200 bg-emerald-50 text-[#15803D]'
                : 'border-amber-200 bg-amber-50 text-[#B45309]'
            }`}
          >
            <span
              className={`h-2 w-2 rounded-full ${
                meta?.syncMode === 'github' ? 'bg-[#15803D]' : 'bg-[#B45309]'
              }`}
              aria-hidden="true"
            />
            {meta?.syncMode === 'github' ? 'GitHub Live Sync' : 'Local Preview'}
          </span>

          <button
            type="button"
            onClick={() => void loadRemote(true)}
            disabled={refreshing}
            aria-label="Refresh remote state"
            className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-60"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {errorMessage && (
        <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">
          {errorMessage}
        </div>
      )}
      {statusMessage && (
        <div role="status" className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-[#15803D]">
          <Check className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{statusMessage}</span>
        </div>
      )}

      <form onSubmit={handleSave} noValidate className="space-y-6">
        {/* Schedule & Safe Ramp-Up */}
        <section className="rounded-lg border border-slate-200 bg-white overflow-hidden">
          <div className="border-b border-slate-100 px-5 py-4 flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
            <h2 className="font-display text-base font-semibold text-slate-900">
              Daily Schedule & Safe Ramp-Up
            </h2>
            <span className="text-xs text-slate-500 tabular-nums">
              At {activeCount}/day: ~120 videos in {daysTo120} days
            </span>
          </div>

          <div className="p-5 space-y-5">
            <div className="space-y-2">
              <div className="text-xs font-medium text-slate-700">Quick ramp-up presets</div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                {RAMP_UP_PRESETS.map((preset) => {
                  const selected =
                    draft.videos_per_day === preset.videos_per_day &&
                    draft.notify_subscribers === preset.notify_subscribers;
                  return (
                    <button
                      key={preset.id}
                      type="button"
                      onClick={() => {
                        setDraft((prev) => ({
                          ...prev,
                          videos_per_day: preset.videos_per_day,
                          notify_subscribers: preset.notify_subscribers,
                        }));
                        setStatusMessage('');
                      }}
                      className={`min-h-[48px] rounded-md border px-3.5 py-2.5 text-left transition-colors ${
                        selected
                          ? 'border-slate-900 bg-slate-900 text-white'
                          : 'border-slate-200 bg-slate-50 text-slate-900 hover:bg-slate-100'
                      }`}
                    >
                      <div className="text-sm font-semibold">{preset.label}</div>
                      <div className={`text-xs ${selected ? 'text-slate-300' : 'text-slate-500'}`}>
                        {preset.sublabel}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="space-y-2">
              <span id="remote-vpd-label" className="block text-sm font-medium text-slate-900">
                Videos per day (1–5 UTC cron slots)
              </span>
              <div
                role="group"
                aria-labelledby="remote-vpd-label"
                className="grid grid-cols-5 gap-1.5 rounded-md bg-slate-100 p-1"
              >
                {([1, 2, 3, 4, 5] as const).map((count) => {
                  const active = draft.videos_per_day === count;
                  return (
                    <button
                      key={count}
                      type="button"
                      aria-pressed={active}
                      onClick={() => {
                        setDraft((prev) => ({ ...prev, videos_per_day: count }));
                        setStatusMessage('');
                      }}
                      className={`min-h-[44px] rounded text-sm font-semibold tabular-nums transition-colors ${
                        active
                          ? 'bg-white text-slate-900 shadow-sm'
                          : 'text-slate-600 hover:text-slate-900'
                      }`}
                    >
                      {count}
                    </button>
                  );
                })}
              </div>
              {fieldErrors.videos_per_day && (
                <p className="text-xs text-red-700" role="alert">
                  {fieldErrors.videos_per_day}
                </p>
              )}

              <div className="grid grid-cols-2 gap-2 pt-1 sm:grid-cols-5">
                {DAILY_CRON_SLOTS.map((slot) => {
                  const isOn = slot.slot <= draft.videos_per_day;
                  return (
                    <div
                      key={slot.slot}
                      className={`rounded-md border px-2.5 py-2 text-xs ${
                        slot.slot === 5 ? 'col-span-2 sm:col-span-1' : ''
                      } ${
                        isOn
                          ? 'border-emerald-200 bg-emerald-50/70 text-slate-900'
                          : 'border-slate-200 bg-slate-50 text-slate-400'
                      }`}
                    >
                      <div className="flex items-center justify-between font-medium">
                        <span>Slot {slot.slot}</span>
                        <span className={isOn ? 'text-[#15803D]' : 'text-slate-400'}>
                          {isOn ? 'Active' : 'Skip'}
                        </span>
                      </div>
                      <div className="mt-0.5 font-mono tabular-nums">{slot.watTime}</div>
                      <div className="font-mono text-[11px] opacity-75 tabular-nums">{slot.utcTime}</div>
                    </div>
                  );
                })}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 border-t border-slate-100 pt-5 md:grid-cols-3">
              <div className="space-y-1.5">
                <span className="block text-xs font-medium text-slate-700">
                  Notify subscribers
                </span>
                <button
                  type="button"
                  role="switch"
                  aria-checked={draft.notify_subscribers}
                  aria-label="Notify subscribers"
                  onClick={() => {
                    setDraft((prev) => ({
                      ...prev,
                      notify_subscribers: !prev.notify_subscribers,
                    }));
                    setStatusMessage('');
                  }}
                  className="flex min-h-[44px] w-full items-center justify-between rounded-md border border-slate-300 bg-white px-3.5 text-sm hover:bg-slate-50"
                >
                  <span className="font-medium text-slate-900">
                    {draft.notify_subscribers ? 'ON (Notify)' : 'OFF (Fresh Test)'}
                  </span>
                  <span
                    className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors ${
                      draft.notify_subscribers ? 'bg-[#15803D]' : 'bg-slate-300'
                    }`}
                  >
                    <span
                      className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white transition-transform ${
                        draft.notify_subscribers ? 'translate-x-[18px]' : 'translate-x-[3px]'
                      }`}
                    />
                  </span>
                </button>
                <p className="text-[11px] text-slate-500">
                  Keep OFF for Days 1–5 so YouTube tests on fresh viewers.
                </p>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="remote-voice" className="block text-xs font-medium text-slate-700">
                  Narrator voice
                </label>
                <select
                  id="remote-voice"
                  value={draft.voice}
                  onChange={(e) => {
                    setDraft((prev) => ({ ...prev, voice: e.target.value }));
                    setStatusMessage('');
                  }}
                  className="min-h-[44px] w-full rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
                >
                  {NARRATOR_VOICE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
                <p className="text-[11px] text-slate-500">
                  Auto-rotate varies Andrew, Ryan & Brian every upload.
                </p>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="remote-privacy" className="block text-xs font-medium text-slate-700">
                  Upload privacy
                </label>
                <select
                  id="remote-privacy"
                  value={draft.privacy_status}
                  onChange={(e) => {
                    setDraft((prev) => ({
                      ...prev,
                      privacy_status: e.target.value as PrivacyStatus,
                    }));
                    setStatusMessage('');
                  }}
                  className="min-h-[44px] w-full rounded-md border border-slate-300 bg-white px-3 text-sm font-mono text-slate-900 focus:border-slate-900 focus:outline-none"
                >
                  <option value="private">private (review first)</option>
                  <option value="unlisted">unlisted</option>
                  <option value="public">public</option>
                </select>
                <p className="text-[11px] text-slate-500">
                  Use private while auditing scripts & thumbnails.
                </p>
              </div>
            </div>
          </div>
        </section>

        {/* Niche & Visual Style Presets */}
        <section className="rounded-lg border border-slate-200 bg-white overflow-hidden">
          <div className="border-b border-slate-100 px-5 py-4">
            <h2 className="font-display text-base font-semibold text-slate-900">
              Niche & Visual Style Presets
            </h2>
          </div>

          <div className="p-5 space-y-4">
            <div className="flex flex-wrap gap-2">
              {NICHE_STYLE_PRESETS.map((preset) => {
                const active = draft.niche === preset.niche;
                return (
                  <button
                    key={preset.id}
                    type="button"
                    onClick={() => {
                      setDraft((prev) => ({
                        ...prev,
                        niche: preset.niche,
                        visual_style: preset.visual_style,
                        paired_cutaway_mode: preset.paired_cutaway_mode,
                      }));
                      setFieldErrors((prev) => ({ ...prev, niche: '', visual_style: '' }));
                      setStatusMessage('');
                    }}
                    className={`min-h-[38px] rounded-md border px-3 py-1.5 text-xs font-medium transition-colors ${
                      active
                        ? 'border-[#B91C1C] bg-red-50 text-[#B91C1C]'
                        : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                    }`}
                  >
                    {preset.label}
                  </button>
                );
              })}
            </div>

            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <div className="space-y-1.5">
                <label htmlFor="remote-niche" className="block text-sm font-medium text-slate-900">
                  Active niche
                </label>
                <input
                  id="remote-niche"
                  type="text"
                  value={draft.niche}
                  onChange={(e) => {
                    setDraft((prev) => ({ ...prev, niche: e.target.value }));
                    if (fieldErrors.niche) setFieldErrors((prev) => ({ ...prev, niche: '' }));
                  }}
                  className="min-h-[44px] w-full rounded-md border border-slate-300 bg-white px-3.5 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
                />
                {fieldErrors.niche && (
                  <p className="text-xs text-red-700" role="alert">
                    {fieldErrors.niche}
                  </p>
                )}
              </div>

              <div className="space-y-1.5">
                <span className="block text-sm font-medium text-slate-900">
                  Paired 3D cutaway dissolves
                </span>
                <button
                  type="button"
                  role="switch"
                  aria-checked={draft.paired_cutaway_mode}
                  aria-label="Paired 3D cutaway dissolves"
                  onClick={() => {
                    setDraft((prev) => ({
                      ...prev,
                      paired_cutaway_mode: !prev.paired_cutaway_mode,
                    }));
                    setStatusMessage('');
                  }}
                  className="flex min-h-[44px] w-full items-center justify-between rounded-md border border-slate-300 bg-white px-3.5 text-sm hover:bg-slate-50"
                >
                  <span className="font-medium text-slate-900">
                    {draft.paired_cutaway_mode ? 'Enabled (Assembled → X-Ray)' : 'Standard single-shot'}
                  </span>
                  <span
                    className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors ${
                      draft.paired_cutaway_mode ? 'bg-[#15803D]' : 'bg-slate-300'
                    }`}
                  >
                    <span
                      className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white transition-transform ${
                        draft.paired_cutaway_mode ? 'translate-x-[18px]' : 'translate-x-[3px]'
                      }`}
                    />
                  </span>
                </button>
              </div>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="remote-visual-style" className="block text-sm font-medium text-slate-900">
                Locked visual style prompt (zero text enforced)
              </label>
              <textarea
                id="remote-visual-style"
                rows={2}
                value={draft.visual_style}
                onChange={(e) => {
                  setDraft((prev) => ({ ...prev, visual_style: e.target.value }));
                  if (fieldErrors.visual_style) {
                    setFieldErrors((prev) => ({ ...prev, visual_style: '' }));
                  }
                }}
                className="w-full rounded-md border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
              />
              {fieldErrors.visual_style && (
                <p className="text-xs text-red-700" role="alert">
                  {fieldErrors.visual_style}
                </p>
              )}
            </div>
          </div>
        </section>

        {/* Custom Topic Queue */}
        <section className="rounded-lg border border-slate-200 bg-white overflow-hidden">
          <div className="border-b border-slate-100 px-5 py-4 flex items-center justify-between">
            <h2 className="font-display text-base font-semibold text-slate-900">
              Custom Topic Queue
            </h2>
            <span className="font-mono text-xs text-slate-500 tabular-nums">
              {draft.topic_queue.length} queued
            </span>
          </div>

          <div className="p-5 space-y-4">
            <div className="flex flex-col gap-2 sm:flex-row">
              <label htmlFor="new-topic-input" className="sr-only">
                Add custom video topic
              </label>
              <input
                id="new-topic-input"
                type="text"
                value={topicInput}
                onChange={(e) => setTopicInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    handleAddTopic();
                  }
                }}
                placeholder="e.g., How a Jet Engine Compresses Air at 30,000 Feet"
                className="min-h-[44px] flex-1 rounded-md border border-slate-300 bg-white px-3.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none"
              />
              <button
                type="button"
                onClick={handleAddTopic}
                className="inline-flex min-h-[44px] items-center justify-center gap-1.5 rounded-md bg-slate-900 px-4 text-sm font-medium text-white hover:bg-slate-800 shrink-0"
              >
                <Plus className="h-4 w-4" aria-hidden="true" />
                Add to Queue
              </button>
            </div>

            {draft.topic_queue.length === 0 ? (
              <div className="rounded-md border border-dashed border-slate-300 px-4 py-6 text-center text-xs text-slate-500">
                Queue is empty. On the next run, Gemini will invent a fresh non-duplicate topic using your active niche and <span className="font-mono">history.json</span>.
              </div>
            ) : (
              <ul className="divide-y divide-slate-200 rounded-md border border-slate-200">
                {draft.topic_queue.map((topic, index) => (
                  <li
                    key={`${topic}-${index}`}
                    className="flex items-center justify-between gap-3 px-3.5 py-2.5"
                  >
                    <div className="flex items-center gap-2.5 min-w-0">
                      <span className="font-mono text-xs text-slate-400 tabular-nums shrink-0">
                        #{index + 1}
                      </span>
                      <span className="text-sm text-slate-900 truncate">{topic}</span>
                    </div>

                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        disabled={index === 0}
                        aria-label={`Move '${topic}' up`}
                        onClick={() =>
                          setDraft((prev) => ({
                            ...prev,
                            topic_queue: moveTopicInQueue(prev.topic_queue, index, 'up'),
                          }))
                        }
                        className="rounded p-2 text-slate-500 hover:bg-slate-100 hover:text-slate-900 disabled:opacity-30"
                      >
                        <ArrowUp className="h-4 w-4" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        disabled={index === draft.topic_queue.length - 1}
                        aria-label={`Move '${topic}' down`}
                        onClick={() =>
                          setDraft((prev) => ({
                            ...prev,
                            topic_queue: moveTopicInQueue(prev.topic_queue, index, 'down'),
                          }))
                        }
                        className="rounded p-2 text-slate-500 hover:bg-slate-100 hover:text-slate-900 disabled:opacity-30"
                      >
                        <ArrowDown className="h-4 w-4" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        aria-label={`Remove '${topic}'`}
                        onClick={() =>
                          setDraft((prev) => ({
                            ...prev,
                            topic_queue: removeTopicAtIndex(prev.topic_queue, index),
                          }))
                        }
                        className="rounded p-2 text-slate-400 hover:bg-red-50 hover:text-red-700"
                      >
                        <Trash2 className="h-4 w-4" aria-hidden="true" />
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="flex flex-col gap-3 border-t border-slate-200 bg-slate-50/70 px-5 py-3.5 sm:flex-row sm:items-center sm:justify-between">
            <div className="text-xs text-slate-600">
              {hasUnsavedChanges ? (
                <span className="font-medium text-[#B45309]">
                  Unsaved changes — tap Save to update {meta?.syncMode === 'github' ? 'GitHub' : 'dashboard_state.json'}.
                </span>
              ) : (
                <span>
                  Target file: <span className="font-mono text-slate-800">{meta?.repo}</span> → <span className="font-mono text-slate-800">dashboard_state.json</span>
                </span>
              )}
            </div>

            <button
              type="submit"
              disabled={saving}
              className="inline-flex min-h-[44px] items-center justify-center gap-2 rounded-md bg-slate-900 px-5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-60 shrink-0"
            >
              <Save className="h-4 w-4" aria-hidden="true" />
              {saving
                ? 'Saving...'
                : meta?.syncMode === 'github'
                  ? 'Save & Sync to GitHub'
                  : 'Save dashboard_state.json'}
            </button>
          </div>
        </section>
      </form>

      {/* Manual Generate Now Card */}
      <section className="rounded-lg border border-slate-200 bg-white overflow-hidden">
        <div className="border-b border-slate-100 px-5 py-4 flex items-center justify-between gap-3">
          <div>
            <h2 className="font-display text-base font-semibold text-slate-900">
              Manual Cloud Trigger (Generate Now)
            </h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Dispatches <span className="font-mono">workflow_dispatch</span> on <span className="font-mono">{meta?.workflowFile || 'daily_video.yml'}</span> — runs immediately even if the current slot is skipped.
            </p>
          </div>
          {actionsUrl && (
            <a
              href={actionsUrl}
              target="_blank"
              rel="noreferrer"
              className="hidden sm:inline-flex items-center gap-1 text-xs font-medium text-slate-600 hover:text-slate-900 shrink-0"
            >
              Actions
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
            </a>
          )}
        </div>

        <div className="p-5 space-y-4">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-12">
            <div className="md:col-span-6 space-y-1">
              <label htmlFor="dispatch-topic-override" className="block text-xs font-medium text-slate-700">
                Optional topic override (leave blank to use queue / auto-pick)
              </label>
              <input
                id="dispatch-topic-override"
                type="text"
                value={topicOverride}
                onChange={(e) => setTopicOverride(e.target.value)}
                placeholder="One-off topic for this run"
                className="min-h-[44px] w-full rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none"
              />
            </div>

            <div className="md:col-span-3 space-y-1">
              <label htmlFor="dispatch-notify-override" className="block text-xs font-medium text-slate-700">
                Notify override
              </label>
              <select
                id="dispatch-notify-override"
                value={notifyOverride}
                onChange={(e) => setNotifyOverride(e.target.value as '' | 'true' | 'false')}
                className="min-h-[44px] w-full rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
              >
                <option value="">Use saved setting</option>
                <option value="false">Force OFF</option>
                <option value="true">Force ON</option>
              </select>
            </div>

            <div className="md:col-span-3 flex items-end">
              <button
                type="button"
                disabled={dispatching}
                onClick={() => void handleDispatch()}
                className="inline-flex min-h-[44px] w-full items-center justify-center gap-2 rounded-md bg-[#B91C1C] px-4 text-sm font-medium text-white hover:bg-[#991B1B] disabled:opacity-60"
              >
                <Rocket className="h-4 w-4" aria-hidden="true" />
                {dispatching ? 'Triggering...' : 'Generate Now'}
              </button>
            </div>
          </div>

          {dispatchError && (
            <div role="alert" className="rounded-md border border-amber-200 bg-amber-50 px-4 py-2.5 text-xs text-amber-900 leading-relaxed">
              {dispatchError}
            </div>
          )}
          {dispatchMessage && (
            <div role="status" className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-[#15803D]">
              {dispatchMessage}
            </div>
          )}
        </div>
      </section>

      {/* Runs & History */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <section className="rounded-lg border border-slate-200 bg-white overflow-hidden">
          <div className="border-b border-slate-100 px-5 py-3.5 flex items-center justify-between">
            <h2 className="font-display text-sm font-semibold text-slate-900">
              Recent GitHub Actions Runs
            </h2>
            <span className="font-mono text-xs text-slate-500 tabular-nums">{runs.length}</span>
          </div>
          {runs.length === 0 ? (
            <div className="px-5 py-8 text-center text-xs text-slate-500">
              {meta?.syncMode === 'github'
                ? 'No workflow runs found yet for this workflow.'
                : 'Connect GITHUB_TOKEN & GITHUB_REPO on Vercel to view live Actions runs.'}
            </div>
          ) : (
            <ul className="divide-y divide-slate-100">
              {runs.map((run) => {
                const outcome = run.conclusion || run.status;
                const colorClass =
                  outcome === 'success'
                    ? 'text-[#15803D]'
                    : outcome === 'failure'
                      ? 'text-red-700'
                      : 'text-[#B45309]';
                return (
                  <li key={run.id} className="flex items-center justify-between gap-3 px-5 py-3">
                    <div className="min-w-0">
                      <a
                        href={run.htmlUrl}
                        target="_blank"
                        rel="noreferrer"
                        className="text-sm font-medium text-slate-900 hover:text-[#B91C1C] truncate block"
                      >
                        Run #{run.runNumber} · {run.event}
                      </a>
                      <div className="text-[11px] text-slate-500 tabular-nums">
                        {run.createdAt ? new Date(run.createdAt).toLocaleString() : ''}
                      </div>
                    </div>
                    <span className={`text-xs font-medium capitalize shrink-0 ${colorClass}`}>
                      {outcome}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <section className="rounded-lg border border-slate-200 bg-white overflow-hidden">
          <div className="border-b border-slate-100 px-5 py-3.5 flex items-center justify-between">
            <h2 className="font-display text-sm font-semibold text-slate-900">
              Uploaded History (<span className="font-mono">history.json</span>)
            </h2>
            <span className="font-mono text-xs text-slate-500 tabular-nums">
              {meta?.historyCount ?? 0} total
            </span>
          </div>
          {!meta?.recentTitles.length ? (
            <div className="px-5 py-8 text-center text-xs text-slate-500">
              No uploaded titles recorded in <span className="font-mono">history.json</span> yet. Duplicate topics are blocked automatically once uploads begin.
            </div>
          ) : (
            <ul className="divide-y divide-slate-100">
              {meta.recentTitles.map((title, i) => (
                <li key={`${title}-${i}`} className="px-5 py-2.5 text-sm text-slate-800 truncate">
                  {title}
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      {/* Collapsible Vercel Free-Tier Setup Guide */}
      <section className="rounded-lg border border-slate-200 bg-white overflow-hidden">
        <button
          type="button"
          onClick={() => setShowSetupGuide((prev) => !prev)}
          aria-expanded={showSetupGuide}
          className="flex w-full items-center justify-between px-5 py-3.5 text-left hover:bg-slate-50"
        >
          <span className="font-display text-sm font-semibold text-slate-900">
            Free Vercel Deployment & GitHub Sync Setup (4 steps)
          </span>
          {showSetupGuide ? (
            <ChevronUp className="h-4 w-4 text-slate-500" aria-hidden="true" />
          ) : (
            <ChevronDown className="h-4 w-4 text-slate-500" aria-hidden="true" />
          )}
        </button>

        {showSetupGuide && (
          <div className="border-t border-slate-100 px-5 py-4 text-xs text-slate-600 space-y-2.5 leading-relaxed">
            <p>
              <strong className="text-slate-900">1. Push this repo to GitHub:</strong> Make sure <span className="font-mono text-slate-800">main.py</span>, <span className="font-mono text-slate-800">.github/workflows/daily_video.yml</span>, <span className="font-mono text-slate-800">dashboard_state.json</span>, <span className="font-mono text-slate-800">vercel.json</span>, and <span className="font-mono text-slate-800">api/github/*</span> are pushed to your <span className="font-mono text-slate-800">YouTube-automate-</span> repo.
            </p>
            <p>
              <strong className="text-slate-900">2. Create a Fine-Grained GitHub Token:</strong> On GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens → select only <span className="font-mono text-slate-800">YouTube-automate-</span> and grant <span className="font-mono text-slate-800">Contents: Read and write</span> and <span className="font-mono text-slate-800">Actions: Read and write</span>.
            </p>
            <p>
              <strong className="text-slate-900">3. Import into Vercel (Free Hobby Tier):</strong> Sign in with GitHub on Vercel, click Add New Project, select your repo (Vite + <span className="font-mono text-slate-800">vercel.json</span> auto-detected), and add these Environment Variables:
            </p>
            <div className="rounded bg-slate-950 p-3 font-mono text-[11px] text-slate-200 space-y-0.5 overflow-x-auto">
              <div>GITHUB_TOKEN=github_pat_...</div>
              <div>GITHUB_REPO=your-username/YouTube-automate-</div>
              <div>GITHUB_BRANCH=main</div>
              <div>GITHUB_WORKFLOW_FILE=daily_video.yml</div>
            </div>
            <p>
              <strong className="text-slate-900">4. Deploy & pin to your phone:</strong> Tap Deploy, open your <span className="font-mono text-slate-800">*.vercel.app</span> URL in Chrome/Safari on your phone, and tap <em>Add to Home Screen</em> for instant app-like control.
            </p>
          </div>
        )}
      </section>
    </div>
  );
}
