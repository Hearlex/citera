import type { ActiveSfxItem, DeckLoopEffectItem, DeckTrackItem, LiveState, PresetsConfig } from '../types';
import { MusicVoice } from './MusicVoice';
import { YouTubeLayer, type YouTubeIssue } from './YouTubeLayer';

interface ActiveAmbienceVoice {
  trackId: string;
  busGain: GainNode;
  organicGain: GainNode;
  buffer: AudioBuffer;
  volume: number;
  muted: boolean;
  fadingOut: boolean;
  organicSeed: number;
  nextCycleLocalSec: number;
  crossfadeSec: number;
  sources: AudioBufferSourceNode[];
}

interface ActiveLoopFxVoice {
  groupId: string;
  trackId: string;
  source: AudioBufferSourceNode;
  gain: GainNode;
  volume: number;
  muted: boolean;
  fadingOut: boolean;
}

interface ActiveSfxVoice {
  instanceId: string;
  source: AudioBufferSourceNode;
  gain: GainNode;
  loop: boolean;
}

export class CiteraAudioEngine {
  private ctx: AudioContext | null = null;
  private masterGain: GainNode | null = null;
  private musicBus: GainNode | null = null;
  private musicDuckGain: GainNode | null = null;
  private ambienceBus: GainNode | null = null;
  private ambienceDuckGain: GainNode | null = null;
  private sfxBus: GainNode | null = null;

  private bufferCache = new Map<string, AudioBuffer>();
  private loadingBuffers = new Map<string, Promise<AudioBuffer | null>>();

  private musicVoice: MusicVoice | null = null;
  private musicTimer: number | null = null;
  private ambienceVoices = new Map<string, ActiveAmbienceVoice>();
  private loopFxVoices = new Map<string, ActiveLoopFxVoice>();
  private sfxVoices = new Map<string, ActiveSfxVoice>();

  private speakerVolume = 0.85;
  private speakerMuted = false;
  private speakerLatencyMs = 0;
  private currentSinkId = 'default';
  private schedulerTimer: number | null = null;
  private lastState: LiveState | null = null;
  private getServerTimeMs: () => number;

  private youtube: YouTubeLayer;
  private reportTrackMeta: ((trackId: string, durationMs: number) => void) | null = null;
  private youtubeIssueListeners = new Set<(issue: YouTubeIssue) => void>();

  constructor(getServerTimeMs: () => number) {
    this.getServerTimeMs = getServerTimeMs;
    this.youtube = new YouTubeLayer({
      getServerTimeMs: () => this.getServerTimeMs(),
      getSpeakerLatencyMs: () => this.speakerLatencyMs,
      getSpeakerGain: () => (this.speakerMuted ? 0 : this.speakerVolume),
      getDuckGain: (ch) => (ch === 'music' ? this.musicDuckGain?.gain.value ?? 1 : this.ambienceDuckGain?.gain.value ?? 1),
      reportDuration: (trackId, durationMs) => this.reportTrackMeta?.(trackId, durationMs),
      onIssueChange: (issue) => this.youtubeIssueListeners.forEach((cb) => cb(issue)),
    });
  }

  /** Phase 4: lets the speaker tell the server a stream's duration. */
  public onTrackMeta(cb: (trackId: string, durationMs: number) => void): void {
    this.reportTrackMeta = cb;
  }

  public youtubeStatus(): { active: boolean; error: string | null } {
    return { active: this.youtube.hasActive(), error: this.youtube.lastError };
  }

  /** Phase 4: notified when a YouTube player is blocked / fails (or recovers: null). */
  public onYouTubeIssue(cb: (issue: YouTubeIssue) => void): () => void {
    this.youtubeIssueListeners.add(cb);
    cb(this.youtube.issue());
    return () => this.youtubeIssueListeners.delete(cb);
  }

  /** Must run inside a click handler: lets blocked YouTube players start with sound. */
  public kickYouTube(): void {
    this.youtube.kick();
  }

