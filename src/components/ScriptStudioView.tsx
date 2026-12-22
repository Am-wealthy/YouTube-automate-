import { useEffect, useState } from 'react';
import { Check, Copy, Download, Play } from 'lucide-react';
import type {
  CameraMotion,
  DocumentaryScript,
  SceneItem,
  TransitionType,
} from '../types/studio.ts';
import {
  ALLOWED_MOTIONS,
  ALLOWED_TRANSITIONS,
  buildYoutubeDescription,
  calculateChapterTimestamps,
  countTotalScenes,
  countWords,
  estimateSceneDurationSec,
  formatDurationCompact,
  normalizeTwoWordKeyword,
  sanitizeCsvOrFilename,
  toExportDocumentaryJson,
} from '../utils/studioLogic.ts';

interface ScriptStudioViewProps {
  scripts: DocumentaryScript[];
  selectedScriptId: string | null;
  onSelectScript: (id: string) => void;
  xfadeDurationSec: number;
  onSaveScript: (script: DocumentaryScript) => Promise<void>;
  onTriggerDryRun: (scriptId: string) => Promise<void>;
  onOpenGenerateModal: () => void;
}

type StudioSubView = 'storyboard' | 'chapters' | 'json';

export function ScriptStudioView({
  scripts,
  selectedScriptId,
  onSelectScript,
  xfadeDurationSec,
  onSaveScript,
  onTriggerDryRun,
  onOpenGenerateModal,
}: ScriptStudioViewProps) {
  const activeScript = scripts.find((s) => s.id === selectedScriptId) ?? scripts[0] ?? null;

  const [draft, setDraft] = useState<DocumentaryScript | null>(activeScript);
  const [chapterIdx, setChapterIdx] = useState(0);
  const [subView, setSubView] = useState<StudioSubView>('storyboard');
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [errorMsg, setErrorMsg] = useState('');
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  useEffect(() => {
    setDraft(activeScript ? structuredClone(activeScript) : null);
    setChapterIdx(0);
    setDirty(false);
    setFeedback('');
    setErrorMsg('');
  }, [activeScript?.id]);

  if (!draft) {
    return (
      <div className="rounded-lg border border-dashed border-slate-300 bg-white px-6 py-16 text-center">
        <h2 className="font-display text-lg font-semibold text-slate-900">No scripts available</h2>
        <p className="mt-1 text-sm text-slate-500">
          Generate a 5-chapter documentary script with Gemini 2.5 Flash to inspect scenes and chapter timestamps.
        </p>
        <button
          type="button"
          onClick={onOpenGenerateModal}
          className="mt-5 rounded-md bg-[#B91C1C] px-4 py-2 text-sm font-medium text-white hover:bg-[#991B1B]"
        >
          Generate Script
        </button>
      </div>
    );
  }

  const timeline = calculateChapterTimestamps(draft.chapters, xfadeDurationSec);
  const totalScenes = countTotalScenes(draft);
  const totalWords = draft.chapters.reduce(
    (sum, ch) => sum + ch.scenes.reduce((s, sc) => s + countWords(sc.narration), 0),
    0
  );
  const currentChapter = draft.chapters[chapterIdx] ?? draft.chapters[0];
  const youtubeDesc = buildYoutubeDescription(draft, xfadeDurationSec);
  const purePayload = toExportDocumentaryJson(draft);
  const rawJson = JSON.stringify(purePayload, null, 2);

  const updateScene = <K extends keyof SceneItem>(
    cIdx: number,
    sIdx: number,
    key: K,
    value: SceneItem[K]
  ) => {
    setDraft((prev) => {
      if (!prev) return prev;
      const next = structuredClone(prev);
      next.chapters[cIdx].scenes[sIdx][key] = value;
      return next;
    });
    setDirty(true);
    setFeedback('');
  };

  const handleSave = async () => {
    setSaving(true);
    setErrorMsg('');
    setFeedback('');
    try {
      const normalized = structuredClone(draft);
      normalized.chapters.forEach((ch) => {
        ch.scenes.forEach((sc) => {
          sc.visual_keyword = normalizeTwoWordKeyword(sc.visual_keyword);
        });
      });
      await onSaveScript(normalized);
      setDraft(normalized);
      setDirty(false);
      setFeedback('Storyboard changes saved.');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Could not save script changes.');
    } finally {
      setSaving(false);
    }
  };

  const copyText = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey(null), 1800);
    } catch {
      setErrorMsg('Clipboard access was denied by the browser.');
    }
  };

  const downloadJson = () => {
    const blob = new Blob([rawJson], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${sanitizeCsvOrFilename(draft.video_title)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
        <div className="space-y-1.5 min-w-0">
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
            <span>{draft.niche}</span>
            <span aria-hidden="true">·</span>
            <span className="font-mono">{draft.model}</span>
            <span aria-hidden="true">·</span>
            <span className="tabular-nums">{draft.chapters.length} chapters</span>
            <span aria-hidden="true">·</span>
            <span className="tabular-nums">{totalScenes} scenes</span>
            <span aria-hidden="true">·</span>
            <span className="tabular-nums">{totalWords.toLocaleString()} words</span>
            <span aria-hidden="true">·</span>
            <span className="font-mono tabular-nums">
              {formatDurationCompact(timeline.totalDurationSec)}
            </span>
          </div>
          <h1 className="font-display text-2xl font-bold tracking-tight text-slate-900">
            {draft.video_title}
          </h1>
          <div className="text-xs text-slate-500 tabular-nums">
            Title length: {draft.video_title.length}/65 chars
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <select
            aria-label="Select documentary script"
            value={draft.id}
            onChange={(e) => onSelectScript(e.target.value)}
            className="max-w-[260px] rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
          >
            {scripts.map((s) => (
              <option key={s.id} value={s.id}>
                {s.video_title}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={() => onTriggerDryRun(draft.id)}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 whitespace-nowrap shrink-0"
          >
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            Validate Dry-Run
          </button>

          {dirty && (
            <button
              type="button"
              onClick={handleSave}
              disabled={saving}
              className="rounded-md bg-slate-900 px-3.5 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-60 whitespace-nowrap shrink-0"
            >
              {saving ? 'Saving...' : 'Save Changes'}
            </button>
          )}
        </div>
      </div>

      {(feedback || errorMsg) && (
        <div
          role={errorMsg ? 'alert' : 'status'}
          className={`rounded-md border px-4 py-2.5 text-sm ${
            errorMsg
              ? 'border-red-200 bg-red-50 text-red-800'
              : 'border-emerald-200 bg-emerald-50 text-[#15803D]'
          }`}
        >
          {errorMsg || feedback}
        </div>
      )}

      <div className="flex items-center justify-between gap-4 border-b border-slate-200">
        <div role="tablist" aria-label="Script view modes" className="flex items-center gap-6">
          {(
            [
              { id: 'storyboard', label: 'Storyboard & Scenes' },
              { id: 'chapters', label: 'YouTube Chapters' },
              { id: 'json', label: 'Exact FFmpeg JSON' },
            ] as const
          ).map((tab) => {
            const active = subView === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setSubView(tab.id)}
                className={`relative pb-3 text-sm font-medium transition-colors whitespace-nowrap shrink-0 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-900 ${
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
      </div>

      {subView === 'storyboard' && (
        <div className="space-y-5">
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5">
            {draft.chapters.map((chapter, idx) => {
              const stamp = timeline.chapters[idx];
              const active = idx === chapterIdx;
              return (
                <button
                  key={chapter.chapter_number}
                  type="button"
                  onClick={() => setChapterIdx(idx)}
                  aria-pressed={active}
                  className={`rounded-md border px-3.5 py-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#B91C1C] ${
                    active
                      ? 'border-slate-900 bg-slate-900 text-white'
                      : 'border-slate-200 bg-white text-slate-900 hover:border-slate-300 hover:bg-slate-50'
                  }`}
                >
                  <div
                    className={`flex items-center justify-between text-xs font-mono tabular-nums ${
                      active ? 'text-slate-300' : 'text-slate-500'
                    }`}
                  >
                    <span>Chapter {chapter.chapter_number}</span>
                    <span>{stamp?.timestamp ?? '00:00'}</span>
                  </div>
                  <div className="mt-1 text-xs font-medium line-clamp-1">{chapter.chapter_title}</div>
                  <div
                    className={`mt-1 text-[11px] tabular-nums ${
                      active ? 'text-slate-300' : 'text-slate-500'
                    }`}
                  >
                    {chapter.scenes.length} scenes
                  </div>
                </button>
              );
            })}
          </div>

          <div className="rounded-lg border border-slate-200 bg-white overflow-hidden">
            <div className="border-b border-slate-200 px-5 py-4 bg-slate-50/60 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <h2 className="font-display text-base font-semibold text-slate-900">
                Chapter {currentChapter.chapter_number}: {currentChapter.chapter_title}
              </h2>
              <div className="text-xs text-slate-500">
                Target pacing: 25–35 words (~8–11s) · alternating zoom_in / zoom_out
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-slate-200 bg-white text-xs font-medium text-slate-500">
                    <th className="px-4 py-3 w-14">Scene</th>
                    <th className="px-4 py-3 min-w-[300px]">Voiceover Narration</th>
                    <th className="px-4 py-3 w-52">visual_keyword</th>
                    <th className="px-4 py-3 w-36">camera_motion</th>
                    <th className="px-4 py-3 w-36">transition</th>
                    <th className="px-4 py-3 w-24 text-right">Words / Sec</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 text-sm">
                  {currentChapter.scenes.map((scene, sIdx) => {
                    const words = countWords(scene.narration);
                    const estSec = estimateSceneDurationSec(scene.narration);
                    const inTargetRange = words >= 25 && words <= 35;
                    return (
                      <tr key={scene.scene_number} className="align-top hover:bg-slate-50/40">
                        <td className="px-4 py-3 font-mono text-xs text-slate-500 tabular-nums">
                          {currentChapter.chapter_number}.{scene.scene_number}
                        </td>
                        <td className="px-4 py-3">
                          <textarea
                            aria-label={`Chapter ${currentChapter.chapter_number} scene ${scene.scene_number} narration`}
                            value={scene.narration}
                            rows={3}
                            onChange={(e) => updateScene(chapterIdx, sIdx, 'narration', e.target.value)}
                            className="w-full resize-y rounded border border-transparent bg-transparent px-1.5 py-1 text-[13px] leading-relaxed text-slate-800 hover:border-slate-200 focus:border-slate-400 focus:bg-white focus:outline-none"
                          />
                        </td>
                        <td className="px-4 py-3">
                          <input
                            type="text"
                            aria-label={`Chapter ${currentChapter.chapter_number} scene ${scene.scene_number} visual keyword`}
                            value={scene.visual_keyword}
                            onChange={(e) => updateScene(chapterIdx, sIdx, 'visual_keyword', e.target.value)}
                            onBlur={(e) =>
                              updateScene(
                                chapterIdx,
                                sIdx,
                                'visual_keyword',
                                normalizeTwoWordKeyword(e.target.value)
                              )
                            }
                            className="w-full rounded border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-xs text-slate-800 focus:border-slate-900 focus:outline-none"
                          />
                        </td>
                        <td className="px-4 py-3">
                          <select
                            aria-label={`Chapter ${currentChapter.chapter_number} scene ${scene.scene_number} camera motion`}
                            value={scene.camera_motion}
                            onChange={(e) =>
                              updateScene(
                                chapterIdx,
                                sIdx,
                                'camera_motion',
                                e.target.value as CameraMotion
                              )
                            }
                            className="w-full rounded border border-slate-200 bg-white px-2 py-1.5 font-mono text-xs text-slate-800 focus:border-slate-900 focus:outline-none"
                          >
                            {ALLOWED_MOTIONS.map((m) => (
                              <option key={m} value={m}>
                                {m}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td className="px-4 py-3">
                          <select
                            aria-label={`Chapter ${currentChapter.chapter_number} scene ${scene.scene_number} transition`}
                            value={scene.transition}
                            onChange={(e) =>
                              updateScene(
                                chapterIdx,
                                sIdx,
                                'transition',
                                e.target.value as TransitionType
                              )
                            }
                            className="w-full rounded border border-slate-200 bg-white px-2 py-1.5 font-mono text-xs text-slate-800 focus:border-slate-900 focus:outline-none"
                          >
                            {ALLOWED_TRANSITIONS.map((t) => (
                              <option key={t} value={t}>
                                {t}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td className="px-4 py-3 text-right font-mono text-xs tabular-nums">
                          <div className={inTargetRange ? 'text-[#15803D] font-medium' : 'text-[#B45309] font-medium'}>
                            {words}w
                          </div>
                          <div className="text-slate-500 mt-0.5">~{estSec}s</div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {subView === 'chapters' && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          <div className="lg:col-span-5 rounded-lg border border-slate-200 bg-white">
            <div className="border-b border-slate-200 px-5 py-3.5">
              <h2 className="font-display text-sm font-semibold text-slate-900">
                Clickable YouTube Chapter Markers
              </h2>
              <p className="mt-0.5 text-xs text-slate-500">
                Adjusted for {xfadeDurationSec.toFixed(2)}s FFmpeg xfade overlaps.
              </p>
            </div>
            <div className="divide-y divide-slate-100">
              {timeline.chapters.map((ch) => (
                <div key={ch.chapter_number} className="flex items-start gap-4 px-5 py-3.5">
                  <span className="font-mono text-sm font-medium text-[#B91C1C] tabular-nums w-14 shrink-0">
                    {ch.timestamp}
                  </span>
                  <div className="min-w-0">
                    <div className="text-sm font-medium text-slate-900">{ch.chapter_title}</div>
                    <div className="text-xs text-slate-500 tabular-nums mt-0.5">
                      {ch.sceneCount} scenes · {formatDurationCompact(ch.durationSeconds)}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="lg:col-span-7 rounded-lg border border-slate-200 bg-white flex flex-col">
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
              <h2 className="font-display text-sm font-semibold text-slate-900">
                Upload Description Preview
              </h2>
              <button
                type="button"
                onClick={() => copyText('desc', youtubeDesc)}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
              >
                {copiedKey === 'desc' ? (
                  <>
                    <Check className="h-3.5 w-3.5 text-[#15803D]" aria-hidden="true" />
                    Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                    Copy Description
                  </>
                )}
              </button>
            </div>
            <pre className="p-5 font-mono text-xs leading-relaxed text-slate-800 whitespace-pre-wrap flex-1">
              {youtubeDesc}
            </pre>
            <div className="border-t border-slate-100 px-5 py-3 text-xs text-slate-500">
              Tags: {draft.tags.join(' · ')}
            </div>
          </div>
        </div>
      )}

      {subView === 'json' && (
        <div className="rounded-lg border border-slate-200 bg-white overflow-hidden">
          <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
            <div>
              <h2 className="font-display text-sm font-semibold text-slate-900">
                Exact FFmpeg Documentary JSON
              </h2>
              <p className="text-xs text-slate-500">
                Pure schema (<span className="font-mono">video_title</span>, <span className="font-mono">youtube_description</span>, <span className="font-mono">tags</span>, <span className="font-mono">chapters</span>) ready for <span className="font-mono">render_video.py</span>.
              </p>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => copyText('json', rawJson)}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
              >
                {copiedKey === 'json' ? (
                  <>
                    <Check className="h-3.5 w-3.5 text-[#15803D]" aria-hidden="true" />
                    Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                    Copy JSON
                  </>
                )}
              </button>
              <button
                type="button"
                onClick={downloadJson}
                className="inline-flex items-center gap-1.5 rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 whitespace-nowrap"
              >
                <Download className="h-3.5 w-3.5" aria-hidden="true" />
                Download
              </button>
            </div>
          </div>
          <pre className="max-h-[540px] overflow-auto bg-slate-950 p-5 font-mono text-xs leading-relaxed text-slate-200">
            {rawJson}
          </pre>
        </div>
      )}
    </div>
  );
}
