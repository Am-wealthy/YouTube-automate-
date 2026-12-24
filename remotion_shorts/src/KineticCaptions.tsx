import React from 'react';
import {interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';

/**
 * Kinetic word-by-word captions: displays strictly 3-4 words per chunk,
 * pops smoothly on chunk switch, and highlights the currently spoken word.
 */
export const KineticCaptions: React.FC<{
  narration: string;
  durationFrames: number;
  accent: string;
  isPayoff?: boolean;
}> = ({narration, durationFrames, accent, isPayoff}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();

  const words = String(narration || '')
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (words.length === 0) {
    return null;
  }

  const chunkSize = words.length <= 4 ? words.length : 4;
  const chunks: string[][] = [];
  for (let i = 0; i < words.length; i += chunkSize) {
    chunks.push(words.slice(i, i + chunkSize));
  }

  const speakEnd = Math.max(12, durationFrames - 4);
  const speakProgress = interpolate(frame, [0, speakEnd], [0, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const globalWordIdx = Math.min(
    words.length - 1,
    Math.floor(speakProgress * words.length),
  );
  const chunkIdx = Math.min(chunks.length - 1, Math.floor(globalWordIdx / chunkSize));
  const localWordIdx = globalWordIdx - chunkIdx * chunkSize;
  const activeChunk = chunks[chunkIdx];

  const chunkDuration = speakEnd / chunks.length;
  const chunkStartFrame = Math.floor(chunkIdx * chunkDuration);
  const chunkPop = spring({
    frame: Math.max(0, frame - chunkStartFrame),
    fps,
    config: {damping: 12, stiffness: 210, mass: 0.7},
  });

  return (
    <div
      style={{
        width: '100%',
        maxWidth: 940,
        minHeight: 168,
        display: 'flex',
        flexWrap: 'wrap',
        justifyContent: 'center',
        alignItems: 'center',
        gap: '14px 20px',
        padding: '26px 38px',
        borderRadius: 34,
        backgroundColor: 'rgba(11, 17, 32, 0.88)',
        border: `6px solid ${isPayoff ? accent : 'rgba(248, 250, 252, 0.2)'}`,
        boxShadow: '0 18px 42px rgba(0, 0, 0, 0.55)',
        transform: `scale(${interpolate(chunkPop, [0, 1], [0.88, 1])}) translateY(${interpolate(chunkPop, [0, 1], [18, 0])}px)`,
      }}
    >
      {activeChunk.map((word, wi) => {
        const isActive = wi === localWordIdx;
        const isSpoken = wi < localWordIdx;
        return (
          <span
            key={`${chunkIdx}-${wi}-${word}`}
            style={{
              fontSize: 64,
              fontWeight: 900,
              lineHeight: 1.08,
              letterSpacing: -1,
              textTransform: 'uppercase',
              color: isActive
                ? accent
                : isSpoken
                  ? '#FFFFFF'
                  : 'rgba(248, 250, 252, 0.62)',
              transform: isActive ? 'scale(1.12) translateY(-4px)' : 'scale(1)',
              display: 'inline-block',
              WebkitTextStroke: '2px #0F172A',
              textShadow: isActive
                ? `0 6px 0 #0F172A, 0 0 28px ${accent}66`
                : '0 5px 0 #0F172A',
            }}
          >
            {word}
          </span>
        );
      })}
    </div>
  );
};