  public async unlock(): Promise<void> {
    if (!this.ctx) {
      const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      this.ctx = new AudioCtx({ latencyHint: 'interactive' });

      this.masterGain = this.ctx.createGain();
      this.masterGain.gain.value = this.speakerMuted ? 0 : this.speakerVolume;
      this.masterGain.connect(this.ctx.destination);

      this.musicDuckGain = this.ctx.createGain();
      this.musicDuckGain.gain.value = 1;
      this.musicDuckGain.connect(this.masterGain);

      this.musicBus = this.ctx.createGain();
      this.musicBus.gain.value = 1;
      this.musicBus.connect(this.musicDuckGain);

      this.ambienceDuckGain = this.ctx.createGain();
      this.ambienceDuckGain.gain.value = 1;
      this.ambienceDuckGain.connect(this.masterGain);

      this.ambienceBus = this.ctx.createGain();
      this.ambienceBus.gain.value = 1;
      this.ambienceBus.connect(this.ambienceDuckGain);

      this.sfxBus = this.ctx.createGain();
      this.sfxBus.gain.value = 1;
      this.sfxBus.connect(this.masterGain);

      if (this.schedulerTimer === null) {
        this.schedulerTimer = window.setInterval(() => this.tickAmbienceAndDucking(), 200);
      }
      if (this.musicTimer === null) {
        this.musicTimer = window.setInterval(() => this.musicVoice?.tick(), 100);
      }
    }

    if (this.ctx.state === 'suspended') {
      await this.ctx.resume();
    }
    this.youtube.enable();

    if (this.lastState) {
      await this.applyState(this.lastState);
    }
  }

  /** Diagnostics (window.citeraDebug() on the speaker page). */
  public debugInfo(): Record<string, unknown> {
    return {
      ctxState: this.ctx?.state ?? 'none',
      music: this.musicVoice?.debugInfo() ?? null,
      youtube: this.youtube.debugInfo(),
      duck: { music: +(this.musicDuckGain?.gain.value ?? 1).toFixed(3), ambience: +(this.ambienceDuckGain?.gain.value ?? 1).toFixed(3) },
      cachedBuffers: this.bufferCache.size,
    };
  }

  public isUnlocked(): boolean {
    return Boolean(this.ctx && this.ctx.state === 'running');
  }

  public supportsSinkId(): boolean {
    if (!this.ctx) {
      return typeof (AudioContext.prototype as unknown as { setSinkId?: unknown }).setSinkId === 'function';
    }
    return typeof (this.ctx as unknown as { setSinkId?: unknown }).setSinkId === 'function';
  }

  public async setSinkId(sinkId: string): Promise<boolean> {
    this.currentSinkId = sinkId;
    if (!this.ctx) return false;
    const fn = (this.ctx as unknown as { setSinkId?: (id: string) => Promise<void> }).setSinkId;
    if (typeof fn !== 'function') return false;
    try {
      await fn.call(this.ctx, sinkId === 'default' ? '' : sinkId);
      return true;
    } catch {
      return false;
    }
  }

  public getSinkId(): string {
    return this.currentSinkId;
  }

  public setLocalSettings(opts: { volume?: number; muted?: boolean; latencyMs?: number }): void {
    if (opts.volume !== undefined) {
      this.speakerVolume = Math.max(0, Math.min(1, opts.volume));
    }
    if (opts.muted !== undefined) {
      this.speakerMuted = opts.muted;
    }
    if (opts.latencyMs !== undefined) {
      this.speakerLatencyMs = opts.latencyMs;
    }
    if (this.ctx && this.masterGain) {
      const target = this.speakerMuted ? 0 : this.speakerVolume;
      this.masterGain.gain.setTargetAtTime(target, this.ctx.currentTime, 0.03);
    }
  }

  public async playTestTone(): Promise<void> {
    await this.unlock();
    if (!this.ctx || !this.masterGain) return;
    const now = this.ctx.currentTime;
    const freqs = [440, 659.25];
    freqs.forEach((freq, idx) => {
      if (!this.ctx || !this.masterGain) return;
      const osc = this.ctx.createOscillator();
      const gain = this.ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = freq;
      const t0 = now + idx * 0.16;
      gain.gain.setValueAtTime(0.0001, t0);
      gain.gain.linearRampToValueAtTime(0.22, t0 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.35);
      osc.connect(gain);
      gain.connect(this.masterGain);
      osc.start(t0);
      osc.stop(t0 + 0.38);
    });
  }

