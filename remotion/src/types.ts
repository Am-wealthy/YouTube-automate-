import {staticFile} from 'remotion';

export interface CalloutCircle {
  x: number; // normalized 0..1 from left
  y: number; // normalized 0..1 from top
  radius: number; // normalized fraction of frame width (e.g. 0.08)
}

export interface WordTiming {
  text: string;
  startSec: number;
  endSec: number;
}

export interface BlokwiseBeat {
  id: number;
  stage?: string;
  domain?: string;
  required_entity?: string;
  forbidden_domains?: string[];
  durationSec: number;
  durationFrames?: number;
  startSec?: number;
  titleEndSec?: number;
  min_duration_sec?: number;
  attemptNumber: number;
  entryNumber?: number;
  badgeLabel?: string;
  stageTitle: string;
  anchorPhrase: string;
  narration: string;
  caption_text?: string;
  onScreenVisual?: string;
  onScreenText?: string;
  on_screen_caption?: string;
  visualQuery?: string;
  visual_query?: string;
  fallbackVisual?: string;
  fallback_visual?: string;
  matchCheck?: string;
  musicCue?: string;
  sfxTag?: string;
  words?: WordTiming[];
  mediaType: 'video' | 'image';
  mediaUrl: string;
  mediaSource?: string;
  flowPrompt?: string;
  statusStamp?: string;
  callouts?: CalloutCircle[];
  cameraMotion?: 'zoom_in_slow' | 'zoom_out_slow' | 'pan_left' | 'pan_right' | 'shake_intense';
  overlay?: 'embers_fire' | 'fog_mist' | 'dust_particles' | 'rain_storm' | 'light_rays' | 'none';
  sfxUrl?: string;
}

export interface ShortVisualStyle {
  id?: string;
  accentColor?: string;
  accentTextColor?: string;
  surfaceColor?: string;
  bgColor?: string;
  hudLayout?: 'dual_pill' | 'editorial_bar' | 'underline_header' | 'minimal_tag' | 'corner_badge' | 'bracket_header';
  progressStyle?: 'segmented' | 'thin_line' | 'dots';
  captionStyle?: 'karaoke_pop' | 'boxed_active' | 'clean_glow' | 'pill_highlight';
  captionBottom?: number;
  captionFontSize?: number;
  captionUppercase?: boolean;
  stampAngleDeg?: number;
  stampSide?: 'left' | 'right';
  scrimTint?: string;
  calloutColor?: string;
  motionMode?: 'zoom_alt' | 'pan_drift' | 'zoom_push';
}

export type BlokwiseShortManifest = {
  title: string;
  primaryNiche?: string;
  domain?: string;
  required_entity?: string;
  mainSubject?: string;
  forbidden_domains?: string[];
  chosenTopic?: string;
  thumbnailIdea?: string;
  hookLine?: string;
  endingTakeaway?: string;
  commentPrompt?: string;
  loopBridge?: string;
  hashtags?: string[];
  voiceUrl: string;
  musicUrl: string;
  visualStyle?: ShortVisualStyle;
  titleEndSec?: number;
  beats: BlokwiseBeat[];
};

export const SHORT_WIDTH = 1080;
export const SHORT_HEIGHT = 1920;
export const SHORT_FPS = 30;
export const SHORT_MAX_SEC = 59;
export const SHORT_MAX_FRAMES = SHORT_FPS * SHORT_MAX_SEC;

export function getBeatDurationInFrames(durationSec: number, fps: number = SHORT_FPS): number {
  const safe = Number.isFinite(durationSec) && durationSec > 0 ? durationSec : 4.5;
  return Math.max(15, Math.round(safe * fps));
}

export function getClampedTotalFrames(
  beats: BlokwiseBeat[] | undefined,
  fps: number = SHORT_FPS,
): number {
  if (!Array.isArray(beats) || beats.length === 0) {
    return fps * 10;
  }
  const sum = beats.reduce((acc, b) => {
    const exact = typeof b.durationFrames === 'number' && Number.isFinite(b.durationFrames) && b.durationFrames > 0
      ? Math.round(b.durationFrames)
      : getBeatDurationInFrames(b.durationSec, fps);
    return acc + exact;
  }, 0);
  return Math.max(fps, Math.min(fps * SHORT_MAX_SEC, Math.round(sum)));
}

/**
 * Resolve asset paths written by pipeline/generate_short.py safely for Remotion staticFile().
 * Strips a leading "public/" prefix because staticFile() resolves relative to remotion/public/.
 */
export function resolvePublicAsset(rawPath: string | undefined): string {
  const trimmed = (rawPath || '').trim();
  if (!trimmed) return '';
  if (/^(https?:|data:|blob:)/i.test(trimmed)) return trimmed;
  const normalized = trimmed.replace(/\\/g, '/').replace(/^\.\/+/, '').replace(/^\/+/, '');
  const rel = normalized.startsWith('public/') ? normalized.slice('public/'.length) : normalized;
  return staticFile(rel);
}
