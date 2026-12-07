// Phase 3 – one playing song on a speaker: stem players driven by the shared
// sequencer, mood-mapped mix, pitch-preserving tempo via Signalsmith Stretch.
import type { AdaptiveState, DeckTrackItem, MoodMapping, MoodValues, PresetsConfig, Range, StemRole } from '../types';
import { computeRuns, locate, type PlaybackRun } from './sequencer';
import { createStretchNode, type StretchNode } from './stretch';

const LOOKAHEAD_MS = 1600;

const DEFAULT_MAPPING: MoodMapping = {
  energy: {
    layers: {
      melody: [0, 0.15, 0.8],
      harmony: [0, 0.35, 0.3],
      texture: [0, 0.3, 0.45],
      low: [0.15, 0.5, 0],
      rhythm: [0.4, 0.85, 0],
    },
    drive_boost: [1, 1],
    compressor_ratio: [2.5, 1],
    activity_gate: { span: 0.8, width: 0.25, onset_weight: 0.65 },
    tempo_factor: [1, 1],
  },
  space: { reverb_wet: [0, 0.6], hall_mix: [0, 1], stereo_width: [1, 1.35], predelay_ms: [5, 45] },
  color: { lowshelf_db: [4, 0, -2], highshelf_db: [-10, 0, 4], lowpass_hz: [4500, 20000], lowpass_until: 0.4, prefer_tone: [0.2, 0.8] },
  focus: { melody_gain: [0.55, 1, 1.3], others_gain: [1, 1, 0.8], speech_cut_db: [-7, 0, 0] },
};

/** Alapállás: the original song – every stem at 1, every effect off. */
export const DEFAULT_MOOD: MoodValues = { energy: 1, space: 0, color: 0.5, focus: 0.5 };
const NEUTRAL_MOOD: MoodValues = DEFAULT_MOOD;

/** Two values: bottom→top.  Three values: bottom→middle (t 0…0.5) and middle→top (t 0.5…1). */
const lerp = (r: Range, t: number) => {
  if (r.length === 3) return t <= 0.5 ? r[0] + (r[1] - r[0]) * (t * 2) : r[1] + (r[2] - r[1]) * ((t - 0.5) * 2);
  return r[0] + (r[1] - r[0]) * t;
};
const expLerp = (r: Range, t: number) => Math.exp(Math.log(Math.max(1, r[0])) + (Math.log(Math.max(1, r[1])) - Math.log(Math.max(1, r[0]))) * t);
const clamp01 = (v: number) => Math.max(0, Math.min(1, v));
const smooth = (x: number) => x * x * (3 - 2 * x);

/** Mood in the current axes (old four-slider values are converted, like backend.adaptive.normalize_mood). */
export function normalizeMood(m: Partial<MoodValues> & Record<string, number | undefined>): MoodValues {
  if (m.energy === undefined && (m.intensity !== undefined || m.tension !== undefined)) {
    const i = clamp01(m.intensity ?? 0.6), t = clamp01(m.tension ?? 0), e = clamp01(m.emotion ?? 0);
    return { energy: 0.7 * i + 0.3 * t, space: 0.3 + 0.4 * e, color: 0.6 - 0.25 * e - 0.2 * t, focus: 0.7 };
  }
  return {
    energy: clamp01(m.energy ?? DEFAULT_MOOD.energy),
    space: clamp01(m.space ?? DEFAULT_MOOD.space),
    color: clamp01(m.color ?? DEFAULT_MOOD.color),
    focus: clamp01(m.focus ?? DEFAULT_MOOD.focus),
  };
}

export interface MixTargets {
  stemGains: Record<string, number>;
  compressorRatio: number;
  reverbWet: number;
  hallMix: number;
  predelaySec: number;
  stereoWidth: number;
  lowshelfDb: number;
  highshelfDb: number;
  lowpassHz: number;
  speechCutDb: number;
}

const GATED_ROLES: StemRole[] = ['melody', 'harmony', 'texture'];

/**
 * How busy / bright each melodic stem is in a section, 0 (calmest) … 1 (busiest).
 * Rhythm and bass are left out: their own energy curves already handle them.
 */
