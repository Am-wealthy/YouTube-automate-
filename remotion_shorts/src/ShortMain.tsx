import React from 'react';
import {
  AbsoluteFill,
  Img,
  OffthreadVideo,
  Sequence,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {BeatsPayload, PaletteConfig, ShortBeat} from './types';

const DEFAULT_PALETTE: PaletteConfig = {
  bg_primary: '#0B1120',
  bg_secondary: '#162036',
  surface: '#1E293B',
  stroke: '#0F172A',
  text_primary: '#F8FAFC',
  text_muted: '#CBD5E1',
  accent: '#FACC15',
};

const FallbackMotifBadge: React.FC<{motifId: string; accent: string}> = ({
  motifId,
  accent,
}) => {
  const label = motifId.replace(/_/g, ' ').toUpperCase();
  return (
    <div
      style={{
        width: 340,
        height: 340,
        borderRadius: 68,
        backgroundColor: '#1E293B',
        border: `10px solid #0F172A`,
        boxShadow: `0 18px 0 ${accent}33`,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 16,
      }}
    >
      <div
        style={{
          width: 112,
          height: 112,
          borderRadius: '50%',
          backgroundColor: accent,
          border: '8px solid #0F172A',
        }}
      />
      <div
        style={{
          color: '#F8FAFC',
          fontSize: 28,
          fontWeight: 900,
          letterSpacing: 2,
          textAlign: 'center',
          padding: '0 24px',
        }}
      >
        {label}
      </div>
    </div>
  );
};

const BeatScene: React.FC<{
  beat: ShortBeat;
  palette: PaletteConfig;
  totalBeats: number;
}> = ({beat, palette, totalBeats}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const dur = Math.max(15, Number(beat.duration_frames) || 90);
  const accent = beat.accent_color || palette.accent;

  // Entrance kinetic springs/curves matched to beat.transition
  const enterSpring = spring({
    frame,
    fps,
    config: {damping: 12, stiffness: 170, mass: 0.8},
  });
  const exitProgress = interpolate(
    frame,
    [Math.max(0, dur - 8), dur],
    [0, 1],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );

  let scale = 1;
  let translateY = 0;
  let opacity = 1;
  let rotateDeg = 0;

  switch (beat.transition) {
    case 'pop_in':
      scale = interpolate(enterSpring, [0, 1], [0.48, 1]);
      rotateDeg = interpolate(enterSpring, [0, 1], [-8, 0]);
      opacity = interpolate(frame, [0, 5], [0, 1], {extrapolateRight: 'clamp'});
      break;
    case 'zoom_in':
      scale = interpolate(frame, [0, dur], [0.84, 1.09], {
        extrapolateRight: 'clamp',
      });
      opacity = interpolate(frame, [0, 6], [0, 1], {extrapolateRight: 'clamp'});
      break;
    case 'slide_up':
      translateY = interpolate(enterSpring, [0, 1], [150, 0]);
      scale = interpolate(enterSpring, [0, 1], [0.92, 1]);
      opacity = interpolate(frame, [0, 6], [0, 1], {extrapolateRight: 'clamp'});
      break;
    case 'morph':
      scale = interpolate(enterSpring, [0, 1], [0.72, 1]);
      rotateDeg = interpolate(frame, [0, dur], [-3, 3]);
      opacity = interpolate(frame, [0, 10], [0, 1], {extrapolateRight: 'clamp'});
      break;
    case 'hard_cut':
    default:
      scale = interpolate(frame, [0, dur], [1.0, 1.06], {
        extrapolateRight: 'clamp',
      });
      opacity = 1;
      break;
  }

  // Subtle continuous breathing/float so visuals never sit static
  const floatY = Math.sin(frame / 11) * 10;
  const breathScale = 1 + Math.sin(frame / 18) * 0.02;
  const finalScale = scale * breathScale * (1 - exitProgress * 0.06);
  const finalOpacity =
    beat.transition === 'hard_cut'
      ? 1
      : opacity * (1 - exitProgress * 0.35);

  // Synced caption word highlighting
  const words = String(beat.narration || '').trim().split(/\s+/).filter(Boolean);
  const speakProgress = interpolate(frame, [0, Math.max(12, dur - 6)], [0, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const activeWordIdx = Math.min(
    Math.max(0, words.length - 1),
    Math.floor(speakProgress * words.length),
  );

  // Resolve visual source: optional pre-baked loop video -> inline data URL -> staticFile asset
  const loopSrc = beat.loop_path ? staticFile(beat.loop_path) : null;
  const imgSrc =
    beat.asset_data_url || (beat.asset_path ? staticFile(beat.asset_path) : null);

  return (
    <AbsoluteFill
      style={{
        justifyContent: 'space-between',
        alignItems: 'center',
        padding: '120px 64px 230px 64px',
        opacity: finalOpacity,
      }}
    >
      {/* Top callout area */}
      <div
        style={{
          minHeight: 112,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
          gap: 14,
        }}
      >
        <div
          style={{
            fontSize: 22,
            fontWeight: 800,
            letterSpacing: 4,
            color: palette.text_muted,
            textTransform: 'uppercase',
            opacity: 0.85,
          }}
        >
          {beat.is_payoff
            ? 'THE PAYOFF'
            : `BEAT ${beat.beat_number} / ${totalBeats}`}
        </div>
        {beat.onscreen_label ? (
          <div
            style={{
              transform: `scale(${interpolate(enterSpring, [0, 1], [0.7, 1])})`,
              backgroundColor: accent,
              color: '#0F172A',
              fontSize: 48,
              fontWeight: 900,
              letterSpacing: 1.5,
              padding: '14px 36px',
              borderRadius: 24,
              border: '8px solid #0F172A',
              boxShadow: '0 10px 0 #0F172A',
              textTransform: 'uppercase',
              textAlign: 'center',
              lineHeight: 1.05,
            }}
          >
            {beat.onscreen_label}
          </div>
        ) : null}
      </div>

      {/* Center animated motif / loop stage */}
      <div
        style={{
          position: 'relative',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          width: 600,
          height: 600,
          transform: `translateY(${translateY + floatY}px) scale(${finalScale}) rotate(${rotateDeg}deg)`,
        }}
      >
        {/* Soft colored backing ring */}
        <div
          style={{
            position: 'absolute',
            width: 520,
            height: 520,
            borderRadius: '50%',
            background: `radial-gradient(circle, ${accent}38 0%, ${accent}08 60%, transparent 72%)`,
          }}
        />

        {/* Sticker-style card frame matching toon SVG stroke language */}
        <div
          style={{
            position: 'relative',
            width: 470,
            height: 470,
            borderRadius: 72,
            backgroundColor: palette.surface,
            border: `10px solid ${palette.stroke}`,
            boxShadow: `0 22px 0 ${palette.stroke}, 0 0 0 4px ${accent}55`,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            overflow: 'hidden',
            padding: loopSrc ? 0 : 48,
          }}
        >
          {loopSrc ? (
            <OffthreadVideo
              src={loopSrc}
              muted
              style={{
                width: '100%',
                height: '100%',
                objectFit: 'cover',
              }}
            />
          ) : imgSrc ? (
            <Img
              src={imgSrc}
              style={{
                width: '100%',
                height: '100%',
                objectFit: 'contain',
              }}
            />
          ) : (
            <FallbackMotifBadge motifId={beat.motif_id} accent={accent} />
          )}
        </div>
      </div>

      {/* Bold lower-third synced captions (above YouTube Shorts chrome) */}
      <div
        style={{
          width: '100%',
          maxWidth: 920,
          minHeight: 240,
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'center',
          alignContent: 'center',
          gap: '10px 14px',
          padding: '26px 30px',
          borderRadius: 30,
          backgroundColor: 'rgba(11, 17, 32, 0.84)',
          border: `5px solid ${beat.is_payoff ? accent : 'rgba(248, 250, 252, 0.16)'}`,
          boxShadow: '0 14px 36px rgba(0, 0, 0, 0.45)',
        }}
      >
        {words.map((word, wi) => {
          const isActive = wi === activeWordIdx;
          const isSpoken = wi < activeWordIdx;
          return (
            <span
              key={`${wi}-${word}`}
              style={{
                fontSize: 54,
                fontWeight: 900,
                lineHeight: 1.16,
                letterSpacing: -0.5,
                color: isActive
                  ? accent
                  : isSpoken
                    ? palette.text_primary
                    : 'rgba(248, 250, 252, 0.58)',
                transform: isActive ? 'scale(1.09)' : 'scale(1)',
                display: 'inline-block',
                textShadow: '0 4px 0 #0F172A',
              }}
            >
              {word}
            </span>
          );
        })}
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
  const overallProgress = interpolate(
    frame,
    [0, Math.max(1, durationInFrames - 1)],
    [0, 100],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const driftX = Math.sin(frame / 55) * 45;
  const driftY = Math.cos(frame / 65) * 35;

  // Compute safe sequential frame ranges so beats never overlap accidentally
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

  return (
    <AbsoluteFill
      style={{
        backgroundColor: palette.bg_primary,
        fontFamily:
          "'Inter', 'DejaVu Sans', system-ui, -apple-system, BlinkMacSystemFont, sans-serif",
        overflow: 'hidden',
      }}
    >
      {/* Unified animated editorial grid background */}
      <AbsoluteFill
        style={{
          background: `radial-gradient(circle at ${50 + driftX * 0.25}% ${34 + driftY * 0.25}%, #1E293B 0%, ${palette.bg_secondary} 45%, ${palette.bg_primary} 100%)`,
        }}
      />
      <AbsoluteFill
        style={{
          opacity: 0.16,
          backgroundImage:
            'linear-gradient(to right, #94A3B8 1px, transparent 1px), linear-gradient(to bottom, #94A3B8 1px, transparent 1px)',
          backgroundSize: '72px 72px',
          transform: `translate(${driftX * 0.35}px, ${driftY * 0.35}px)`,
        }}
      />

      {/* Top progress bar */}
      <div
        style={{
          position: 'absolute',
          top: 52,
          left: 56,
          right: 56,
          height: 12,
          borderRadius: 99,
          backgroundColor: 'rgba(255, 255, 255, 0.14)',
          overflow: 'hidden',
          zIndex: 20,
        }}
      >
        <div
          style={{
            height: '100%',
            width: `${overallProgress}%`,
            borderRadius: 99,
            backgroundColor: palette.accent,
          }}
        />
      </div>

      {/* Beat sequences */}
      {scheduled.map(({beat, start, dur}) => (
        <Sequence
          key={`beat-${beat.beat_number}-${start}`}
          from={start}
          durationInFrames={dur}
        >
          <BeatScene
            beat={beat}
            palette={palette}
            totalBeats={scheduled.length}
          />
        </Sequence>
      ))}
    </AbsoluteFill>
  );
};