  public destroy(): void {
    if (this.schedulerTimer !== null) {
      window.clearInterval(this.schedulerTimer);
      this.schedulerTimer = null;
    }
    if (this.musicTimer !== null) {
      window.clearInterval(this.musicTimer);
      this.musicTimer = null;
    }
    this.stopAllAudio(50);
    this.youtube.destroy();
    if (this.ctx) {
      this.ctx.close().catch(() => undefined);
      this.ctx = null;
    }
  }

  private stopAllAudio(fadeMs = 150): void {
    if (this.musicVoice) {
      this.musicVoice.dispose(fadeMs);
      this.musicVoice = null;
    }
    for (const amb of this.ambienceVoices.values()) {
      this.fadeOutAmbience(amb, fadeMs);
    }
    this.ambienceVoices.clear();
    for (const fx of this.loopFxVoices.values()) {
      this.fadeOutAndStopSource(fx.source, fx.gain, fadeMs);
    }
    this.loopFxVoices.clear();
    for (const sfx of this.sfxVoices.values()) {
      this.fadeOutAndStopSource(sfx.source, sfx.gain, fadeMs);
    }
    this.sfxVoices.clear();
  }

  private async fetchBuffer(url: string): Promise<AudioBuffer | null> {
    if (!url || !this.ctx) return null;
    const cached = this.bufferCache.get(url);
    if (cached) return cached;

    const existingPromise = this.loadingBuffers.get(url);
    if (existingPromise) return existingPromise;

    const promise = (async () => {
      try {
        const res = await fetch(url);
        if (!res.ok) return null;
        const arr = await res.arrayBuffer();
        if (!this.ctx) return null;
        const decoded = await this.ctx.decodeAudioData(arr);
        this.bufferCache.set(url, decoded);
        return decoded;
      } catch {
        return null;
      } finally {
        this.loadingBuffers.delete(url);
      }
    })();

    this.loadingBuffers.set(url, promise);
    return promise;
  }

  private prefetchDeck(state: LiveState): void {
    const urls: string[] = [];
    const nextMusic = state.next_deck.music;
    if (nextMusic) {
      const stems = Object.values(nextMusic.adaptive?.stems ?? {});
      if (stems.length > 0) urls.push(...stems);
      else if (nextMusic.audio_url) urls.push(nextMusic.audio_url);
    }
    for (const amb of state.next_deck.ambience) {
      if (amb.audio_url) urls.push(amb.audio_url);
    }
    for (const fx of state.next_deck.loop_effects) {
      if (fx.audio_url) urls.push(fx.audio_url);
    }
    for (const u of urls) {
      void this.fetchBuffer(u);
    }
  }

  /** Drop decoded song buffers (stems are big) that no deck references any more. */
  private pruneCache(state: LiveState): void {
    const keep = new Set<string>();
    for (const deck of [state.now_deck, state.next_deck]) {
      if (deck.music) {
        for (const u of MusicVoice.urlsFor(deck.music)) {
          keep.add(u);
          this.songUrls.add(u);
        }
      }
    }
    for (const url of this.songUrls) {
      if (!keep.has(url)) {
        this.bufferCache.delete(url);
        this.songUrls.delete(url);
      }
    }
  }

  private songUrls = new Set<string>();

  private serverMsToAudioTime(serverMs: number): number {
    if (!this.ctx) return 0;
    const serverNow = this.getServerTimeMs();
    const deltaMs = serverMs - serverNow - this.speakerLatencyMs;
    return this.ctx.currentTime + deltaMs / 1000;
  }

  private fadeOutAndStopSource(source: AudioBufferSourceNode, gain: GainNode, fadeMs: number): void {
    if (!this.ctx) return;
    const now = this.ctx.currentTime;
    const dur = Math.max(0.03, fadeMs / 1000);
    gain.gain.cancelScheduledValues(now);
    gain.gain.setValueAtTime(gain.gain.value, now);
    gain.gain.linearRampToValueAtTime(0.0001, now + dur);
    try {
      source.stop(now + dur + 0.05);
    } catch {
      // already stopped
    }
  }