export function activityScores(
  features: Record<string, [number, number, number]> | undefined,
  roles: Record<string, StemRole>,
  onsetWeight = 0.65,
): Record<string, number> {
  if (!features) return {};
  const cand = Object.entries(features).filter(([stem]) => GATED_ROLES.includes(roles[stem]));
  const maxLoud = Math.max(0, ...cand.map(([, f]) => f[0]));
  const present = cand.filter(([, f]) => f[0] >= maxLoud * 0.05 && f[0] > 0);
  if (present.length < 2) return {};
  const maxOn = Math.max(1e-6, ...present.map(([, f]) => f[1]));
  const logB = present.map(([, f]) => Math.log(Math.max(100, f[2])));
  const bMin = Math.min(...logB), bMax = Math.max(...logB);
  const raw = present.map(([stem, f], i) => [stem, onsetWeight * (f[1] / maxOn) + (1 - onsetWeight) * (bMax > bMin ? (logB[i] - bMin) / (bMax - bMin) : 0)] as const);
  const rMin = Math.min(...raw.map((r) => r[1])), rMax = Math.max(...raw.map((r) => r[1]));
  const out: Record<string, number> = {};
  for (const [stem, r] of raw) out[stem] = rMax > rMin ? (r - rMin) / (rMax - rMin) : 0;
  return out;
}

/** Pure mood -> mix mapping on musical roles (exported for tests/visualisation). */
export function computeMix(
  moodIn: MoodValues,
  roles: Record<string, StemRole>,
  leadStem: string | null,
  mutes: Record<string, boolean>,
  mapping: MoodMapping = DEFAULT_MAPPING,
  activity: Record<string, number> = {},
): MixTargets {
  const m = normalizeMood(moodIn as MoodValues & Record<string, number>);
  const map: MoodMapping = mapping?.energy?.layers ? mapping : DEFAULT_MAPPING;
  const e = m.energy, sp = m.space, c = m.color, f = m.focus;
  const drive = lerp(map.energy.drive_boost, smooth(clamp01((e - 0.7) / 0.3)));
  const gains: Record<string, number> = {};
  for (const [stem, role] of Object.entries(roles)) {
    // Energia: vertical layering – each role fades in over its own energy range
    const [from, to, floor] = map.energy.layers[role] ?? [0, 0.3, 0.5];
    const x = to > from ? clamp01((e - from) / (to - from)) : e >= from ? 1 : 0;
    let g = floor + (1 - floor) * smooth(x);
    if (role === 'rhythm' || role === 'low') g *= drive;
    // Energia: the busiest / brightest stems of this section drop out first, the calmest stays
    const a = activity[stem];
    if (a !== undefined && a > 1e-3) {
      const gate = map.energy.activity_gate ?? DEFAULT_MAPPING.energy.activity_gate!;
      g *= smooth(clamp01((e - a * gate.span) / Math.max(0.01, gate.width) + 1));
    }
    // Fókusz: melody forward vs. stepping back behind the narrator
    const isLead = role === 'melody' || stem === leadStem;
    g *= isLead ? lerp(map.focus.melody_gain, f) : lerp(map.focus.others_gain, f);
    gains[stem] = mutes[stem] ? 0 : Math.max(0, g);
  }
  // Szín: tilt EQ, plus a closing low-pass only on the dark end
  const darkT = map.color.lowpass_until > 0 ? clamp01(c / map.color.lowpass_until) : 1;
  return {
    stemGains: gains,
    compressorRatio: lerp(map.energy.compressor_ratio, e),
    reverbWet: lerp(map.space.reverb_wet, sp),
    hallMix: lerp(map.space.hall_mix, smooth(sp)),
    predelaySec: lerp(map.space.predelay_ms, sp) / 1000,
    stereoWidth: lerp(map.space.stereo_width, sp),
    lowshelfDb: lerp(map.color.lowshelf_db, c),
    highshelfDb: lerp(map.color.highshelf_db, c),
    lowpassHz: expLerp(map.color.lowpass_hz, darkT),
    speechCutDb: lerp(map.focus.speech_cut_db, f),
  };
}

interface ScheduledRun {
  run: PlaybackRun;
  sources: AudioBufferSourceNode[];
  gains: GainNode[];
  endMs: number;
  stopCtx: number;
}

export interface VoiceDeps {
  ctx: AudioContext;
  output: AudioNode;
  getServerTimeMs: () => number;
  getSpeakerLatencyMs: () => number;
  fetchBuffer: (url: string) => Promise<AudioBuffer | null>;
}

function impulseResponse(ctx: AudioContext, seconds = 2.6, decay = 3.2): AudioBuffer {
  const len = Math.floor(ctx.sampleRate * seconds);
  const buf = ctx.createBuffer(2, len, ctx.sampleRate);
  for (let ch = 0; ch < 2; ch++) {
    const data = buf.getChannelData(ch);
    let seed = 1234567 + ch * 7919;
    for (let n = 0; n < len; n++) {
      seed = (seed * 1103515245 + 12345) & 0x7fffffff;
      const noise = (seed / 0x7fffffff) * 2 - 1;
      data[n] = noise * Math.pow(1 - n / len, decay);
    }
  }
  return buf;
}

