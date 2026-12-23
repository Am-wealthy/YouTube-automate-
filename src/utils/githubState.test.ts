import test from 'node:test';
import assert from 'node:assert/strict';
import {
  DEFAULT_DASHBOARD_STATE,
  DAILY_CRON_SLOTS,
  NICHE_STYLE_PRESETS,
  RAMP_UP_PRESETS,
  addTopicToQueue,
  decodeUtf8Base64,
  encodeUtf8Base64,
  estimateDaysToTarget,
  getActiveSlots,
  isValidGitHubRepo,
  moveTopicInQueue,
  normalizeDashboardState,
  removeTopicAtIndex,
  validateDashboardState,
} from './githubState.ts';

test('normalizeDashboardState clamps videos_per_day to 1..5 and defaults safely', () => {
  const high = normalizeDashboardState({ videos_per_day: 99, privacy_status: 'INVALID' });
  assert.equal(high.videos_per_day, 5);
  assert.equal(high.privacy_status, 'private');
  assert.equal(high.voice, 'rotate');
  assert.equal(high.notify_subscribers, false);

  const low = normalizeDashboardState({ videos_per_day: -2, notifySubscribers: true });
  assert.equal(low.videos_per_day, 1);
  assert.equal(low.notify_subscribers, true);
});

test('validateDashboardState enforces niche, visual style, and daily slot range', () => {
  const ok = validateDashboardState({
    ...DEFAULT_DASHBOARD_STATE,
    videos_per_day: 3,
    notify_subscribers: true,
    topic_queue: ['How a Jet Engine Works'],
  });
  assert.equal(ok.valid, true);
  assert.equal(ok.normalized?.videos_per_day, 3);
  assert.equal(ok.normalized?.notify_subscribers, true);
  assert.ok(ok.normalized?.updated_at);

  const bad = validateDashboardState({
    niche: 'Hi',
    visual_style: 'short',
    videos_per_day: 6 as 5,
    privacy_status: 'private',
  });
  assert.equal(bad.valid, false);
  assert.ok(bad.errors.niche);
  assert.ok(bad.errors.visual_style);
  assert.ok(bad.errors.videos_per_day);
});

test('DAILY_CRON_SLOTS maps all 5 UTC slots with Nigeria WAT (+1h) labels', () => {
  assert.equal(DAILY_CRON_SLOTS.length, 5);
  assert.deepEqual(
    DAILY_CRON_SLOTS.map((s) => s.cron),
    ['0 6 * * *', '0 10 * * *', '0 14 * * *', '0 18 * * *', '0 21 * * *']
  );
  assert.equal(DAILY_CRON_SLOTS[0].watTime, '07:00 WAT');
  assert.equal(getActiveSlots(2).length, 2);
  assert.equal(getActiveSlots(5).length, 5);
});

test('topic queue helpers add, deduplicate, reorder, and remove cleanly', () => {
  let q: string[] = [];
  q = addTopicToQueue(q, 'How a Jet Engine Works');
  q = addTopicToQueue(q, '  how a jet engine works  ');
  assert.equal(q.length, 1);

  q = addTopicToQueue(q, 'Inside a Nuclear Submarine');
  q = addTopicToQueue(q, 'Why Bridges Never Collapse');
  assert.equal(q.length, 3);

  q = moveTopicInQueue(q, 2, 'up');
  assert.equal(q[1], 'Why Bridges Never Collapse');

  q = moveTopicInQueue(q, 0, 'up');
  assert.equal(q[0], 'How a Jet Engine Works');

  q = removeTopicAtIndex(q, 1);
  assert.deepEqual(q, ['How a Jet Engine Works', 'Inside a Nuclear Submarine']);
});

test('UTF-8 base64 round-trip preserves punctuation and em dashes', () => {
  const sample = JSON.stringify({
    niche: '3D Engineering — Cutaways & X-Rays',
    topic_queue: ['How Lithium-Ion Batteries Work…'],
  });
  const encoded = encodeUtf8Base64(sample);
  assert.equal(decodeUtf8Base64(encoded), sample);
});

test('isValidGitHubRepo validates owner/repo slugs strictly', () => {
  assert.equal(isValidGitHubRepo('boboike/YouTube-automate-'), true);
  assert.equal(isValidGitHubRepo('invalid slug'), false);
  assert.equal(isValidGitHubRepo('https://github.com/a/b'), false);
  assert.equal(isValidGitHubRepo('only-one'), false);
});

test('ramp-up presets, niche presets, and target estimator stay coherent', () => {
  assert.equal(RAMP_UP_PRESETS[0].videos_per_day, 2);
  assert.equal(RAMP_UP_PRESETS[0].notify_subscribers, false);
  assert.equal(RAMP_UP_PRESETS[1].videos_per_day, 3);
  assert.equal(RAMP_UP_PRESETS[1].notify_subscribers, true);
  assert.ok(NICHE_STYLE_PRESETS.some((p) => p.paired_cutaway_mode));
  assert.equal(estimateDaysToTarget(3, 120), 40);
  assert.equal(estimateDaysToTarget(5, 120), 24);
});
