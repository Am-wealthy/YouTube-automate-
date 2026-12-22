import type {
  CameraMotion,
  ChannelConfig,
  ChapterItem,
  ChapterTimestamp,
  DocumentaryScript,
  DocumentaryScriptPayload,
  TransitionType,
} from '../types/studio.ts';

export const ALLOWED_MOTIONS: readonly CameraMotion[] = ['zoom_in', 'zoom_out'];

export const ALLOWED_TRANSITIONS: readonly TransitionType[] = [
  'fade',
  'dissolve',
  'wipeleft',
  'smoothup',
];

/** Average documentary narration pace (~3.0 words/sec -> 25-35 words ≈ 8.3-11.7s) */
const WORDS_PER_SECOND = 3.0;

export function countWords(text: string): number {
  return text.trim() ? text.trim().split(/\s+/).length : 0;
}

export function estimateSceneDurationSec(narration: string): number {
  const words = countWords(narration);
  if (words === 0) return 8;
  return Math.max(6, Math.min(20, Math.round(words / WORDS_PER_SECOND)));
}

export function normalizeTwoWordKeyword(raw: string): string {
  const words = raw
    .toLowerCase()
    .replace(/[^a-z0-9\s]+/g, ' ')
    .trim()
    .split(/\s+/)
    .filter(Boolean);

  if (words.length >= 2) {
    return `${words[0]} ${words[1]}`;
  }
  if (words.length === 1) {
    return `${words[0]} office`;
  }
  return 'server room';
}

export function formatTimestamp(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  if (hours > 0) {
    return `${hours}:${pad(minutes)}:${pad(secs)}`;
  }
  return `${pad(minutes)}:${pad(secs)}`;
}

export function formatDurationCompact(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const minutes = Math.floor(total / 60);
  const secs = total % 60;
  return `${minutes}m ${String(secs).padStart(2, '0')}s`;
}

export function calculateChapterTimestamps(
  chapters: ChapterItem[],
  xfadeDurationSec: number
): { chapters: ChapterTimestamp[]; totalDurationSec: number } {
  const safeXfade = Math.max(0, Math.min(2.5, Number.isFinite(xfadeDurationSec) ? xfadeDurationSec : 0.75));
  let cursor = 0;
  let seenFirstScene = false;
  const result: ChapterTimestamp[] = [];

  for (let i = 0; i < chapters.length; i += 1) {
    const ch = chapters[i];
    const chapterStart = cursor;

    for (const scene of ch.scenes) {
      const safeDur = estimateSceneDurationSec(scene.narration);
      if (seenFirstScene) {
        cursor += Math.max(0.5, safeDur - safeXfade);
      } else {
        cursor += safeDur;
        seenFirstScene = true;
      }
    }

    result.push({
      chapter_number: ch.chapter_number || i + 1,
      chapter_title: ch.chapter_title.trim() || `Chapter ${i + 1}`,
      startSeconds: Number(chapterStart.toFixed(2)),
      timestamp: formatTimestamp(chapterStart),
      sceneCount: ch.scenes.length,
      durationSeconds: Number(Math.max(0, cursor - chapterStart).toFixed(2)),
    });
  }

  return {
    chapters: result,
    totalDurationSec: Number(cursor.toFixed(2)),
  };
}

export function countTotalScenes(script: Pick<DocumentaryScriptPayload, 'chapters'>): number {
  return script.chapters.reduce((sum, ch) => sum + ch.scenes.length, 0);
}

export function buildYoutubeDescription(
  script: Pick<DocumentaryScriptPayload, 'youtube_description' | 'chapters'>,
  xfadeDurationSec: number
): string {
  const { chapters } = calculateChapterTimestamps(script.chapters, xfadeDurationSec);
  const lines = chapters.map((ch) => `${ch.timestamp} ${ch.chapter_title}`);
  return `${script.youtube_description.trim()}\n\nChapters:\n${lines.join('\n')}`.trim();
}