  private fadeOutAmbience(voice: ActiveAmbienceVoice, fadeMs: number): void {
    if (!this.ctx) return;
    const now = this.ctx.currentTime;
    const dur = Math.max(0.04, fadeMs / 1000);
    voice.busGain.gain.cancelScheduledValues(now);
    voice.busGain.gain.setValueAtTime(voice.busGain.gain.value, now);
    voice.busGain.gain.linearRampToValueAtTime(0.0001, now + dur);
    window.setTimeout(() => {
      for (const s of voice.sources) {
        try {
          s.stop();
        } catch {
          // ignore
        }
      }
      voice.sources = [];
    }, fadeMs + 80);
  }

  public async applyState(state: LiveState): Promise<void> {
    this.lastState = state;
    if (!this.ctx || this.ctx.state !== 'running') {
      return;
    }

    this.prefetchDeck(state);
    this.pruneCache(state);

    this.youtube.sync(state);
    const fileMusic = state.now_deck.music && state.now_deck.music.source !== 'youtube' ? state.now_deck.music : null;
    const fileAmbience = state.now_deck.ambience.filter((a) => a.source !== 'youtube');
    await Promise.all([
      this.syncMusic(fileMusic, state.presets),
      this.syncAmbience(fileAmbience, state.presets),
      this.syncLoopEffects(state.now_deck.loop_effects),
      this.syncSfx(state.active_sfx),
    ]);

    this.updateDucking(state);
  }

  private async syncMusic(item: DeckTrackItem | null, presets: PresetsConfig): Promise<void> {
    if (!this.ctx || !this.musicBus) return;
    const existing = this.musicVoice;
    if (!item) {
      if (existing) {
        existing.dispose(350);
        this.musicVoice = null;
      }
      return;
    }
    if (existing && existing.trackId === item.track_id) {
      existing.update(item, presets);
      return;
    }
    if (existing) {
      existing.dispose(item.fade_ms || 1500);
      this.musicVoice = null;
    }
    if (item.fading_out) return;

    const voice = new MusicVoice(
      {
        ctx: this.ctx,
        output: this.musicBus,
        getServerTimeMs: this.getServerTimeMs,
        getSpeakerLatencyMs: () => this.speakerLatencyMs,
        fetchBuffer: (url) => this.fetchBuffer(url),
      },
      item,
      presets,
    );
    this.musicVoice = voice;
    const ok = await voice.init();
    if (!ok || this.musicVoice !== voice) {
      voice.dispose(50);
      if (this.musicVoice === voice) this.musicVoice = null;
      return;
    }
    // State may have moved on while buffers were decoding
    const latest = this.lastState?.now_deck.music;
    if (latest && latest.track_id === item.track_id && latest.source !== 'youtube') voice.update(latest, this.lastState!.presets);
  }

