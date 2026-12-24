export type TransitionType =
  | 'pop_in'
  | 'zoom_in'
  | 'slide_up'
  | 'morph'
  | 'hard_cut';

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

export interface ShortBeat {
  beat_number: number;
  narration: string;
  motif_id: string;
  asset_path?: string;
  asset_data_url?: string;
  loop_path?: string;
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
  palette?: Partial<PaletteConfig>;
  beats: ShortBeat[];
}
