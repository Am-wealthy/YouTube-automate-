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
  ShortVisualStyle,
  WordTiming,
  getBeatDurationInFrames,
  resolvePublicAsset,
} from './types';

const DEFAULT_STYLE: Required<ShortVisualStyle> = {
  id: 'amber_pulse',
  accentColor: '#facc15',
  accentTextColor: '#0f172a',
  surfaceColor: 'rgba(15, 23, 42, 0.88)',
  bgColor: '#0b1220',
  hudLayout: 'dual_pill',
  progressStyle: 'segmented',
  captionStyle: 'karaoke_pop',
  captionBottom: 768,
  captionFontSize: 66,
  captionUppercase: true,
  stampAngleDeg: -9,
  stampSide: 'right',
  scrimTint: '0, 0, 0',
  calloutColor: '#ef4444',
  motionMode: 'zoom_alt',
};

const VOICE_VOLUME = 1.0;
const SOURCE_VIDEO_VOLUME = 0.16;
const MUSIC_BASE_VOLUME = 0.063; // -24 dB target (inside -22 dB to -26 dB)
const MUSIC_DUCK_VOLUME = 0.056; // -25 dB gently ducked during active speech
const MUSIC_PAUSE_VOLUME = 0.075; // -22.5 dB subtle swell during inter-beat pauses
const MUSIC_FADE_OUT_SEC = 2.0;
const SFX_VOLUME = 0.18;
const ACCENT_YELLOW = '#facc15';
const CALLOUT_RED = '#ef4444';

interface TimedWord {
  text: string;
  startFrame: number;
  endFrame: number;
}

const CAPTION_WORDS_PER_CHUNK = 3;

function buildTimedWords(
  narration: string,
  durationInFrames: number,
  fps: number,
  wordTimings?: WordTiming[],
): TimedWord[] {
  const safeFrames = Math.max(12, durationInFrames);
  // Leave a tiny breathing margin at the end so the final word settles cleanly before the cut
  const usableFrames = Math.max(8, safeFrames - 2);

  if (Array.isArray(wordTimings) && wordTimings.length > 0) {
    const valid = wordTimings.filter(
      (w) => w && typeof w.text === 'string' && w.text.trim().length > 0 && Number.isFinite(w.startSec),
    );
    if (valid.length > 0) {
      return valid.map((w, idx) => {
        const startF = Math.max(0, Math.min(usableFrames - 1, Math.round(w.startSec * fps)));
        const rawEnd = Number.isFinite(w.endSec) && w.endSec > w.startSec
          ? Math.round(w.endSec * fps)
          : idx < valid.length - 1
            ? Math.round(valid[idx + 1].startSec * fps)
            : usableFrames;
        const endF = Math.max(startF + 1, Math.min(usableFrames, rawEnd));
        return {text: w.text.trim(), startFrame: startF, endFrame: endF};
      });
    }
  }

  const tokens = (narration || '').trim().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return [];

  // Deterministic character + punctuation weighted fallback when TTS word boundaries are absent
  const weights = tokens.map((tok) => {
    const letters = tok.replace(/[^a-zA-Z0-9]/g, '').length;
    const base = Math.max(2, letters) + 1.2;
    const pause = /[.!?]$/.test(tok) ? 3.2 : /[,;:—-]$/.test(tok) ? 1.8 : 0;
    return base + pause;
  });
  const totalW = weights.reduce((a, b) => a + b, 0) || 1;
  let cursor = 0;
  return tokens.map((tok, i) => {
    const span = (weights[i] / totalW) * usableFrames;
    const startF = Math.round(cursor);
    cursor += span;
    const endF = i === tokens.length - 1 ? usableFrames : Math.max(startF + 1, Math.round(cursor));
    return {text: tok, startFrame: startF, endFrame: Math.min(usableFrames, endF)};
  });
}

