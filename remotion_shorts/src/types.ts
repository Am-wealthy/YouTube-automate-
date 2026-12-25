export type TransitionType =
  | 'pop_in'
  | 'zoom_in'
  | 'slide_up'
  | 'morph'
  | 'hard_cut';

export type LayoutTemplate =
  | 'hero_motion'
  | 'split_compare'
  | 'meter_stat'
  | 'diagram_callout';

export type CameraMove = 'dolly_in' | 'pan' | 'shake' | 'float';

export type ShotFraming = 'split_scale' | 'wide_earth' | 'medium_subject';

export type HudOverlay =
  | ''
  | 'globe_inset'
  | 'meter_gauge'
  | 'diagram_callout'
  | 'ring_pulse';

export type SfxTag = 'whoosh' | 'pop' | 'impact' | 'tick' | 'chime';

export interface PaletteConfig {
  bg_primary: string;
  bg_secondary: string;
  surface: string;
  stroke: string;
  text_primary: string;
  text_muted: string;
  accent: string;
}

export interface SceneData {
  stat_value?: number;
  stat_prefix?: string;
  stat_unit?: string;
  stat_max?: number;
  compare_left_label?: string;
  compare_left_value?: string;
  compare_right_label?: string;
  compare_right_value?: string;
  callout_subtext?: string;
}

export type AssetSource =
  | 'local_model'
  | 'local_rig'
  | 'procedural_glb'
  | 'composited_layer_2d'
  | 'rig_missing_silhouette_2d'
  | 'invalid_model_2d_fallback'
  | 'motif_2d_fallback';

export interface MeshValidationStats {
  valid?: boolean;
  vertices?: number;
  triangles?: number;
  bbox_min?: number[];
  bbox_max?: number[];
  bbox_size?: number[];
  bytes?: number;
}

export interface ShortBeat {
  beat_number: number;
  narration: string;
  motif_id: string;
  model_id?: string;
  model_path?: string | null;
  asset_source?: AssetSource;
  is_human_beat?: boolean;
  prop_kind?: string | null;
  prop_hash?: string | null;
  cache_hit?: boolean;
  mesh_stats?: MeshValidationStats;
  camera_move?: CameraMove;
  layout?: LayoutTemplate;
  shot_framing?: ShotFraming;
  backdrop_layer?: string;
  foreground_layer?: string;
  hud_overlay?: HudOverlay;
  allow_procedural_gltf?: boolean;
  scene_data?: SceneData;
  asset_path?: string;
  asset_data_url?: string;
  loop_path?: string | null;
  accent_color?: string;
  onscreen_label?: string;
  transition: TransitionType;
  sfx_tag?: SfxTag;
  start_frame: number;
  duration_frames: number;
  duration_sec: number;
  is_payoff?: boolean;
}

export interface BeatsPayload {
  title: string;
  hook?: string;
  payoff_callback?: string;
  fps: number;
  width: number;
  height: number;
  total_frames: number;
  webgl_enabled?: boolean;
  palette?: Partial<PaletteConfig>;
  beats: ShortBeat[];
}