export function toExportDocumentaryJson(script: DocumentaryScriptPayload): DocumentaryScriptPayload {
  return {
    video_title: script.video_title.trim().slice(0, 65),
    youtube_description: script.youtube_description.trim(),
    tags: [...script.tags],
    chapters: script.chapters.map((ch, cIdx) => ({
      chapter_number: cIdx + 1,
      chapter_title: ch.chapter_title.trim(),
      scenes: ch.scenes.map((sc, sIdx) => ({
        scene_number: sIdx + 1,
        narration: sc.narration.trim(),
        visual_keyword: normalizeTwoWordKeyword(sc.visual_keyword),
        camera_motion: sc.camera_motion,
        transition: sc.transition,
      })),
    })),
  };
}

export function enforceDynamicPacing(chapters: ChapterItem[]): ChapterItem[] {
  let globalIndex = 0;
  return chapters.slice(0, 5).map((ch, cIdx) => ({
    chapter_number: cIdx + 1,
    chapter_title: String(ch.chapter_title ?? `Chapter ${cIdx + 1}`).trim(),
    scenes: (ch.scenes ?? []).map((sc, sIdx) => {
      const expectedMotion: CameraMotion = globalIndex % 2 === 0 ? 'zoom_in' : 'zoom_out';
      const expectedTransition: TransitionType =
        ALLOWED_TRANSITIONS[globalIndex % ALLOWED_TRANSITIONS.length];
      const nextMotion: CameraMotion = ALLOWED_MOTIONS.includes(sc.camera_motion)
        ? sc.camera_motion
        : expectedMotion;
      const nextTransition: TransitionType = ALLOWED_TRANSITIONS.includes(sc.transition)
        ? sc.transition
        : expectedTransition;

      // Guarantee consecutive scenes never freeze on identical motion or transition
      const finalMotion: CameraMotion =
        globalIndex > 0 && nextMotion !== expectedMotion ? expectedMotion : nextMotion;
      globalIndex += 1;

      return {
        scene_number: sIdx + 1,
        narration: String(sc.narration ?? '').trim(),
        visual_keyword: normalizeTwoWordKeyword(String(sc.visual_keyword ?? '')),
        camera_motion: finalMotion,
        transition: nextTransition,
      };
    }),
  }));
}

export function buildDailyCronExpression(utcHour: number): string {
  const clamped = Math.max(0, Math.min(23, Math.floor(Number(utcHour) || 0)));
  return `0 ${clamped} * * *`;
}

export function validateChannelConfigInput(input: Partial<ChannelConfig>): {
  valid: boolean;
  errors: Record<string, string>;
  normalized?: Partial<ChannelConfig>;
} {
  const errors: Record<string, string> = {};
  const niche = typeof input.niche === 'string' ? input.niche.trim() : '';

  if (niche.length < 3) {
    errors.niche = 'Enter a channel niche of at least 3 characters.';
  } else if (niche.length > 100) {
    errors.niche = 'Keep the channel niche under 100 characters.';
  }

  const rawCount = Number(input.videosPerDay);
  if (!Number.isInteger(rawCount) || rawCount < 1 || rawCount > 3) {
    errors.videosPerDay = 'Choose between 1 and 3 videos per day.';
  }

  const rawHour = input.dailyRunUtcHour === undefined ? 13 : Number(input.dailyRunUtcHour);
  if (!Number.isInteger(rawHour) || rawHour < 0 || rawHour > 23) {
    errors.dailyRunUtcHour = 'UTC run hour must be between 0 and 23.';
  }

  const rawBgm = input.bgmVolume === undefined ? 0.08 : Number(input.bgmVolume);
  if (!Number.isFinite(rawBgm) || rawBgm < 0 || rawBgm > 0.4) {
    errors.bgmVolume = 'Background music volume must be between 0% and 40%.';
  }

  const rawXfade = input.xfadeDurationSec === undefined ? 0.75 : Number(input.xfadeDurationSec);
  if (!Number.isFinite(rawXfade) || rawXfade < 0.2 || rawXfade > 2.0) {
    errors.xfadeDurationSec = 'Crossfade duration must be between 0.2s and 2.0s.';
  }

  if (Object.keys(errors).length > 0) {
    return { valid: false, errors };
  }

  return {
    valid: true,
    errors: {},
    normalized: {
      niche,
      videosPerDay: rawCount as 1 | 2 | 3,
      autoScheduleEnabled: Boolean(input.autoScheduleEnabled),
      dailyRunUtcHour: rawHour,
      bgmVolume: Number(rawBgm.toFixed(2)),
      xfadeDurationSec: Number(rawXfade.toFixed(2)),
      voice:
        typeof input.voice === 'string' && input.voice.trim()
          ? input.voice.trim()
          : 'en-US-AndrewMultilingualNeural',
      categoryId:
        typeof input.categoryId === 'string' && /^\d+$/.test(input.categoryId.trim())
          ? input.categoryId.trim()
          : '27',
      privacyStatus: 'private',
    },
  };
}