function equalPowerCurve(fadeIn: boolean, from: number, steps = 32): Float32Array {
  const c = new Float32Array(steps);
  for (let k = 0; k < steps; k++) {
    const x = k / (steps - 1);
    c[k] = from * (fadeIn ? Math.sin((x * Math.PI) / 2) : Math.cos((x * Math.PI) / 2));
  }
  c[0] = fadeIn ? 0.0001 : from;
  c[steps - 1] = fadeIn ? from : 0.0001;
  return c;
}

export class MusicVoice {
  readonly trackId: string;
  private deps: VoiceDeps;
  private item: DeckTrackItem;
  private presets: PresetsConfig;
  private adaptive: AdaptiveState;

  private stemNames: string[] = [];
  private buffers = new Map<string, AudioBuffer>();
  private stemGains = new Map<string, GainNode>();
  private sum: GainNode;
  private stretch: StretchNode | null = null;
  /** at 100% tempo the pitch corrector is not transparent: a delayed bypass carries the sound instead */
  private stretchGain: GainNode | null = null;
  private bypassGain: GainNode | null = null;
  private lowshelf: BiquadFilterNode;
  private highshelf: BiquadFilterNode;
  private lowpass: BiquadFilterNode;
  private speechCut: BiquadFilterNode;
  private compressor: DynamicsCompressorNode;
  private dry: GainNode;
  private predelay: DelayNode;
  private wetRoom: GainNode;
  private wetHall: GainNode;
  private widthDirect: GainNode[] = [];
  private widthCross: GainNode[] = [];
  private voiceGain: GainNode;

  private scheduled = new Map<string, ScheduledRun>();
  private semitoneEpochs = new Set<number>();
  private ready = false;
  private disposed = false;
  private lastMoodKey = '';
  /** section audible right now: the Energia gate uses its busyness figures */
  private currentSection = '';
  /** the next section boundary whose stem gains are already scheduled (key: time, section, mood) */
  private plannedBoundary = '';
  private stretchLatencySec = 0;

  constructor(deps: VoiceDeps, item: DeckTrackItem, presets: PresetsConfig) {
    this.deps = deps;
    this.item = item;
    this.presets = presets;
    this.trackId = item.track_id;
    this.adaptive = item.adaptive ?? MusicVoice.fallbackAdaptive(item);
    const ctx = deps.ctx;

    this.sum = ctx.createGain();
    // Szín: tilt EQ + low-pass that closes only on the dark end
    this.lowshelf = ctx.createBiquadFilter();
    this.lowshelf.type = 'lowshelf';
    this.lowshelf.frequency.value = 250;
    this.highshelf = ctx.createBiquadFilter();
    this.highshelf.type = 'highshelf';
    this.highshelf.frequency.value = 3000;
    this.lowpass = ctx.createBiquadFilter();
    this.lowpass.type = 'lowpass';
    this.lowpass.frequency.value = 20000;
    // Fókusz: a gentle dip where speech lives, so the narrator cuts through
    this.speechCut = ctx.createBiquadFilter();
    this.speechCut.type = 'peaking';
    this.speechCut.frequency.value = 2500;
    this.speechCut.Q.value = 0.8;
    this.speechCut.gain.value = 0;
    this.compressor = ctx.createDynamicsCompressor();
    this.compressor.threshold.value = -20;
    this.compressor.knee.value = 12;
    this.compressor.attack.value = 0.012;
    this.compressor.release.value = 0.25;
    this.compressor.ratio.value = 1.5;
    this.dry = ctx.createGain();
    // Tér: pre-delay into a small room and a large hall, cross-faded
    this.predelay = ctx.createDelay(0.2);
    this.predelay.delayTime.value = 0.01;
    const room = ctx.createConvolver();
    room.buffer = impulseResponse(ctx, 0.9, 2.4);
    const hall = ctx.createConvolver();
    hall.buffer = impulseResponse(ctx, 3.8, 2.8);
    this.wetRoom = ctx.createGain();
    this.wetRoom.gain.value = 0;
    this.wetHall = ctx.createGain();
    this.wetHall.gain.value = 0;

    // Stereo width (M/S as a 2x2 matrix)
    const splitter = ctx.createChannelSplitter(2);
    const merger = ctx.createChannelMerger(2);
    for (let ch = 0; ch < 2; ch++) {
      const direct = ctx.createGain();
      const cross = ctx.createGain();
      direct.gain.value = 1;
      cross.gain.value = 0;
      splitter.connect(direct, ch);
      splitter.connect(cross, ch);
      direct.connect(merger, 0, ch);
      cross.connect(merger, 0, 1 - ch);
      this.widthDirect.push(direct);
      this.widthCross.push(cross);
    }
    this.voiceGain = ctx.createGain();
    this.voiceGain.gain.value = 0.0001;

    this.lowshelf.connect(this.highshelf);
    this.highshelf.connect(this.lowpass);
    this.lowpass.connect(this.speechCut);
    this.speechCut.connect(this.compressor);
    this.compressor.connect(this.dry);
    this.compressor.connect(this.predelay);
    this.predelay.connect(room);
    this.predelay.connect(hall);
    room.connect(this.wetRoom);
    hall.connect(this.wetHall);
    this.dry.connect(splitter);
    this.wetRoom.connect(splitter);
    this.wetHall.connect(splitter);
    merger.connect(this.voiceGain);
    this.voiceGain.connect(deps.output);
  }