  private async syncAmbience(items: DeckTrackItem[], presets: PresetsConfig): Promise<void> {
    if (!this.ctx || !this.ambienceBus) return;
    const desiredIds = new Set(items.map((i) => i.track_id));

    for (const [tid, voice] of this.ambienceVoices.entries()) {
      if (!desiredIds.has(tid)) {
        this.fadeOutAmbience(voice, 600);
        this.ambienceVoices.delete(tid);
      }
    }

    for (const item of items) {
      const existing = this.ambienceVoices.get(item.track_id);
      if (existing) {
        const targetVol = item.fading_out || item.muted ? 0 : item.volume;
        const rampSec = Math.max(0.04, (item.fade_ms || 300) / 1000);
        const now = this.ctx.currentTime;
        existing.busGain.gain.cancelScheduledValues(now);
        existing.busGain.gain.setValueAtTime(existing.busGain.gain.value, now);
        existing.busGain.gain.linearRampToValueAtTime(targetVol, now + rampSec);
        existing.volume = item.volume;
        existing.muted = item.muted;
        existing.fadingOut = item.fading_out;
        continue;
      }

      if (item.fading_out) continue;

      const buffer = await this.fetchBuffer(item.audio_url);
      if (!buffer || !this.ctx || !this.ambienceBus) continue;
      if (!this.lastState?.now_deck.ambience.some((a) => a.track_id === item.track_id && a.source !== 'youtube')) continue;

      const busGain = this.ctx.createGain();
      const organicGain = this.ctx.createGain();
      const crossfadeSec = Math.min(
        (presets.fade.ambience_loop_crossfade_ms || 1500) / 1000,
        Math.max(0.1, buffer.duration * 0.25),
      );

      const startAt = Math.max(this.ctx.currentTime, this.serverMsToAudioTime(item.started_server_ms));
      const targetVol = item.muted ? 0 : item.volume;
      const fadeSec = Math.max(0.04, (item.fade_ms || 600) / 1000);

      busGain.gain.setValueAtTime(0.0001, startAt);
      busGain.gain.linearRampToValueAtTime(targetVol, startAt + fadeSec);
      organicGain.gain.value = 1.0;

      organicGain.connect(busGain);
      busGain.connect(this.ambienceBus);

      const voice: ActiveAmbienceVoice = {
        trackId: item.track_id,
        busGain,
        organicGain,
        buffer,
        volume: item.volume,
        muted: item.muted,
        fadingOut: false,
        organicSeed: item.organic_seed || 1,
        nextCycleLocalSec: startAt,
        crossfadeSec,
        sources: [],
      };
      this.ambienceVoices.set(item.track_id, voice);
      this.scheduleAmbienceCycle(voice);
    }
  }

  private scheduleAmbienceCycle(voice: ActiveAmbienceVoice): void {
    if (!this.ctx || voice.fadingOut) return;
    const dur = voice.buffer.duration;
    if (dur <= 0.15) return;

    const now = this.ctx.currentTime;
    // Schedule up to 1.5s ahead so crossfade seams never miss
    while (voice.nextCycleLocalSec < now + 1.5) {
      const startSec = Math.max(now, voice.nextCycleLocalSec);
      const xf = voice.crossfadeSec;
      const src = this.ctx.createBufferSource();
      const chunkGain = this.ctx.createGain();
      src.buffer = voice.buffer;

      if (voice.sources.length === 0) {
        chunkGain.gain.setValueAtTime(1.0, startSec);
      } else {
        chunkGain.gain.setValueAtTime(0.0001, startSec);
        chunkGain.gain.linearRampToValueAtTime(1.0, startSec + xf);
      }

      const fadeOutStart = startSec + dur - xf;
      if (fadeOutStart > startSec + xf) {
        chunkGain.gain.setValueAtTime(1.0, fadeOutStart);
        chunkGain.gain.linearRampToValueAtTime(0.0001, startSec + dur);
      }

      src.connect(chunkGain);
      chunkGain.connect(voice.organicGain);
      src.start(startSec);
      src.stop(startSec + dur + 0.05);

      voice.sources.push(src);
      src.onended = () => {
        voice.sources = voice.sources.filter((s) => s !== src);
      };

      voice.nextCycleLocalSec = startSec + Math.max(0.2, dur - xf);
    }
  }

