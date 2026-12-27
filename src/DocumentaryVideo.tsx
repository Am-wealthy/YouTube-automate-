import React, { useMemo } from "react";
import {
  AbsoluteFill,
  Audio,
  Easing,
  Img,
  OffthreadVideo,
  Sequence,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

export type BeatMediaType = "video" | "image";
export type BeatMotion = "zoom_in" | "zoom_out" | "pan_left" | "pan_right" | "static";
export type BeatTransition = "fade" | "slide" | "zoom" | "none";

export interface DocumentaryBeat {
  id: number;
  anchor_phrase: string;
  narration: string;
  durationSec: number;
  mediaType: BeatMediaType;
  mediaSrc: string;
  motion: BeatMotion;
  transition: BeatTransition;
  sfxUrl?: string;
}

export type DocumentaryManifest = {
  title: string;
  voiceUrl: string;
  musicUrl: string;
  beats: DocumentaryBeat[];
};

export const DOCUMENTARY_FPS = 30;
export const DOCUMENTARY_WIDTH = 1920;
export const DOCUMENTARY_HEIGHT = 1080;

const MUSIC_BASE_VOLUME = 0.14;
const MUSIC_FADE_OUT_SEC = 2.5;
const VOICE_VOLUME = 1.0;
const SFX_VOLUME = 0.35;

/**
 * Compute exact frame count for a single beat, matching Remotion <Sequence> sizing.
 */
export function getBeatDurationInFrames(durationSec: number, fps: number = DOCUMENTARY_FPS): number {
  const safeDuration = Number.isFinite(durationSec) && durationSec > 0 ? durationSec : 3.0;
  return Math.max(1, Math.round(safeDuration * fps));
}

/**
 * Compute total composition duration in frames across all manifest beats.
 */
export function getManifestDurationInFrames(
  beats: DocumentaryBeat[] | undefined,
  fps: number = DOCUMENTARY_FPS
): number {
  if (!Array.isArray(beats) || beats.length === 0) {
    return fps * 3;
  }
  const sum = beats.reduce((acc, beat) => acc + getBeatDurationInFrames(beat.durationSec, fps), 0);
  return Math.max(1, sum);
}

/**
 * Resolve asset paths for Remotion:
 * - Remote URLs (http/https/data) pass straight through.
 * - Local paths from Python manifests like "public/clips/beat_001.mp4" have their leading
 *   "public/" stripped so Remotion's staticFile() resolves <repo>/public/clips/beat_001.mp4.
 */
export function resolveAssetSrc(rawPath: string): string {
  const trimmed = (rawPath || "").trim();
  if (!trimmed) return "";
  if (/^(https?:|data:|blob:)/i.test(trimmed)) {
    return trimmed;
  }
  const normalized = trimmed.replace(/\\/g, "/").replace(/^\.\/+/, "").replace(/^\/+/, "");
  const relativeToPublic = normalized.startsWith("public/")
    ? normalized.slice("public/".length)
    : normalized;
  return staticFile(relativeToPublic);
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Split narration text into plain and highlighted segments around beat.anchor_phrase.
 */
function highlightAnchorPhrase(
  narration: string,
  anchorPhrase: string
): Array<{ text: string; highlighted: boolean }> {
  const text = (narration || "").trim();
  const anchor = (anchorPhrase || "").trim();
  if (!text) return [];
  if (!anchor) return [{ text, highlighted: false }];

  // Match anchor phrase case-insensitively with flexible whitespace
  const pattern = escapeRegExp(anchor).replace(/\s+/g, "\\s+");
  const regex = new RegExp(`(${pattern})`, "i");
  const match = regex.exec(text);
  if (!match || match.index === undefined) {
    return [{ text, highlighted: false }];
  }

  const parts: Array<{ text: string; highlighted: boolean }> = [];
  if (match.index > 0) {
    parts.push({ text: text.slice(0, match.index), highlighted: false });
  }
  parts.push({ text: match[0], highlighted: true });
  const endIdx = match.index + match[0].length;
  if (endIdx < text.length) {
    parts.push({ text: text.slice(endIdx), highlighted: false });
  }
  return parts;
}

/**
 * Subtle cohesive documentary film grade applied consistently across Pixabay, Coverr, NASA, and Wikimedia media.
 */
const COHESIVE_MEDIA_FILTER = "contrast(1.06) saturate(0.90) brightness(0.95)";

interface BeatVisualProps {
  beat: DocumentaryBeat;
  durationInFrames: number;
  isFirstBeat: boolean;
  isLastBeat: boolean;
}

const BeatVisual: React.FC<BeatVisualProps> = ({
  beat,
  durationInFrames,
  isFirstBeat,
  isLastBeat,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const transition = beat.transition || "fade";
  const transInFrames = transition === "none" ? 0 : Math.min(11, Math.max(4, Math.floor(durationInFrames * 0.24)));
  const transOutFrames = isLastBeat ? Math.min(15, Math.floor(durationInFrames * 0.25)) : Math.min(7, Math.floor(durationInFrames * 0.16));

  const progress = interpolate(frame, [0, Math.max(1, durationInFrames - 1)], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const easedProgress = Easing.inOut(Easing.cubic)(progress);

  // Entry transition punch & opacity
  let enterOpacity = 1;
  let enterScale = 1;
  let enterTranslateX = 0;
  let enterBlur = 0;

  if (transInFrames > 0) {
    const tIn = interpolate(frame, [0, transInFrames], [0, 1], {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
      easing: Easing.out(Easing.cubic),
    });
    const springPunch = spring({
      frame,
      fps,
      config: { damping: 16, stiffness: 150, mass: 0.8 },
    });

    if (transition === "fade") {
      enterOpacity = isFirstBeat
        ? interpolate(frame, [0, Math.min(18, Math.max(8, transInFrames))], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
            easing: Easing.out(Easing.quad),
          })
        : tIn;
      enterScale = interpolate(tIn, [0, 1], [1.035, 1.0]);
    } else if (transition === "slide") {
      enterOpacity = interpolate(frame, [0, Math.max(3, Math.floor(transInFrames * 0.65))], [0, 1], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      });
      enterTranslateX = interpolate(springPunch, [0, 1], [68, 0]);
      enterScale = interpolate(tIn, [0, 1], [1.055, 1.0]);
    } else if (transition === "zoom") {
      enterOpacity = interpolate(frame, [0, Math.max(3, Math.floor(transInFrames * 0.6))], [0, 1], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      });
      enterScale = interpolate(springPunch, [0, 1], [1.14, 1.0]);
      enterBlur = interpolate(tIn, [0, 1], [6, 0]);
    }
  }

  // Smooth exit dissolve so cuts blend cleanly against the obsidian backing
  const exitOpacity =
    transOutFrames > 0
      ? interpolate(
          frame,
          [Math.max(0, durationInFrames - transOutFrames), Math.max(1, durationInFrames - 1)],
          [1, isLastBeat ? 0 : 0.72],
          {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
            easing: Easing.in(Easing.quad),
          }
        )
      : 1;

  const combinedOpacity = enterOpacity * exitOpacity;

  // Ken Burns motion for still images (and gentle micro-push on video beats for extra polish)
  let motionScale = 1.02;
  let motionXPercent = 0;

  if (beat.mediaType === "image") {
    switch (beat.motion) {
      case "zoom_in":
        motionScale = interpolate(easedProgress, [0, 1], [1.0, 1.13]);
        break;
      case "zoom_out":
        motionScale = interpolate(easedProgress, [0, 1], [1.13, 1.0]);
        break;
      case "pan_left":
        motionScale = 1.12;
        motionXPercent = interpolate(easedProgress, [0, 1], [3.5, -3.5]);
        break;
      case "pan_right":
        motionScale = 1.12;
        motionXPercent = interpolate(easedProgress, [0, 1], [-3.5, 3.5]);
        break;
      case "static":
      default:
        motionScale = 1.02;
        motionXPercent = 0;
        break;
    }
  } else {
    // Video clips stay tight with a whisper-subtle cinematic settle
    motionScale = interpolate(easedProgress, [0, 1], [1.01, 1.035]);
  }

  const finalScale = motionScale * enterScale;
  const transform = `translate3d(${enterTranslateX.toFixed(2)}px, 0, 0) translateX(${motionXPercent.toFixed(3)}%) scale(${finalScale.toFixed(4)})`;
  const filter = enterBlur > 0.15 ? `${COHESIVE_MEDIA_FILTER} blur(${enterBlur.toFixed(2)}px)` : COHESIVE_MEDIA_FILTER;
  const src = resolveAssetSrc(beat.mediaSrc);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#05070B",
        overflow: "hidden",
      }}
    >
      <AbsoluteFill
        style={{
          opacity: combinedOpacity,
          transform,
          transformOrigin: "center center",
          willChange: "transform, opacity",
        }}
      >
        {beat.mediaType === "video" ? (
          <OffthreadVideo
            src={src}
            muted
            style={{
              width: "100%",
              height: "100%",
              objectFit: "cover",
              filter,
            }}
          />
        ) : (
          <Img
            src={src}
            style={{
              width: "100%",
              height: "100%",
              objectFit: "cover",
              filter,
            }}
          />
        )}
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