  static fallbackAdaptive(item: DeckTrackItem): AdaptiveState {
    const dur = Math.max(0.1, item.duration_ms / 1000);
    return {
      enabled: false,
      duration_sec: dur,
      bpm: null,
      downbeats: [],
      sections: [{ id: 'full', label: 'Full', start: 0, end: dur, loopable: true }],
      order: ['full'],
      selected_section_id: 'full',
      mood: { ...NEUTRAL_MOOD },
      tempo: 1,
      rate: 1,
      stems: {},
      stem_energies: {},
      stem_roles: {},
      lead_stem: null,
      stem_mutes: {},
      epochs: [{ from_ms: item.started_server_ms, section_id: 'full', pos: 0, rate: 1, final: false, order: ['full'] }],
      end: null,
    };
  }

  /** Loads buffers and the pitch corrector; resolves false if the song cannot play. */
  async init(): Promise<boolean> {
    const stems = this.adaptive.stems || {};
    const entries = Object.entries(stems);
    let loaded: [string, AudioBuffer | null][] = [];
    if (entries.length > 0) {
      loaded = await Promise.all(entries.map(async ([name, url]) => [name, await this.deps.fetchBuffer(url)] as [string, AudioBuffer | null]));
    }
    const okStems = loaded.filter((x): x is [string, AudioBuffer] => Boolean(x[1]));
    if (okStems.length > 0 && okStems.length === entries.length) {
      for (const [name, buf] of okStems) this.buffers.set(name, buf);
    } else {
      const mix = await this.deps.fetchBuffer(this.item.audio_url);
      if (!mix) return false;
      this.buffers.set('mix', mix);
    }
    if (this.disposed) return false;
    this.stemNames = [...this.buffers.keys()];
    for (const name of this.stemNames) {
      const g = this.deps.ctx.createGain();
      g.connect(this.sum);
      this.stemGains.set(name, g);
    }

    this.stretch = await createStretchNode(this.deps.ctx);
    if (this.disposed) return false;
    if (this.stretch) {
      const ctx = this.deps.ctx;
      this.stretchLatencySec = this.stretch.latencySec;
      this.stretchGain = ctx.createGain();
      this.bypassGain = ctx.createGain();
      // the bypass is delayed by the stretcher's latency, so both paths stay sample-aligned
      const bypassDelay = ctx.createDelay(Math.max(1, this.stretchLatencySec + 0.1));
      bypassDelay.delayTime.value = this.stretchLatencySec;
      const unity = this.isUnityRate(this.adaptive.rate);
      this.stretchGain.gain.value = unity ? 0 : 1;
      this.bypassGain.gain.value = unity ? 1 : 0;
      this.sum.connect(this.stretch.node);
      this.stretch.connect(this.stretchGain);
      this.stretchGain.connect(this.lowshelf);
      this.sum.connect(bypassDelay);
      bypassDelay.connect(this.bypassGain);
      this.bypassGain.connect(this.lowshelf);
    } else {
      this.sum.connect(this.lowshelf);
    }
    this.ready = true;
    // start with the section that will actually be heard first, so its Energia gate applies from the first note
    this.currentSection = locate(this.adaptive, Math.max(this.inputNowMs(), this.item.started_server_ms)).sectionId;
    this.applyMix(true);
    this.applyVoiceGain(true);
    this.tick();
    return true;
  }

