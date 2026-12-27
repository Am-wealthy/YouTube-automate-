import React from 'react';
import {Composition} from 'remotion';
import {BlokwiseShort} from './BlokwiseShort';
import {
  BlokwiseShortManifest,
  SHORT_FPS,
  SHORT_HEIGHT,
  SHORT_WIDTH,
  getClampedTotalFrames,
} from './types';

const DEFAULT_MANIFEST: BlokwiseShortManifest = {
  title: 'Why Bridges Fail Before One Clever Fix #shorts',
  voiceUrl: 'public/audio/voice.mp3',
  musicUrl: 'public/audio/music.mp3',
  beats: [
    {
      id: 1,
      durationSec: 5.5,
      attemptNumber: 1,
      stageTitle: 'FLAT CONCRETE SLAB',
      anchorPhrase: 'cracks under load',
      narration: 'Attempt one is a flat concrete slab, and it cracks under load immediately.',
      mediaType: 'image',
      mediaUrl: 'public/media/fallback_bg.png',
      statusStamp: 'CRACKS',
      callouts: [{x: 0.5, y: 0.48, radius: 0.09}],
      sfxUrl: 'public/sfx/impact.wav',
    },
    {
      id: 2,
      durationSec: 5.5,
      attemptNumber: 2,
      stageTitle: 'THICKER CENTER BEAM',
      anchorPhrase: 'sags at both edges',
      narration: 'Attempt two adds a thicker center beam, yet it sags at both edges.',
      mediaType: 'image',
      mediaUrl: 'public/media/fallback_bg.png',
      statusStamp: 'TILTS',
      sfxUrl: 'public/sfx/whoosh.wav',
    },
    {
      id: 3,
      durationSec: 5.5,
      attemptNumber: 3,
      stageTitle: 'SIDE STEEL CABLES',
      anchorPhrase: 'balances the force',
      narration: 'Attempt three anchors side steel cables, which balances the force evenly.',
      mediaType: 'image',
      mediaUrl: 'public/media/fallback_bg.png',
      statusStamp: 'HOLDS',
      sfxUrl: 'public/sfx/chime.wav',
    },
  ],
};

export const RemotionRoot: React.FC = () => {
  return (
    <Composition
      id="BlokwiseShort"
      component={BlokwiseShort}
      durationInFrames={getClampedTotalFrames(DEFAULT_MANIFEST.beats, SHORT_FPS)}
      fps={SHORT_FPS}
      width={SHORT_WIDTH}
      height={SHORT_HEIGHT}
      defaultProps={DEFAULT_MANIFEST}
      calculateMetadata={({props}) => {
        const durationInFrames = getClampedTotalFrames(props?.beats, SHORT_FPS);
        return {
          fps: SHORT_FPS,
          width: SHORT_WIDTH,
          height: SHORT_HEIGHT,
          durationInFrames,
        };
      }}
    />
  );
};
