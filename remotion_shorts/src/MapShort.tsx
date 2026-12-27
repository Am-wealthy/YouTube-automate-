import React, {useEffect, useMemo, useRef, useState} from 'react';
import maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import {Protocol} from 'pmtiles';
import {
  AbsoluteFill,
  Audio,
  Easing,
  Sequence,
  continueRender,
  delayRender,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {
  DEFAULT_MAP_STYLE_URL,
  FALLBACK_MAP_STYLE_URL,
  MapCamera,
  MapComparison,
  MapShortBeat,
  MapShortManifest,
  getBeatDurationInFrames,
  resolvePublicAsset,
} from './mapTypes';

const VOICE_VOLUME = 1.0;
const MUSIC_BASE_VOLUME = 0.14;
const MUSIC_FADE_OUT_SEC = 2.0;
const SFX_VOLUME = 0.35;
const HIGHLIGHT_COLOR = '#38bdf8';

let _pmtilesRegistered = false;
function ensurePmtilesProtocol(): void {
  if (_pmtilesRegistered) return;
  try {
    const protocol = new Protocol();
    maplibregl.addProtocol('pmtiles', protocol.tile);
    _pmtilesRegistered = true;
  } catch {
    // Already registered in this context
    _pmtilesRegistered = true;
  }
}

/**
 * Shortest-arc longitude interpolation so flights across the antimeridian (+/-180) never spin the globe.
 */
function interpolateLon(fromLon: number, toLon: number, t: number): number {
  let delta = toLon - fromLon;
  if (delta > 180) delta -= 360;
  if (delta < -180) delta += 360;
  const raw = fromLon + delta * t;
  return ((((raw + 180) % 360) + 360) % 360) - 180;
}

function interpolateCamera(from: MapCamera, to: MapCamera, progress: number): MapCamera {
  const t = Easing.inOut(Easing.cubic)(Math.max(0, Math.min(1, progress)));
  return {
    lon: interpolateLon(from.lon, to.lon, t),
    lat: from.lat + (to.lat - from.lat) * t,
    zoom: from.zoom + (to.zoom - from.zoom) * t,
    pitch: from.pitch + (to.pitch - from.pitch) * t,
    bearing: from.bearing + (to.bearing - from.bearing) * t,
  };
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function splitHighlightedCaption(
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

function buildRouteGeoJson(beats: MapShortBeat[], activeIndex: number) {
  const coords = beats.slice(0, Math.max(1, activeIndex + 1)).map((b) => [b.camera.lon, b.camera.lat]);
  const active = beats[Math.min(activeIndex, beats.length - 1)];
  return {
    route: {
      type: 'FeatureCollection' as const,
      features:
        coords.length >= 2
          ? [
              {
                type: 'Feature' as const,
                properties: {},
                geometry: {type: 'LineString' as const, coordinates: coords},
              },
            ]
          : [],
    },
    points: {
      type: 'FeatureCollection' as const,
      features: active
        ? [
            {
              type: 'Feature' as const,
              properties: {label: active.label || ''},
              geometry: {type: 'Point' as const, coordinates: [active.camera.lon, active.camera.lat]},
            },
          ]
        : [],
    },
  };
}

interface SequencedBeat {
  beat: MapShortBeat;
  from: number;
  durationFrames: number;
  index: number;
}

const CalloutLabelPin: React.FC<{label: string; durationInFrames: number}> = ({
  label,
  durationInFrames,
}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();

  const enter = spring({
    frame,
    fps,
    config: {damping: 14, stiffness: 200, mass: 0.7},
  });
  const exitOpacity = interpolate(
    frame,
    [Math.max(0, durationInFrames - 8), Math.max(1, durationInFrames - 1)],
    [1, 0],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const scale = interpolate(enter, [0, 1], [0.85, 1.0]);
  const translateY = interpolate(enter, [0, 1], [16, 0]);
  const opacity = interpolate(frame, [0, 5], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'}) * exitOpacity;

  return (
    <div
      style={{
        position: 'absolute',
        top: 230,
        left: 48,
        right: 132,
        display: 'flex',
        justifyContent: 'flex-start',
        pointerEvents: 'none',
      }}
    >
      <div
        style={{
          opacity,
          transform: `translate3d(0, ${translateY.toFixed(2)}px, 0) scale(${scale.toFixed(4)})`,
          display: 'inline-flex',
          alignItems: 'center',
          gap: 14,
          backgroundColor: 'rgba(8, 15, 28, 0.86)',
          border: `2px solid ${HIGHLIGHT_COLOR}`,
          borderRadius: 999,
          padding: '12px 26px',
          boxShadow: '0 14px 34px rgba(0, 0, 0, 0.55), 0 0 24px rgba(56, 189, 248, 0.25)',
        }}
      >
        <div
          style={{
            width: 14,
            height: 14,
            borderRadius: '50%',
            backgroundColor: HIGHLIGHT_COLOR,
            boxShadow: `0 0 14px ${HIGHLIGHT_COLOR}`,
          }}
        />
        <span
          style={{
            fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif",
            fontWeight: 800,
            fontSize: 28,
            letterSpacing: '0.12em',
            textTransform: 'uppercase',
            color: '#F8FAFC',
          }}
        >
          {label}
        </span>
      </div>
    </div>
  );
};

const ComparisonBars: React.FC<{comparison: MapComparison; durationInFrames: number}> = ({
  comparison,
  durationInFrames,
}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();

  const maxVal = Math.max(1, Math.abs(comparison.leftValue), Math.abs(comparison.rightValue));
  const leftTargetPct = Math.max(4, Math.min(100, (Math.abs(comparison.leftValue) / maxVal) * 100));
  const rightTargetPct = Math.max(4, Math.min(100, (Math.abs(comparison.rightValue) / maxVal) * 100));

  const cardSpring = spring({
    frame,
    fps,
    config: {damping: 16, stiffness: 170, mass: 0.8},
  });
  const barSpring = spring({
    frame: Math.max(0, frame - 5),
    fps,
    config: {damping: 18, stiffness: 110, mass: 0.9},
  });
  const exitOpacity = interpolate(
    frame,
    [Math.max(0, durationInFrames - 8), Math.max(1, durationInFrames - 1)],
    [1, 0],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const opacity = interpolate(frame, [0, 6], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'}) * exitOpacity;
  const unit = comparison.unit ? ` ${comparison.unit}` : '';

  return (
    <div
      style={{
        position: 'absolute',
        top: 340,
        left: 48,
        right: 132,
        pointerEvents: 'none',
        opacity,
        transform: `translate3d(0, ${interpolate(cardSpring, [0, 1], [22, 0]).toFixed(2)}px, 0) scale(${interpolate(cardSpring, [0, 1], [0.94, 1]).toFixed(4)})`,
      }}
    >
      <div
        style={{
          backgroundColor: 'rgba(8, 15, 28, 0.86)',
          backdropFilter: 'blur(12px)',
          border: '1px solid rgba(148, 163, 184, 0.28)',
          borderRadius: 22,
          padding: '22px 26px',
          boxShadow: '0 20px 44px rgba(0, 0, 0, 0.58)',
        }}
      >
        {/* Top / Left comparison bar */}
        <div style={{marginBottom: 18}}>
          <div style={{display: 'flex', justifyContent: 'space-between', marginBottom: 8}}>
            <span style={{fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif", fontWeight: 700, fontSize: 22, letterSpacing: '0.08em', color: '#CBD5E1', textTransform: 'uppercase'}}>
              {comparison.leftLabel}
            </span>
            <span style={{fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif", fontWeight: 800, fontSize: 24, color: HIGHLIGHT_COLOR, fontVariantNumeric: 'tabular-nums'}}>
              {comparison.leftValue.toLocaleString()}{unit}
            </span>
          </div>
          <div style={{width: '100%', height: 18, borderRadius: 999, backgroundColor: 'rgba(255,255,255,0.1)', overflow: 'hidden'}}>
            <div style={{height: '100%', width: `${(leftTargetPct * barSpring).toFixed(2)}%`, borderRadius: 999, background: `linear-gradient(90deg, #0284c7, ${HIGHLIGHT_COLOR})`}} />
          </div>
        </div>

        {/* Bottom / Right comparison bar */}
        <div>
          <div style={{display: 'flex', justifyContent: 'space-between', marginBottom: 8}}>
            <span style={{fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif", fontWeight: 700, fontSize: 22, letterSpacing: '0.08em', color: '#CBD5E1', textTransform: 'uppercase'}}>
              {comparison.rightLabel}
            </span>
            <span style={{fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif", fontWeight: 800, fontSize: 24, color: '#FACC15', fontVariantNumeric: 'tabular-nums'}}>
              {comparison.rightValue.toLocaleString()}{unit}
            </span>
          </div>
          <div style={{width: '100%', height: 18, borderRadius: 999, backgroundColor: 'rgba(255,255,255,0.1)', overflow: 'hidden'}}>
            <div style={{height: '100%', width: `${(rightTargetPct * barSpring).toFixed(2)}%`, borderRadius: 999, background: 'linear-gradient(90deg, #f59e0b, #facc15)'}} />
          </div>
        </div>
      </div>
    </div>
  );
};

const ShortsCaption: React.FC<{
  narration: string;
  anchorPhrase: string;
  durationInFrames: number;
}> = ({narration, anchorPhrase, durationInFrames}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();

  const segments = useMemo(
    () => splitHighlightedCaption(narration, anchorPhrase),
    [narration, anchorPhrase],
  );
  if (segments.length === 0) return null;

  const pop = spring({
    frame,
    fps,
    config: {damping: 13, stiffness: 220, mass: 0.65},
  });
  const exitOpacity = interpolate(
    frame,
    [Math.max(0, durationInFrames - 6), Math.max(1, durationInFrames - 1)],
    [1, 0],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
  );
  const opacity = interpolate(frame, [0, 4], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'}) * exitOpacity;

  return (
    <div
      style={{
        position: 'absolute',
        left: 44,
        right: 128, // Safe zone clear of right-side YouTube Shorts icons
        bottom: 390, // Safe zone clear of bottom YouTube Shorts UI/buttons
        display: 'flex',
        justifyContent: 'center',
        pointerEvents: 'none',
      }}
    >
      <div
        style={{
          opacity,
          transform: `translate3d(0, ${interpolate(pop, [0, 1], [18, 0]).toFixed(2)}px, 0) scale(${interpolate(pop, [0, 1], [0.92, 1]).toFixed(4)})`,
          backgroundColor: 'rgba(6, 10, 18, 0.84)',
          backdropFilter: 'blur(10px)',
          WebkitBackdropFilter: 'blur(10px)',
          border: '1px solid rgba(255, 255, 255, 0.16)',
          borderRadius: 24,
          padding: '20px 30px',
          boxShadow: '0 18px 46px rgba(0, 0, 0, 0.62)',
          textAlign: 'center',
          maxWidth: '100%',
        }}
      >
        <p
          style={{
            margin: 0,
            fontFamily: "'Inter', 'Noto Sans', 'Helvetica Neue', Arial, sans-serif",
            fontWeight: 900,
            fontSize: 48,
            lineHeight: 1.24,
            letterSpacing: '-0.015em',
            color: '#FFFFFF',
            textShadow: '0 3px 12px rgba(0, 0, 0, 0.68)',
          }}
        >
          {segments.map((seg, i) =>
            seg.highlighted ? (
              <span
                key={i}
                style={{
                  color: HIGHLIGHT_COLOR,
                  textShadow: `0 0 18px rgba(56, 189, 248, 0.48)`,
                }}
              >
                {seg.text}
              </span>
            ) : (
              <React.Fragment key={i}>{seg.text}</React.Fragment>
            ),
          )}
        </p>
      </div>
    </div>
  );
};

export const MapShort: React.FC<MapShortManifest> = ({
  title,
  voiceUrl,
  musicUrl,
  mapStyleUrl,
  pmtilesUrl,
  beats = [],
}) => {
  const frame = useCurrentFrame();
  const {fps, durationInFrames, width, height} = useVideoConfig();

  const mapContainerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const lastGeoIndexRef = useRef<number>(-1);
  const [mapReady, setMapReady] = useState(false);

  const sequencedBeats: SequencedBeat[] = useMemo(() => {
    let cursor = 0;
    return beats.map((beat, index) => {
      const durationFrames = getBeatDurationInFrames(beat.durationSec, fps);
      const from = cursor;
      cursor += durationFrames;
      return {beat, from, durationFrames, index};
    });
  }, [beats, fps]);

  // Determine current active beat and smoothly interpolated 3D camera state
  const {activeIndex, camera} = useMemo(() => {
    if (sequencedBeats.length === 0) {
      return {
        activeIndex: 0,
        camera: {lon: 0, lat: 20, zoom: 2.2, pitch: 25, bearing: 0},
      };
    }
    let idx = sequencedBeats.length - 1;
    for (let i = 0; i < sequencedBeats.length; i++) {
      const sb = sequencedBeats[i];
      if (frame >= sb.from && frame < sb.from + sb.durationFrames) {
        idx = i;
        break;
      }
    }
    const curr = sequencedBeats[idx];
    const prev = idx > 0 ? sequencedBeats[idx - 1] : curr;
    const localFrame = Math.max(0, frame - curr.from);
    const travelFrames = Math.max(12, Math.min(Math.round(curr.durationFrames * 0.65), Math.round(fps * 1.9)));

    const cam =
      idx === 0
        ? {
            lon: curr.beat.camera.lon,
            lat: curr.beat.camera.lat,
            zoom: interpolate(localFrame, [0, curr.durationFrames], [Math.max(1.2, curr.beat.camera.zoom - 1.3), curr.beat.camera.zoom + 0.18], {
              extrapolateLeft: 'clamp',
              extrapolateRight: 'clamp',
              easing: Easing.out(Easing.cubic),
            }),
            pitch: interpolate(localFrame, [0, curr.durationFrames], [Math.max(0, curr.beat.camera.pitch - 14), curr.beat.camera.pitch], {
              extrapolateLeft: 'clamp',
              extrapolateRight: 'clamp',
              easing: Easing.out(Easing.cubic),
            }),
            bearing: curr.beat.camera.bearing + interpolate(localFrame, [0, curr.durationFrames], [-6, 4], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'}),
          }
        : localFrame < travelFrames
          ? interpolateCamera(prev.beat.camera, curr.beat.camera, localFrame / travelFrames)
          : {
              ...curr.beat.camera,
              zoom:
                curr.beat.camera.zoom +
                interpolate(localFrame, [travelFrames, curr.durationFrames], [0, 0.22], {
                  extrapolateLeft: 'clamp',
                  extrapolateRight: 'clamp',
                }),
              bearing:
                curr.beat.camera.bearing +
                interpolate(localFrame, [travelFrames, curr.durationFrames], [0, 3.5], {
                  extrapolateLeft: 'clamp',
                  extrapolateRight: 'clamp',
                }),
            };

    return {activeIndex: idx, camera: cam};
  }, [frame, fps, sequencedBeats]);

  // 1) Initialize MapLibre GL JS + PMTiles once with delayRender/continueRender
  useEffect(() => {
    if (!mapContainerRef.current || mapRef.current) return;
    ensurePmtilesProtocol();
    const handle = delayRender('maplibre-init', {timeoutInMilliseconds: 60000});

    const initialStyle = pmtilesUrl
      ? {
          version: 8 as const,
          sources: {
            protomaps: {
              type: 'vector' as const,
              url: pmtilesUrl.startsWith('pmtiles://') ? pmtilesUrl : `pmtiles://${pmtilesUrl}`,
            },
          },
          layers: [
            {id: 'bg', type: 'background' as const, paint: {'background-color': '#0b192c'}},
          ],
        }
      : mapStyleUrl || DEFAULT_MAP_STYLE_URL;

    let styleFallbackAttempted = false;
    let settled = false;
    const finishInit = () => {
      if (settled) return;
      settled = true;
      setMapReady(true);
      continueRender(handle);
    };

    const map = new maplibregl.Map({
      container: mapContainerRef.current,
      style: initialStyle,
      center: [camera.lon, camera.lat],
      zoom: camera.zoom,
      pitch: camera.pitch,
      bearing: camera.bearing,
      interactive: false,
      attributionControl: false,
      fadeDuration: 0,
      canvasContextAttributes: {
        preserveDrawingBuffer: true,
        powerPreference: 'default',
        failIfMajorPerformanceCaveat: false,
      },
    });
    mapRef.current = map;

    const fallbackTimer = setTimeout(finishInit, 25000);

    const attachOverlayLayers = () => {
      try {
        lastGeoIndexRef.current = 0;
        const initGeo = buildRouteGeoJson(beats, 0);
        if (!map.getSource('route-src')) {
          map.addSource('route-src', {type: 'geojson', data: initGeo.route});
          map.addLayer({
            id: 'route-line',
            type: 'line',
            source: 'route-src',
            paint: {
              'line-color': HIGHLIGHT_COLOR,
              'line-width': 5,
              'line-opacity': 0.85,
              'line-dasharray': [2, 1.5],
            },
          });
        }
        if (!map.getSource('pin-src')) {
          map.addSource('pin-src', {type: 'geojson', data: initGeo.points});
          map.addLayer({
            id: 'pin-glow',
            type: 'circle',
            source: 'pin-src',
            paint: {
              'circle-radius': 24,
              'circle-color': HIGHLIGHT_COLOR,
              'circle-opacity': 0.28,
              'circle-blur': 0.8,
            },
          });
          map.addLayer({
            id: 'pin-core',
            type: 'circle',
            source: 'pin-src',
            paint: {
              'circle-radius': 9,
              'circle-color': '#FFFFFF',
              'circle-stroke-width': 4,
              'circle-stroke-color': HIGHLIGHT_COLOR,
            },
          });
        }
      } catch {
        // Keep rendering cleanly even if a custom style omits layers
      }
    };

    map.on('error', () => {
      if (!styleFallbackAttempted && !pmtilesUrl) {
        styleFallbackAttempted = true;
        try {
          map.once('style.load', () => {
            attachOverlayLayers();
            finishInit();
          });
          map.setStyle(FALLBACK_MAP_STYLE_URL);
        } catch {
          finishInit();
        }
      }
    });

    map.on('load', () => {
      clearTimeout(fallbackTimer);
      attachOverlayLayers();
      finishInit();
    });

    return () => {
      clearTimeout(fallbackTimer);
      finishInit();
      map.remove();
      mapRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 2) Synchronize every frame's camera + route GeoJSON deterministically with delayRender/continueRender
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;

    const handle = delayRender(`maplibre-frame-${frame}`, {timeoutInMilliseconds: 30000});
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      continueRender(handle);
    };

    try {
      if (activeIndex !== lastGeoIndexRef.current && map.isStyleLoaded()) {
        const geo = buildRouteGeoJson(beats, activeIndex);
        const routeSrc = map.getSource('route-src') as maplibregl.GeoJSONSource | undefined;
        if (routeSrc) routeSrc.setData(geo.route);
        const pinSrc = map.getSource('pin-src') as maplibregl.GeoJSONSource | undefined;
        if (pinSrc) pinSrc.setData(geo.points);
        lastGeoIndexRef.current = activeIndex;
      }

      map.jumpTo({
        center: [camera.lon, camera.lat],
        zoom: camera.zoom,
        pitch: camera.pitch,
        bearing: camera.bearing,
      });
    } catch {
      finish();
      return;
    }

    const onIdle = () => {
      clearTimeout(timer);
      finish();
    };
    const timer = setTimeout(() => {
      map.off('idle', onIdle);
      finish();
    }, 4000);
    map.once('idle', onIdle);
    map.triggerRepaint();

    return () => {
      clearTimeout(timer);
      map.off('idle', onIdle);
      finish();
    };
  }, [mapReady, frame, activeIndex, camera.lon, camera.lat, camera.zoom, camera.pitch, camera.bearing, beats]);

  const progressRatio = Math.min(1, Math.max(0, frame / Math.max(1, durationInFrames - 1)));
  const fadeOutFrames = Math.round(MUSIC_FADE_OUT_SEC * fps);
  const fadeStartFrame = Math.max(0, durationInFrames - fadeOutFrames);
  const resolvedVoice = resolvePublicAsset(voiceUrl);
  const resolvedMusic = resolvePublicAsset(musicUrl);
  const titleOpacity = interpolate(frame, [0, 10, Math.round(2.8 * fps), Math.round(3.4 * fps)], [0, 1, 1, 0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const grainSeed = Math.floor(frame / 2) % 12;

  return (
    <AbsoluteFill style={{backgroundColor: '#07111F', width, height}}>
      {/* 3D MapLibre GL JS canvas */}
      <div
        ref={mapContainerRef}
        style={{
          position: 'absolute',
          inset: 0,
          width: '100%',
          height: '100%',
        }}
      />

      {/* Dark radial vignette + subtle top/bottom safe-zone scrims */}
      <AbsoluteFill
        style={{
          pointerEvents: 'none',
          background:
            'radial-gradient(ellipse at center, rgba(0,0,0,0) 36%, rgba(4,9,18,0.45) 75%, rgba(2,5,12,0.86) 100%)',
        }}
      />
      <AbsoluteFill
        style={{
          pointerEvents: 'none',
          background:
            'linear-gradient(to bottom, rgba(4,9,18,0.72) 0%, rgba(4,9,18,0) 18%, rgba(4,9,18,0) 64%, rgba(4,9,18,0.78) 100%)',
        }}
      />

      {/* Faint animated film grain for cohesive documentary texture */}
      <svg
        width="100%"
        height="100%"
        style={{position: 'absolute', inset: 0, opacity: 0.045, mixBlendMode: 'overlay', pointerEvents: 'none'}}
      >
        <filter id={`map-grain-${grainSeed}`}>
          <feTurbulence type="fractalNoise" baseFrequency="0.85" numOctaves={2} seed={grainSeed} stitchTiles="stitch" />
          <feColorMatrix type="saturate" values="0" />
        </filter>
        <rect width="100%" height="100%" filter={`url(#map-grain-${grainSeed})`} />
      </svg>

      {/* Top safe-zone progress hairline */}
      <div style={{position: 'absolute', top: 0, left: 0, right: 0, height: 6, backgroundColor: 'rgba(255,255,255,0.14)'}}>
        <div style={{height: '100%', width: `${(progressRatio * 100).toFixed(3)}%`, backgroundColor: HIGHLIGHT_COLOR}} />
      </div>

      {/* Opening title badge (first ~3.4s, clear of top YouTube chrome) */}
      {title && titleOpacity > 0.01 ? (
        <div
          style={{
            position: 'absolute',
            top: 108,
            left: 48,
            right: 132,
            opacity: titleOpacity,
            pointerEvents: 'none',
          }}
        >
          <div
            style={{
              fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif",
              fontSize: 20,
              fontWeight: 800,
              letterSpacing: '0.2em',
              textTransform: 'uppercase',
              color: HIGHLIGHT_COLOR,
              marginBottom: 6,
            }}
          >
            MAP EXPLAINER
          </div>
          <div
            style={{
              fontFamily: "'Inter', 'Noto Sans', Arial, sans-serif",
              fontSize: 36,
              fontWeight: 900,
              lineHeight: 1.15,
              color: '#F8FAFC',
              textShadow: '0 4px 16px rgba(0,0,0,0.8)',
            }}
          >
            {title.replace(/#shorts/gi, '').trim()}
          </div>
        </div>
      ) : null}

      {/* Per-beat overlays & SFX */}
      {sequencedBeats.map(({beat, from, durationFrames, index}) => {
        const sfxSrc = resolvePublicAsset(beat.sfxUrl);
        return (
          <Sequence
            key={`${beat.id}-${index}`}
            from={from}
            durationInFrames={durationFrames}
            name={`Beat ${beat.id}: ${beat.label || beat.anchorPhrase}`}
          >
            {beat.label ? <CalloutLabelPin label={beat.label} durationInFrames={durationFrames} /> : null}
            {beat.comparison ? <ComparisonBars comparison={beat.comparison} durationInFrames={durationFrames} /> : null}
            <ShortsCaption
              narration={beat.narration}
              anchorPhrase={beat.anchorPhrase}
              durationInFrames={durationFrames}
            />
            {sfxSrc ? <Audio src={sfxSrc} volume={SFX_VOLUME} /> : null}
          </Sequence>
        );
      })}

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