function groupWordsIntoChunks(words: TimedWord[], chunkSize: number = CAPTION_WORDS_PER_CHUNK): TimedWord[][] {
  if (words.length === 0) return [];
  const chunks: TimedWord[][] = [];
  for (let i = 0; i < words.length; i += chunkSize) {
    chunks.push(words.slice(i, i + chunkSize));
  }
  // Avoid leaving a lonely 1-word final flash by merging it into the previous chunk (max 4 words)
  if (chunks.length >= 2 && chunks[chunks.length - 1].length === 1 && chunks[chunks.length - 2].length < 4) {
    const orphan = chunks.pop()!;
    chunks[chunks.length - 1].push(...orphan);
  }
  return chunks;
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
  style: Required<ShortVisualStyle>;
}> = ({beat, durationInFrames, beatIndex, style}) => {
  const frame = useCurrentFrame();
  const src = resolvePublicAsset(beat.mediaUrl);
  if (!src) {
    return <AbsoluteFill style={{backgroundColor: style.bgColor}} />;
  }

  if (beat.mediaType === 'video') {
    return (
      <AbsoluteFill style={{overflow: 'hidden', backgroundColor: style.bgColor}}>
        <OffthreadVideo
          src={src}
          volume={SOURCE_VIDEO_VOLUME}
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
  const cm = beat.cameraMotion;
  const mode = style.motionMode;
  let kenBurnsScale = 1.04;
  let tx = 0;
  let ty = 0;

  if (cm === 'zoom_in_slow') {
    kenBurnsScale = interpolate(frame, [0, maxF], [1.01, 1.09], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  } else if (cm === 'zoom_out_slow') {
    kenBurnsScale = interpolate(frame, [0, maxF], [1.10, 1.01], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  } else if (cm === 'pan_left') {
    kenBurnsScale = 1.12;
    tx = interpolate(frame, [0, maxF], [34, -34], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  } else if (cm === 'pan_right') {
    kenBurnsScale = 1.12;
    tx = interpolate(frame, [0, maxF], [-34, 34], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  } else if (cm === 'shake_intense') {
    kenBurnsScale = 1.10 + 0.02 * Math.abs(Math.sin(frame / 2.2));
    tx = 14 * Math.sin(frame * 1.9);
    ty = 10 * Math.cos(frame * 2.3);
  } else {
    const zoomIn = mode === 'zoom_push' ? true : beatIndex % 2 === 0;
    const scaleRange: [number, number] =
      mode === 'pan_drift' ? [1.08, 1.11] : zoomIn ? [1.02, 1.13] : [1.13, 1.02];
    kenBurnsScale = interpolate(frame, [0, maxF], scaleRange, {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
    const panAmp = mode === 'pan_drift' ? 28 : 16;
    const panDir = beatIndex % 3 === 0 ? 1 : beatIndex % 3 === 1 ? -1 : 0;
    tx = interpolate(frame, [0, maxF], [-panAmp * panDir, panAmp * panDir], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
    ty = interpolate(frame, [0, maxF], zoomIn ? [10, -14] : [-12, 12], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  }

  return (
    <AbsoluteFill style={{overflow: 'hidden', backgroundColor: style.bgColor}}>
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

const AtmosphericOverlay: React.FC<{overlay?: string}> = ({overlay}) => {
  const frame = useCurrentFrame();
  const ov = (overlay || 'none').toLowerCase();
  if (ov === 'none') return null;
  if (ov === 'embers_fire') {
    const pulse = 0.20 + 0.06 * Math.sin(frame / 4);
    return (
      <AbsoluteFill
        style={{
          pointerEvents: 'none',
          background: `radial-gradient(circle at 50% 95%, rgba(255,115,29,${pulse.toFixed(3)}) 0%, rgba(220,38,38,0.08) 42%, rgba(0,0,0,0) 75%)`,
          mixBlendMode: 'screen',
        }}
      />
    );
  }
  if (ov === 'fog_mist') {
    const drift = (frame * 0.6) % 40;
    return (
      <AbsoluteFill
        style={{
          pointerEvents: 'none',
          background: `linear-gradient(to top, rgba(226,232,240,0.22) 0%, rgba(203,213,225,0.08) ${32 + (drift % 12)}%, rgba(0,0,0,0) 68%)`,
        }}
      />
    );
  }
  if (ov === 'rain_storm') {
    const shift = (frame * 18) % 120;
    return (
      <AbsoluteFill
        style={{
          pointerEvents: 'none',
          backgroundColor: 'rgba(15, 23, 42, 0.14)',
          backgroundImage: 'repeating-linear-gradient(108deg, rgba(186,230,253,0.16) 0px, rgba(186,230,253,0.16) 2px, transparent 2px, transparent 48px)',
          backgroundPosition: `${shift}px ${shift * 2}px`,
        }}
      />
    );
  }
  if (ov === 'light_rays') {
    const sway = 0.16 + 0.05 * Math.sin(frame / 14);
    return (
      <AbsoluteFill
        style={{
          pointerEvents: 'none',
          background: `linear-gradient(132deg, rgba(254,240,138,${sway.toFixed(3)}) 0%, rgba(254,240,138,0.05) 38%, rgba(0,0,0,0) 65%)`,
          mixBlendMode: 'screen',
        }}
      />
    );
  }
  if (ov === 'dust_particles') {
    const shift = (frame * 0.8) % 80;
    return (
      <AbsoluteFill
        style={{
          pointerEvents: 'none',
          backgroundImage: 'radial-gradient(rgba(255,255,255,0.26) 2px, transparent 3px)',
          backgroundSize: '120px 120px',
          backgroundPosition: `${shift}px ${-shift * 0.6}px`,
          opacity: 0.45,
        }}
      />
    );
  }
  return null;
};

const TopHud: React.FC<{
  badgeLabel: string;
  stageTitle: string;
  totalBeats: number;
  activeIndex: number;
  localProgress: number;
  style: Required<ShortVisualStyle>;
}> = ({badgeLabel, stageTitle, totalBeats, activeIndex, localProgress, style}) => {
  const segments = Math.max(1, totalBeats);
  const overallPct = Math.max(2, ((activeIndex + localProgress) / segments) * 100);
  const accent = style.accentColor;
  const accentText = style.accentTextColor;
  const surface = style.surfaceColor;

  const progressBar =
    style.progressStyle === 'thin_line' ? (
      <div style={{width: '100%', height: 6, backgroundColor: 'rgba(255,255,255,0.22)', borderRadius: 4, overflow: 'hidden'}}>
        <div style={{width: `${overallPct.toFixed(2)}%`, height: '100%', backgroundColor: accent, borderRadius: 4}} />
      </div>
    ) : style.progressStyle === 'dots' ? (
      <div style={{display: 'flex', gap: 12, justifyContent: 'center', width: '100%'}}>
        {Array.from({length: segments}).map((_, idx) => {
          const isCur = idx === activeIndex;
          const isDone = idx < activeIndex;
          return (
            <div
              key={idx}
              style={{
                width: isCur ? 38 : 12,
                height: 12,
                borderRadius: 999,
                backgroundColor: isCur || isDone ? accent : 'rgba(255,255,255,0.28)',
              }}
            />
          );
        })}
      </div>
    ) : (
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
                  backgroundColor: accent,
                }}
              />
            </div>
          );
        })}
      </div>
    );

  const fontStack = "'Inter', 'Noto Sans', Arial, sans-serif";
  let headerContent: React.ReactNode;
  if (style.hudLayout === 'editorial_bar') {
    headerContent = (
      <div style={{display: 'inline-flex', alignItems: 'stretch', alignSelf: 'flex-start', backgroundColor: surface, borderLeft: `8px solid ${accent}`, boxShadow: '0 10px 26px rgba(0,0,0,0.42)'}}>
        <div style={{padding: '12px 24px', display: 'flex', flexDirection: 'column', gap: 2}}>
          <span style={{color: accent, fontFamily: fontStack, fontWeight: 900, fontSize: 22, letterSpacing: '0.12em', textTransform: 'uppercase'}}>{badgeLabel}</span>
          <span style={{color: '#f8fafc', fontFamily: fontStack, fontWeight: 800, fontSize: 30, letterSpacing: '0.02em', textTransform: 'uppercase', maxWidth: 740, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap'}}>{stageTitle}</span>
        </div>
      </div>
    );
  } else if (style.hudLayout === 'underline_header') {
    headerContent = (
      <div style={{display: 'flex', flexDirection: 'column', alignItems: 'center', alignSelf: 'center', gap: 8}}>
        <span style={{color: accent, fontFamily: fontStack, fontWeight: 900, fontSize: 24, letterSpacing: '0.16em', textTransform: 'uppercase', textShadow: '0 2px 12px rgba(0,0,0,0.9)'}}>{badgeLabel}</span>
        <span style={{color: '#ffffff', fontFamily: fontStack, fontWeight: 900, fontSize: 34, letterSpacing: '0.03em', textTransform: 'uppercase', textShadow: '0 3px 16px rgba(0,0,0,0.92)', paddingBottom: 8, borderBottom: `4px solid ${accent}`}}>{stageTitle}</span>
      </div>
    );
  } else if (style.hudLayout === 'minimal_tag') {
    headerContent = (
      <div style={{display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%'}}>
        <span style={{color: accentText, backgroundColor: accent, fontFamily: fontStack, fontWeight: 900, fontSize: 24, letterSpacing: '0.08em', textTransform: 'uppercase', padding: '8px 18px', borderRadius: 6}}>{badgeLabel}</span>
        <span style={{color: '#f8fafc', fontFamily: fontStack, fontWeight: 800, fontSize: 25, letterSpacing: '0.05em', textTransform: 'uppercase', textShadow: '0 3px 14px rgba(0,0,0,0.95)', maxWidth: 620, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap'}}>{stageTitle}</span>
      </div>
    );
  } else if (style.hudLayout === 'corner_badge') {
    headerContent = (
      <div style={{display: 'inline-flex', alignItems: 'center', gap: 14, alignSelf: 'flex-start', backgroundColor: surface, padding: '10px 22px', borderRadius: 12, border: `2px solid ${accent}`, boxShadow: '0 10px 24px rgba(0,0,0,0.45)'}}>
        <div style={{width: 12, height: 12, borderRadius: 999, backgroundColor: accent}} />
        <span style={{color: accent, fontFamily: fontStack, fontWeight: 900, fontSize: 24, letterSpacing: '0.08em', textTransform: 'uppercase'}}>{badgeLabel}</span>
        <span style={{color: 'rgba(255,255,255,0.35)', fontSize: 24}}>|</span>
        <span style={{color: '#f8fafc', fontFamily: fontStack, fontWeight: 800, fontSize: 25, textTransform: 'uppercase', maxWidth: 580, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap'}}>{stageTitle}</span>
      </div>
    );
  } else if (style.hudLayout === 'bracket_header') {
    headerContent = (
      <div style={{display: 'inline-flex', alignItems: 'center', gap: 14, alignSelf: 'flex-start', padding: '10px 22px', backgroundColor: surface, borderTop: `3px solid ${accent}`, borderBottom: `3px solid ${accent}`}}>
        <span style={{color: accent, fontFamily: fontStack, fontWeight: 900, fontSize: 25, letterSpacing: '0.1em', textTransform: 'uppercase'}}>[{badgeLabel}]</span>
        <span style={{color: '#ffffff', fontFamily: fontStack, fontWeight: 800, fontSize: 27, letterSpacing: '0.04em', textTransform: 'uppercase', maxWidth: 640, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap'}}>{stageTitle}</span>
      </div>
    );
  } else {
    headerContent = (
      <div style={{display: 'inline-flex', alignItems: 'center', alignSelf: 'flex-start', borderRadius: 999, overflow: 'hidden', boxShadow: '0 10px 28px rgba(0, 0, 0, 0.45)'}}>
        <div
          style={{
            backgroundColor: accent,
            color: accentText,
            fontFamily: fontStack,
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
            backgroundColor: surface,
            color: '#f8fafc',
            fontFamily: fontStack,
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
    );
  }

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
      {progressBar}
      {headerContent}
    </div>
  );
};

const CalloutOverlay: React.FC<{
  callouts: CalloutCircle[];
  durationInFrames: number;
  color?: string;
}> = ({callouts, durationInFrames, color = CALLOUT_RED}) => {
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
            <circle cx={cx} cy={cy} r={r + 8} fill="none" stroke={color} strokeOpacity={0.35} strokeWidth={14} />
            <circle cx={cx} cy={cy} r={r} fill="none" stroke={color} strokeWidth={8} />
          </g>
        );
      })}
    </svg>
  );
};

const StatusStamp: React.FC<{
  label: string;
  durationInFrames: number;
  style: Required<ShortVisualStyle>;
}> = ({label, durationInFrames, style}) => {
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
  const posStyle = style.stampSide === 'left' ? {left: 56} : {right: 124};

  return (
    <div
      style={{
        position: 'absolute',
        top: 290,
        ...posStyle,
        opacity,
        transform: `rotate(${style.stampAngleDeg}deg) scale(${scale.toFixed(4)})`,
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

const cleanDisplayTitle = (rawTitle: string): string =>
  String(rawTitle || '')
    .replace(/#\w+/g, '')
    .replace(/\s+/g, ' ')
    .replace(/^[\s\-|:—–]+|[\s\-|:—–]+$/g, '');

const OpeningTitleCard: React.FC<{
  title: string;
  durationInFrames: number;
  style: Required<ShortVisualStyle>;
}> = ({title, durationInFrames, style}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const displayTitle = cleanDisplayTitle(title);
  if (!displayTitle || frame >= durationInFrames) return null;

  const pop = spring({
    frame,
    fps,
    config: {damping: 16, stiffness: 220, mass: 0.7},
  });
  const fadeOut = interpolate(
    frame,
    [Math.max(1, durationInFrames - 10), durationInFrames],
    [1, 0],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const scale = interpolate(pop, [0, 1], [1.08, 1.0]);
  const fontSize = displayTitle.length > 52 ? 64 : displayTitle.length > 36 ? 72 : 80;

  return (
    <AbsoluteFill
      style={{
        backgroundColor: 'rgba(5, 7, 13, 0.88)',
        justifyContent: 'center',
        alignItems: 'center',
        padding: '0 72px',
        opacity: fadeOut,
        pointerEvents: 'none',
        zIndex: 45,
      }}
    >
      <div
        style={{
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          maxWidth: 940,
          transform: `scale(${scale.toFixed(4)})`,
        }}
      >
        <div
          style={{
            fontFamily: "'Inter', 'Noto Sans', 'Helvetica Neue', Arial, sans-serif",
            fontWeight: 800,
            fontSize: 28,
            letterSpacing: '0.24em',
            textTransform: 'uppercase',
            color: style.accentColor,
            marginBottom: 24,
            textShadow: '0 4px 16px rgba(0, 0, 0, 0.85)',
          }}
        >
          TODAY&apos;S TOPIC
        </div>
        <div
          style={{
            width: 148,
            height: 6,
            borderRadius: 999,
            backgroundColor: style.accentColor,
            marginBottom: 34,
            boxShadow: `0 0 24px ${style.accentColor}66`,
          }}
        />
        <div
          style={{
            fontFamily: "'Inter', 'Noto Sans', 'Helvetica Neue', Arial, sans-serif",
            fontWeight: 900,
            fontSize,
            lineHeight: 1.1,
            letterSpacing: '-0.025em',
            textAlign: 'center',
            color: '#FFFFFF',
            textShadow: '0 10px 34px rgba(0, 0, 0, 0.92), 0 4px 12px rgba(0, 0, 0, 0.9)',
            wordBreak: 'break-word',
          }}
        >
          {displayTitle}
        </div>
      </div>
    </AbsoluteFill>
  );
};

const SoloNumberCard: React.FC<{
  entryNumber: number;
  durationInFrames: number;
  style: Required<ShortVisualStyle>;
}> = ({entryNumber, durationInFrames, style}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const cardFrames = Math.max(16, Math.min(28, Math.round(durationInFrames * 0.30)));
  if (frame >= cardFrames) return null;

  const pop = spring({
    frame,
    fps,
    config: {damping: 12, stiffness: 260, mass: 0.6},
  });
  const fadeOut = interpolate(
    frame,
    [Math.max(1, cardFrames - 7), cardFrames],
    [1, 0],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const scale = interpolate(pop, [0, 1], [1.32, 1.0]);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: '#05070d',
        justifyContent: 'center',
        alignItems: 'center',
        opacity: fadeOut,
        pointerEvents: 'none',
        zIndex: 50,
      }}
    >
      <div
        style={{
          fontFamily: "'Inter', 'Noto Sans', 'Helvetica Neue', Arial, sans-serif",
          fontWeight: 900,
          fontSize: 420,
          lineHeight: 1,
          letterSpacing: '-0.04em',
          color: style.accentColor,
          transform: `scale(${scale.toFixed(4)})`,
          textShadow: `0 18px 64px rgba(0, 0, 0, 0.9), 0 0 42px ${style.accentColor}44`,
        }}
      >
        {entryNumber}
      </div>
    </AbsoluteFill>
  );
};

const OutlinedCaption: React.FC<{
  narration: string;
  wordTimings?: WordTiming[];
  durationInFrames: number;
  hideBeforeFrame?: number;
  style: Required<ShortVisualStyle>;
}> = ({narration, wordTimings, durationInFrames, hideBeforeFrame = 0, style}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();

  const timedWords = useMemo(
    () => buildTimedWords(narration, durationInFrames, fps, wordTimings),
    [narration, durationInFrames, fps, wordTimings],
  );
  const chunks = useMemo(() => groupWordsIntoChunks(timedWords), [timedWords]);
  if (!chunks.length) return null;
  // Wait until the opening title card finishes reading the exact title so captions never bleed underneath it
  if (hideBeforeFrame > 0 && frame < Math.max(0, hideBeforeFrame - 6)) return null;
  // Do not flash words before the narrator actually starts speaking
  if (frame < Math.max(0, chunks[0][0].startFrame - 2)) return null;

  let activeChunkIdx = 0;
  let activeWordIdxInChunk = 0;
  for (let ci = 0; ci < chunks.length; ci++) {
    const ch = chunks[ci];
    const chStart = ch[0].startFrame;
    const chEnd = ci < chunks.length - 1 ? chunks[ci + 1][0].startFrame : durationInFrames;
    if (frame >= chStart && frame < chEnd) {
      activeChunkIdx = ci;
      activeWordIdxInChunk = 0;
      for (let wi = 0; wi < ch.length; wi++) {
        if (frame >= ch[wi].startFrame) {
          activeWordIdxInChunk = wi;
        }
      }
      break;
    }
    if (ci === chunks.length - 1 && frame >= chStart) {
      activeChunkIdx = ci;
      activeWordIdxInChunk = ch.length - 1;
    }
  }

  const activeChunk = chunks[activeChunkIdx];
  const chunkStartFrame = activeChunk[0].startFrame;
  const activeWordStart = activeChunk[activeWordIdxInChunk].startFrame;

  const chunkPop = spring({
    frame: Math.max(0, frame - chunkStartFrame),
    fps,
    config: {damping: 14, stiffness: 260, mass: 0.55},
  });
  const wordPop = spring({
    frame: Math.max(0, frame - activeWordStart),
    fps,
    config: {damping: 12, stiffness: 320, mass: 0.45},
  });
  const exit = interpolate(
    frame,
    [Math.max(0, durationInFrames - 4), Math.max(1, durationInFrames - 1)],
    [1, 0],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const opacity = interpolate(frame, [0, 2], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'}) * exit;

  const accent = style.accentColor;
  const accentText = style.accentTextColor;
  const isBoxed = style.captionStyle === 'boxed_active';
  const isPill = style.captionStyle === 'pill_highlight';
  const isCleanGlow = style.captionStyle === 'clean_glow';

  return (
    <div
      style={{
        position: 'absolute',
        left: 52,
        right: 92,
        top: '60%',
        transform: 'translateY(-50%)',
        display: 'flex',
        justifyContent: 'center',
        pointerEvents: 'none',
      }}
    >
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'center',
          alignItems: 'center',
          columnGap: 18,
          rowGap: 12,
          opacity,
          transform: `translate3d(0, ${interpolate(chunkPop, [0, 1], [14, 0]).toFixed(2)}px, 0) scale(${interpolate(chunkPop, [0, 1], [0.92, 1]).toFixed(4)})`,
        }}
      >
        {activeChunk.map((w, i) => {
          const isActive = i === activeWordIdxInChunk;
          const isSpoken = i < activeWordIdxInChunk;
          const scale = isActive ? interpolate(wordPop, [0, 1], [0.96, isBoxed ? 1.06 : 1.12]) : 1.0;
          const highlightBg = isActive && (isBoxed || isPill) ? accent : 'transparent';
          const textColor =
            isActive && (isBoxed || isPill)
              ? accentText
              : isActive
                ? accent
                : isSpoken
                  ? 'rgba(255, 255, 255, 0.90)'
                  : '#FFFFFF';
          return (
            <span
              key={`${activeChunkIdx}-${i}-${w.text}`}
              style={{
                display: 'inline-block',
                fontFamily: "'Inter', 'Noto Sans', 'Helvetica Neue', Arial, sans-serif",
                fontWeight: 900,
                fontSize: style.captionFontSize,
                lineHeight: 1.1,
                textAlign: 'center',
                letterSpacing: '-0.015em',
                textTransform: style.captionUppercase ? 'uppercase' : 'none',
                color: textColor,
                backgroundColor: highlightBg,
                borderRadius: isPill ? 999 : isBoxed ? 12 : 0,
                padding: isActive && (isBoxed || isPill) ? '4px 16px' : '0px',
                transform: `scale(${scale.toFixed(4)})`,
                transformOrigin: 'center center',
                WebkitTextStroke: isActive && (isBoxed || isPill) ? '0px transparent' : '4px rgba(0, 0, 0, 0.94)',
                paintOrder: 'stroke fill',
                boxShadow: isActive && (isBoxed || isPill) ? '0 8px 22px rgba(0,0,0,0.48)' : 'none',
                textShadow:
                  isActive && (isBoxed || isPill)
                    ? 'none'
                    : isActive && isCleanGlow
                      ? `0 4px 18px ${accent}, 0 6px 14px rgba(0,0,0,0.9)`
                      : isActive
                        ? '0 6px 0 rgba(0,0,0,0.95), 0 12px 26px rgba(0,0,0,0.88)'
                        : '0 5px 0 rgba(0,0,0,0.94), 0 10px 22px rgba(0,0,0,0.85)',
              }}
            >
              {w.text}
            </span>
          );
        })}
      </div>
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
  title = '',
  titleEndSec,
  voiceUrl,
  musicUrl,
  visualStyle,
  beats = [],
}) => {
  const frame = useCurrentFrame();
  const {fps, durationInFrames, width, height} = useVideoConfig();
  const style: Required<ShortVisualStyle> = useMemo(
    () => ({...DEFAULT_STYLE, ...(visualStyle || {})}),
    [visualStyle],
  );

  const sequencedBeats: SequencedBeat[] = useMemo(() => {
    let cursor = 0;
    return beats.map((beat, index) => {
      const durationFrames =
        typeof beat.durationFrames === 'number' && Number.isFinite(beat.durationFrames) && beat.durationFrames > 0
          ? Math.max(15, Math.round(beat.durationFrames))
          : getBeatDurationInFrames(beat.durationSec, fps);
      const from = cursor;
      cursor += durationFrames;
      return {beat, from, durationFrames, index};
    });
  }, [beats, fps]);

  // Lock OpeningTitleCard duration to the exact moment the voiceover finishes reading the title
  const openingTitleCardFrames = useMemo(() => {
    if (sequencedBeats.length === 0 || !cleanDisplayTitle(title)) return 0;
    const beat0Frames = sequencedBeats[0].durationFrames;
    const measuredSec =
      typeof titleEndSec === 'number' && titleEndSec > 0
        ? titleEndSec
        : typeof sequencedBeats[0].beat.titleEndSec === 'number' && sequencedBeats[0].beat.titleEndSec > 0
          ? sequencedBeats[0].beat.titleEndSec
          : 0;
    if (measuredSec > 0) {
      return Math.min(Math.max(36, Math.round(measuredSec * fps)), Math.max(36, Math.min(135, beat0Frames - 18)));
    }
    return Math.min(82, Math.max(48, Math.round(beat0Frames * 0.55)));
  }, [sequencedBeats, title, titleEndSec, fps]);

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
    <AbsoluteFill style={{backgroundColor: style.bgColor, width, height}}>
      {sequencedBeats.map(({beat, from, durationFrames, index}) => {
        const sfxSrc = resolvePublicAsset(beat.sfxUrl);
        return (
          <Sequence
            key={`${beat.id}-${index}`}
            from={from}
            durationInFrames={durationFrames}
            name={`Beat ${beat.id}: ${beat.stageTitle}`}
          >
            <BeatMedia beat={beat} durationInFrames={durationFrames} beatIndex={index} style={style} />
            <AtmosphericOverlay overlay={beat.overlay} />

            {/* Light edge-only + subtle 60%-band readability scrim (zero blur over subject) */}
            <AbsoluteFill
              style={{
                pointerEvents: 'none',
                background: `linear-gradient(to bottom, rgba(${style.scrimTint},0.52) 0%, rgba(${style.scrimTint},0) 22%, rgba(${style.scrimTint},0) 42%, rgba(${style.scrimTint},0.42) 60%, rgba(${style.scrimTint},0.68) 100%)`,
              }}
            />

            {Array.isArray(beat.callouts) && beat.callouts.length > 0 ? (
              <CalloutOverlay callouts={beat.callouts} durationInFrames={durationFrames} color={style.calloutColor} />
            ) : null}

            {beat.statusStamp ? (
              <StatusStamp label={beat.statusStamp} durationInFrames={durationFrames} style={style} />
            ) : null}

            <OutlinedCaption
              narration={beat.caption_text || beat.narration}
              wordTimings={beat.words}
              durationInFrames={durationFrames}
              hideBeforeFrame={index === 0 ? openingTitleCardFrames : 0}
              style={style}
            />

            {sfxSrc ? <Audio src={sfxSrc} volume={SFX_VOLUME} /> : null}
          </Sequence>
        );
      })}

      {/* Persistent top HUD with per-video distinct layout & accent */}
      {activeBeat ? (
        <TopHud
          badgeLabel={activeBeat.badgeLabel || `FACT ${activeBeat.attemptNumber || activeIdx + 1}`}
          stageTitle={activeBeat.stageTitle || 'MOMENT'}
          totalBeats={sequencedBeats.length}
          activeIndex={activeIdx}
          localProgress={localProgress}
          style={style}
        />
      ) : null}

      {/* Bold Clickable Title pasted front-center at 0:00 while voiceover calls it out word-for-word */}
      {openingTitleCardFrames > 0 && sequencedBeats.length > 0 ? (
        <Sequence
          key="opening-title-card"
          from={sequencedBeats[0].from}
          durationInFrames={openingTitleCardFrames}
          name="Opening Title Card"
        >
          <OpeningTitleCard
            title={title}
            durationInFrames={openingTitleCardFrames}
            style={style}
          />
        </Sequence>
      ) : null}

      {/* Full-screen bold number reveal card FIRST (alone on screen before visuals/HUD/captions) */}
      {sequencedBeats.map(({beat, from, durationFrames, index}) => {
        const num = typeof beat.entryNumber === 'number' && beat.entryNumber >= 1 ? Math.round(beat.entryNumber) : 0;
        if (!num) return null;
        const prevNum = index > 0 ? Math.round(sequencedBeats[index - 1].beat.entryNumber || 0) : 0;
        if (prevNum === num) return null;
        return (
          <Sequence
            key={`numcard-${beat.id}-${index}`}
            from={from}
            durationInFrames={Math.min(28, durationFrames)}
            name={`Number ${num} Reveal`}
          >
            <SoloNumberCard entryNumber={num} durationInFrames={durationFrames} style={style} />
          </Sequence>
        );
      })}

      {/* Seamless loop-out settle (last 10 frames) so Shorts replay smoothly back into frame 0 */}
      {durationInFrames > 24 && frame >= durationInFrames - 10 ? (
        <AbsoluteFill
          style={{
            pointerEvents: 'none',
            backgroundColor: style.bgColor,
            opacity: interpolate(
              frame,
              [durationInFrames - 10, durationInFrames - 1],
              [0, 0.38],
              {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
            ),
            zIndex: 40,
          }}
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
            const fadeGain = interpolate(
              f,
              [fadeStartFrame, Math.max(fadeStartFrame + 1, durationInFrames - 1)],
              [1, 0.25],
              {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
            );
            // Gently duck under active spoken beats (-25 dB) and swell slightly in inter-beat pauses (-22.5 dB)
            let isInBeatPause = false;
            for (let i = 0; i < sequencedBeats.length; i++) {
              const sb = sequencedBeats[i];
              const beatEnd = sb.from + sb.durationFrames;
              const isLast = i === sequencedBeats.length - 1;
              const pauseFrames = isLast ? 18 : 10;
              if (f >= beatEnd - pauseFrames && f < beatEnd) {
                isInBeatPause = true;
                break;
              }
            }
            const targetVol = isInBeatPause ? MUSIC_PAUSE_VOLUME : MUSIC_DUCK_VOLUME;
            return targetVol * fadeGain;
          }}
        />
      ) : null}
    </AbsoluteFill>
  );
};
