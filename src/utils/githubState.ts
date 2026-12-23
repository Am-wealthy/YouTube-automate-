export type PrivacyStatus = 'private' | 'unlisted' | 'public';

export interface DashboardState {
  videos_per_day: 1 | 2 | 3 | 4 | 5;
  niche: string;
  visual_style: string;
  voice: string;
  privacy_status: PrivacyStatus;
  notify_subscribers: boolean;
  paired_cutaway_mode: boolean;
  topic_queue: string[];
  updated_at?: string;
}

export interface GitHubSyncMeta {
  syncMode: 'github' | 'local';
  repo: string;
  branch: string;
  workflowFile: string;
  tokenConfigured: boolean;
  historyCount: number;
  recentTitles: string[];
  sha?: string;
  stateFilePath: string;
}

export interface WorkflowRunItem {
  id: number;
  name: string;
  status: string;
  conclusion: string | null;
  event: string;
  createdAt: string;
  updatedAt: string;
  htmlUrl: string;
  runNumber: number;
}

export interface CronSlotInfo {
  slot: 1 | 2 | 3 | 4 | 5;
  cron: string;
  utcTime: string;
  watTime: string;
}

export const DAILY_CRON_SLOTS: readonly CronSlotInfo[] = [
  { slot: 1, cron: '0 6 * * *', utcTime: '06:00 UTC', watTime: '07:00 WAT' },
  { slot: 2, cron: '0 10 * * *', utcTime: '10:00 UTC', watTime: '11:00 WAT' },
  { slot: 3, cron: '0 14 * * *', utcTime: '14:00 UTC', watTime: '15:00 WAT' },
  { slot: 4, cron: '0 18 * * *', utcTime: '18:00 UTC', watTime: '19:00 WAT' },
  { slot: 5, cron: '0 21 * * *', utcTime: '21:00 UTC', watTime: '22:00 WAT' },
];

export interface NicheStylePreset {
  id: string;
  label: string;
  niche: string;
  visual_style: string;
  paired_cutaway_mode: boolean;
}

export const NICHE_STYLE_PRESETS: readonly NicheStylePreset[] = [
  {
    id: 'engineering-3d',
    label: '3D Engineering Cutaways',
    niche: '3D Engineering & How It Works',
    visual_style:
      'hyper-realistic 3D CAD cutaway engineering render, studio rim lighting, octane render, dark slate background, no text',
    paired_cutaway_mode: true,
  },
  {
    id: 'business-tech',
    label: 'Business & Tech Collapses',
    niche: 'Business, Technology & Wealth Psychology',
    visual_style:
      'moody investigative documentary cinematography, volumetric lighting, 35mm film grain, high contrast, 16:9 film still, no text',
    paired_cutaway_mode: false,
  },
  {
    id: 'hidden-history',
    label: 'Hidden History & Mysteries',
    niche: 'Hidden History & Unsolved Mysteries',
    visual_style:
      'hyper-realistic historical oil painting meets cinematic still, chiaroscuro lighting, rich textures, atmospheric fog, 16:9, no text',
    paired_cutaway_mode: false,
  },
  {
    id: 'space-science',
    label: 'Space & Future Science',
    niche: 'Space Exploration & Future Physics',
    visual_style:
      'ultra-detailed photorealistic deep space scientific visualization, crisp rim light, deep indigo shadows, 16:9 IMAX still, no text',
    paired_cutaway_mode: true,
  },
  {
    id: 'megastructures',
    label: 'Megastructures Explained',
    niche: 'Megastructures & Civil Engineering',
    visual_style:
      'architectural X-ray cutaway visualization, precision steel and concrete textures, golden hour lighting, 16:9 drone frame, no text',
    paired_cutaway_mode: true,
  },
];

export interface RampUpPreset {
  id: string;
  label: string;
  sublabel: string;
  videos_per_day: 1 | 2 | 3 | 4 | 5;
  notify_subscribers: boolean;
}

export const RAMP_UP_PRESETS: readonly RampUpPreset[] = [
  {
    id: 'days-1-5',
    label: 'Days 1–5 Safe',
    sublabel: '2/day · notify off',
    videos_per_day: 2,
    notify_subscribers: false,
  },
  {
    id: 'days-6-14',
    label: 'Days 6–14 Growth',
    sublabel: '3/day · notify on',
    videos_per_day: 3,
    notify_subscribers: true,
  },
  {
    id: 'days-15-plus',
    label: 'Day 15+ Scale',
    sublabel: '5/day · notify on',
    videos_per_day: 5,
    notify_subscribers: true,
  },
];

export const NARRATOR_VOICE_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'rotate', label: 'Auto-Rotate Voices (Anti-Spam)' },
  { value: 'en-US-AndrewMultilingualNeural', label: 'Andrew (US Baritone)' },
  { value: 'en-GB-RyanNeural', label: 'Ryan (UK Editorial)' },
  { value: 'en-US-BrianNeural', label: 'Brian (US Clear)' },
  { value: 'en-US-ChristopherNeural', label: 'Christopher (US Deep)' },
];

export const DEFAULT_DASHBOARD_STATE: DashboardState = {
  videos_per_day: 2,
  niche: NICHE_STYLE_PRESETS[0].niche,
  visual_style: NICHE_STYLE_PRESETS[0].visual_style,
  voice: 'rotate',
  privacy_status: 'private',
  notify_subscribers: false,
  paired_cutaway_mode: true,
  topic_queue: [],
};

const ALLOWED_PRIVACY: readonly PrivacyStatus[] = ['private', 'unlisted', 'public'];

export function isValidGitHubRepo(repo: string): boolean {
  const trimmed = repo.trim();
  return /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(trimmed);
}

