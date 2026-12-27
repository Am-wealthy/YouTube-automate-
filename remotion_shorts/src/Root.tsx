import React from 'react';
import {Composition} from 'remotion';
import {MapShort} from './MapShort';
import {
  DEFAULT_MAP_STYLE_URL,
  MAP_SHORT_FPS,
  MAP_SHORT_HEIGHT,
  MAP_SHORT_WIDTH,
  MapShortManifest,
  getClampedTotalFrames,
} from './mapTypes';

const DEFAULT_MANIFEST: MapShortManifest = {
  title: 'Why Bir Tawil Is Claimed By No Country On Earth #shorts',
  voiceUrl: 'public/audio/voice.mp3',
  musicUrl: 'public/audio/music.mp3',
  mapStyleUrl: DEFAULT_MAP_STYLE_URL,
  beats: [
    {
      id: 1,
      durationSec: 5.2,
      anchorPhrase: 'zero countries claim',
      narration: 'Right between Egypt and Sudan sits a desert triangle that zero countries claim.',
      camera: {lon: 33.75, lat: 21.87, zoom: 5.0, pitch: 46, bearing: -14},
      label: 'BIR TAWIL',
      sfxUrl: 'public/sfx/impact.wav',
    },
    {
      id: 2,
      durationSec: 5.4,
      anchorPhrase: 'two different borders',
      narration: 'In eighteen ninety-nine and nineteen oh-two, Britain drew two different borders here.',
      camera: {lon: 34.4, lat: 22.15, zoom: 6.4, pitch: 50, bearing: 16},
      label: '1899 VS 1902',
      sfxUrl: 'public/sfx/whoosh.wav',
    },
    {
      id: 3,
      durationSec: 5.8,
      anchorPhrase: 'tiny barren patch',
      narration: 'Claiming this tiny barren patch forces a country to give up something huge.',
      camera: {lon: 35.8, lat: 22.35, zoom: 6.8, pitch: 48, bearing: -22},
      label: 'THE CATCH',
      comparison: {
        leftLabel: 'HALAIB',
        leftValue: 20580,
        rightLabel: 'BIR TAWIL',
        rightValue: 2060,
        unit: 'km²',
      },
      sfxUrl: 'public/sfx/tick.wav',
    },
    {
      id: 4,
      durationSec: 5.6,
      anchorPhrase: 'ten times larger',
      narration: 'The neighboring Halaib Triangle is ten times larger and hugs the Red Sea.',
      camera: {lon: 36.2, lat: 22.5, zoom: 6.2, pitch: 52, bearing: 18},
      label: 'HALAIB TRIANGLE',
      sfxUrl: 'public/sfx/pop.wav',
    },
    {
      id: 5,
      durationSec: 5.4,
      anchorPhrase: 'empty sand and rock',
      narration: 'So both nations insist the empty sand and rock belongs to the other.',
      camera: {lon: 33.75, lat: 21.87, zoom: 8.4, pitch: 54, bearing: -10},
      label: "NO MAN'S LAND",
      sfxUrl: 'public/sfx/whoosh.wav',
    },
    {
      id: 6,
      durationSec: 5.6,
      anchorPhrase: 'nobody even wants',
      narration: 'In geopolitics, the rarest territory is the border nobody even wants.',
      camera: {lon: 34.5, lat: 22.1, zoom: 4.6, pitch: 36, bearing: 0},
      label: 'EDGE OF THE MAP',
      sfxUrl: 'public/sfx/chime.wav',
    },
  ],
};

export const RemotionRoot: React.FC = () => {
  return (
    <Composition
      id="MapShort"
      component={MapShort}
      durationInFrames={getClampedTotalFrames(DEFAULT_MANIFEST.beats, MAP_SHORT_FPS)}
      fps={MAP_SHORT_FPS}
      width={MAP_SHORT_WIDTH}
      height={MAP_SHORT_HEIGHT}
      defaultProps={DEFAULT_MANIFEST}
      calculateMetadata={({props}) => {
        const durationInFrames = getClampedTotalFrames(props?.beats, MAP_SHORT_FPS);
        return {
          fps: MAP_SHORT_FPS,
          width: MAP_SHORT_WIDTH,
          height: MAP_SHORT_HEIGHT,
          durationInFrames,
        };
      }}
    />
  );
};
