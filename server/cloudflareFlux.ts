const CLOUDFLARE_FLUX2_MODEL = '@cf/black-forest-labs/flux-2-dev';
const MASTER_SIZE = 1024;
const SCENE_WIDTH = 1280;
const SCENE_HEIGHT = 720;
const DEFAULT_STEPS = 20;
const MAX_PROMPT_LENGTH = 1500;
const MAX_INPUT_IMAGE_BYTES = 5 * 1024 * 1024;
const MAX_ATTEMPTS = 4;

export interface CloudflareFluxGenerateInput {
  mode?: 'master' | 'scene';
  prompt: string;
  masterHeroBase64?: string;
  width?: number;
  height?: number;
  steps?: number;
}

export interface CloudflareFluxGenerateResult {
  model: string;
  mode: 'master' | 'scene';
  width: number;
  height: number;
  steps: number;
  mimeType: string;
  imageBase64: string;
  dataUrl: string;
}

export class CloudflareFluxError extends Error {
  status: number;
  constructor(message: string, status = 500) {
    super(message);
    this.name = 'CloudflareFluxError';
    this.status = status;
  }
}

function getCredentials(): { accountId: string; apiToken: string } {
  const accountId = (
    process.env.CF_ACCOUNT_ID ||
    process.env.CLOUDFLARE_ACCOUNT_ID ||
    ''
  ).trim();
  const apiToken = (
    process.env.CF_API_TOKEN ||
    process.env.CLOUDFLARE_API_TOKEN ||
    ''
  ).trim();

  if (!accountId || !apiToken) {
    throw new CloudflareFluxError(
      'Cloudflare Workers AI credentials are not configured on the server. Set CF_ACCOUNT_ID and CF_API_TOKEN in environment variables.',
      503,
    );
  }
  if (!/^[a-f0-9]{16,64}$/i.test(accountId)) {
    throw new CloudflareFluxError('Configured CF_ACCOUNT_ID has an invalid format.', 500);
  }
  return { accountId, apiToken };
}

function detectImageMime(bytes: Uint8Array): 'image/png' | 'image/jpeg' | 'image/webp' | null {
  if (bytes.byteLength < 12) return null;
  if (
    bytes[0] === 0x89 &&
    bytes[1] === 0x50 &&
    bytes[2] === 0x4e &&
    bytes[3] === 0x47
  ) {
    return 'image/png';
  }
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
    return 'image/jpeg';
  }
  if (
    bytes[0] === 0x52 &&
    bytes[1] === 0x49 &&
    bytes[2] === 0x46 &&
    bytes[3] === 0x46 &&
    bytes[8] === 0x57 &&
    bytes[9] === 0x45 &&
    bytes[10] === 0x42 &&
    bytes[11] === 0x50
  ) {
    return 'image/webp';
  }
  return null;
}

function decodeReferenceImage(rawInput: string): Uint8Array<ArrayBuffer> {
  const trimmed = rawInput.trim();
  const commaIdx = trimmed.startsWith('data:') ? trimmed.indexOf(',') : -1;
  const b64 = commaIdx >= 0 ? trimmed.slice(commaIdx + 1) : trimmed;
  if (!b64 || !/^[A-Za-z0-9+/=\s]+$/.test(b64)) {
    throw new CloudflareFluxError('masterHeroBase64 must be a valid base64-encoded image.', 400);
  }
  const nodeBuf = Buffer.from(b64.replace(/\s+/g, ''), 'base64');
  if (nodeBuf.byteLength === 0 || nodeBuf.byteLength > MAX_INPUT_IMAGE_BYTES) {
    throw new CloudflareFluxError(
      'masterHeroBase64 image size must be between 1 byte and 5 MB.',
      400,
    );
  }
  const ab = new ArrayBuffer(nodeBuf.byteLength);
  const copy = new Uint8Array(ab);
  copy.set(nodeBuf);
  if (!detectImageMime(copy)) {
    throw new CloudflareFluxError(
      'masterHeroBase64 must decode to a valid PNG, JPEG, or WEBP image.',
      400,
    );
  }
  return copy;
}

