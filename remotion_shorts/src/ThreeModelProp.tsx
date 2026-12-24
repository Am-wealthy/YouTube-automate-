import React, {useEffect, useRef, useState} from 'react';
import {
  continueRender,
  delayRender,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import * as THREE from 'three';
import {GLTFLoader} from 'three/examples/jsm/loaders/GLTFLoader.js';
import {CameraMove} from './types';

function detectSoftwareWebGL(): boolean {
  try {
    const probeCanvas = document.createElement('canvas');
    const gl = probeCanvas.getContext('webgl2') || probeCanvas.getContext('webgl');
    if (!gl) return true;
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    const gpu = ext ? String(gl.getParameter(ext.UNMASKED_RENDERER_WEBGL)) : String(gl.getParameter(gl.RENDERER));
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    return /SwiftShader|llvmpipe|softpipe|Software|Basic Render/i.test(gpu);
  } catch {
    return true;
  }
}

function disposeObject3D(root: THREE.Object3D): void {
  root.traverse((obj: THREE.Object3D) => {
    const mesh = obj as THREE.Mesh;
    if (mesh.geometry && typeof mesh.geometry.dispose === 'function') {
      mesh.geometry.dispose();
    }
    const mat = mesh.material;
    const materials = Array.isArray(mat) ? mat : mat ? [mat] : [];
    for (const m of materials) {
      const record = m as unknown as Record<string, unknown>;
      for (const val of Object.values(record)) {
        if (val && typeof val === 'object' && 'isTexture' in val) {
          (val as THREE.Texture).dispose();
        }
      }
      m.dispose();
    }
  });
}

/**
 * Lightweight, CPU-safe Three.js GLB/GLTF prop component for Remotion.
 * Automatically falls back to the provided 2D SVG/CSS node if WebGL is
 * unavailable or if the .glb model fails to load on GitHub Actions.
 */
export const ThreeModelProp: React.FC<{
  modelPath: string;
  size: number;
  accent: string;
  cameraMove?: CameraMove;
  durationFrames: number;
  fallback: React.ReactNode;
}> = ({modelPath, size, accent, cameraMove = 'float', durationFrames, fallback}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const mountRef = useRef<HTMLDivElement | null>(null);
  const [failed, setFailed] = useState(false);

  const stateRef = useRef<{
    renderer: THREE.WebGLRenderer;
    scene: THREE.Scene;
    camera: THREE.PerspectiveCamera;
    pivot: THREE.Group;
  } | null>(null);

  const frameRef = useRef({frame, fps, durationFrames, cameraMove});
  frameRef.current = {frame, fps, durationFrames, cameraMove};

  useEffect(() => {
    const container = mountRef.current;
    if (!container) return;

    const handle = delayRender(`load-3d-model:${modelPath}`, {timeoutInMilliseconds: 15_000});
    let cancelled = false;
    let disposed = false;

    const renderCurrentPose = () => {
      const ctx = stateRef.current;
      if (!ctx || disposed) return;
      const {frame: f, fps: currentFps, durationFrames: dur, cameraMove: move} = frameRef.current;
      const safeDur = Math.max(15, dur);
      const t = f / Math.max(1, currentFps);

      const enter = spring({
        frame: f,
        fps: currentFps,
        config: {damping: 12, stiffness: 150, mass: 0.85},
      });
      const bounceScale = interpolate(enter, [0, 1], [0.55, 1.0]);
      ctx.pivot.scale.setScalar(bounceScale);
      ctx.pivot.rotation.y = f * 0.045;
      ctx.pivot.position.y = Math.sin(t * 2.4) * 0.08;

      let camX = 0;
      let camY = 0.28;
      let camZ = 3.2;

      if (move === 'dolly_in') {
        camZ = interpolate(f, [0, safeDur], [3.8, 2.55], {extrapolateRight: 'clamp'});
        camY = interpolate(f, [0, safeDur], [0.42, 0.2], {extrapolateRight: 'clamp'});
      } else if (move === 'pan') {
        camX = interpolate(f, [0, safeDur], [-0.75, 0.75], {extrapolateRight: 'clamp'});
        camZ = 3.1;
      } else if (move === 'shake') {
        const env = Math.exp(-f / 10);
        camX = Math.sin(f * 2.7) * 0.16 * env;
        camY = 0.28 + Math.cos(f * 3.1) * 0.11 * env;
        camZ = 2.95;
      } else {
        camX = Math.sin(t * 1.1) * 0.22;
        camY = 0.28 + Math.cos(t * 1.5) * 0.1;
      }

      ctx.camera.position.set(camX, camY, camZ);
      ctx.camera.lookAt(0, 0, 0);
      ctx.renderer.render(ctx.scene, ctx.camera);
    };

    const failGracefully = (err: unknown) => {
      if (cancelled) return;
      console.warn(`[ThreeModelProp] Falling back to 2D motif for ${modelPath}:`, err);
      setFailed(true);
      continueRender(handle);
    };

    try {
      const isSoftwareGl = detectSoftwareWebGL();
      const renderer = new THREE.WebGLRenderer({
        alpha: true,
        antialias: !isSoftwareGl,
        preserveDrawingBuffer: true,
        powerPreference: 'high-performance',
      });
      renderer.outputColorSpace = THREE.SRGBColorSpace;
      renderer.setPixelRatio(1);
      renderer.setSize(size, size);
      renderer.setClearColor(0x000000, 0);
      container.innerHTML = '';
      container.appendChild(renderer.domElement);

      const scene = new THREE.Scene();
      const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 50);
      camera.position.set(0, 0.28, 3.2);

      // Balanced warm/cool studio lighting (no external HDRI required)
      const hemi = new THREE.HemisphereLight(0xbde0fe, 0x1e293b, 1.35);
      scene.add(hemi);
      const key = new THREE.DirectionalLight(0xfff4d6, 1.85);
      key.position.set(3.5, 4.5, 3.0);
      scene.add(key);
      const rim = new THREE.DirectionalLight(new THREE.Color(accent), 1.1);
      rim.position.set(-3.0, 1.5, -2.5);
      scene.add(rim);

      const pivot = new THREE.Group();
      scene.add(pivot);
      stateRef.current = {renderer, scene, camera, pivot};

      const loader = new GLTFLoader();
      const resolvedUrl = staticFile(modelPath);
      loader.load(
        resolvedUrl,
        (gltf: {scene: THREE.Group}) => {
          if (cancelled || disposed) {
            disposeObject3D(gltf.scene);
            return;
          }
          const model = gltf.scene;
          // 3-step procedural toon gradient ramp (RGBAFormat for universal SwiftShader/WebGL support)
          const rampData = new Uint8Array([
            95, 95, 95, 255,
            175, 175, 175, 255,
            255, 255, 255, 255,
          ]);
          const toonRamp = new THREE.DataTexture(rampData, 3, 1, THREE.RGBAFormat);
          toonRamp.minFilter = THREE.NearestFilter;
          toonRamp.magFilter = THREE.NearestFilter;
          toonRamp.generateMipmaps = false;
          toonRamp.needsUpdate = true;

          // Normalize flat/toon-friendly shading for crisp mobile readability
          const replacedMaterials = new Set<THREE.Material>();
          model.traverse((obj: THREE.Object3D) => {
            const mesh = obj as THREE.Mesh;
            if (mesh.isMesh && mesh.material) {
              const mats = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
              const converted = mats.map((m: THREE.Material) => {
                const std = m as THREE.MeshStandardMaterial;
                if (std.isMeshStandardMaterial && !std.map) {
                  replacedMaterials.add(m);
                  return new THREE.MeshToonMaterial({
                    color: std.color ? std.color.clone() : new THREE.Color(accent),
                    gradientMap: toonRamp,
                    side: THREE.DoubleSide,
                  });
                }
                return m;
              });
              mesh.material = Array.isArray(mesh.material) ? converted : converted[0];
            }
          });
          replacedMaterials.forEach((m) => m.dispose());

          // Auto-center & normalize bounding box to ~1.75 units (reject degenerate bounds)
          const box = new THREE.Box3().setFromObject(model);
          const center = new THREE.Vector3();
          const dims = new THREE.Vector3();
          box.getCenter(center);
          box.getSize(dims);
          const maxDim = Math.max(dims.x, dims.y, dims.z);
          if (!Number.isFinite(maxDim) || maxDim < 0.001) {
            toonRamp.dispose();
            disposeObject3D(model);
            failGracefully(new Error('Degenerate or non-finite 3D bounding box'));
            return;
          }
          const normScale = 1.75 / maxDim;
          model.position.sub(center);
          model.scale.setScalar(normScale);

          pivot.add(model);
          renderCurrentPose();
          continueRender(handle);
        },
        undefined,
        failGracefully,
      );
    } catch (err) {
      failGracefully(err);
    }

    return () => {
      cancelled = true;
      disposed = true;
      const ctx = stateRef.current;
      stateRef.current = null;
      if (ctx) {
        disposeObject3D(ctx.scene);
        ctx.renderer.dispose();
        if (ctx.renderer.domElement.parentElement === container) {
          container.removeChild(ctx.renderer.domElement);
        }
      }
      continueRender(handle);
    };
  }, [modelPath, size, accent]);

  // Re-render deterministically on every Remotion frame advance
  useEffect(() => {
    const ctx = stateRef.current;
    if (!ctx || failed) return;
    const safeDur = Math.max(15, durationFrames);
    const t = frame / Math.max(1, fps);
    const enter = spring({
      frame,
      fps,
      config: {damping: 12, stiffness: 150, mass: 0.85},
    });
    const bounceScale = interpolate(enter, [0, 1], [0.55, 1.0]);
    ctx.pivot.scale.setScalar(bounceScale);
    ctx.pivot.rotation.y = frame * 0.045;
    ctx.pivot.position.y = Math.sin(t * 2.4) * 0.08;

    let camX = 0;
    let camY = 0.28;
    let camZ = 3.2;

    if (cameraMove === 'dolly_in') {
      camZ = interpolate(frame, [0, safeDur], [3.8, 2.55], {extrapolateRight: 'clamp'});
      camY = interpolate(frame, [0, safeDur], [0.42, 0.2], {extrapolateRight: 'clamp'});
    } else if (cameraMove === 'pan') {
      camX = interpolate(frame, [0, safeDur], [-0.75, 0.75], {extrapolateRight: 'clamp'});
      camZ = 3.1;
    } else if (cameraMove === 'shake') {
      const env = Math.exp(-frame / 10);
      camX = Math.sin(frame * 2.7) * 0.16 * env;
      camY = 0.28 + Math.cos(frame * 3.1) * 0.11 * env;
      camZ = 2.95;
    } else {
      camX = Math.sin(t * 1.1) * 0.22;
      camY = 0.28 + Math.cos(t * 1.5) * 0.1;
    }

    ctx.camera.position.set(camX, camY, camZ);
    ctx.camera.lookAt(0, 0, 0);
    ctx.renderer.render(ctx.scene, ctx.camera);
  }, [frame, fps, durationFrames, cameraMove, failed]);

  if (failed) {
    return <>{fallback}</>;
  }

  return (
    <div
      ref={mountRef}
      style={{
        width: size,
        height: size,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
      }}
    />
  );
};