  update(item: DeckTrackItem, presets: PresetsConfig): void {
    this.item = item;
    this.presets = presets;
    if (item.adaptive) this.adaptive = item.adaptive;
    if (!this.ready) return;
    this.applyMix(false);
    // the timeline may have changed (jump, loop, tempo): the planned section boundary moves with it
    const now = this.deps.ctx.currentTime;
    for (const g of this.stemGains.values()) g.gain.cancelScheduledValues(now + 0.001);
    this.plannedBoundary = '';
    this.planBoundary();
    this.applyVoiceGain(false);
    this.tick();
  }

  // ---- time helpers --------------------------------------------------------
  /** AudioContext time at which input must enter the chain to be heard at server time `ms`. */
  private inputCtxTime(ms: number): number {
    const ctx = this.deps.ctx;
    const delta = ms - this.deps.getServerTimeMs() - this.deps.getSpeakerLatencyMs();
    return ctx.currentTime + delta / 1000 - this.stretchLatencySec;
  }

  /** Timeline position (ms) that enters the chain right now. */
  private inputNowMs(): number {
    return this.deps.getServerTimeMs() + this.deps.getSpeakerLatencyMs() + this.stretchLatencySec * 1000;
  }

  private outputCtxTime(ms: number): number {
    const ctx = this.deps.ctx;
    const delta = ms - this.deps.getServerTimeMs() - this.deps.getSpeakerLatencyMs();
    return ctx.currentTime + delta / 1000;
  }

  // ---- mix -----------------------------------------------------------------
  private rampSec(): number {
    const bars = this.presets.adaptive?.mood_ramp_bars ?? 1.5;
    const bpm = this.adaptive.bpm || 0;
    if (bpm > 30) return Math.min(6, Math.max(0.4, (bars * 240) / bpm));
    return 2;
  }

  private mixFor(sectionId: string): MixTargets {
    const ad = this.adaptive;
    const isMixOnly = this.stemNames.length === 1 && this.stemNames[0] === 'mix';
    const roles: Record<string, StemRole> = {};
    for (const name of this.stemNames) roles[name] = isMixOnly ? 'melody' : ad.stem_roles?.[name] ?? 'harmony';
    const mapping = this.presets.mood_mapping ?? DEFAULT_MAPPING;
    const activity = ad.enabled && !isMixOnly
      ? activityScores(
          ad.section_features?.[sectionId],
          roles,
          mapping.energy?.activity_gate?.onset_weight ?? DEFAULT_MAPPING.energy.activity_gate!.onset_weight,
        )
      : {};
    return computeMix(ad.enabled ? ad.mood : NEUTRAL_MOOD, roles, isMixOnly ? 'mix' : ad.lead_stem, ad.stem_mutes || {}, mapping, activity);
  }

  /**
   * mode 'immediate': snap (new song); 'mood': the GM moved a fader, glide over ~1.5 bars;
   * 'section': a new section began, its own stem balance applies at once (no audible glide from the old one).
   */
  private applyMix(immediate: boolean, mode: 'mood' | 'section' = 'mood'): void {
    const ad = this.adaptive;
    const key = JSON.stringify([ad.mood, ad.stem_mutes, ad.stem_roles, this.stemNames, this.currentSection]);
    if (!immediate && key === this.lastMoodKey) return;
    const faderKey = (k: string) => JSON.stringify((JSON.parse(k) as unknown[]).slice(0, 4));
    const moodChanged = this.lastMoodKey === '' || faderKey(this.lastMoodKey) !== faderKey(key);
    this.lastMoodKey = key;
    const ctx = this.deps.ctx;
    const now = ctx.currentTime;
    const tc = immediate ? 0.01 : this.rampSec() / 3; // ~95% reached after the ramp
    const mix = this.mixFor(this.currentSection);
    const stemTc = immediate ? 0.01 : mode === 'section' && !moodChanged ? 0.03 : tc;
    for (const [name, g] of this.stemGains) {
      g.gain.cancelScheduledValues(now); // a boundary planned with the old faders is re-planned below
      g.gain.setTargetAtTime(mix.stemGains[name] ?? 1, now, stemTc);
    }
    this.plannedBoundary = '';
    this.planBoundary();
    if (!ad.enabled) return; // un-analysed songs: plain playback
    this.lowshelf.gain.setTargetAtTime(mix.lowshelfDb, now, tc);
    this.highshelf.gain.setTargetAtTime(mix.highshelfDb, now, tc);
    this.lowpass.frequency.setTargetAtTime(mix.lowpassHz, now, tc);
    this.speechCut.gain.setTargetAtTime(mix.speechCutDb, now, tc);
    this.compressor.ratio.setTargetAtTime(mix.compressorRatio, now, tc);
    // equal-power split between the small room and the large hall
    const hallT = mix.hallMix;
    this.wetRoom.gain.setTargetAtTime(mix.reverbWet * Math.cos((hallT * Math.PI) / 2), now, tc);
    this.wetHall.gain.setTargetAtTime(mix.reverbWet * Math.sin((hallT * Math.PI) / 2), now, tc);
    this.predelay.delayTime.setTargetAtTime(mix.predelaySec, now, tc);
    this.dry.gain.setTargetAtTime(1 - mix.reverbWet * 0.45, now, tc);
    const w = mix.stereoWidth;
    for (const g of this.widthDirect) g.gain.setTargetAtTime((1 + w) / 2, now, tc);
    for (const g of this.widthCross) g.gain.setTargetAtTime((1 - w) / 2, now, tc);
  }

