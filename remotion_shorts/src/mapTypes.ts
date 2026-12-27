import {staticFile} from 'remotion';

export interface MapCamera {
  lon: number;
  lat: number;
  zoom: number;
  pitch: number;
  bearing: number;
}

export interface MapComparison {
  leftLabel: string;
  leftValue: number;
  rightLabel: string;
  rightValue: number;
  unit?: string;
}

export interface MapShortBeat {
  id: number;
  durationSec: number;
  anchorPhrase: string;
  narration: string;
  camera: MapCamera;
  label?: string;
  comparison?: MapComparison;
  sfxUrl?: string;
}

export type MapShortManifest = {
  title: string;
  voiceUrl: string;
  musicUrl: string;
  mapStyleUrl?: string;
  pmtilesUrl?: string;
  beats: MapShortBeat[];
};

export const MAP_SHORT_WIDTH = 1080;
export const MAP_SHORT_HEIGHT = 1920;
export const MAP_SHORT_FPS = 30;
export const MAP_SHORT_MAX_SEC = 59;
export const MAP_SHORT_MAX_FRAMES = MAP_SHORT_FPS * MAP_SHORT_MAX_SEC;

/**
 * Free, zero-API-key MapLibre GL vector style URLs (OpenFreeMap Fiord -> MapLibre demo fallback).
 */
export const DEFAULT_MAP_STYLE_URL = 'https://tiles.openfreemap.org/styles/fiord';
export const FALLBACK_MAP_STYLE_URL = 'https://demotiles.maplibre.org/style.json';

export function getBeatDurationInFrames(durationSec: number, fps: number = MAP_SHORT_FPS): number {
  const safe = Number.isFinite(durationSec) && durationSec > 0 ? durationSec : 4.0;
  return Math.max(15, Math.round(safe * fps));
}

export function getClampedTotalFrames(
  beats: MapShortBeat[] | undefined,
  fps: number = MAP_SHORT_FPS,
): number {
  if (!Array.isArray(beats) || beats.length === 0) {
    return fps * 10;
  }
  const sum = beats.reduce((acc, b) => acc + getBeatDurationInFrames(b.durationSec, fps), 0);
  return Math.max(fps, Math.min(fps * MAP_SHORT_MAX_SEC, Math.round(sum)));
}

/**
 * Resolve asset paths from Python manifests safely for Remotion staticFile().
 * Strips a leading "public/" prefix because staticFile() already resolves relative to public/.
 */
export function resolvePublicAsset(rawPath: string | undefined): string {
  const trimmed = (rawPath || '').trim();
  if (!trimmed) return '';
  if (/^(https?:|data:|blob:)/i.test(trimmed)) return trimmed;
  const normalized = trimmed.replace(/\\/g, '/').replace(/^\.\/+/, '').replace(/^\/+/, '');
  const rel = normalized.startsWith('public/') ? normalized.slice('public/'.length) : normalized;
  return staticFile(rel);
}