export function validateDocumentaryScriptStructure(
  candidate: unknown
): { valid: boolean; errors: string[] } {
  const errors: string[] = [];
  if (!candidate || typeof candidate !== 'object') {
    return { valid: false, errors: ['Script payload must be a JSON object.'] };
  }

  const obj = candidate as Partial<DocumentaryScriptPayload>;
  if (!obj.video_title || typeof obj.video_title !== 'string' || !obj.video_title.trim()) {
    errors.push('Missing video_title.');
  } else if (obj.video_title.trim().length > 65) {
    errors.push(`video_title must be under 65 characters (got ${obj.video_title.trim().length}).`);
  }

  if (!obj.youtube_description || typeof obj.youtube_description !== 'string' || !obj.youtube_description.trim()) {
    errors.push('Missing youtube_description.');
  }

  if (!Array.isArray(obj.chapters) || obj.chapters.length !== 5) {
    errors.push(`Expected exactly 5 chapters, got ${Array.isArray(obj.chapters) ? obj.chapters.length : 0}.`);
  } else {
    let sceneTotal = 0;
    let prevMotion: CameraMotion | null = null;
    obj.chapters.forEach((chapter, cIdx) => {
      if (!chapter.chapter_title || !chapter.chapter_title.trim()) {
        errors.push(`Chapter ${cIdx + 1} is missing chapter_title.`);
      }
      if (!Array.isArray(chapter.scenes) || chapter.scenes.length < 5 || chapter.scenes.length > 6) {
        errors.push(`Chapter ${cIdx + 1} must contain 5 to 6 scenes.`);
      } else {
        sceneTotal += chapter.scenes.length;
        chapter.scenes.forEach((scene, sIdx) => {
          const words = (scene.visual_keyword || '').trim().split(/\s+/).filter(Boolean);
          if (words.length !== 2) {
            errors.push(`Chapter ${cIdx + 1} scene ${sIdx + 1} visual_keyword must be exactly 2 words.`);
          }
          if (!ALLOWED_MOTIONS.includes(scene.camera_motion)) {
            errors.push(`Chapter ${cIdx + 1} scene ${sIdx + 1} camera_motion must be zoom_in or zoom_out.`);
          }
          if (prevMotion && scene.camera_motion === prevMotion) {
            errors.push(`Chapter ${cIdx + 1} scene ${sIdx + 1} repeats camera_motion '${prevMotion}'.`);
          }
          prevMotion = scene.camera_motion;
          if (!ALLOWED_TRANSITIONS.includes(scene.transition)) {
            errors.push(`Chapter ${cIdx + 1} scene ${sIdx + 1} has invalid transition.`);
          }
        });
      }
    });
    if (sceneTotal < 25 || sceneTotal > 30) {
      errors.push(`Expected 25 to 30 total scenes, got ${sceneTotal}.`);
    }
  }

  return { valid: errors.length === 0, errors };
}

export function sanitizeCsvOrFilename(value: string): string {
  return (
    value
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 60) || 'documentary'
  );
}