  private async syncLoopEffects(items: DeckLoopEffectItem[]): Promise<void> {
    if (!this.ctx || !this.sfxBus) return;
    const desiredIds = new Set(items.map((i) => i.group_id));

    for (const [gid, voice] of this.loopFxVoices.entries()) {
      if (!desiredIds.has(gid)) {
        this.fadeOutAndStopSource(voice.source, voice.gain, 400);
        this.loopFxVoices.delete(gid);
      }
    }

    for (const item of items) {
      const existing = this.loopFxVoices.get(item.group_id);
      if (existing && existing.trackId === item.track_id) {
        const targetVol = item.fading_out || item.muted ? 0 : item.volume;
        const rampSec = Math.max(0.04, (item.fade_ms || 300) / 1000);
        const now = this.ctx.currentTime;
        existing.gain.gain.cancelScheduledValues(now);
        existing.gain.gain.setValueAtTime(existing.gain.gain.value, now);
        existing.gain.gain.linearRampToValueAtTime(targetVol, now + rampSec);
        existing.volume = item.volume;
        existing.muted = item.muted;
        existing.fadingOut = item.fading_out;
        continue;
      }

      if (existing) {
        this.fadeOutAndStopSource(existing.source, existing.gain, 250);
        this.loopFxVoices.delete(item.group_id);
      }
      if (item.fading_out) continue;

      const buffer = await this.fetchBuffer(item.audio_url);
      if (!buffer || !this.ctx || !this.sfxBus) continue;
      if (!this.lastState?.now_deck.loop_effects.some((e) => e.group_id === item.group_id)) continue;

      const source = this.ctx.createBufferSource();
      source.buffer = buffer;
      source.loop = true;

      const gain = this.ctx.createGain();
      const startAt = Math.max(this.ctx.currentTime, this.serverMsToAudioTime(item.started_server_ms));
      const targetVol = item.muted ? 0 : item.volume;
      const fadeSec = Math.max(0.03, (item.fade_ms || 400) / 1000);

      gain.gain.setValueAtTime(0.0001, startAt);
      gain.gain.linearRampToValueAtTime(targetVol, startAt + fadeSec);
      source.connect(gain);
      gain.connect(this.sfxBus);
      source.start(startAt);

      this.loopFxVoices.set(item.group_id, {
        groupId: item.group_id,
        trackId: item.track_id,
        source,
        gain,
        volume: item.volume,
        muted: item.muted,
        fadingOut: false,
      });
    }
  }

  private async syncSfx(items: ActiveSfxItem[]): Promise<void> {
    if (!this.ctx || !this.sfxBus) return;
    const desiredIds = new Set(items.map((i) => i.instance_id));

    for (const [iid, voice] of this.sfxVoices.entries()) {
      if (!desiredIds.has(iid)) {
        this.fadeOutAndStopSource(voice.source, voice.gain, 120);
        this.sfxVoices.delete(iid);
      }
    }

    for (const item of items) {
      if (this.sfxVoices.has(item.instance_id)) continue;
      const buffer = await this.fetchBuffer(item.audio_url);
      if (!buffer || !this.ctx || !this.sfxBus) continue;
      if (!this.lastState?.active_sfx.some((s) => s.instance_id === item.instance_id)) continue;

      const source = this.ctx.createBufferSource();
      source.buffer = buffer;
      source.loop = item.loop;

      const gain = this.ctx.createGain();
      const startAt = this.serverMsToAudioTime(item.started_server_ms);
      const now = this.ctx.currentTime;
      const actualStart = Math.max(now, startAt);

      let offsetSec = 0;
      if (startAt < now) {
        const elapsedSec = now - startAt;
        if (item.loop && buffer.duration > 0.05) {
          offsetSec = elapsedSec % buffer.duration;
        } else if (!item.loop && elapsedSec >= buffer.duration) {
          continue;
        } else {
          offsetSec = elapsedSec;
        }
      }

      gain.gain.setValueAtTime(0.0001, actualStart);
      gain.gain.linearRampToValueAtTime(item.volume, actualStart + 0.02);

      source.connect(gain);
      gain.connect(this.sfxBus);
      source.start(actualStart, offsetSec);
      source.onended = () => {
        this.sfxVoices.delete(item.instance_id);
      };

      this.sfxVoices.set(item.instance_id, {
        instanceId: item.instance_id,
        source,
        gain,
        loop: item.loop,
      });
    }
  }

  private tickAmbienceAndDucking(): void {
    if (!this.ctx || this.ctx.state !== 'running') return;
    const serverSec = this.getServerTimeMs() / 1000;

    for (const voice of this.ambienceVoices.values()) {
      this.scheduleAmbienceCycle(voice);
      // Deterministic organic gain drift from server time + seed
      const s = voice.organicSeed * 0.017;
      const wave =
        0.5 * Math.sin(serverSec * 0.37 + s) +
        0.3 * Math.sin(serverSec * 0.19 + s * 2.1) +
        0.2 * Math.cos(serverSec * 0.11 + s * 0.7);
      const mod = 0.86 + 0.14 * wave; // oscillates smoothly between 0.72 and 1.00
      voice.organicGain.gain.setTargetAtTime(mod, this.ctx.currentTime, 0.25);
    }

    if (this.lastState) {
      this.updateDucking(this.lastState);
    }
  }