function parseRetryAfterMs(headerVal: string | null, attempt: number): number {
  if (headerVal) {
    const parsed = Number.parseFloat(headerVal);
    if (Number.isFinite(parsed) && parsed > 0) {
      return Math.min(60_000, Math.max(5_000, Math.round(parsed * 1000)));
    }
  }
  return Math.min(45_000, 6_000 * 2 ** (attempt - 1));
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function clampDim(val: unknown, fallback: number): number {
  if (typeof val !== 'number' || !Number.isFinite(val)) return fallback;
  return Math.min(1536, Math.max(256, Math.round(val / 32) * 32));
}

function clampSteps(val: unknown, fallback: number): number {
  if (typeof val !== 'number' || !Number.isFinite(val)) return fallback;
  return Math.min(50, Math.max(1, Math.round(val)));
}

export async function generateWithCloudflareFlux2Dev(
  input: CloudflareFluxGenerateInput,
): Promise<CloudflareFluxGenerateResult> {
  const { accountId, apiToken } = getCredentials();

  const prompt = typeof input.prompt === 'string' ? input.prompt.trim().slice(0, MAX_PROMPT_LENGTH) : '';
  if (!prompt) {
    throw new CloudflareFluxError('Provide a non-empty prompt.', 400);
  }

  const hasRef = typeof input.masterHeroBase64 === 'string' && input.masterHeroBase64.trim().length > 0;
  const mode: 'master' | 'scene' =
    input.mode === 'scene' ? 'scene' : input.mode === 'master' ? 'master' : hasRef ? 'scene' : 'master';

  if (mode === 'scene' && !hasRef) {
    throw new CloudflareFluxError(
      'Step 2 (scene mode) requires masterHeroBase64 so input_image_0 stays locked to the original master_hero portrait.',
      400,
    );
  }

  const width = clampDim(input.width, mode === 'master' ? MASTER_SIZE : SCENE_WIDTH);
  const height = clampDim(input.height, mode === 'master' ? MASTER_SIZE : SCENE_HEIGHT);
  const steps = clampSteps(input.steps, DEFAULT_STEPS);
  const refBytes = mode === 'scene' && hasRef ? decodeReferenceImage(input.masterHeroBase64!) : null;

  const url = `https://api.cloudflare.com/client/v4/accounts/${accountId}/ai/run/${CLOUDFLARE_FLUX2_MODEL}`;

  let lastErrorMessage = 'Cloudflare Workers AI image generation failed.';
  let lastStatus = 502;

  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    const formData = new FormData();
    formData.append('prompt', prompt);
    formData.append('width', String(width));
    formData.append('height', String(height));
    formData.append('steps', String(steps));
    if (refBytes) {
      formData.append(
        'input_image_0',
        new Blob([refBytes], { type: 'image/png' }),
        'master_hero.png',
      );
    }

    try {
      // Do NOT manually set Content-Type so fetch generates the multipart/form-data boundary automatically.
      const resp = await fetch(url, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${apiToken}`,
        },
        body: formData,
        signal: AbortSignal.timeout(120_000),
      });

      if (resp.status === 401 || resp.status === 402 || resp.status === 403) {
        throw new CloudflareFluxError(
          `Cloudflare Workers AI rejected the request (HTTP ${resp.status}). Verify CF_ACCOUNT_ID and CF_API_TOKEN permissions.`,
          resp.status,
        );
      }

      if (resp.status === 429) {
        const waitMs = parseRetryAfterMs(resp.headers.get('retry-after'), attempt);
        lastErrorMessage = 'Cloudflare Workers AI rate limit (429) exceeded.';
        lastStatus = 429;
        if (attempt < MAX_ATTEMPTS) {
          await sleep(waitMs);
          continue;
        }
        throw new CloudflareFluxError(lastErrorMessage, 429);
      }

      if (!resp.ok) {
        const errText = (await resp.text().catch(() => '')).slice(0, 200);
        lastErrorMessage = `Cloudflare Workers AI returned HTTP ${resp.status}${errText ? `: ${errText}` : ''}`;
        lastStatus = resp.status >= 400 && resp.status < 600 ? resp.status : 502;
        if (attempt < MAX_ATTEMPTS && resp.status >= 500) {
          await sleep(Math.min(30_000, 4_000 * attempt));
          continue;
        }
        throw new CloudflareFluxError(lastErrorMessage, lastStatus);
      }

      const contentType = (resp.headers.get('content-type') || '').toLowerCase();
      if (contentType.startsWith('image/')) {
        const raw = new Uint8Array(await resp.arrayBuffer());
        const detected = detectImageMime(raw) || 'image/png';
        const imageBase64 = Buffer.from(raw).toString('base64');
        return {
          model: CLOUDFLARE_FLUX2_MODEL,
          mode,
          width,
          height,
          steps,
          mimeType: detected,
          imageBase64,
          dataUrl: `data:${detected};base64,${imageBase64}`,
        };
      }

      const payload = (await resp.json()) as {
        result?: { image?: unknown };
        image?: unknown;
      };
      const rawB64 =
        typeof payload?.result?.image === 'string'
          ? payload.result.image
          : typeof payload?.image === 'string'
            ? payload.image
            : '';
      if (!rawB64) {
        throw new CloudflareFluxError(
          'Cloudflare Workers AI returned an unexpected response without image data.',
          502,
        );
      }
      const cleanB64 =
        rawB64.startsWith('data:') && rawB64.includes(',')
          ? rawB64.slice(rawB64.indexOf(',') + 1)
          : rawB64;
      const bytes = new Uint8Array(Buffer.from(cleanB64, 'base64'));
      const mimeType = detectImageMime(bytes) || 'image/png';
      return {
        model: CLOUDFLARE_FLUX2_MODEL,
        mode,
        width,
        height,
        steps,
        mimeType,
        imageBase64: cleanB64,
        dataUrl: `data:${mimeType};base64,${cleanB64}`,
      };
    } catch (err) {
      if (err instanceof CloudflareFluxError) {
        throw err;
      }
      lastErrorMessage = err instanceof Error ? err.message : 'Network error calling Cloudflare Workers AI.';
      lastStatus = 502;
      if (attempt < MAX_ATTEMPTS) {
        await sleep(Math.min(30_000, 4_000 * attempt));
        continue;
      }
    }
  }

  throw new CloudflareFluxError(lastErrorMessage, lastStatus);
}
