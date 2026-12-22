import { useEffect, useState } from 'react';
import { ArrowRight, Check, Film, Search, Trash2 } from 'lucide-react';
import type { ChannelConfig, DocumentaryScript } from '../types/studio.ts';
import {
  buildDailyCronExpression,
  calculateChapterTimestamps,
  countTotalScenes,
  formatDurationCompact,
  validateChannelConfigInput,
} from '../utils/studioLogic.ts';

interface OverviewViewProps {
  config: ChannelConfig;
  scripts: DocumentaryScript[];
  onSaveConfig: (next: Partial<ChannelConfig>) => Promise<void>;
  onOpenScript: (scriptId: string) => void;
  onDeleteScript: (scriptId: string) => Promise<void>;
  onOpenGenerateModal: () => void;
}

const VOICE_OPTIONS = [
  { value: 'en-US-AndrewMultilingualNeural', label: 'Andrew (US Baritone)' },
  { value: 'en-US-AvaMultilingualNeural', label: 'Ava (US Narrative)' },
  { value: 'en-GB-RyanNeural', label: 'Ryan (UK Editorial)' },
  { value: 'en-GB-SoniaNeural', label: 'Sonia (UK Documentary)' },
];

export function OverviewView({
  config,
  scripts,
  onSaveConfig,
  onOpenScript,
  onDeleteScript,
  onOpenGenerateModal,
}: OverviewViewProps) {
  const [niche, setNiche] = useState(config.niche);
  const [videosPerDay, setVideosPerDay] = useState<1 | 2 | 3>(config.videosPerDay);
  const [autoScheduleEnabled, setAutoScheduleEnabled] = useState(config.autoScheduleEnabled);
  const [dailyRunUtcHour, setDailyRunUtcHour] = useState(config.dailyRunUtcHour);
  const [voice, setVoice] = useState(config.voice);
  const [bgmVolume, setBgmVolume] = useState(config.bgmVolume);
  const [xfadeDurationSec, setXfadeDurationSec] = useState(config.xfadeDurationSec);

  const [saving, setSaving] = useState(false);
  const [saveMessage, setSaveMessage] = useState('');
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [searchQuery, setSearchQuery] = useState('');
  const [pendingDeleteId, setPendingDeleteId] = useState<string | null>(null);

  useEffect(() => {
    setNiche(config.niche);
    setVideosPerDay(config.videosPerDay);
    setAutoScheduleEnabled(config.autoScheduleEnabled);
    setDailyRunUtcHour(config.dailyRunUtcHour);
    setVoice(config.voice);
    setBgmVolume(config.bgmVolume);
    setXfadeDurationSec(config.xfadeDurationSec);
  }, [config]);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaveMessage('');
    const candidate = {
      niche,
      videosPerDay,
      autoScheduleEnabled,
      dailyRunUtcHour,
      voice,
      bgmVolume,
      xfadeDurationSec,
      categoryId: config.categoryId,
    };
    const check = validateChannelConfigInput(candidate);
    if (!check.valid) {
      setFieldErrors(check.errors);
      return;
    }
    setFieldErrors({});
    setSaving(true);
    try {
      await onSaveConfig(check.normalized ?? candidate);
      setSaveMessage('Channel automation settings saved to config/channel_config.json.');
    } catch (err) {
      setFieldErrors({ form: err instanceof Error ? err.message : 'Failed to save configuration.' });
    } finally {
      setSaving(false);
    }
  };

  const filteredScripts = scripts.filter((script) => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return true;
    return (
      script.video_title.toLowerCase().includes(q) ||
      script.niche.toLowerCase().includes(q) ||
      script.tags.some((t) => t.toLowerCase().includes(q))
    );
  });

  const cronExpr = buildDailyCronExpression(dailyRunUtcHour);

  return (
    <div className="space-y-10">
      <section className="space-y-6">
        <div className="flex flex-col gap-2 md:flex-row md:items-end md:justify-between">
          <div>
            <h1 className="font-display text-2xl font-bold tracking-tight text-slate-900">
              Channel Automation Studio
            </h1>
            <p className="mt-1.5 text-sm text-slate-600 max-w-2xl leading-relaxed">
              Configure your documentary niche, daily publishing target, and GitHub Actions cloud schedule. All uploads stay set to private for quality review before going live.
            </p>
          </div>
          <div className="text-xs text-slate-500 font-mono tabular-nums whitespace-nowrap shrink-0">
            Cron {cronExpr} UTC
          </div>
        </div>

        <form
          onSubmit={handleSave}
          noValidate
          className="rounded-lg border border-slate-200 bg-white"
        >
          <div className="p-6 space-y-6">
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
              <div className="lg:col-span-6 space-y-2">
                <label htmlFor="channel-niche" className="block text-sm font-medium text-slate-900">
                  Channel niche
                </label>
                <input
                  id="channel-niche"
                  type="text"
                  value={niche}
                  onChange={(e) => {
                    setNiche(e.target.value);
                    if (fieldErrors.niche) {
                      setFieldErrors((prev) => ({ ...prev, niche: '' }));
                    }
                  }}
                  placeholder="e.g., Business, Technology & Wealth Psychology"
                  className="w-full rounded-md border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none focus:ring-1 focus:ring-slate-900"
                />
                {fieldErrors.niche ? (
                  <p className="text-xs text-red-700" role="alert">
                    {fieldErrors.niche}
                  </p>
                ) : (
                  <p className="text-xs text-slate-500">
                    Used by Gemini 2.5 Flash to plan 5-chapter documentary scripts with 25+ scenes.
                  </p>
                )}
              </div>

              <div className="lg:col-span-3 space-y-2">
                <span id="videos-per-day-label" className="block text-sm font-medium text-slate-900">
                  Videos per day
                </span>
                <div
                  role="group"
                  aria-labelledby="videos-per-day-label"
                  className="grid grid-cols-3 gap-1 rounded-md bg-slate-100 p-1"
                >
                  {([1, 2, 3] as const).map((count) => {
                    const active = videosPerDay === count;
                    return (
                      <button
                        key={count}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setVideosPerDay(count)}
                        className={`rounded py-2 text-sm font-medium tabular-nums transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-slate-900 ${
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
                <p className="text-xs text-slate-500">Limit of 1 to 3 daily cloud renders.</p>
              </div>

              <div className="lg:col-span-3 space-y-2">
                <span className="block text-sm font-medium text-slate-900">
                  Automatic daily scheduling
                </span>
                <button
                  type="button"
                  role="switch"
                  aria-checked={autoScheduleEnabled}
                  aria-label="Automatic daily scheduling"
                  onClick={() => setAutoScheduleEnabled((prev) => !prev)}
                  className="flex h-[42px] w-full items-center justify-between rounded-md border border-slate-300 bg-white px-3.5 text-sm transition-colors hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#B91C1C]"
                >
                  <span className="font-medium text-slate-900">
                    {autoScheduleEnabled ? 'Enabled' : 'Disabled'}
                  </span>
                  <span
                    className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors ${
                      autoScheduleEnabled ? 'bg-[#15803D]' : 'bg-slate-300'
                    }`}
                  >
                    <span
                      className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white transition-transform ${
                        autoScheduleEnabled ? 'translate-x-[18px]' : 'translate-x-[3px]'
                      }`}
                    />
                  </span>
                </button>
                <p className="text-xs text-slate-500">
                  Controls daily GitHub Actions cron.
                </p>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-6 border-t border-slate-100 pt-6 md:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1.5">
                <label htmlFor="edge-tts-voice" className="block text-xs font-medium text-slate-700">
                  Edge-TTS voiceover
                </label>
                <select
                  id="edge-tts-voice"
                  value={voice}
                  onChange={(e) => setVoice(e.target.value)}
                  className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
                >
                  {VOICE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="daily-utc-hour" className="block text-xs font-medium text-slate-700">
                  Daily run hour (UTC)
                </label>
                <select
                  id="daily-utc-hour"
                  value={dailyRunUtcHour}
                  onChange={(e) => setDailyRunUtcHour(Number(e.target.value))}
                  className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 tabular-nums focus:border-slate-900 focus:outline-none"
                >
                  {Array.from({ length: 24 }, (_, hour) => (
                    <option key={hour} value={hour}>
                      {String(hour).padStart(2, '0')}:00 UTC
                    </option>
                  ))}
                </select>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="bgm-volume" className="block text-xs font-medium text-slate-700">
                  Background music volume
                </label>
                <div className="flex items-center gap-3 pt-1.5">
                  <input
                    id="bgm-volume"
                    type="range"
                    min="0"
                    max="0.25"
                    step="0.01"
                    value={bgmVolume}
                    onChange={(e) => setBgmVolume(Number(e.target.value))}
                    className="w-full accent-slate-900"
                  />
                  <span className="w-10 text-right font-mono text-xs text-slate-700 tabular-nums">
                    {Math.round(bgmVolume * 100)}%
                  </span>
                </div>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="xfade-duration" className="block text-xs font-medium text-slate-700">
                  Transition overlap (xfade)
                </label>
                <select
                  id="xfade-duration"
                  value={xfadeDurationSec}
                  onChange={(e) => setXfadeDurationSec(Number(e.target.value))}
                  className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 tabular-nums focus:border-slate-900 focus:outline-none"
                >
                  <option value={0.5}>0.50 seconds</option>
                  <option value={0.75}>0.75 seconds</option>
                  <option value={1.0}>1.00 second</option>
                  <option value={1.25}>1.25 seconds</option>
                </select>
              </div>
            </div>
          </div>

          <div className="flex flex-col gap-3 border-t border-slate-200 bg-slate-50/70 px-6 py-3.5 sm:flex-row sm:items-center sm:justify-between rounded-b-lg">
            <div className="text-xs text-slate-600">
              {fieldErrors.form ? (
                <span className="text-red-700 font-medium" role="alert">
                  {fieldErrors.form}
                </span>
              ) : saveMessage ? (
                <span className="inline-flex items-center gap-1.5 text-[#15803D] font-medium" role="status">
                  <Check className="h-3.5 w-3.5" aria-hidden="true" />
                  {saveMessage}
                </span>
              ) : (
                <span>
                  Writes directly to <span className="font-mono text-slate-700">config/channel_config.json</span> for cloud runs.
                </span>
              )}
            </div>

            <button
              type="submit"
              disabled={saving}
              className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-slate-800 disabled:opacity-60 whitespace-nowrap shrink-0 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-900"
            >
              {saving ? 'Saving...' : 'Save Settings'}
            </button>
          </div>
        </form>

        <div className="grid grid-cols-2 gap-y-5 gap-x-8 border-y border-slate-200 py-5 lg:grid-cols-4">
          <div>
            <div className="text-xs text-slate-500">Active niche</div>
            <div className="mt-1 text-sm font-semibold text-slate-900 truncate">{config.niche}</div>
          </div>
          <div>
            <div className="text-xs text-slate-500">Daily output</div>
            <div className="mt-1 text-sm font-semibold text-slate-900 tabular-nums">
              {config.videosPerDay} {config.videosPerDay === 1 ? 'video' : 'videos'} / day
            </div>
          </div>
          <div>
            <div className="text-xs text-slate-500">Daily schedule</div>
            <div className="mt-1 text-sm font-semibold text-slate-900">
              {config.autoScheduleEnabled ? `Active at ${String(config.dailyRunUtcHour).padStart(2, '0')}:00 UTC` : 'Paused'}
            </div>
          </div>
          <div>
            <div className="text-xs text-slate-500">YouTube upload policy</div>
            <div className="mt-1 text-sm font-semibold text-slate-900 font-mono">private</div>
          </div>
        </div>
      </section>

      <section className="space-y-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="font-display text-lg font-semibold text-slate-900">
              Documentary Library
            </h2>
            <p className="text-xs text-slate-500 mt-0.5">
              5-chapter structured scripts ready for Edge-TTS narration, Pexels 16:9 clips, and FFmpeg assembly.
            </p>
          </div>

          <div className="relative w-full sm:w-64">
            <Search
              className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400"
              aria-hidden="true"
            />
            <input
              type="search"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search title or niche"
              aria-label="Search documentary scripts"
              className="w-full rounded-md border border-slate-300 bg-white pl-9 pr-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none"
            />
          </div>
        </div>

        {filteredScripts.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-300 bg-white px-6 py-12 text-center">
            <p className="text-sm font-medium text-slate-900">
              {scripts.length === 0 ? 'No documentary scripts generated yet.' : 'No scripts match that search.'}
            </p>
            <p className="mt-1 text-xs text-slate-500">
              {scripts.length === 0
                ? 'Generate your first 5-chapter script using Gemini 2.5 Flash.'
                : 'Clear your search filter or generate a new script.'}
            </p>
            {scripts.length === 0 && (
              <button
                type="button"
                onClick={onOpenGenerateModal}
                className="mt-4 rounded-md bg-[#B91C1C] px-4 py-2 text-sm font-medium text-white hover:bg-[#991B1B]"
              >
                Generate First Script
              </button>
            )}
          </div>
        ) : (
          <div className="divide-y divide-slate-200 rounded-lg border border-slate-200 bg-white">
            {filteredScripts.map((script) => {
              const totalScenes = countTotalScenes(script);
              const { totalDurationSec } = calculateChapterTimestamps(
                script.chapters,
                config.xfadeDurationSec
              );
              const isConfirming = pendingDeleteId === script.id;

              return (
                <div
                  key={script.id}
                  className="flex flex-col gap-4 p-4 sm:flex-row sm:items-center sm:justify-between hover:bg-slate-50/70 transition-colors"
                >
                  <div className="flex items-start gap-4 min-w-0">
                    <div className="relative h-[68px] w-[120px] shrink-0 overflow-hidden rounded bg-slate-900">
                      {script.thumbnailUrl ? (
                        <img
                          src={script.thumbnailUrl}
                          alt={script.video_title}
                          referrerPolicy="no-referrer"
                          className="h-full w-full object-cover"
                        />
                      ) : (
                        <div className="flex h-full w-full items-center justify-center bg-gradient-to-br from-slate-800 to-slate-950 text-slate-400">
                          <Film className="h-5 w-5" aria-hidden="true" />
                        </div>
                      )}
                    </div>

                    <div className="min-w-0 space-y-1">
                      <button
                        type="button"
                        onClick={() => onOpenScript(script.id)}
                        className="text-left font-display text-[15px] font-semibold text-slate-900 hover:text-[#B91C1C] transition-colors line-clamp-1 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#B91C1C]"
                      >
                        {script.video_title}
                      </button>
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-slate-500">
                        <span>{script.niche}</span>
                        <span aria-hidden="true">·</span>
                        <span className="tabular-nums">{script.chapters.length} chapters</span>
                        <span aria-hidden="true">·</span>
                        <span className="tabular-nums">{totalScenes} scenes</span>
                        <span aria-hidden="true">·</span>
                        <span className="font-mono tabular-nums">
                          {formatDurationCompact(totalDurationSec)}
                        </span>
                      </div>
                      <p className="text-xs text-slate-500 line-clamp-1 max-w-2xl">
                        {script.youtube_description.split('\n')[0]}
                      </p>
                    </div>
                  </div>

                  <div className="flex items-center gap-2 shrink-0 sm:ml-4">
                    <button
                      type="button"
                      onClick={() => onOpenScript(script.id)}
                      className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 hover:text-slate-900 whitespace-nowrap shrink-0"
                    >
                      Open Storyboard
                      <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>

                    {isConfirming ? (
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={async () => {
                            await onDeleteScript(script.id);
                            setPendingDeleteId(null);
                          }}
                          className="rounded-md bg-red-700 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-red-800 whitespace-nowrap"
                        >
                          Confirm
                        </button>
                        <button
                          type="button"
                          onClick={() => setPendingDeleteId(null)}
                          className="rounded-md px-2 py-1.5 text-xs font-medium text-slate-600 hover:text-slate-900 whitespace-nowrap"
                        >
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        aria-label={`Delete '${script.video_title}'`}
                        onClick={() => setPendingDeleteId(script.id)}
                        className="rounded-md p-2 text-slate-400 hover:bg-slate-100 hover:text-red-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-red-700"
                      >
                        <Trash2 className="h-4 w-4" aria-hidden="true" />
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
