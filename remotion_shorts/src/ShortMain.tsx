import React from 'react';
import {
  AbsoluteFill,
  Sequence,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {KineticCaptions} from './KineticCaptions';
import {
  DiagramCalloutTemplate,
  HeroMotionTemplate,
  MeterStatTemplate,
  SplitCompareTemplate,
  SplitScaleLayerTemplate,
  WideEarthBackdropTemplate,
  resolveBeatLayerSpec,
} from './SceneTemplates';
import {
  BeatsPayload,
  CameraMove,
  LayoutTemplate,
  PaletteConfig,
  ShortBeat,
} from './types';

const DEFAULT_PALETTE: PaletteConfig = {
  bg_primary: '#090F1E',
  bg_secondary: '#131E38',
  surface: '#1E293B',
  stroke: '#0F172A',
  text_primary: '#F8FAFC',
  text_muted: '#CBD5E1',
  accent: '#FACC15',
};

const LAYOUT_CYCLE: LayoutTemplate[] = [
  'hero_motion',
  'meter_stat',
  'split_compare',
  'diagram_callout',
];

// Deterministic seeded ambient dust particles (never flashes or resets across beats)
const AMBIENT_PARTICLES = Array.from({length: 22}, (_, i) => {
  const s1 = ((i * 73 + 17) % 100) / 100;
  const s2 = ((i * 41 + 29) % 100) / 100;
  return {
    xPct: 6 + s1 * 88,
    yPct: 5 + s2 * 90,
    size: 4 + (i % 4) * 3,
    speedX: (i % 2 === 0 ? 1 : -1) * (0.25 + (i % 5) * 0.12),
    speedY: -0.35 - (i % 6) * 0.1,
    phase: i * 1.15,
    tint: i % 3 === 0 ? '#FACC15' : i % 3 === 1 ? '#38BDF8' : '#E2E8F0',
  };
});

/**
 * Persistent cinematic stage rendered once behind all beat Sequences
 * so consecutive beats share one connected world without blank frame resets.
 */
const PersistentCinematicStage: React.FC<{
  palette: PaletteConfig;
  activeAccent: string;
}> = ({palette, activeAccent}) => {
  const frame = useCurrentFrame();
  const driftX = Math.sin(frame / 70) * 60;
  const driftY = Math.cos(frame / 85) * 45;
  const gridShiftY = (frame * 0.45) % 80;
  const gridShiftX = (frame * 0.2) % 80;

  return (
    <AbsoluteFill style={{pointerEvents: 'none'}}>
      {/* Deep animated gradient wash */}
      <AbsoluteFill
        style={{
          background: `radial-gradient(circle at ${50 + driftX * 0.28}% ${32 + driftY * 0.25}%, ${activeAccent}22 0%, ${palette.bg_secondary} 46%, ${palette.bg_primary} 100%)`,
        }}
      />
      {/* Secondary cool counterweight glow */}
      <AbsoluteFill
        style={{
          background: `radial-gradient(circle at ${22 - driftX * 0.2}% ${82 - driftY * 0.18}%, #38BDF81C 0%, transparent 52%)`,
        }}
      />

      {/* Slow drifting drafting grid */}
      <AbsoluteFill
        style={{
          opacity: 0.15,
          backgroundImage:
            'linear-gradient(to right, #94A3B8 1px, transparent 1px), linear-gradient(to bottom, #94A3B8 1px, transparent 1px)',
          backgroundSize: '80px 80px',
          backgroundPosition: `${gridShiftX}px ${gridShiftY}px`,
        }}
      />

      {/* Ambient drifting particles */}
      <AbsoluteFill>
        {AMBIENT_PARTICLES.map((p, idx) => {
          const y = ((p.yPct + frame * p.speedY * 0.08) % 108 + 108) % 108 - 4;
          const x =
            p.xPct + Math.sin(frame / 36 + p.phase) * 3.5 + frame * p.speedX * 0.012;
          const opacity = 0.14 + (Math.sin(frame / 18 + p.phase) * 0.5 + 0.5) * 0.28;
          return (
            <div
              key={idx}
              style={{
                position: 'absolute',
                left: `${((x % 100) + 100) % 100}%`,
                top: `${y}%`,
                width: p.size,
                height: p.size,
                borderRadius: '50%',
                backgroundColor: p.tint,
                opacity,
                boxShadow: `0 0 ${p.size * 3}px ${p.tint}88`,
              }}
            />
          );
        })}
      </AbsoluteFill>

      {/* Subtle inline SVG film grain texture (zero external assets) */}
      <svg
        width="100%"
        height="100%"
        style={{position: 'absolute', inset: 0, opacity: 0.055, mixBlendMode: 'overlay'}}
      >
        <filter id="shortFilmGrain">
          <feTurbulence
            type="fractalNoise"
            baseFrequency="0.72"
            numOctaves="2"
            seed={Math.floor(frame / 3) % 17}
          />
          <feColorMatrix type="saturate" values="0" />
        </filter>
        <rect width="100%" height="100%" filter="url(#shortFilmGrain)" />
      </svg>

      {/* Soft cinematic edge vignette */}
      <AbsoluteFill
        style={{
          background:
            'radial-gradient(ellipse at center, transparent 48%, rgba(4, 7, 15, 0.72) 100%)',
        }}
      />
    </AbsoluteFill>
  );
};

const BeatScene: React.FC<{
  beat: ShortBeat;
  palette: PaletteConfig;
  totalBeats: number;
  index: number;
  webglEnabled: boolean;
}> = ({beat, palette, totalBeats, index, webglEnabled}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const dur = Math.max(15, Number(beat.duration_frames) || 90);
  const accent = beat.accent_color || palette.accent;
  const layout: LayoutTemplate =
    beat.layout && LAYOUT_CYCLE.includes(beat.layout)
      ? beat.layout
      : LAYOUT_CYCLE[index % LAYOUT_CYCLE.length];

  const enterSpring = spring({
    frame,
    fps,
    config: {damping: 13, stiffness: 160, mass: 0.85},
  });
  const exitFade = interpolate(
    frame,
    [Math.max(0, dur - 6), dur],
    [1, 0.15],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const enterFade =
    beat.transition === 'hard_cut'
      ? 1
      : interpolate(frame, [0, 5], [0, 1], {extrapolateRight: 'clamp'});
  const containerOpacity = Math.min(enterFade, exitFade);

  const cameraMove: CameraMove = beat.camera_move || 'float';
  let cameraTransform = 'none';
  if (cameraMove === 'dolly_in') {
    const z = interpolate(frame, [0, dur], [0.96, 1.07], {extrapolateRight: 'clamp'});
    cameraTransform = `scale(${z})`;
  } else if (cameraMove === 'pan') {
    const px = interpolate(frame, [0, dur], [-28, 28], {extrapolateRight: 'clamp'});
    cameraTransform = `translateX(${px}px)`;
  } else if (cameraMove === 'shake') {
    const env = Math.exp(-frame / 9);
    const sx = Math.sin(frame * 2.6) * 14 * env;
    const sy = Math.cos(frame * 3.1) * 9 * env;
    cameraTransform = `translate(${sx}px, ${sy}px)`;
  } else {
    const fy = Math.sin(frame / 16) * 10;
    cameraTransform = `translateY(${fy}px)`;
  }

  let enterTransform = cameraTransform;
  if (beat.transition === 'slide_up') {
    enterTransform = `${cameraTransform} translateY(${interpolate(enterSpring, [0, 1], [70, 0])}px)`;
  } else if (beat.transition === 'zoom_in') {
    enterTransform = `${cameraTransform} scale(${interpolate(enterSpring, [0, 1], [0.9, 1])})`;
  } else if (beat.transition === 'pop_in') {
    enterTransform = `${cameraTransform} scale(${interpolate(enterSpring, [0, 1], [0.85, 1])})`;
  }

  const layerSpec = resolveBeatLayerSpec(beat);
  const isFullBleedScale =
    layerSpec.shotFraming === 'split_scale' ||
    layerSpec.shotFraming === 'wide_earth';

  return (
    <AbsoluteFill
      style={{
        justifyContent: 'space-between',
        alignItems: 'center',
        padding: '98px 54px 190px 54px',
        opacity: containerOpacity,
      }}
    >
      {/* Full-bleed dual-layer Earth+human or orbital establishing backdrop */}
      {layerSpec.shotFraming === 'split_scale' ? (
        <AbsoluteFill style={{pointerEvents: 'none', zIndex: 0}}>
          <SplitScaleLayerTemplate
            beat={beat}
            palette={palette}
            accent={accent}
            webglEnabled={webglEnabled}
          />
        </AbsoluteFill>
      ) : layerSpec.shotFraming === 'wide_earth' ? (
        <AbsoluteFill style={{pointerEvents: 'none', zIndex: 0}}>
          <WideEarthBackdropTemplate
            beat={beat}
            palette={palette}
            accent={accent}
          />
        </AbsoluteFill>
      ) : null}

      {/* Top subtle beat tag */}
      <div
        style={{
          position: 'relative',
          zIndex: 4,
          display: 'flex',
          alignItems: 'center',
          gap: 14,
          padding: '10px 26px',
          borderRadius: 99,
          backgroundColor: 'rgba(15, 23, 42, 0.72)',
          border: `3px solid ${accent}88`,
          fontSize: 22,
          fontWeight: 900,
          letterSpacing: 3,
          color: beat.is_payoff ? accent : palette.text_muted,
          textTransform: 'uppercase',
        }}
      >
        <span
          style={{
            width: 12,
            height: 12,
            borderRadius: '50%',
            backgroundColor: accent,
            display: 'inline-block',
          }}
        />
        {beat.is_payoff
          ? 'PAYOFF CALLBACK'
          : `BEAT ${beat.beat_number} / ${totalBeats}`}
      </div>

      {/* Medium-subject templates (skipped on full-bleed split_scale/wide_earth beats) */}
      {isFullBleedScale ? (
        <div style={{flex: 1}} />
      ) : (
        <div
          style={{
            position: 'relative',
            zIndex: 3,
            width: '100%',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            transform: enterTransform,
          }}
        >
          {layout === 'split_compare' ? (
            <SplitCompareTemplate beat={beat} palette={palette} accent={accent} webglEnabled={webglEnabled} />
          ) : layout === 'meter_stat' ? (
            <MeterStatTemplate beat={beat} palette={palette} accent={accent} webglEnabled={webglEnabled} />
          ) : layout === 'diagram_callout' ? (
            <DiagramCalloutTemplate beat={beat} palette={palette} accent={accent} webglEnabled={webglEnabled} />
          ) : (
            <HeroMotionTemplate beat={beat} palette={palette} accent={accent} webglEnabled={webglEnabled} />
          )}
        </div>
      )}

      {/* Kinetic word-by-word captions (strictly 3-4 words visible at a time) */}
      <div style={{position: 'relative', zIndex: 5, width: '100%', display: 'flex', justifyContent: 'center'}}>
        <KineticCaptions
          narration={beat.narration}
          durationFrames={dur}
          accent={accent}
          isPayoff={beat.is_payoff}
        />
      </div>
    </AbsoluteFill>
  );
};

export const ShortMain: React.FC<BeatsPayload> = (props) => {
  const frame = useCurrentFrame();
  const {durationInFrames} = useVideoConfig();
  const palette: PaletteConfig = {
    ...DEFAULT_PALETTE,
    ...(props.palette || {}),
  };
  const beats = Array.isArray(props.beats) ? props.beats : [];

  let cursor = 0;
  const scheduled = beats.map((beat) => {
    const dur = Math.max(15, Math.round(Number(beat.duration_frames) || 90));
    const start =
      typeof beat.start_frame === 'number' && beat.start_frame >= 0
        ? Math.round(beat.start_frame)
        : cursor;
    cursor = start + dur;
    return {beat, start, dur};
  });

  const activeEntry =
    scheduled.find((s) => frame >= s.start && frame < s.start + s.dur) ||
    scheduled[scheduled.length - 1];
  const activeAccent = activeEntry?.beat.accent_color || palette.accent;

  const overallProgress = interpolate(
    frame,
    [0, Math.max(1, durationInFrames - 1)],
    [0, 100],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );

  return (
    <AbsoluteFill
      style={{
        backgroundColor: palette.bg_primary,
        fontFamily:
          "'Inter', 'DejaVu Sans', system-ui, -apple-system, BlinkMacSystemFont, sans-serif",
        overflow: 'hidden',
      }}
    >
      {/* Persistent stage shared continuously across ALL beats */}
      <PersistentCinematicStage palette={palette} activeAccent={activeAccent} />

      {/* Top continuous timeline progress bar */}
      <div
        style={{
          position: 'absolute',
          top: 44,
          left: 52,
          right: 52,
          height: 12,
          borderRadius: 99,
          backgroundColor: 'rgba(255, 255, 255, 0.14)',
          overflow: 'hidden',
          zIndex: 30,
        }}
      >
        <div
          style={{
            height: '100%',
            width: `${overallProgress}%`,
            borderRadius: 99,
            backgroundColor: activeAccent,
            boxShadow: `0 0 18px ${activeAccent}AA`,
          }}
        />
      </div>

      {/* Full-frame animated beats */}
      {scheduled.map(({beat, start, dur}, idx) => (
        <Sequence
          key={`beat-${beat.beat_number}-${start}`}
          from={start}
          durationInFrames={dur}
        >
          <BeatScene
            beat={beat}
            palette={palette}
            totalBeats={scheduled.length}
            index={idx}
            webglEnabled={props.webgl_enabled !== false}
          />
        </Sequence>
      ))}
    </AbsoluteFill>
  );
};