interface DocumentaryCaptionProps {
  narration: string;
  anchorPhrase: string;
  durationInFrames: number;
}

const DocumentaryCaption: React.FC<DocumentaryCaptionProps> = ({
  narration,
  anchorPhrase,
  durationInFrames,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const segments = useMemo(
    () => highlightAnchorPhrase(narration, anchorPhrase),
    [narration, anchorPhrase]
  );

  if (segments.length === 0) return null;

  const pop = spring({
    frame,
    fps,
    config: { damping: 14, stiffness: 190, mass: 0.7 },
  });

  const fadeOutFrames = Math.min(6, Math.max(2, Math.floor(durationInFrames * 0.15)));
  const exitOpacity = interpolate(
    frame,
    [Math.max(0, durationInFrames - fadeOutFrames), Math.max(1, durationInFrames - 1)],
    [1, 0],
    {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
    }
  );

  const translateY = interpolate(pop, [0, 1], [18, 0]);
  const scale = interpolate(pop, [0, 1], [0.94, 1.0]);
  const opacity = interpolate(frame, [0, 5], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  }) * exitOpacity;

  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-end",
        alignItems: "center",
        paddingBottom: 78,
        paddingLeft: 120,
        paddingRight: 120,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          opacity,
          transform: `translate3d(0, ${translateY.toFixed(2)}px, 0) scale(${scale.toFixed(4)})`,
          maxWidth: "82%",
          backgroundColor: "rgba(10, 13, 20, 0.78)",
          backdropFilter: "blur(10px)",
          WebkitBackdropFilter: "blur(10px)",
          border: "1px solid rgba(255, 255, 255, 0.14)",
          borderRadius: 20,
          padding: "16px 34px",
          boxShadow: "0 16px 42px rgba(0, 0, 0, 0.52)",
          textAlign: "center",
        }}
      >
        <p
          style={{
            margin: 0,
            fontFamily: "'Inter', 'Noto Sans', 'Helvetica Neue', Arial, sans-serif",
            fontWeight: 800,
            fontSize: 40,
            lineHeight: 1.28,
            letterSpacing: "-0.01em",
            color: "#FFFFFF",
            textShadow: "0 2px 10px rgba(0, 0, 0, 0.65)",
          }}
        >
          {segments.map((seg, idx) =>
            seg.highlighted ? (
              <span
                key={idx}
                style={{
                  color: "#FACC15",
                  backgroundColor: "rgba(250, 204, 21, 0.16)",
                  padding: "2px 10px",
                  borderRadius: 10,
                  boxDecorationBreak: "clone",
                  WebkitBoxDecorationBreak: "clone",
                }}
              >
                {seg.text}
              </span>
            ) : (
              <React.Fragment key={idx}>{seg.text}</React.Fragment>
            )
          )}
        </p>
      </div>
    </AbsoluteFill>
  );
};