  /** Schedules the next section's stem balance exactly at its first sample (the Energia gate differs per section). */
  private planBoundary(): void {
    const ad = this.adaptive;
    if (!ad.enabled || !ad.section_features || this.stemNames.length < 2) return;
    const nowMs = this.inputNowMs();
    const loc = locate(ad, nowMs);
    if (loc.ended) return;
    const sec = ad.sections.find((s) => s.id === loc.sectionId);
    if (!sec) return;
    const boundaryMs = nowMs + ((sec.end - loc.pos) / (loc.rate || 1)) * 1000;
    if (boundaryMs > nowMs + LOOKAHEAD_MS) return;
    const next = locate(ad, boundaryMs + 5).sectionId;
    if (next === loc.sectionId) return;
    const key = `${Math.round(boundaryMs)}:${next}:${this.lastMoodKey}`;
    if (key === this.plannedBoundary) return;
    this.plannedBoundary = key;
    const gains = this.mixFor(next).stemGains;
    const at = Math.max(this.deps.ctx.currentTime, this.inputCtxTime(boundaryMs) - 0.02);
    for (const [name, g] of this.stemGains) g.gain.setTargetAtTime(gains[name] ?? 1, at, 0.03);
  }

  private applyVoiceGain(initial: boolean): void {
    const ctx = this.deps.ctx;
    const item = this.item;
    const target = item.fading_out || item.muted ? 0.0001 : Math.max(0.0001, item.volume);
    const g = this.voiceGain.gain;
    if (initial) {
      const at = Math.max(ctx.currentTime, this.outputCtxTime(item.started_server_ms));
      const fadeSec = Math.max(0.03, (item.fade_ms || 400) / 1000);
      g.cancelScheduledValues(ctx.currentTime);
      g.setValueAtTime(0.0001, ctx.currentTime);
      g.setValueAtTime(0.0001, at);
      g.linearRampToValueAtTime(target, at + fadeSec);
      return;
    }
    const now = ctx.currentTime;
    const rampSec = Math.max(0.04, (item.fade_ms || 250) / 1000);
    g.cancelScheduledValues(now);
    g.setValueAtTime(g.value, now);
    g.linearRampToValueAtTime(target, now + rampSec);
  }

  // ---- scheduling ----------------------------------------------------------
  tick(): void {
    if (!this.ready || this.disposed) return;
    const ad = this.adaptive;
    const nowMs = this.inputNowMs();
    if (ad.enabled && ad.section_features) {
      const sec = locate(ad, nowMs).sectionId;
      if (sec !== this.currentSection) {
        this.currentSection = sec;
        this.applyMix(false, 'section');
      } else {
        this.planBoundary();
      }
    }
    const runs = computeRuns(ad, nowMs, nowMs + LOOKAHEAD_MS);
    const wanted = new Set(runs.map((r) => r.key));

    // Runs that are no longer part of the timeline (a new epoch replaced them)
    for (const [key, sr] of this.scheduled) {
      if (!wanted.has(key)) {
        if (sr.run.startMs > nowMs) this.killRun(sr, 0.005);
        else if (sr.endMs > nowMs + 30) this.killRun(sr, 0.06);
        if (sr.endMs <= nowMs || sr.run.startMs > nowMs) this.scheduled.delete(key);
      }
    }

    for (const run of runs) {
      const existing = this.scheduled.get(run.key);
      if (!existing) {
        this.scheduleRun(run);
      } else if (Math.abs(existing.endMs - run.endMs) > 1) {
        this.retail(existing, run);
      }
    }

    this.scheduleSemitones();
  }

  private crossfadeHalfSec(kind: string): number {
    const a = this.presets.adaptive;
    if (kind === 'epoch') return (a?.jump_crossfade_ms ?? 90) / 2000;
    if (kind === 'jump' || kind === 'loop') return (a?.loop_crossfade_ms ?? 40) / 2000;
    return 0;
  }

