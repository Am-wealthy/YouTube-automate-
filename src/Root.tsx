import React from "react";
import { CalculateMetadataFunction, Composition } from "remotion";
import {
  DOCUMENTARY_FPS,
  DOCUMENTARY_HEIGHT,
  DOCUMENTARY_WIDTH,
  DocumentaryManifest,
  DocumentaryVideo,
  getManifestDurationInFrames,
} from "./DocumentaryVideo";

const defaultManifest: DocumentaryManifest = {
  title: "Sample Documentary",
  voiceUrl: "public/audio/voice.mp3",
  musicUrl: "public/audio/music.mp3",
  beats: [
    {
      id: 1,
      anchor_phrase: "ancient ruins",
      narration: "Beneath the shifting desert sands lie ancient ruins waiting to speak.",
      durationSec: 3.5,
      mediaType: "image",
      mediaSrc: "public/clips/beat_001.jpg",
      motion: "zoom_in",
      transition: "fade",
      sfxUrl: "public/sfx/whoosh.wav",
    },
    {
      id: 2,
      anchor_phrase: "lost forever",
      narration: "For centuries historians feared the entire archive was lost forever.",
      durationSec: 3.2,
      mediaType: "video",
      mediaSrc: "public/clips/beat_002.mp4",
      motion: "static",
      transition: "slide",
    },
  ],
};

const calculateDocumentaryMetadata: CalculateMetadataFunction<DocumentaryManifest> = async ({
  props,
}) => {
  const durationInFrames = getManifestDurationInFrames(props?.beats, DOCUMENTARY_FPS);
  return {
    durationInFrames,
    fps: DOCUMENTARY_FPS,
    width: DOCUMENTARY_WIDTH,
    height: DOCUMENTARY_HEIGHT,
  };
};

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Composition
        id="DocumentaryVideo"
        component={DocumentaryVideo}
        width={DOCUMENTARY_WIDTH}
        height={DOCUMENTARY_HEIGHT}
        fps={DOCUMENTARY_FPS}
        durationInFrames={getManifestDurationInFrames(defaultManifest.beats, DOCUMENTARY_FPS)}
        defaultProps={defaultManifest}
        calculateMetadata={calculateDocumentaryMetadata}
      />
    </>
  );
};
