import React, {useMemo} from 'react';
import {
  AbsoluteFill,
  Audio,
  Img,
  OffthreadVideo,
  Sequence,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {
  BlokwiseBeat,
  BlokwiseShortManifest,
  CalloutCircle,
  getBeatDurationInFrames,
  resolvePublicAsset,
} from './types';

const VOICE_VOLUME = 1.0;
const MUSIC_BASE_VOLUME = 0.14;
const MUSIC_FADE_OUT_SEC = 2.0;
const SFX_VOLUME = 0.35;
const ACCENT_YELLOW = '#facc15';
const CALLOUT_RED = '#ef4444';

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function splitCaption(
  narration: string,
  anchorPhrase: string,
): Array<{text: string; highlighted: boolean}> {
  const text = (narration || '').trim();
  const anchor = (anchorPhrase || '').trim();
  if (!text) return [];
  if (!anchor) return [{text, highlighted: false}];

  const pattern = escapeRegExp(anchor).replace(/\s+/g, '\\s+');
  const match = new RegExp(`(${pattern})`, 'i').exec(text);
  if (!match || match.index === undefined) {
    return [{text, highlighted: false}];
  }
  const parts: Array<{text: string; highlighted: boolean}> = [];
  if (match.index > 0) parts.push({text: text.slice(0, match.index), highlighted: false});
  parts.push({text: match[0], highlighted: true});
  const end = match.index + match[0].length;
  if (end < text.length) parts.push({text: text.slice(end), highlighted: false});
  return parts;
}

function getStampTone(stamp: string): {bg: string; border: string; text: string} {
  const upper = stamp.toUpperCase();
  if (/(HOLD|PASS|WORK|SAFE|LOCK|WIN|SUCCESS|FIXED|SOLID)/.test(upper)) {
    return {
      bg: 'rgba(20, 83, 45, 0.90)',
      border: '#22c55e',
      text: '#bbf7d0',
    };
  }
  if (/(LEAK|CRACK|FAIL|BEND|TILT|SINK|SHIFT|BREAK|FLOOD|WEAK)/.test(upper)) {
    return {
      bg: 'rgba(127, 29, 29, 0.90)',
      border: '#ef4444',
      text: '#fecaca',
    };
  }
  return {
    bg: 'rgba(113, 63, 18, 0.90)',
    border: ACCENT_YELLOW,
    text: '#fef08a',
  };
}

const BeatMedia: React.FC<{
  beat: BlokwiseBeat;
  durationInFrames: number;
  beatIndex: number;
}> = ({beat, durationInFrames, beatIndex}) => {
  const frame = useCurrentFrame();
  const src = resolvePublicAsset(beat.mediaUrl);
  if (!src) {
    return <AbsoluteFill style={{backgroundColor: '#0b1220'}} />;
  }

  if (beat.mediaType === 'video') {
    return (
      <AbsoluteFill style={{overflow: 'hidden', backgroundColor: '#0b1220'}}>
        <OffthreadVideo
          src={src}
          muted
          style={{
            width: '100%',
            height: '100%',
            objectFit: 'cover',
          }}
        />
      </AbsoluteFill>
    );
  }

  const maxF = Math.max(1, durationInFrames - 1);
  const zoomIn = beatIndex % 2 === 0;
  const kenBurnsScale = interpolate(
    frame,
    [0, maxF],
    zoomIn ? [1.02, 1.12] : [1.12, 1.02],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const panDir = beatIndex % 3 === 0 ? 1 : beatIndex % 3 === 1 ? -1 : 0;
  const tx = interpolate(frame, [0, maxF], [-18 * panDir, 18 * panDir], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const ty = interpolate(frame, [0, maxF], zoomIn ? [10, -14] : [-12, 12], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });

  return (
    <AbsoluteFill style={{overflow: 'hidden', backgroundColor: '#0b1220'}}>
      <Img
        src={src}
        style={{
          width: '100%',
          height: '100%',
          objectFit: 'cover',
          transform: `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0) scale(${kenBurnsScale.toFixed(4)})`,
          transformOrigin: 'center center',
        }}
      />
    </AbsoluteFill>
  );
};

const TopHud: React.FC<{
  badgeLabel: string;
  stageTitle: string;
  totalBeats: number;
  activeIndex: number;
  localProgress: number;
}> = ({badgeLabel, stageTitle, totalBeats, activeIndex, localProgress}) => {
  const segments = Math.max(1, totalBeats);
  return (
    <div
      style={{
        position: 'absolute',
        top: 96,
        left: 44,
        right: 44,
        display: 'flex',
        flexDirection: 'column',
        gap: 18,
        pointerEvents: 'none',
      }}
    >
      {/* N-segment progress bar */}
      <div style={{display: 'flex', gap: 8, width: '100%'}}>
        {Array.from({length: segments}).map((_, idx) => {
          const fillPct = idx < activeIndex ? 100 : idx === activeIndex ? Math.max(4, localProgress * 100) : 0;
          return (
            <div
              key={idx}
              style={{
                flex: 1,
                height: 8,
                borderRadius: 999,
                backgroundColor: 'rgba(255, 255, 255, 0.24)',
                overflow: 'hidden',
              }}
            >
              <div
                style={{
                  height: '100%',
                  width: `${fillPct.toFixed(2)}%`,
                  borderRadius: 999,
                  backgroundColor: ACCENT_YELLOW,
                }}
              />
            </div>
          );
        })}
      </div>

      {/* Dual pill: dynamic badge label (#facc15) + STAGE_TITLE (dark) */}
      <div style={{display: 'inline-flex', alignItems: 'center', alignSelf: 'flex-start', borderRadius: 999, overflow: 'hidden', boxShadow: '0 10px 28px rgba(0, 0, 0, 0.45)'}}>
        <div
          style={{
            backgroundColor: ACCENT_YELLOW,
            color: '#0f172a',
            fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif",
            fontWeight: 900,
            fontSize: 28,
            letterSpacing: '0.06em',
            textTransform: 'uppercase',
            padding: '12px 24px',
            whiteSpace: 'nowrap',
          }}
        >
          {badgeLabel}
        </div>
        <div
          style={{
            backgroundColor: 'rgba(15, 23, 42, 0.88)',
            color: '#f8fafc',
            fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif",
            fontWeight: 800,
            fontSize: 26,
            letterSpacing: '0.04em',
            textTransform: 'uppercase',
            padding: '12px 26px',
            borderTop: '2px solid rgba(255,255,255,0.16)',
            borderRight: '2px solid rgba(255,255,255,0.16)',
            borderBottom: '2px solid rgba(255,255,255,0.16)',
            borderTopRightRadius: 999,
            borderBottomRightRadius: 999,
            whiteSpace: 'nowrap',
            maxWidth: 680,
            overflow: 'hidden',
            textOverflow: 'ellipsis',
          }}
        >
          {stageTitle}
        </div>
      </div>
    </div>
  );
};

const CalloutOverlay: React.FC<{
  callouts: CalloutCircle[];
  durationInFrames: number;
}> = ({callouts, durationInFrames}) => {
  const frame = useCurrentFrame();
  const {fps, width, height} = useVideoConfig();

  if (!callouts.length) return null;

  const enter = spring({
    frame: Math.max(0, frame - 6),
    fps,
    config: {damping: 14, stiffness: 190, mass: 0.7},
  });
  const exit = interpolate(
    frame,
    [Math.max(0, durationInFrames - 8), Math.max(1, durationInFrames - 1)],
    [1, 0],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const pulse = 1 + 0.06 * Math.sin(frame / 4.5);

  return (
    <svg
      width={width}
      height={height}
      style={{position: 'absolute', inset: 0, pointerEvents: 'none', opacity: exit}}
    >
      {callouts.map((c, idx) => {
        const cx = Math.max(0.08, Math.min(0.92, c.x)) * width;
        const cy = Math.max(0.14, Math.min(0.84, c.y)) * height;
        const baseR = Math.max(0.04, Math.min(0.24, c.radius)) * width;
        const r = baseR * enter * pulse;
        return (
          <g key={idx}>
            <circle
              cx={cx}
              cy={cy}
              r={r + 8}
              fill="none"
              stroke="rgba(239, 68, 68, 0.35)"
              strokeWidth={14}
            />
            <circle
              cx={cx}
              cy={cy}
              r={r}
              fill="rgba(239, 68, 68, 0.08)"
              stroke={CALLOUT_RED}
              strokeWidth={8}
            />
          </g>
        );
      })}
    </svg>
  );
};

const StatusStamp: React.FC<{
  label: string;
  durationInFrames: number;
}> = ({label, durationInFrames}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();

  const punch = spring({
    frame: Math.max(0, frame - 10),
    fps,
    config: {damping: 11, stiffness: 260, mass: 0.6},
  });
  const exitOpacity = interpolate(
    frame,
    [Math.max(0, durationInFrames - 8), Math.max(1, durationInFrames - 1)],
    [1, 0],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const scale = interpolate(punch, [0, 1], [1.65, 1.0]);
  const opacity = interpolate(frame, [10, 14], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'}) * exitOpacity;
  const tone = getStampTone(label);

  return (
    <div
      style={{
        position: 'absolute',
        top: 290,
        right: 124,
        opacity,
        transform: `rotate(-9deg) scale(${scale.toFixed(4)})`,
        pointerEvents: 'none',
      }}
    >
      <div
        style={{
          backgroundColor: tone.bg,
          border: `6px solid ${tone.border}`,
          color: tone.text,
          borderRadius: 14,
          padding: '10px 28px',
          fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif",
          fontWeight: 900,
          fontSize: 44,
          letterSpacing: '0.14em',
          textTransform: 'uppercase',
          boxShadow: '0 16px 36px rgba(0, 0, 0, 0.55)',
        }}
      >
        {label}
      </div>
    </div>
  );
};

const OutlinedCaption: React.FC<{
  narration: string;
  anchorPhrase: string;
  durationInFrames: number;
}> = ({narration, anchorPhrase, durationInFrames}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();

  const segments = useMemo(
    () => splitCaption(narration, anchorPhrase),
    [narration, anchorPhrase],
  );
  if (!segments.length) return null;

  const pop = spring({
    frame,
    fps,
    config: {damping: 13, stiffness: 220, mass: 0.65},
  });
  const exit = interpolate(
    frame,
    [Math.max(0, durationInFrames - 5), Math.max(1, durationInFrames - 1)],
    [1, 0],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const opacity = interpolate(frame, [0, 3], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'}) * exit;

  return (
    <div
      style={{
        position: 'absolute',
        left: 52,
        right: 112,
        bottom: 340,
        display: 'flex',
        justifyContent: 'center',
        pointerEvents: 'none',
      }}
    >
      <p
        style={{
          margin: 0,
          opacity,
          transform: `translate3d(0, ${interpolate(pop, [0, 1], [16, 0]).toFixed(2)}px, 0) scale(${interpolate(pop, [0, 1], [0.92, 1]).toFixed(4)})`,
          fontFamily: "'Inter', 'Noto Sans', 'Helvetica Neue', Arial, sans-serif",
          fontWeight: 900,
          fontSize: 58,
          lineHeight: 1.18,
          textAlign: 'center',
          letterSpacing: '-0.01em',
          color: '#FFFFFF',
          WebkitTextStroke: '3px rgba(0, 0, 0, 0.92)',
          paintOrder: 'stroke fill',
          textShadow:
            '0 5px 0 rgba(0,0,0,0.92), 0 10px 24px rgba(0,0,0,0.85), 3px 3px 0 rgba(0,0,0,0.88), -3px -3px 0 rgba(0,0,0,0.88)',
        }}
      >
        {segments.map((seg, i) =>
          seg.highlighted ? (
            <span key={i} style={{color: ACCENT_YELLOW}}>
              {seg.text}
            </span>
          ) : (
            <React.Fragment key={i}>{seg.text}</React.Fragment>
          ),
        )}
      </p>
    </div>
  );
};

interface SequencedBeat {
  beat: BlokwiseBeat;
  from: number;
  durationFrames: number;
  index: number;
}

export const BlokwiseShort: React.FC<BlokwiseShortManifest> = ({
  voiceUrl,
  musicUrl,
  beats = [],
}) => {
  const frame = useCurrentFrame();
  const {fps, durationInFrames, width, height} = useVideoConfig();

  const sequencedBeats: SequencedBeat[] = useMemo(() => {
    let cursor = 0;
    return beats.map((beat, index) => {
      const durationFrames = getBeatDurationInFrames(beat.durationSec, fps);
      const from = cursor;
      cursor += durationFrames;
      return {beat, from, durationFrames, index};
    });
  }, [beats, fps]);

  let activeIdx = 0;
  let localProgress = 0;
  for (let i = 0; i < sequencedBeats.length; i++) {
    const sb = sequencedBeats[i];
    if (frame >= sb.from && frame < sb.from + sb.durationFrames) {
      activeIdx = i;
      localProgress = Math.max(0, Math.min(1, (frame - sb.from) / Math.max(1, sb.durationFrames - 1)));
      break;
    }
    if (i === sequencedBeats.length - 1 && frame >= sb.from) {
      activeIdx = i;
      localProgress = 1;
    }
  }

  const activeBeat = sequencedBeats[activeIdx]?.beat;
  const fadeOutFrames = Math.round(MUSIC_FADE_OUT_SEC * fps);
  const fadeStartFrame = Math.max(0, durationInFrames - fadeOutFrames);
  const resolvedVoice = resolvePublicAsset(voiceUrl);
  const resolvedMusic = resolvePublicAsset(musicUrl);

  return (
    <AbsoluteFill style={{backgroundColor: '#0b1220', width, height}}>
      {sequencedBeats.map(({beat, from, durationFrames, index}) => {
        const sfxSrc = resolvePublicAsset(beat.sfxUrl);
        return (
          <Sequence
            key={`${beat.id}-${index}`}
            from={from}
            durationInFrames={durationFrames}
            name={`Beat ${beat.id}: ${beat.stageTitle}`}
          >
            <BeatMedia beat={beat} durationInFrames={durationFrames} beatIndex={index} />

            {/* Light edge-only readability scrims (zero blur over subject) */}
            <AbsoluteFill
              style={{
                pointerEvents: 'none',
                background:
                  'linear-gradient(to bottom, rgba(0,0,0,0.52) 0%, rgba(0,0,0,0) 20%, rgba(0,0,0,0) 62%, rgba(0,0,0,0.68) 100%)',
              }}
            />

            {Array.isArray(beat.callouts) && beat.callouts.length > 0 ? (
              <CalloutOverlay callouts={beat.callouts} durationInFrames={durationFrames} />
            ) : null}

            {beat.statusStamp ? (
              <StatusStamp label={beat.statusStamp} durationInFrames={durationFrames} />
            ) : null}

            <OutlinedCaption
              narration={beat.narration}
              anchorPhrase={beat.anchorPhrase}
              durationInFrames={durationFrames}
            />

            {sfxSrc ? <Audio src={sfxSrc} volume={SFX_VOLUME} /> : null}
          </Sequence>
        );
      })}

      {/* Persistent top HUD: N-segment progress bar + dual pill */}
      {activeBeat ? (
        <TopHud
          badgeLabel={activeBeat.badgeLabel || `FACT ${activeBeat.attemptNumber || activeIdx + 1}`}
          stageTitle={activeBeat.stageTitle || 'MOMENT'}
          totalBeats={sequencedBeats.length}
          activeIndex={activeIdx}
          localProgress={localProgress}
        />
      ) : null}

      {/* Master Audio Mix */}
      {resolvedVoice ? <Audio src={resolvedVoice} volume={VOICE_VOLUME} /> : null}
      {resolvedMusic ? (
        <Audio
          src={resolvedMusic}
          loop
          volume={(f) => {
            if (durationInFrames <= 1) return MUSIC_BASE_VOLUME;
            return interpolate(
              f,
              [fadeStartFrame, Math.max(fadeStartFrame + 1, durationInFrames - 1)],
              [MUSIC_BASE_VOLUME, 0],
              {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
            );
          }}
        />
      ) : null}
    </AbsoluteFill>
  );
};