interface TitleOverlayProps {
  title: string;
}

const TitleOverlay: React.FC<TitleOverlayProps> = ({ title }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const cleanTitle = (title || "").trim();
  const visibleFrames = Math.round(3.4 * fps);
  if (!cleanTitle || frame > visibleFrames + 12) return null;

  const enter = spring({
    frame,
    fps,
    config: { damping: 18, stiffness: 120, mass: 0.9 },
  });
  const fadeOut = interpolate(
    frame,
    [visibleFrames - Math.round(0.7 * fps), visibleFrames],
    [1, 0],
    { extrapolateLeft: "clamp", extrapolateRight: "clamp" }
  );
  const opacity = interpolate(enter, [0, 1], [0, 1]) * fadeOut;
  const x = interpolate(enter, [0, 1], [-22, 0]);
  const ruleScaleX = interpolate(frame, [6, 30], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: Easing.out(Easing.cubic),
  });

  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-start",
        alignItems: "flex-start",
        paddingTop: 58,
        paddingLeft: 72,
        pointerEvents: "none",
      }}
    >
      <div style={{ opacity, transform: `translate3d(${x.toFixed(2)}px, 0, 0)` }}>
        <div
          style={{
            fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif",
            fontSize: 15,
            fontWeight: 700,
            letterSpacing: "0.24em",
            textTransform: "uppercase",
            color: "#FACC15",
            marginBottom: 8,
            textShadow: "0 2px 8px rgba(0, 0, 0, 0.75)",
          }}
        >
          DOCUMENTARY
        </div>
        <div
          style={{
            fontFamily: "'Inter', 'Noto Sans', 'Helvetica Neue', Arial, sans-serif",
            fontSize: 34,
            fontWeight: 800,
            letterSpacing: "-0.02em",
            color: "#F8FAFC",
            maxWidth: 900,
            lineHeight: 1.15,
            textShadow: "0 3px 16px rgba(0, 0, 0, 0.85)",
          }}
        >
          {cleanTitle}
        </div>
        <div
          style={{
            marginTop: 12,
            width: 110,
            height: 3,
            backgroundColor: "#FACC15",
            transformOrigin: "left center",
            transform: `scaleX(${ruleScaleX.toFixed(4)})`,
            boxShadow: "0 0 12px rgba(250, 204, 21, 0.45)",
          }}
        />
      </div>
    </AbsoluteFill>
  );
};