  /** Section loop: let the outgoing tail (reverb, held notes) ring out longer than the incoming head. */
  private loopTailSec(): number {
    return Math.max(0.04, (this.presets.adaptive?.loop_tail_ms ?? 220) / 1000);
  }

  private scheduleRun(run: PlaybackRun): void {
    const ctx = this.deps.ctx;
    const duration = this.adaptive.duration_sec;
    const rate = run.rate;
    const now = ctx.currentTime + 0.005;

    let headHalf = Math.min(this.crossfadeHalfSec(run.startKind), run.posStart / rate);
    if (headHalf < 0.002) headHalf = 0;
    let startCtx = this.inputCtxTime(run.startMs) - headHalf;
    let offset = run.posStart - headHalf * rate;
    let lateJoin = false;
    if (startCtx < now) {
      offset += (now - startCtx) * rate;
      startCtx = now;
      lateJoin = true;
    }
    if (offset >= duration - 0.01) return;

    const { tailStart, tailEnd, stopCtx, hardSplice } = this.tailTimes(run);
    if (stopCtx <= startCtx + 0.005) return;

    const sources: AudioBufferSourceNode[] = [];
    const gains: GainNode[] = [];
    for (const name of this.stemNames) {
      const buf = this.buffers.get(name);
      const dest = this.stemGains.get(name);
      if (!buf || !dest) continue;
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.playbackRate.value = rate;
      const g = ctx.createGain();
      const p = g.gain;
      if (lateJoin) {
        p.setValueAtTime(0.0001, startCtx);
        p.linearRampToValueAtTime(1, startCtx + 0.03);
      } else if (headHalf > 0) {
        p.setValueCurveAtTime(equalPowerCurve(true, 1), startCtx, headHalf * 2);
      } else {
        p.setValueAtTime(1, startCtx);
      }
      const headEnd = lateJoin ? startCtx + 0.03 : startCtx + headHalf * 2;
      if (tailEnd > tailStart && tailStart >= headEnd) {
        p.setValueAtTime(1, tailStart);
        p.setValueCurveAtTime(equalPowerCurve(false, 1), tailStart, tailEnd - tailStart);
      } else if (!hardSplice) {
        p.setValueAtTime(1, Math.max(headEnd, stopCtx - 0.004));
        p.linearRampToValueAtTime(0.0001, stopCtx);
      }
      src.connect(g);
      g.connect(dest);
      src.start(startCtx, Math.max(0, offset));
      src.stop(stopCtx + 0.01);
      sources.push(src);
      gains.push(g);
    }
    if (sources.length === 0) return;
    const sr: ScheduledRun = { run, sources, gains, endMs: run.endMs, stopCtx };
    sources[0].onended = () => {
      for (const g of gains) g.disconnect();
      if (this.scheduled.get(run.key) === sr) this.scheduled.delete(run.key);
    };
    this.scheduled.set(run.key, sr);
  }

  private tailTimes(run: PlaybackRun): { tailStart: number; tailEnd: number; stopCtx: number; hardSplice: boolean } {
    const endCtx = this.inputCtxTime(run.endMs);
    if (run.endKind === 'final') {
      const fade = Math.max(0.03, (this.adaptive.end?.fade_ms ?? 120) / 1000);
      return { tailStart: endCtx - fade, tailEnd: endCtx, stopCtx: endCtx, hardSplice: false };
    }
    let tailHalf = Math.min(this.crossfadeHalfSec(run.endKind), (this.adaptive.duration_sec - run.posEnd) / run.rate);
    if (tailHalf < 0.002) tailHalf = 0;
    if (run.endKind === 'loop' && tailHalf > 0) {
      const tail = Math.min(this.loopTailSec(), (this.adaptive.duration_sec - run.posEnd) / run.rate);
      return { tailStart: endCtx - tailHalf, tailEnd: endCtx + tail, stopCtx: endCtx + tail, hardSplice: false };
    }
    if (tailHalf === 0) return { tailStart: endCtx, tailEnd: endCtx, stopCtx: endCtx, hardSplice: true };
    return { tailStart: endCtx - tailHalf, tailEnd: endCtx + tailHalf, stopCtx: endCtx + tailHalf, hardSplice: false };
  }

