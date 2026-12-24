import React from 'react';
import {
  Easing,
  Img,
  OffthreadVideo,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {PaletteConfig, ShortBeat} from './types';
import {ThreeModelProp} from './ThreeModelProp';

function extractNumberFromText(text: string): {
  value: number;
  prefix: string;
  unit: string;
} {
  const match = text.match(/([$€£]?)(\d[\d,]*(?:\.\d+)?)\s*(%|mph|km\/h|km|mi|m|s|sec|seconds?|ms|x|yrs?|years?|hrs?|hours?|min|°c|°f|k|m|b)?/i);
  if (!match) {
    return {value: 100, prefix: '', unit: '%'};
  }
  const num = Number(match[2].replace(/,/g, ''));
  return {
    value: Number.isFinite(num) && num > 0 ? num : 100,
    prefix: match[1] || '',
    unit: (match[3] || '').toUpperCase(),
  };
}

function formatCounter(val: number, target: number): string {
  if (!Number.isInteger(target)) {
    return val.toFixed(1);
  }
  return Math.round(val).toLocaleString('en-US');
}

const Silhouette2DFallback: React.FC<{
  size: number;
  accent: string;
  imgSrc: string | null;
}> = ({size, accent, imgSrc}) => {
  return (
    <div
      style={{
        position: 'relative',
        width: size,
        height: size,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
      }}
    >
      {/* Concentric rim halo */}
      <div
        style={{
          position: 'absolute',
          width: size * 0.94,
          height: size * 0.94,
          borderRadius: '50%',
          background: `radial-gradient(circle, ${accent}30 0%, rgba(15, 23, 42, 0.85) 68%, transparent 100%)`,
          border: `6px solid ${accent}88`,
        }}
      />
      {/* Clean geometric human silhouette emblem (no procedural 3D anatomy) */}
      <svg
        viewBox="0 0 240 240"
        style={{
          width: size * 0.78,
          height: size * 0.78,
          position: 'relative',
          filter: 'drop-shadow(0 14px 20px rgba(0,0,0,0.45))',
        }}
      >
        <circle cx="120" cy="120" r="102" fill="#0F172A" stroke={accent} strokeWidth="7" />
        <path
          d="M42 204 C48 156, 78 136, 120 136 C162 136, 192 156, 198 204 Z"
          fill="#E2E8F0"
          stroke="#0F172A"
          strokeWidth="6"
        />
        <circle cx="120" cy="88" r="36" fill="#E2E8F0" stroke="#0F172A" strokeWidth="6" />
        <path
          d="M90 156 L120 184 L150 156"
          fill="none"
          stroke={accent}
          strokeWidth="8"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
      {/* Paired motif badge in lower-right corner */}
      {imgSrc ? (
        <div
          style={{
            position: 'absolute',
            right: size * 0.04,
            bottom: size * 0.04,
            width: size * 0.34,
            height: size * 0.34,
            borderRadius: '50%',
            backgroundColor: '#1E293B',
            border: `6px solid ${accent}`,
            boxShadow: '0 8px 0 #0F172A',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 10,
          }}
        >
          <Img
            src={imgSrc}
            style={{width: '100%', height: '100%', objectFit: 'contain'}}
          />
        </div>
      ) : null}
    </div>
  );
};

const MotifVisual: React.FC<{
  beat: ShortBeat;
  accent: string;
  size: number;
  webglEnabled?: boolean;
}> = ({beat, accent, size, webglEnabled = true}) => {
  const loopSrc = beat.loop_path ? staticFile(beat.loop_path) : null;
  const imgSrc =
    beat.asset_data_url || (beat.asset_path ? staticFile(beat.asset_path) : null);

  const isSilhouetteFallback =
    beat.asset_source === 'rig_missing_silhouette_2d' ||
    (Boolean(beat.is_human_beat) && !beat.model_path);

  const twoDFallback = isSilhouetteFallback ? (
    <Silhouette2DFallback size={size} accent={accent} imgSrc={imgSrc} />
  ) : loopSrc ? (
    <OffthreadVideo
      src={loopSrc}
      muted
      style={{
        width: size,
        height: size,
        objectFit: 'cover',
        borderRadius: 48,
      }}
    />
  ) : imgSrc ? (
    <Img
      src={imgSrc}
      style={{
        width: size,
        height: size,
        objectFit: 'contain',
        filter: 'drop-shadow(0 18px 28px rgba(0, 0, 0, 0.45))',
      }}
    />
  ) : (
    <div
      style={{
        width: size * 0.85,
        height: size * 0.85,
        borderRadius: 64,
        backgroundColor: '#1E293B',
        border: '10px solid #0F172A',
        boxShadow: `0 18px 0 #0F172A, 0 0 0 5px ${accent}66`,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 18,
      }}
    >
      <div
        style={{
          width: size * 0.28,
          height: size * 0.28,
          borderRadius: '50%',
          backgroundColor: accent,
          border: '8px solid #0F172A',
        }}
      />
      <div
        style={{
          color: '#F8FAFC',
          fontSize: 30,
          fontWeight: 900,
          letterSpacing: 2,
          textAlign: 'center',
          padding: '0 24px',
        }}
      >
        {beat.motif_id.replace(/_/g, ' ').toUpperCase()}
      </div>
    </div>
  );

  if (webglEnabled && beat.model_path) {
    return (
      <ThreeModelProp
        modelPath={beat.model_path}
        size={size}
        accent={accent}
        cameraMove={beat.camera_move || 'float'}
        durationFrames={Math.max(15, Number(beat.duration_frames) || 90)}
        fallback={twoDFallback}
      />
    );
  }

  return twoDFallback;
};

/* -------------------------------------------------------------------------- */
/* Template 1: hero_motion                                                    */
/* Large foreground visual, sweeping speed lines, diagonal beam, micro-shake. */
/* -------------------------------------------------------------------------- */
export const HeroMotionTemplate: React.FC<{
  beat: ShortBeat;
  palette: PaletteConfig;
  accent: string;
  webglEnabled?: boolean;
}> = ({beat, palette, accent, webglEnabled = true}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const dur = Math.max(20, Number(beat.duration_frames) || 90);

  const enter = spring({
    frame,
    fps,
    config: {damping: 11, stiffness: 155, mass: 0.9},
  });

  // Subtle camera shake on punch-in frames (decays quickly)
  const shakeEnv = Math.exp(-frame / 7);
  const shakeX = Math.sin(frame * 2.4) * 14 * shakeEnv;
  const shakeY = Math.cos(frame * 3.1) * 9 * shakeEnv;

  const slideX = interpolate(enter, [0, 1], [-140, 0]);
  const driftX = interpolate(frame, [0, dur], [-18, 22], {
    extrapolateRight: 'clamp',
  });
  const zoom = interpolate(frame, [0, dur], [0.94, 1.12], {
    extrapolateRight: 'clamp',
  });
  const floatY = Math.sin(frame / 10) * 14;
  const tilt = Math.sin(frame / 17) * 3.2;

  const motionLines = [
    {y: 120, w: 320, delay: 0, h: 12},
    {y: 250, w: 460, delay: 4, h: 8},
    {y: 420, w: 380, delay: 8, h: 14},
    {y: 610, w: 500, delay: 2, h: 9},
    {y: 780, w: 340, delay: 6, h: 11},
    {y: 900, w: 280, delay: 10, h: 7},
  ];

  return (
    <div
      style={{
        position: 'relative',
        width: '100%',
        height: 980,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        transform: `translate(${shakeX}px, ${shakeY}px)`,
      }}
    >
      {/* Diagonal energy spotlight */}
      <div
        style={{
          position: 'absolute',
          width: 980,
          height: 520,
          background: `linear-gradient(125deg, transparent 10%, ${accent}2E 50%, transparent 90%)`,
          transform: `rotate(-14deg) translateY(${Math.sin(frame / 20) * 20}px)`,
          borderRadius: 99,
        }}
      />

      {/* Sweeping motion lines behind subject */}
      <svg
        viewBox="0 0 1080 980"
        style={{
          position: 'absolute',
          inset: 0,
          width: '100%',
          height: '100%',
          pointerEvents: 'none',
        }}
      >
        {motionLines.map((ln, idx) => {
          const cycle = ((frame + ln.delay * 5) * 26) % (1080 + ln.w);
          const x = cycle - ln.w;
          return (
            <rect
              key={idx}
              x={x}
              y={ln.y}
              width={ln.w}
              height={ln.h}
              rx={ln.h / 2}
              fill={idx % 2 === 0 ? accent : '#F8FAFC'}
              opacity={idx % 2 === 0 ? 0.26 : 0.14}
            />
          );
        })}
      </svg>

      {/* Large layered backing card */}
      <div
        style={{
          position: 'relative',
          width: 680,
          height: 680,
          borderRadius: 112,
          background: `linear-gradient(145deg, ${palette.surface}EE 0%, #0F172AF2 100%)`,
          border: `12px solid ${palette.stroke}`,
          boxShadow: `0 28px 0 ${palette.stroke}, 0 0 90px ${accent}38`,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          transform: `translateX(${slideX + driftX}px) translateY(${floatY}px) scale(${zoom}) rotate(${tilt}deg)`,
        }}
      >
        {/* Inner glowing ring */}
        <div
          style={{
            position: 'absolute',
            width: 540,
            height: 540,
            borderRadius: '50%',
            border: `5px dashed ${accent}66`,
            transform: `rotate(${frame * 0.9}deg)`,
          }}
        />
        <MotifVisual beat={beat} accent={accent} size={460} webglEnabled={webglEnabled} />
      </div>

      {/* Punch callout ribbon */}
      {beat.onscreen_label ? (
        <div
          style={{
            marginTop: -44,
            zIndex: 5,
            transform: `scale(${interpolate(enter, [0, 1], [0.65, 1])}) rotate(-2deg)`,
            backgroundColor: accent,
            color: '#0F172A',
            fontSize: 56,
            fontWeight: 900,
            letterSpacing: 1.5,
            padding: '16px 46px',
            borderRadius: 24,
            border: '9px solid #0F172A',
            boxShadow: '0 12px 0 #0F172A',
            textTransform: 'uppercase',
            textAlign: 'center',
          }}
        >
          {beat.onscreen_label}
        </div>
      ) : null}
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Template 2: split_compare                                                  */
/* Animated stacked top/bottom comparison cards with contrasting stat labels. */
/* -------------------------------------------------------------------------- */
export const SplitCompareTemplate: React.FC<{
  beat: ShortBeat;
  palette: PaletteConfig;
  accent: string;
  webglEnabled?: boolean;
}> = ({beat, palette, accent, webglEnabled = true}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const dur = Math.max(20, Number(beat.duration_frames) || 90);
  const sd = beat.scene_data || {};

  const topSpring = spring({
    frame,
    fps,
    config: {damping: 13, stiffness: 150},
  });
  const bottomSpring = spring({
    frame: Math.max(0, frame - 7),
    fps,
    config: {damping: 13, stiffness: 150},
  });
  const badgeSpring = spring({
    frame: Math.max(0, frame - 10),
    fps,
    config: {damping: 10, stiffness: 200},
  });

  const leftLabel = sd.compare_left_label || 'BEFORE';
  const leftValue = sd.compare_left_value || 'NORMAL';
  const rightLabel = sd.compare_right_label || 'AFTER';
  const rightValue = sd.compare_right_value || beat.onscreen_label || 'SHIFT';

  const topX = interpolate(topSpring, [0, 1], [-540, 0]);
  const bottomX = interpolate(bottomSpring, [0, 1], [540, 0]);
  const subtlePulse = 1 + Math.sin(frame / 14) * 0.015;
  const topDrift = interpolate(frame, [0, dur], [0, -8], {extrapolateRight: 'clamp'});
  const bottomDrift = interpolate(frame, [0, dur], [0, 8], {extrapolateRight: 'clamp'});

  return (
    <div
      style={{
        position: 'relative',
        width: '100%',
        height: 980,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 36,
        padding: '0 24px',
      }}
    >
      {/* Top card */}
      <div
        style={{
          width: '100%',
          maxWidth: 920,
          minHeight: 330,
          borderRadius: 44,
          background: 'linear-gradient(135deg, #1E293B 0%, #0F172A 100%)',
          border: '10px solid #0F172A',
          boxShadow: '0 18px 0 #0F172A, 0 0 0 4px #38BDF866',
          padding: '38px 46px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          transform: `translateX(${topX}px) translateY(${topDrift}px)`,
        }}
      >
        <div style={{display: 'flex', flexDirection: 'column', gap: 14, maxWidth: '64%'}}>
          <div
            style={{
              fontSize: 28,
              fontWeight: 900,
              letterSpacing: 3,
              color: '#38BDF8',
              textTransform: 'uppercase',
            }}
          >
            {leftLabel}
          </div>
          <div
            style={{
              fontSize: 66,
              fontWeight: 900,
              color: palette.text_primary,
              lineHeight: 1.05,
              textTransform: 'uppercase',
            }}
          >
            {leftValue}
          </div>
        </div>
        <div
          style={{
            width: 190,
            height: 190,
            borderRadius: '50%',
            backgroundColor: '#38BDF822',
            border: '6px solid #38BDF888',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
        >
          <MotifVisual beat={beat} accent="#38BDF8" size={140} webglEnabled={false} />
        </div>
      </div>

      {/* Center animated VS badge */}
      <div
        style={{
          position: 'absolute',
          zIndex: 10,
          width: 126,
          height: 126,
          borderRadius: '50%',
          backgroundColor: accent,
          border: '10px solid #0F172A',
          boxShadow: '0 10px 0 #0F172A',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          color: '#0F172A',
          fontSize: 44,
          fontWeight: 900,
          transform: `scale(${badgeSpring * subtlePulse}) rotate(${interpolate(badgeSpring, [0, 1], [-40, -6])}deg)`,
        }}
      >
        VS
      </div>

      {/* Bottom contrasting card */}
      <div
        style={{
          width: '100%',
          maxWidth: 920,
          minHeight: 330,
          borderRadius: 44,
          background: `linear-gradient(135deg, ${accent}24 0%, #1E293B 65%, #0F172A 100%)`,
          border: '10px solid #0F172A',
          boxShadow: `0 20px 0 #0F172A, 0 0 0 5px ${accent}AA`,
          padding: '38px 46px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          transform: `translateX(${bottomX}px) translateY(${bottomDrift}px) scale(${subtlePulse})`,
        }}
      >
        <div
          style={{
            width: 190,
            height: 190,
            borderRadius: '50%',
            backgroundColor: `${accent}26`,
            border: `6px solid ${accent}`,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
        >
          <MotifVisual beat={beat} accent={accent} size={146} webglEnabled={webglEnabled} />
        </div>
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'flex-end',
            gap: 14,
            maxWidth: '64%',
            textAlign: 'right',
          }}
        >
          <div
            style={{
              fontSize: 28,
              fontWeight: 900,
              letterSpacing: 3,
              color: accent,
              textTransform: 'uppercase',
            }}
          >
            {rightLabel}
          </div>
          <div
            style={{
              fontSize: 70,
              fontWeight: 900,
              color: '#FFFFFF',
              lineHeight: 1.05,
              textTransform: 'uppercase',
              textShadow: `0 5px 0 ${palette.stroke}`,
            }}
          >
            {rightValue}
          </div>
        </div>
      </div>
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Template 3: meter_stat                                                     */
/* Live animated counter + radial SVG gauge + progress bar ticking up live.   */
/* -------------------------------------------------------------------------- */
export const MeterStatTemplate: React.FC<{
  beat: ShortBeat;
  palette: PaletteConfig;
  accent: string;
  webglEnabled?: boolean;
}> = ({beat, palette, accent, webglEnabled = true}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const dur = Math.max(24, Number(beat.duration_frames) || 90);
  const sd = beat.scene_data || {};

  const parsed = extractNumberFromText(`${beat.onscreen_label || ''} ${beat.narration}`);
  const targetVal =
    typeof sd.stat_value === 'number' && Number.isFinite(sd.stat_value) && sd.stat_value > 0
      ? sd.stat_value
      : parsed.value;
  const prefix = sd.stat_prefix ?? parsed.prefix;
  const unit = (sd.stat_unit ?? parsed.unit).toUpperCase();

  const tickEnd = Math.max(18, Math.floor(dur * 0.68));
  const progress = interpolate(frame, [4, tickEnd], [0, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
    easing: Easing.out(Easing.cubic),
  });
  const enter = spring({
    frame,
    fps,
    config: {damping: 12, stiffness: 150},
  });

  const maxVal =
    typeof sd.stat_max === 'number' && sd.stat_max >= targetVal
      ? sd.stat_max
      : unit === '%'
        ? 100
        : targetVal * 1.15;
  const fillFraction = Math.min(1, Math.max(0.08, (targetVal / Math.max(1, maxVal)) * progress));
  const displayNumber = formatCounter(targetVal * progress, targetVal);

  const radius = 250;
  const circumference = 2 * Math.PI * radius;
  const dashOffset = circumference * (1 - fillFraction * 0.82);

  return (
    <div
      style={{
        position: 'relative',
        width: '100%',
        height: 980,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 40,
      }}
    >
      {/* Radial gauge + animated number */}
      <div
        style={{
          position: 'relative',
          width: 620,
          height: 620,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          transform: `scale(${interpolate(enter, [0, 1], [0.82, 1])})`,
        }}
      >
        <svg viewBox="0 0 620 620" style={{width: 620, height: 620, position: 'absolute'}}>
          <circle
            cx="310"
            cy="310"
            r={radius}
            fill="rgba(15, 23, 42, 0.78)"
            stroke="#1E293B"
            strokeWidth="42"
          />
          <circle
            cx="310"
            cy="310"
            r={radius}
            fill="none"
            stroke={accent}
            strokeWidth="42"
            strokeLinecap="round"
            strokeDasharray={circumference}
            strokeDashoffset={dashOffset}
            transform="rotate(-215 310 310)"
          />
        </svg>

        <div
          style={{
            position: 'relative',
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            gap: 12,
          }}
        >
          <div style={{transform: `translateY(${Math.sin(frame / 11) * 6}px)`}}>
            <MotifVisual beat={beat} accent={accent} size={170} webglEnabled={webglEnabled} />
          </div>
          <div
            style={{
              fontSize: displayNumber.length > 5 ? 92 : 118,
              fontWeight: 900,
              color: '#FFFFFF',
              lineHeight: 0.95,
              letterSpacing: -3,
              textShadow: '0 8px 0 #0F172A',
            }}
          >
            {prefix}
            {displayNumber}
          </div>
          {unit ? (
            <div
              style={{
                fontSize: 38,
                fontWeight: 900,
                letterSpacing: 4,
                color: accent,
                textTransform: 'uppercase',
              }}
            >
              {unit}
            </div>
          ) : null}
        </div>
      </div>

      {/* Horizontal live progress bar */}
      <div style={{width: '100%', maxWidth: 840, display: 'flex', flexDirection: 'column', gap: 16}}>
        {beat.onscreen_label ? (
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              fontSize: 32,
              fontWeight: 900,
              color: palette.text_primary,
              letterSpacing: 2,
              textTransform: 'uppercase',
            }}
          >
            <span>{beat.onscreen_label}</span>
            <span style={{color: accent}}>{Math.round(progress * 100)}%</span>
          </div>
        ) : null}
        <div
          style={{
            width: '100%',
            height: 44,
            borderRadius: 99,
            backgroundColor: '#1E293B',
            border: '7px solid #0F172A',
            overflow: 'hidden',
            boxShadow: '0 10px 0 #0F172A',
          }}
        >
          <div
            style={{
              height: '100%',
              width: `${Math.round(fillFraction * 100)}%`,
              background: `linear-gradient(90deg, ${accent}CC 0%, ${accent} 100%)`,
              borderRadius: 99,
            }}
          />
        </div>
      </div>
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Template 4: diagram_callout                                                */
/* Layered subject + pulsing rings + animated SVG callout arrows + label card */
/* -------------------------------------------------------------------------- */
export const DiagramCalloutTemplate: React.FC<{
  beat: ShortBeat;
  palette: PaletteConfig;
  accent: string;
  webglEnabled?: boolean;
}> = ({beat, palette, accent, webglEnabled = true}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const enter = spring({
    frame,
    fps,
    config: {damping: 12, stiffness: 150},
  });

  const ringPulse1 = 1 + (Math.sin(frame / 9) * 0.5 + 0.5) * 0.14;
  const ringPulse2 = 1 + (Math.sin(frame / 9 + 1.8) * 0.5 + 0.5) * 0.22;
  const arrowDraw = interpolate(frame, [6, 26], [300, 0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
    easing: Easing.out(Easing.cubic),
  });
  const labelText = beat.onscreen_label || 'KEY MECHANISM';
  const subText = beat.scene_data?.callout_subtext || 'CAUSE → EFFECT';

  return (
    <div
      style={{
        position: 'relative',
        width: '100%',
        height: 980,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
      }}
    >
      {/* Blueprint corner framing ticks */}
      <svg
        viewBox="0 0 960 900"
        style={{position: 'absolute', width: 920, height: 860, pointerEvents: 'none'}}
      >
        <path d="M20 110 V20 H110" fill="none" stroke={accent} strokeWidth="8" opacity="0.55" />
        <path d="M850 20 H940 V110" fill="none" stroke={accent} strokeWidth="8" opacity="0.55" />
        <path d="M20 790 V880 H110" fill="none" stroke={accent} strokeWidth="8" opacity="0.55" />
        <path d="M850 880 H940 V790" fill="none" stroke={accent} strokeWidth="8" opacity="0.55" />

        {/* Animated callout arrow top-right to center */}
        <path
          d="M720 160 Q 610 185 555 300"
          fill="none"
          stroke={accent}
          strokeWidth="10"
          strokeLinecap="round"
          strokeDasharray="300"
          strokeDashoffset={arrowDraw}
        />
        <circle cx="555" cy="300" r="14" fill={accent} stroke="#0F172A" strokeWidth="6" />

        {/* Animated callout arrow bottom-left to center */}
        <path
          d="M220 720 Q 340 700 400 580"
          fill="none"
          stroke="#38BDF8"
          strokeWidth="10"
          strokeLinecap="round"
          strokeDasharray="300"
          strokeDashoffset={arrowDraw}
        />
        <circle cx="400" cy="580" r="14" fill="#38BDF8" stroke="#0F172A" strokeWidth="6" />
      </svg>

      {/* Concentric pulsing highlight rings */}
      <div
        style={{
          position: 'absolute',
          width: 470,
          height: 470,
          borderRadius: '50%',
          border: `6px solid ${accent}66`,
          transform: `scale(${ringPulse2})`,
          opacity: 0.55,
        }}
      />
      <div
        style={{
          position: 'absolute',
          width: 400,
          height: 400,
          borderRadius: '50%',
          border: `8px solid ${accent}AA`,
          transform: `scale(${ringPulse1})`,
        }}
      />

      {/* Center layered subject */}
      <div
        style={{
          position: 'relative',
          width: 390,
          height: 390,
          borderRadius: '50%',
          background: `radial-gradient(circle, ${palette.surface} 0%, #0F172A 100%)`,
          border: `12px solid ${palette.stroke}`,
          boxShadow: `0 22px 0 ${palette.stroke}`,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          transform: `scale(${enter}) translateY(${Math.sin(frame / 12) * 8}px)`,
        }}
      >
        <MotifVisual beat={beat} accent={accent} size={270} webglEnabled={webglEnabled} />
      </div>

      {/* Top-right callout badge */}
      <div
        style={{
          position: 'absolute',
          top: 90,
          right: 48,
          backgroundColor: accent,
          color: '#0F172A',
          padding: '18px 34px',
          borderRadius: 24,
          border: '8px solid #0F172A',
          boxShadow: '0 10px 0 #0F172A',
          fontSize: 40,
          fontWeight: 900,
          textTransform: 'uppercase',
          transform: `scale(${interpolate(enter, [0, 1], [0.6, 1])}) rotate(2deg)`,
        }}
      >
        {labelText}
      </div>

      {/* Bottom-left secondary callout tag */}
      <div
        style={{
          position: 'absolute',
          bottom: 105,
          left: 48,
          backgroundColor: '#0F172A',
          color: '#38BDF8',
          padding: '16px 32px',
          borderRadius: 22,
          border: '6px solid #38BDF8',
          boxShadow: '0 10px 0 #0F172A',
          fontSize: 30,
          fontWeight: 900,
          letterSpacing: 2,
          textTransform: 'uppercase',
          transform: `scale(${interpolate(enter, [0, 1], [0.6, 1])}) rotate(-2deg)`,
        }}
      >
        {subText}
      </div>
    </div>
  );
};