/**
 * Cohesive dark radial vignette + faint animated 35mm film grain + bottom readability scrim + hairline progress bar.
 */
const CinemaAtmosphere: React.FC = () => {
  const frame = useCurrentFrame();
  const { durationInFrames } = useVideoConfig();

  // Animate grain seed gently every 2 frames for subtle organic texture without flicker
  const grainSeed = Math.floor(frame / 2) % 16;
  const progressRatio = Math.min(1, Math.max(0, frame / Math.max(1, durationInFrames - 1)));

  return (
    <AbsoluteFill style={{ pointerEvents: "none" }}>
      {/* Soft dark radial vignette + bottom gradient scrim */}
      <AbsoluteFill
        style={{
          background:
            "radial-gradient(ellipse at center, rgba(0,0,0,0) 40%, rgba(5,7,11,0.42) 76%, rgba(3,4,8,0.82) 100%)",
        }}
      />
      <AbsoluteFill
        style={{
          background:
            "linear-gradient(to top, rgba(4,6,10,0.68) 0%, rgba(4,6,10,0.22) 22%, rgba(4,6,10,0) 42%)",
        }}
      />

      {/* Faint animated film grain */}
      <svg
        width="100%"
        height="100%"
        style={{
          position: "absolute",
          inset: 0,
          opacity: 0.065,
          mixBlendMode: "overlay",
        }}
      >
        <filter id={`doc-film-grain-${grainSeed}`}>
          <feTurbulence
            type="fractalNoise"
            baseFrequency="0.82"
            numOctaves={2}
            seed={grainSeed}
            stitchTiles="stitch"
          />
          <feColorMatrix type="saturate" values="0" />
        </filter>
        <rect
          width="100%"
          height="100%"
          filter={`url(#doc-film-grain-${grainSeed})`}
        />
      </svg>

      {/* Ultra-thin antique-gold timeline progress bar */}
      <div
        style={{
          position: "absolute",
          left: 0,
          right: 0,
          bottom: 0,
          height: 4,
          backgroundColor: "rgba(255, 255, 255, 0.12)",
        }}
      >
        <div
          style={{
            height: "100%",
            width: `${(progressRatio * 100).toFixed(3)}%`,
            backgroundColor: "rgba(250, 204, 21, 0.85)",
          }}
        />
      </div>
    </AbsoluteFill>
  );
};

