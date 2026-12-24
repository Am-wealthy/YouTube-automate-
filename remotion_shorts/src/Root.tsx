import React from 'react';
import {Composition} from 'remotion';
import {ShortMain} from './ShortMain';
import {BeatsPayload} from './types';

const DEFAULT_PROPS: BeatsPayload = {
  title: 'What If Gravity Stopped For 1 Second?',
  hook: 'If Earth stopped pulling for one second, nothing would float gently.',
  payoff_callback: 'One missing second of gravity would rearrange the entire planet.',
  fps: 30,
  width: 1080,
  height: 1920,
  total_frames: 360,
  beats: [
    {
      beat_number: 1,
      narration: 'If Earth stopped pulling for one second, nothing would float gently.',
      motif_id: 'earth',
      accent_color: '#38BDF8',
      onscreen_label: '1 SECOND',
      transition: 'zoom_in',
      sfx_tag: 'impact',
      start_frame: 0,
      duration_frames: 120,
      duration_sec: 4,
    },
    {
      beat_number: 2,
      narration: 'Air, oceans, and people would keep racing sideways at 1,000 miles an hour.',
      motif_id: 'lightning',
      accent_color: '#FACC15',
      onscreen_label: '1,000 MPH',
      transition: 'pop_in',
      sfx_tag: 'whoosh',
      start_frame: 120,
      duration_frames: 120,
      duration_sec: 4,
    },
    {
      beat_number: 3,
      narration: 'One missing second of gravity would rearrange the entire planet.',
      motif_id: 'clock',
      accent_color: '#F59E0B',
      onscreen_label: 'FULL RESET',
      transition: 'slide_up',
      sfx_tag: 'chime',
      start_frame: 240,
      duration_frames: 120,
      duration_sec: 4,
      is_payoff: true,
    },
  ],
};

export const RemotionRoot: React.FC = () => {
  return (
    <Composition
      id="ShortMain"
      component={ShortMain}
      durationInFrames={DEFAULT_PROPS.total_frames}
      fps={DEFAULT_PROPS.fps}
      width={DEFAULT_PROPS.width}
      height={DEFAULT_PROPS.height}
      defaultProps={DEFAULT_PROPS}
      calculateMetadata={({props}) => {
        const fps = Number(props.fps) || 30;
        const width = Number(props.width) || 1080;
        const height = Number(props.height) || 1920;
        const beats = Array.isArray(props.beats) ? props.beats : [];
        const computed = beats.reduce(
          (sum, b) => sum + Math.max(15, Number(b.duration_frames) || 90),
          0,
        );
        const total = Math.max(30, Number(props.total_frames) || computed || 300);
        return {
          fps,
          width,
          height,
          durationInFrames: Math.round(total),
        };
      }}
    />
  );
};
