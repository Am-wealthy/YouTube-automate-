import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildDailyCronExpression,
  buildYoutubeDescription,
  calculateChapterTimestamps,
  countTotalScenes,
  enforceDynamicPacing,
  estimateSceneDurationSec,
  formatTimestamp,
  normalizeTwoWordKeyword,
  toExportDocumentaryJson,
  validateChannelConfigInput,
  validateDocumentaryScriptStructure,
} from './studioLogic.ts';
import type { ChapterItem } from '../types/studio.ts';

const SAMPLE_30_WORD_NARRATION =
  'At nine thirty on a quiet August morning, alarms began screaming across Wall Street trading desks as one powerful firm started losing nearly ten million dollars every single minute.';

function makeSampleChapters(): ChapterItem[] {
  let idx = 0;
  return [1, 2, 3, 4, 5].map((chNum) => ({
    chapter_number: chNum,
    chapter_title: `Chapter ${chNum} Title`,
    scenes: [1, 2, 3, 4, 5].map((scNum) => {
      const motion = idx % 2 === 0 ? 'zoom_in' : 'zoom_out';
      const transitions = ['fade', 'dissolve', 'wipeleft', 'smoothup'] as const;
      const transition = transitions[idx % transitions.length];
      idx += 1;
      return {
        scene_number: scNum,
        narration: SAMPLE_30_WORD_NARRATION,
        visual_keyword: 'server room',
        camera_motion: motion,
        transition,
      };
    }),
  }));
}

test('normalizeTwoWordKeyword enforces exactly 2 clean words', () => {
  assert.equal(normalizeTwoWordKeyword('Server Room Lights!'), 'server room');
  assert.equal(normalizeTwoWordKeyword('trader'), 'trader office');
  assert.equal(normalizeTwoWordKeyword('   '), 'server room');
});

test('estimateSceneDurationSec estimates ~10s for 30 words', () => {
  assert.equal(estimateSceneDurationSec(SAMPLE_30_WORD_NARRATION), 10);
});

test('formatTimestamp formats mm:ss and h:mm:ss cleanly', () => {
  assert.equal(formatTimestamp(0), '00:00');
  assert.equal(formatTimestamp(65), '01:05');
  assert.equal(formatTimestamp(3723), '1:02:03');
});

test('calculateChapterTimestamps uses estimated speech durations minus xfade overlap', () => {
  const chapters = makeSampleChapters();
  const { chapters: timeline, totalDurationSec } = calculateChapterTimestamps(chapters, 0.75);
  assert.equal(timeline.length, 5);
  assert.equal(timeline[0].timestamp, '00:00');
  // Chapter 1: 10 + 4 * (10 - 0.75) = 47s
  assert.equal(timeline[1].startSeconds, 47);
  assert.equal(timeline[1].timestamp, '00:47');
  // Total: 10 + 24 * 9.25 = 232s
  assert.equal(totalDurationSec, 232);
});

test('buildYoutubeDescription appends clickable chapters block', () => {
  const chapters = makeSampleChapters();
  const desc = buildYoutubeDescription(
    { youtube_description: 'A high-stakes tech collapse.', chapters },
    0.75
  );
  assert.match(desc, /^A high-stakes tech collapse\./);
  assert.match(desc, /Chapters:\n00:00 Chapter 1 Title/);
});

test('enforceDynamicPacing guarantees alternating zoom_in / zoom_out', () => {
  const broken = makeSampleChapters().map((ch) => ({
    ...ch,
    scenes: ch.scenes.map((sc) => ({ ...sc, camera_motion: 'zoom_in' as const })),
  }));
  const fixed = enforceDynamicPacing(broken);
  assert.equal(fixed[0].scenes[0].camera_motion, 'zoom_in');
  assert.equal(fixed[0].scenes[1].camera_motion, 'zoom_out');
  assert.equal(fixed[1].scenes[0].camera_motion, 'zoom_out');
});

test('validateDocumentaryScriptStructure enforces exact schema & alternating motion', () => {
  const chapters = makeSampleChapters();
  assert.equal(countTotalScenes({ chapters }), 25);
  const ok = validateDocumentaryScriptStructure({
    video_title: 'How One Switch Destroyed $440 Million in 45 Minutes',
    youtube_description: 'Two crisp investigative sentences explaining the story.',
    tags: ['business documentary', 'tech history'],
    chapters,
  });
  assert.equal(ok.valid, true);

  const tooLongTitle = validateDocumentaryScriptStructure({
    video_title: 'A'.repeat(66),
    youtube_description: 'Summary.',
    tags: [],
    chapters,
  });
  assert.equal(tooLongTitle.valid, false);
});

test('toExportDocumentaryJson outputs only the exact schema keys', () => {
  const exported = toExportDocumentaryJson({
    video_title: 'How One Switch Destroyed $440 Million in 45 Minutes',
    youtube_description: 'Summary.',
    tags: ['business documentary'],
    chapters: makeSampleChapters(),
  });
  assert.deepEqual(Object.keys(exported).sort(), [
    'chapters',
    'tags',
    'video_title',
    'youtube_description',
  ]);
  assert.deepEqual(Object.keys(exported.chapters[0]).sort(), [
    'chapter_number',
    'chapter_title',
    'scenes',
  ]);
  assert.deepEqual(Object.keys(exported.chapters[0].scenes[0]).sort(), [
    'camera_motion',
    'narration',
    'scene_number',
    'transition',
    'visual_keyword',
  ]);
});

test('validateChannelConfigInput rejects invalid count and niche', () => {
  const invalid = validateChannelConfigInput({
    niche: 'Hi',
    videosPerDay: 4 as 1,
    autoScheduleEnabled: true,
    dailyRunUtcHour: 13,
  });
  assert.equal(invalid.valid, false);
  assert.ok(invalid.errors.niche);
  assert.ok(invalid.errors.videosPerDay);
  assert.equal(buildDailyCronExpression(13), '0 13 * * *');
});
