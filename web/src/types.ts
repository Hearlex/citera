export type ChannelKind = 'music' | 'ambience' | 'sfx';

export type ThemeId = 'tavern' | 'crypt' | 'midnight';

export interface SectionItem {
  id: string;
  label: string;
  raw_label: string;
  start: number;
  end: number;
  loopable: boolean;
}

export interface TrackAnalysis {
  version: number;
  status: 'none' | 'pending' | 'analyzing' | 'ready' | 'error';
  step: string;
  progress: number;
  error: string | null;
  duration_ms: number;
  analysis_time_sec: number | null;
  bpm: number | null;
  beats: number[];
  downbeats: number[];
  sections: SectionItem[];
  stems: Record<string, string>;
  stem_energies: Record<string, number>;
  style_tags: string[];
  instrument_tags: string[];
  mood_tags: string[];
  valence: number | null;
  arousal: number | null;
  sam_status?: 'none' | 'pending' | 'skipped' | 'unavailable' | 'done' | 'no_match';
  sam_error?: string | null;
  sam_stems?: string[];
  split_status?: 'none' | 'skipped' | 'done' | 'no_gain' | 'error';
  stem_roles?: Record<string, StemRole>;
}

export interface Track {
  id: string;
  title: string;
  kind: ChannelKind;
  original_filename: string;
  audio_url: string;
  duration_ms: number;
  tags: string[];
  loopable: boolean;
  analysis_status: 'none' | 'pending' | 'analyzing' | 'ready' | 'error';
  analysis_step?: string;
  analysis_progress?: number;
  analysis_error?: string;
  /** phase 2 (SAM instruments) of a ready song: pending, running, done, skipped, off, unavailable */
  sam_status?: string;
  created_at: string;
  source?: 'file' | 'youtube';
  external_id?: string;
  /** author / licence line from a sound pack */
  credit?: string;
  artist?: string;
  start_sec?: number;
  youtube_id?: string;
  thumbnail_url?: string;
}

export interface EffectGroup {
  id: string;
  title: string;
  category: string;
  hotkey: string | null;
  loopable: boolean;
  duck_enabled: boolean;
  favorite: boolean;
  variant_track_ids: string[];
  created_at: string;
}

export interface SceneMusicRef {
  track_id: string;
  volume: number;
}

export interface SceneEffectRef {
  group_id: string;
  volume: number;
}

/** A scene's music: one song (track_id) or a playlist (playlist_id) */
export interface SceneMusicSlot {
  track_id?: string;
  playlist_id?: string;
  volume: number;
}

export interface Playlist {
  id: string;
  name: string;
  track_ids: string[];
  sort_order: number;
  created_at: string;
}

/** A playlist on a deck: its own (live-editable) copy; ``index`` is the song on the deck */
export interface DeckPlaylist {
  id: string | null;
  name: string;
  track_ids: string[];
  index: number;
}

export interface Scene {
  id: string;
  name: string;
  music: SceneMusicSlot | null;
  ambience: SceneMusicRef[];
  loop_effects: SceneEffectRef[];
  default_fade_ms: number;
  sort_order: number;
  created_at: string;
}

export type StemRole = 'rhythm' | 'low' | 'melody' | 'harmony' | 'texture';

export const ROLE_LABELS: Record<StemRole, string> = {
  rhythm: 'Rhythm',
  low: 'Low',
  melody: 'Melody',
  harmony: 'Harmony',
  texture: 'Texture',
};

export const STEM_LABELS: Record<string, string> = {
  vocals: 'Vocals',
  drums: 'Drums',
  bass: 'Bass',
  guitar: 'Guitar',
  piano: 'Piano',
  other: 'Other',
  other_perc: 'Other · percussion',
  other_low: 'Other · low',
  other_mid: 'Other · mid',
  other_high: 'Other · high',
  strings: 'Strings',
  brass: 'Brass',
  choir: 'Choir',
  woodwinds: 'Woodwinds',
  harp: 'Harp',
};

export interface AdaptiveSection {
  id: string;
  label: string;
  start: number;
  end: number;
  loopable: boolean;
  /** minor (-1) … major (+1) leaning of the harmony */
  tone?: number;
  mode?: 'major' | 'minor' | null;
}

export interface AdaptiveEpoch {
  from_ms: number;
  section_id: string;
  pos: number;
  rate: number;
  final: boolean;
  order: string[];
  /** Section repeated in this epoch (right-click / ⟲), or null. */
  loop?: string | null;
}

/** Mood axes, all 0..1: Energia (layers), Tér (reverb/width), Szín (dark–bright), Fókusz (background–foreground). */
export interface MoodValues {
  energy: number;
  space: number;
  color: number;
  focus: number;
}

export type MoodKey = keyof MoodValues;

/** home: where Alapállás (= the original song) sits on the fader */
export const MOOD_AXES: { key: MoodKey; label: string; low: string; high: string; home: number }[] = [
  { key: 'energy', label: 'Energy', low: 'calm', high: 'intense', home: 1 },
  { key: 'space', label: 'Space', low: 'dry', high: 'echoing', home: 0 },
  { key: 'color', label: 'Color', low: 'dark', high: 'bright', home: 0.5 },
  { key: 'focus', label: 'Focus', low: 'background', high: 'foreground', home: 0.5 },
];

export interface PlacePreset {
  id: string;
  name: string;
  energy?: number;
  space: number;
  color: number;
  focus?: number;
}