  private updateDucking(state: LiveState): void {
    if (!this.ctx || !this.musicDuckGain || !this.ambienceDuckGain) return;
    const cfg = state.presets.ducking;
    const duckCfg = state.ducking;
    const serverNow = this.getServerTimeMs();

    const sfxDuckingActive =
      duckCfg.sfx_auto_duck &&
      state.active_sfx.some(
        (s) => s.duck_enabled && (s.loop || s.ends_server_ms === null || s.ends_server_ms > serverNow),
      );

    let musicTarget = 1.0;
    let ambTarget = 1.0;

    if (duckCfg.narration_active) {
      if (duckCfg.music_enabled) musicTarget = cfg.narration_music_gain ?? 0.2;
      if (duckCfg.ambience_enabled) ambTarget = cfg.narration_ambience_gain ?? 0.3;
    } else if (sfxDuckingActive) {
      if (duckCfg.music_enabled) musicTarget = cfg.music_duck_gain ?? 0.28;
      if (duckCfg.ambience_enabled) ambTarget = cfg.ambience_duck_gain ?? 0.42;
    }

    const attackSec = Math.max(0.03, (cfg.attack_ms || 180) / 1000);
    const releaseSec = Math.max(0.1, (cfg.release_ms || 650) / 1000);
    // narration on/off: slow eased S-curve (default 3 s); effect ducking stays snappy
    const narrationChanged = duckCfg.narration_active !== this.lastNarrationActive;
    const eased = duckCfg.narration_active || narrationChanged || this.duckEasingUntil > this.ctx.currentTime;
    this.lastNarrationActive = duckCfg.narration_active;
    const easeSec = Math.max(0.2, (cfg.narration_fade_ms ?? 3000) / 1000);

    this.duckTo('music', this.musicDuckGain.gain, musicTarget, eased, easeSec, attackSec, releaseSec);
    this.duckTo('ambience', this.ambienceDuckGain.gain, ambTarget, eased, easeSec, attackSec, releaseSec);
  }

  private lastNarrationActive = false;
  private duckEasingUntil = 0;
  private duckTargets: Record<'music' | 'ambience', number> = { music: 1, ambience: 1 };

  private duckTo(
    bus: 'music' | 'ambience',
    param: AudioParam,
    target: number,
    eased: boolean,
    easeSec: number,
    attackSec: number,
    releaseSec: number,
  ): void {
    if (!this.ctx || Math.abs(this.duckTargets[bus] - target) < 1e-4) return; // already heading there
    this.duckTargets[bus] = target;
    const now = this.ctx.currentTime;
    const from = param.value;
    // hold the current value even mid-curve (a running curve cannot be overlapped by new events)
    const holder = param as AudioParam & { cancelAndHoldAtTime?: (t: number) => AudioParam };
    if (holder.cancelAndHoldAtTime) holder.cancelAndHoldAtTime(now);
    else param.cancelScheduledValues(0);
    if (eased) {
      // cosine ease-in-out from the current value; equal-loudness-ish because the curve is in gain
      const n = 96;
      const curve = new Float32Array(n);
      for (let i = 0; i < n; i++) curve[i] = from + (target - from) * (0.5 - 0.5 * Math.cos((Math.PI * i) / (n - 1)));
      try {
        param.setValueCurveAtTime(curve, now, easeSec);
      } catch {
        param.setTargetAtTime(target, now, easeSec / 4);
      }
      this.duckEasingUntil = Math.max(this.duckEasingUntil, now + easeSec);
    } else {
      param.setValueAtTime(from, now);
      param.setTargetAtTime(target, now, (target < from ? attackSec : releaseSec) / 2);
    }
  }
}
