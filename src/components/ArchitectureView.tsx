import { useEffect, useState } from 'react';
import { Check, Copy, Download } from 'lucide-react';

const STAGES = [
  {
    number: '01',
    title: 'Investigative Scripting (Gemini 2.5 Flash)',
    detail:
      'Runs the exact elite YouTube Documentary Director prompt: cold-open hook in the first 15 seconds, 5 chapters (25 to 30 fast-paced scenes, 25–35 words per narration), exact 2-word visual_keyword, alternating zoom_in/zoom_out, and cycling transitions (fade, dissolve, wipeleft, smoothup). Outputs strict video_title (< 65 chars), youtube_description, tags, and chapters JSON.',
    file: 'server.ts · pipeline/generate_script.py',
  },
  {
    number: '02',
    title: 'Voiceover Synthesis (Edge-TTS)',
    detail:
      'Synthesizes natural narration audio per scene using Microsoft Edge neural voices, then probes exact millisecond durations via ffprobe to lock visuals and chapter timing.',
    file: 'pipeline/render_video.py',
  },
  {
    number: '03',
    title: 'HD Landscape Footage (Pexels Videos API)',
    detail:
      'Downloads deduplicated 16:9 HD landscape MP4 clips matching each scene’s 2-word visual_keyword with orientation filtering and width matching near 1920px.',
    file: 'pipeline/render_video.py',
  },
  {
    number: '04',
    title: 'FFmpeg Assembly (zoompan, xfade, BGM & Chapters)',
    detail:
      'Applies alternating zoom_in / zoom_out camera motion, stitches scenes with xfade + acrossfade transitions (fade, dissolve, wipeleft, smoothup), mixes low-volume background music, and outputs clickable YouTube chapter timestamps.',
    file: 'pipeline/render_video.py',
  },
  {
    number: '05',
    title: 'Private Upload & Daily Cloud Cron',
    detail:
      'Uploads finished MP4s via YouTube Data API v3 resumable insert with privacyStatus strictly set to "private". GitHub Actions executes 1 to 3 daily renders automatically using config/channel_config.json.',
    file: '.github/workflows/daily-youtube-automation.yml',
  },
];

const SECRETS = [
  { name: 'GEMINI_API_KEY', purpose: 'Generates 5-chapter documentary scripts with gemini-2.5-flash.' },
  { name: 'PEXELS_API_KEY', purpose: 'Searches and downloads 16:9 HD landscape stock video clips.' },
  { name: 'YOUTUBE_CLIENT_ID', purpose: 'Google Cloud OAuth client ID for YouTube Data API v3.' },
  { name: 'YOUTUBE_CLIENT_SECRET', purpose: 'Google Cloud OAuth client secret for token refresh.' },
  { name: 'YOUTUBE_REFRESH_TOKEN', purpose: 'Long-lived refresh token scoped to youtube.upload.' },
];

export function ArchitectureView() {
  const [markdown, setMarkdown] = useState('');
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    fetch('/api/artifacts/architecture')
      .then((res) => res.json())
      .then((data) => setMarkdown(data.content || ''))
      .catch(() => setMarkdown(''));
  }, []);

  const copyDoc = async () => {
    try {
      await navigator.clipboard.writeText(markdown);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // ignore clipboard refusal
    }
  };

  const downloadDoc = () => {
    const blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'ARCHITECTURE.md';
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-8">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="font-display text-2xl font-bold tracking-tight text-slate-900">
            Saved System Architecture
          </h1>
          <p className="mt-1.5 text-sm text-slate-600 max-w-2xl leading-relaxed">
            Canonical reference persisted in <span className="font-mono text-slate-800">ARCHITECTURE.md</span> so every script generation, render, and daily cloud run follows the exact same contract.
          </p>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={copyDoc}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
          >
            {copied ? (
              <>
                <Check className="h-3.5 w-3.5 text-[#15803D]" aria-hidden="true" />
                Copied
              </>
            ) : (
              <>
                <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                Copy Blueprint
              </>
            )}
          </button>
          <button
            type="button"
            onClick={downloadDoc}
            className="inline-flex items-center gap-1.5 rounded-md bg-slate-900 px-3 py-2 text-xs font-medium text-white hover:bg-slate-800 whitespace-nowrap"
          >
            <Download className="h-3.5 w-3.5" aria-hidden="true" />
            Download ARCHITECTURE.md
          </button>
        </div>
      </div>

      <section className="divide-y divide-slate-200 rounded-lg border border-slate-200 bg-white">
        {STAGES.map((stage) => (
          <div key={stage.number} className="grid grid-cols-1 gap-2 p-5 sm:grid-cols-12 sm:gap-6">
            <div className="sm:col-span-4">
              <div className="font-mono text-xs text-[#B91C1C] tabular-nums">{stage.number}</div>
              <h2 className="mt-1 font-display text-[15px] font-semibold text-slate-900">
                {stage.title}
              </h2>
              <div className="mt-1 font-mono text-[11px] text-slate-500">{stage.file}</div>
            </div>
            <p className="sm:col-span-8 text-sm leading-relaxed text-slate-600">{stage.detail}</p>
          </div>
        ))}
      </section>

      <section className="rounded-lg border border-slate-200 bg-white overflow-hidden">
        <div className="border-b border-slate-200 px-5 py-3.5">
          <h2 className="font-display text-sm font-semibold text-slate-900">
            Required Environment & GitHub Repository Secrets
          </h2>
          <p className="text-xs text-slate-500 mt-0.5">
            Configure these in your server environment or GitHub Actions Secrets panel. Secrets are never entered into browser UI forms.
          </p>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-sm">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50/60 text-xs font-medium text-slate-500">
                <th className="px-5 py-2.5 w-60">Secret Name</th>
                <th className="px-5 py-2.5">Purpose</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {SECRETS.map((sec) => (
                <tr key={sec.name}>
                  <td className="px-5 py-3 font-mono text-xs font-medium text-slate-900">
                    {sec.name}
                  </td>
                  <td className="px-5 py-3 text-xs text-slate-600">{sec.purpose}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