export const DocumentaryVideo: React.FC<DocumentaryManifest> = ({
  title,
  voiceUrl,
  musicUrl,
  beats = [],
}) => {
  const { fps, durationInFrames } = useVideoConfig();

  // Compute exact sequential <Sequence> offsets
  const sequencedBeats = useMemo(() => {
    let cursor = 0;
    return beats.map((beat, index) => {
      const durationFrames = getBeatDurationInFrames(beat.durationSec, fps);
      const from = cursor;
      cursor += durationFrames;
      return { beat, from, durationFrames, index };
    });
  }, [beats, fps]);

  const fadeOutFrames = Math.round(MUSIC_FADE_OUT_SEC * fps);
  const fadeStartFrame = Math.max(0, durationInFrames - fadeOutFrames);
  const resolvedVoice = resolveAssetSrc(voiceUrl);
  const resolvedMusic = resolveAssetSrc(musicUrl);

  return (
    <AbsoluteFill style={{ backgroundColor: "#05070B" }}>
      {/* Visual & SFX track: sequential beats */}
      {sequencedBeats.map(({ beat, from, durationFrames, index }) => {
        const sfxSrc = beat.sfxUrl ? resolveAssetSrc(beat.sfxUrl) : "";
        return (
          <Sequence
            key={`${beat.id}-${index}`}
            from={from}
            durationInFrames={durationFrames}
            name={`Beat ${beat.id}: ${beat.anchor_phrase || beat.mediaType}`}
          >
            <BeatVisual
              beat={beat}
              durationInFrames={durationFrames}
              isFirstBeat={index === 0}
              isLastBeat={index === sequencedBeats.length - 1}
            />
            <DocumentaryCaption
              narration={beat.narration}
              anchorPhrase={beat.anchor_phrase}
              durationInFrames={durationFrames}
            />
            {sfxSrc ? <Audio src={sfxSrc} volume={SFX_VOLUME} /> : null}
          </Sequence>
        );
      })}

      {/* Global cohesive cinema overlays */}
      <CinemaAtmosphere />
      <TitleOverlay title={title} />

      {/* Master Audio Mix */}
      {resolvedVoice ? <Audio src={resolvedVoice} volume={VOICE_VOLUME} /> : null}
      {resolvedMusic ? (
        <Audio
          src={resolvedMusic}
          loop
          volume={(f) => {
            if (durationInFrames <= 1) return MUSIC_BASE_VOLUME;
            if (fadeStartFrame <= 0) {
              return interpolate(f, [0, durationInFrames - 1], [MUSIC_BASE_VOLUME, 0], {
                extrapolateLeft: "clamp",
                extrapolateRight: "clamp",
              });
            }
            return interpolate(
              f,
              [fadeStartFrame, Math.max(fadeStartFrame + 1, durationInFrames - 1)],
              [MUSIC_BASE_VOLUME, 0],
              {
                extrapolateLeft: "clamp",
                extrapolateRight: "clamp",
              }
            );
          }}
        />
      ) : null}
    </AbsoluteFill>
  );
};