export interface AdaptiveState {
  enabled: boolean;
  duration_sec: number;
  bpm: number | null;
  downbeats: number[];
  sections: AdaptiveSection[];
  order: string[];
  selected_section_id: string;
  mood: MoodValues;
  loop_section_id?: string | null;
  tempo: number;
  rate: number;
  stems: Record<string, string>;
  stem_energies: Record<string, number>;
  stem_roles: Record<string, StemRole>;
  lead_stem: string | null;
  stem_mutes: Record<string, boolean>;
  /** section id -> stem -> [loudness, onsets per second, brightness Hz] */
  section_features?: Record<string, Record<string, [number, number, number]>>;
  prefer_tone?: [number, number];
  epochs: AdaptiveEpoch[];
  end: { mode: 'outro' | 'abrupt'; at_ms: number; stop_at_ms: number; fade_ms: number } | null;
  last_jump?: { section_id: string; at_ms: number };
}

export interface DeckTrackItem {
  track_id: string;
  title: string;
  audio_url: string;
  duration_ms: number;
  volume: number;
  muted: boolean;
  fade_ms: number;
  fading_out: boolean;
  started_server_ms: number;
  organic_seed?: number;
  analysis_status?: string;
  bpm?: number | null;
  sections?: SectionItem[];
  stems?: Record<string, string>;
  valence?: number | null;
  arousal?: number | null;
  adaptive?: AdaptiveState;
  source?: 'file' | 'youtube';
  youtube_id?: string;
  start_sec?: number;
  loopable?: boolean;
}

export interface DeckLoopEffectItem {
  group_id: string;
  track_id: string;
  title: string;
  audio_url: string;
  duration_ms: number;
  variant_index: number;
  volume: number;
  muted: boolean;
  fade_ms: number;
  fading_out: boolean;
  started_server_ms: number;
}

export interface DeckState {
  scene_id: string | null;
  scene_name: string;
  music: DeckTrackItem | null;
  playlist?: DeckPlaylist | null;
  ambience: DeckTrackItem[];
  loop_effects: DeckLoopEffectItem[];
  transition_fade_ms: number;
  transition_mode?: 'fade' | 'cut';
  transition_at_ms?: number;
}

export interface ActiveSfxItem {
  instance_id: string;
  group_id: string;
  title: string;
  track_id: string;
  audio_url: string;
  variant_index: number;
  variant_count: number;
  loop: boolean;
  duck_enabled: boolean;
  volume: number;
  started_server_ms: number;
  duration_ms: number;
  ends_server_ms: number | null;
}

export interface DuckingConfig {
  music_enabled: boolean;
  ambience_enabled: boolean;
  sfx_auto_duck: boolean;
  narration_active: boolean;
}

export interface SpeakerInfo {
  client_id: string;
  name: string;
  volume: number;
  muted: boolean;
  latency_ms: number;
  show_now_playing: boolean;
  output_label: string;
  clock_offset_ms: number;
  rtt_ms: number;
  audio_ready: boolean;
  youtube_issue?: string | null;
}

export interface PresetsConfig {
  fade: {
    default_transition_ms: number;
    default_element_fade_ms: number;
    quick_fade_out_ms: number;
    ambience_loop_crossfade_ms: number;
  };
  ducking: {
    music_duck_gain: number;
    ambience_duck_gain: number;
    attack_ms: number;
    release_ms: number;
    narration_music_gain: number;
    narration_ambience_gain: number;
    narration_fade_ms?: number;
  };
  sync: {
    schedule_lead_ms: number;
    clock_ping_interval_ms: number;
  };
  adaptive?: {
    mood_ramp_bars: number;
    jump_crossfade_ms: number;
    loop_crossfade_ms: number;
    loop_tail_ms?: number;
    abrupt_end_bars: number;
    abrupt_end_fade_ms: number;
    manual_tempo_range: [number, number];
  };
  mood_mapping?: MoodMapping;
  places?: PlacePreset[];
}

/** [bottom, top], or [bottom, middle, top] for the two-way faders */
export type Range = [number, number] | [number, number, number];

export interface MoodMapping {
  /** role -> [fade-in start, fade-in end, floor gain below start] */
  energy: {
    layers: Partial<Record<StemRole, [number, number, number]>>;
    drive_boost: Range;
    compressor_ratio: Range;
    tempo_factor: Range;
    /** busiest stems drop out first: full above score·span, silent below score·span − width */
    activity_gate?: { span: number; width: number; onset_weight: number };
  };
  space: { reverb_wet: Range; hall_mix: Range; stereo_width: Range; predelay_ms: Range };
  color: { lowshelf_db: Range; highshelf_db: Range; lowpass_hz: Range; lowpass_until: number; prefer_tone?: Range };
  focus: { melody_gain: Range; others_gain: Range; speech_cut_db: Range };
}

export interface LiveState {
  state_version: number;
  server_time_ms: number;
  session_code: string;
  now_deck: DeckState;
  next_deck: DeckState;
  active_sfx: ActiveSfxItem[];
  ducking: DuckingConfig;
  speakers: SpeakerInfo[];
  controllers_count: number;
  presets: PresetsConfig;
}

export interface LibraryData {
  tracks: Track[];
  effect_groups: EffectGroup[];
  scenes: Scene[];
  playlists?: Playlist[];
}