export function normalizeDashboardState(raw: Record<string, unknown> | null | undefined): DashboardState {
  const input = raw && typeof raw === 'object' ? raw : {};

  const rawVpd = Number(input.videos_per_day);
  const clampedVpd = Number.isFinite(rawVpd)
    ? (Math.max(1, Math.min(5, Math.round(rawVpd))) as 1 | 2 | 3 | 4 | 5)
    : DEFAULT_DASHBOARD_STATE.videos_per_day;

  const niche =
    typeof input.niche === 'string' && input.niche.trim()
      ? input.niche.trim().slice(0, 120)
      : DEFAULT_DASHBOARD_STATE.niche;

  const visualStyle =
    typeof input.visual_style === 'string' && input.visual_style.trim()
      ? input.visual_style.trim().slice(0, 320)
      : DEFAULT_DASHBOARD_STATE.visual_style;

  const voice =
    typeof input.voice === 'string' && input.voice.trim()
      ? input.voice.trim().slice(0, 80)
      : DEFAULT_DASHBOARD_STATE.voice;

  const privacyRaw = String(input.privacy_status ?? DEFAULT_DASHBOARD_STATE.privacy_status)
    .trim()
    .toLowerCase() as PrivacyStatus;
  const privacy_status: PrivacyStatus = ALLOWED_PRIVACY.includes(privacyRaw)
    ? privacyRaw
    : 'private';

  const notify_subscribers =
    typeof input.notify_subscribers === 'boolean'
      ? input.notify_subscribers
      : typeof input.notifySubscribers === 'boolean'
        ? input.notifySubscribers
        : DEFAULT_DASHBOARD_STATE.notify_subscribers;

  const paired_cutaway_mode =
    typeof input.paired_cutaway_mode === 'boolean'
      ? input.paired_cutaway_mode
      : DEFAULT_DASHBOARD_STATE.paired_cutaway_mode;

  const topic_queue = Array.isArray(input.topic_queue)
    ? input.topic_queue
        .map((item) => String(item ?? '').trim().slice(0, 160))
        .filter(Boolean)
        .slice(0, 50)
    : [];

  return {
    videos_per_day: clampedVpd,
    niche,
    visual_style: visualStyle,
    voice,
    privacy_status,
    notify_subscribers,
    paired_cutaway_mode,
    topic_queue,
    updated_at:
      typeof input.updated_at === 'string' && input.updated_at.trim()
        ? input.updated_at.trim()
        : undefined,
  };
}

export function validateDashboardState(input: Partial<DashboardState>): {
  valid: boolean;
  errors: Record<string, string>;
  normalized?: DashboardState;
} {
  const errors: Record<string, string> = {};

  const niche = typeof input.niche === 'string' ? input.niche.trim() : '';
  if (niche.length < 3 || niche.length > 120) {
    errors.niche = 'Enter a niche between 3 and 120 characters.';
  }

  const visualStyle = typeof input.visual_style === 'string' ? input.visual_style.trim() : '';
  if (visualStyle.length < 10 || visualStyle.length > 320) {
    errors.visual_style = 'Enter a visual style prompt between 10 and 320 characters.';
  }

  const vpd = Number(input.videos_per_day);
  if (!Number.isInteger(vpd) || vpd < 1 || vpd > 5) {
    errors.videos_per_day = 'Choose between 1 and 5 videos per day.';
  }

  const privacy = String(input.privacy_status ?? 'private').toLowerCase() as PrivacyStatus;
  if (!ALLOWED_PRIVACY.includes(privacy)) {
    errors.privacy_status = 'Privacy must be private, unlisted, or public.';
  }

  if (Object.keys(errors).length > 0) {
    return { valid: false, errors };
  }

  return {
    valid: true,
    errors: {},
    normalized: normalizeDashboardState({
      ...input,
      niche,
      visual_style: visualStyle,
      videos_per_day: vpd,
      privacy_status: privacy,
      updated_at: new Date().toISOString(),
    }),
  };
}

export function getActiveSlots(videosPerDay: number): CronSlotInfo[] {
  const count = Math.max(1, Math.min(5, Math.floor(Number(videosPerDay) || 1)));
  return DAILY_CRON_SLOTS.slice(0, count);
}

export function addTopicToQueue(queue: string[], rawTopic: string): string[] {
  const clean = rawTopic.trim().replace(/\s+/g, ' ').slice(0, 160);
  if (!clean) return queue;
  const exists = queue.some((t) => t.toLowerCase() === clean.toLowerCase());
  if (exists) return queue;
  return [...queue, clean].slice(0, 50);
}

export function removeTopicAtIndex(queue: string[], index: number): string[] {
  if (index < 0 || index >= queue.length) return queue;
  return queue.filter((_, i) => i !== index);
}

export function moveTopicInQueue(
  queue: string[],
  index: number,
  direction: 'up' | 'down'
): string[] {
  const target = direction === 'up' ? index - 1 : index + 1;
  if (index < 0 || index >= queue.length || target < 0 || target >= queue.length) {
    return queue;
  }
  const next = [...queue];
  const temp = next[index];
  next[index] = next[target];
  next[target] = temp;
  return next;
}

export function encodeUtf8Base64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary);
}

export function decodeUtf8Base64(b64: string): string {
  const clean = b64.replace(/\s+/g, '');
  const binary = atob(clean);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return new TextDecoder().decode(bytes);
}

export function estimateDaysToTarget(videosPerDay: number, targetVideos = 120): number {
  const rate = Math.max(1, Math.min(5, Math.floor(Number(videosPerDay) || 1)));
  return Math.ceil(targetVideos / rate);
}