  /** The run got a new end (a later epoch truncated it): re-plan its tail. */
  private retail(sr: ScheduledRun, run: PlaybackRun): void {
    const { tailStart, tailEnd, stopCtx } = this.tailTimes(run);
    const now = this.deps.ctx.currentTime;
    for (const g of sr.gains) {
      const p = g.gain;
      try {
        const from = Math.max(now, tailStart);
        p.cancelScheduledValues(from);
        p.setValueAtTime(1, from);
        if (tailEnd > from + 0.002) p.linearRampToValueAtTime(0.0001, tailEnd);
        else p.linearRampToValueAtTime(0.0001, from + 0.004);
      } catch {
        // automation conflict – fall back to a hard but short fade
        p.setTargetAtTime(0, now, 0.01);
      }
    }
    for (const s of sr.sources) {
      try {
        s.stop(Math.max(now, stopCtx) + 0.01);
      } catch {
        // already stopped
      }
    }
    sr.run = run;
    sr.endMs = run.endMs;
    sr.stopCtx = stopCtx;
  }

  private killRun(sr: ScheduledRun, fadeSec: number): void {
    const now = this.deps.ctx.currentTime;
    for (const g of sr.gains) {
      try {
        g.gain.cancelScheduledValues(now);
        g.gain.setValueAtTime(g.gain.value, now);
        g.gain.linearRampToValueAtTime(0.0001, now + fadeSec);
      } catch {
        g.gain.value = 0;
      }
    }
    for (const s of sr.sources) {
      try {
        s.stop(now + fadeSec + 0.01);
      } catch {
        // ignore
      }
    }
  }

  private isUnityRate(rate: number | undefined): boolean {
    return Math.abs((rate || 1) - 1) < 0.0005;
  }

  private scheduleSemitones(): void {
    if (!this.stretch) return;
    for (const ep of this.adaptive.epochs) {
      if (this.semitoneEpochs.has(ep.from_ms)) continue;
      this.semitoneEpochs.add(ep.from_ms);
      const semis = -12 * Math.log2(ep.rate || 1);
      const at = Math.max(this.deps.ctx.currentTime, this.outputCtxTime(ep.from_ms));
      this.stretch.setSemitones(semis, at);
      // 100% tempo: the untouched signal through the bypass; otherwise the pitch-corrected one
      const unity = this.isUnityRate(ep.rate);
      this.bypassGain?.gain.setTargetAtTime(unity ? 1 : 0, at, 0.015);
      this.stretchGain?.gain.setTargetAtTime(unity ? 0 : 1, at, 0.015);
    }
  }

  debugInfo(): Record<string, unknown> {
    return {
      trackId: this.trackId,
      ready: this.ready,
      stems: this.stemNames,
      stretch: Boolean(this.stretch),
      stretchLatencyMs: Math.round(this.stretchLatencySec * 1000),
      scheduledRuns: [...this.scheduled.values()].map((s) => ({ key: s.run.key, posStart: +s.run.posStart.toFixed(3), endKind: s.run.endKind })),
      voiceGain: +this.voiceGain.gain.value.toFixed(3),
      stemGains: Object.fromEntries([...this.stemGains].map(([k, g]) => [k, +g.gain.value.toFixed(3)])),
      lowshelfDb: +this.lowshelf.gain.value.toFixed(1),
      highshelfDb: +this.highshelf.gain.value.toFixed(1),
      lowpassHz: Math.round(this.lowpass.frequency.value),
      speechCutDb: +this.speechCut.gain.value.toFixed(1),
      wetRoom: +this.wetRoom.gain.value.toFixed(3),
      wetHall: +this.wetHall.gain.value.toFixed(3),
    };
  }

  dispose(fadeMs: number): void {
    if (this.disposed) return;
    this.disposed = true;
    const ctx = this.deps.ctx;
    const now = ctx.currentTime;
    const dur = Math.max(0.03, fadeMs / 1000);
    this.voiceGain.gain.cancelScheduledValues(now);
    this.voiceGain.gain.setValueAtTime(this.voiceGain.gain.value, now);
    this.voiceGain.gain.linearRampToValueAtTime(0.0001, now + dur);
    window.setTimeout(() => {
      for (const sr of this.scheduled.values()) this.killRun(sr, 0.01);
      this.scheduled.clear();
      try {
        this.voiceGain.disconnect();
        this.sum.disconnect();
        this.stretch?.dispose();
      } catch {
        // ignore
      }
      this.buffers.clear();
    }, dur * 1000 + 120);
  }

  /** Buffer URLs this voice needs (to protect them from cache pruning). */
  static urlsFor(item: DeckTrackItem): string[] {
    const stems = item.adaptive?.stems ?? {};
    const urls = Object.values(stems);
    urls.push(item.audio_url);
    return urls;
  }
}
