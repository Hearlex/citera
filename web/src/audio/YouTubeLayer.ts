// Phase 4 – YouTube stream sources on a speaker.
// Every speaker runs its own embedded IFrame player per source. The audio of a
// cross-origin iframe cannot be routed through Web Audio, so fades, ducking,
// narration and the speaker volume are applied through player.setVolume(), and
// sync is kept by comparing the player position with the server clock.
import type { DeckTrackItem, LiveState } from '../types';

interface YTPlayer {
  playVideo: () => void;
  pauseVideo: () => void;
  seekTo: (sec: number, allowSeekAhead: boolean) => void;
  setVolume: (v: number) => void;
  mute: () => void;
  unMute: () => void;
  isMuted: () => boolean;
  getCurrentTime: () => number;
  getDuration: () => number;
  getPlayerState: () => number;
  destroy: () => void;
}

interface YTNamespace {
  Player: new (el: HTMLElement, opts: Record<string, unknown>) => YTPlayer;
  PlayerState: { PLAYING: number; PAUSED: number; ENDED: number; BUFFERING: number; CUED: number };
}

declare global {
  interface Window {
    YT?: YTNamespace;
    onYouTubeIframeAPIReady?: () => void;
  }
}

let apiPromise: Promise<YTNamespace> | null = null;

function loadYouTubeApi(): Promise<YTNamespace> {
  if (window.YT?.Player) return Promise.resolve(window.YT);
  if (!apiPromise) {
    apiPromise = new Promise((resolve, reject) => {
      const prev = window.onYouTubeIframeAPIReady;
      window.onYouTubeIframeAPIReady = () => {
        prev?.();
        if (window.YT) resolve(window.YT);
      };
      const tag = document.createElement('script');
      tag.src = 'https://www.youtube.com/iframe_api';
      tag.async = true;
      tag.onerror = () => {
        apiPromise = null;
        reject(new Error('The YouTube player could not be loaded (no internet?)'));
      };
      document.head.appendChild(tag);
    });
  }
  return apiPromise;
}

type Channel = 'music' | 'ambience';

interface Voice {
  key: string;
  channel: Channel;
  item: DeckTrackItem;
  host: HTMLDivElement;
  player: YTPlayer | null;
  ready: boolean;
  gain: number; // current applied 0..1 (before speaker volume)
  removing: boolean;
  removeFadeMs: number;
  lastSyncCheck: number;
  reportedDuration: boolean;
  error: string | null;
  createdAt: number;
  playRequestedAt: number; // when we last asked the player to play (0 = never)
  blocked: boolean; // the browser refused autoplay with sound
  mutedFallback: boolean; // playing muted so it stays in sync until the user taps
}

export type YouTubeIssue = { kind: 'blocked' | 'error'; message: string } | null;

export interface YouTubeLayerDeps {
  getServerTimeMs: () => number;
  getSpeakerLatencyMs: () => number;
  getSpeakerGain: () => number; // speaker volume × mute
  getDuckGain: (channel: Channel) => number;
  reportDuration: (trackId: string, durationMs: number) => void;
  onIssueChange?: (issue: YouTubeIssue) => void;
}

const SYNC_TOLERANCE_SEC = 0.8;
const SEEK_COMPENSATION_SEC = 0.25;
const AUTOPLAY_GRACE_MS = 3500; // no PLAYING state this long after playVideo() -> autoplay blocked
const READY_TIMEOUT_MS = 20000;

export class YouTubeLayer {
  private deps: YouTubeLayerDeps;
  private voices = new Map<string, Voice>();
  private dock: HTMLDivElement | null = null;
  private timer: number | null = null;
  private lastTick = performance.now();
  private enabled = false;
  public lastError: string | null = null;
  private lastIssueKey = '';

  constructor(deps: YouTubeLayerDeps) {
    this.deps = deps;
  }

  /** Call after the user unlocked audio (autoplay with sound needs a gesture). */
  enable(): void {
    this.enabled = true;
    if (this.timer === null) this.timer = window.setInterval(() => this.tick(), 100);
  }

  private ensureDock(): HTMLDivElement {
    if (this.dock) return this.dock;
    const dock = document.createElement('div');
    dock.className = 'yt-dock';
    document.body.appendChild(dock);
    this.dock = dock;
    return dock;
  }

  sync(state: LiveState): void {
    if (!this.enabled) return;
    const wanted = new Map<string, { channel: Channel; item: DeckTrackItem }>();
    const music = state.now_deck.music;
    if (music?.source === 'youtube') wanted.set(`music:${music.track_id}`, { channel: 'music', item: music });
    for (const amb of state.now_deck.ambience) {
      if (amb.source === 'youtube') wanted.set(`ambience:${amb.track_id}`, { channel: 'ambience', item: amb });
    }

    for (const [key, v] of this.voices) {
      if (!wanted.has(key) && !v.removing) {
        v.removing = true;
        v.removeFadeMs = Math.max(300, v.item.fade_ms || 1200);
      }
    }
    for (const [key, { channel, item }] of wanted) {
      const existing = this.voices.get(key);
      if (existing) {
        // a restarted item (new start time) re-syncs on the next check
        if (existing.item.started_server_ms !== item.started_server_ms) existing.lastSyncCheck = 0;
        existing.item = item;
        existing.removing = false;
        continue;
      }
      this.createVoice(key, channel, item);
    }
  }

  private createVoice(key: string, channel: Channel, item: DeckTrackItem): void {
    const dock = this.ensureDock();
    const wrap = document.createElement('div');
    wrap.className = 'yt-dock-item';
    const label = document.createElement('div');
    label.className = 'yt-dock-label';
    label.textContent = `${channel === 'music' ? '♫' : '≈'} ${item.title}`;
    const host = document.createElement('div');
    wrap.appendChild(host);
    wrap.appendChild(label);
    dock.appendChild(wrap);

    const voice: Voice = {
      key,
      channel,
      item,
      host: wrap,
      player: null,
      ready: false,
      gain: 0,
      removing: false,
      removeFadeMs: 0,
      lastSyncCheck: 0,
      reportedDuration: false,
      error: null,
      createdAt: performance.now(),
      playRequestedAt: 0,
      blocked: false,
      mutedFallback: false,
    };
    this.voices.set(key, voice);

    loadYouTubeApi()
      .then((YT) => {
        if (!this.voices.has(key)) return;
        const id = item.youtube_id || '';
        voice.player = new YT.Player(host, {
          videoId: id,
          width: 160,
          height: 90,
          host: 'https://www.youtube-nocookie.com',
          playerVars: {
            autoplay: 1,
            controls: 0,
            disablekb: 1,
            playsinline: 1,
            rel: 0,
            iv_load_policy: 3,
            start: Math.floor(this.expectedPosition(voice) ?? item.start_sec ?? 0),
            origin: window.location.origin,
          },
          events: {
            onReady: () => {
              voice.ready = true;
              voice.player?.setVolume(0);
              voice.player?.unMute();
              voice.player?.playVideo();
              voice.playRequestedAt = performance.now();
            },
            onStateChange: (e: { data: number }) => {
              if (e.data === YT.PlayerState.PLAYING && voice.blocked && !voice.mutedFallback) {
                // the user tapped the video itself
                voice.blocked = false;
                this.refreshHostClass(voice);
              }
              if (e.data === YT.PlayerState.PLAYING && voice.mutedFallback && voice.player && !voice.player.isMuted()) {
                voice.blocked = false;
                voice.mutedFallback = false;
                this.refreshHostClass(voice);
              }
              if (e.data === YT.PlayerState.PAUSED && voice.blocked) {
                // a tap on the (muted) video: that tap is a gesture inside the iframe, so sound is allowed now
                voice.player?.unMute();
                voice.player?.playVideo();
              }
              // looping without the playlist trick: restart on end (sync check realigns)
              if (e.data === YT.PlayerState.ENDED && voice.item.loopable !== false) {
                voice.player?.seekTo(voice.item.start_sec || 0, true);
                voice.player?.playVideo();
              }
            },
            onError: (e: { data: number }) => {
              voice.error = e.data === 101 || e.data === 150 ? 'The video cannot be embedded' : `YouTube error (${e.data})`;
              this.lastError = voice.error;
            },
          },
        });
      })
      .catch((err: Error) => {
        voice.error = err.message;
        this.lastError = err.message;
      });
  }

  /** Expected player position (seconds) from the server timeline, or null before the start time. */
  private expectedPosition(v: Voice): number | null {
    const elapsedMs = this.deps.getServerTimeMs() - this.deps.getSpeakerLatencyMs() - v.item.started_server_ms;
    if (elapsedMs < 0) return null;
    const start = v.item.start_sec || 0;
    let pos = start + elapsedMs / 1000;
    const durSec = v.player && v.ready ? v.player.getDuration() : (v.item.duration_ms || 0) / 1000;
    if (durSec > start + 1 && v.item.loopable !== false) {
      const loopLen = durSec - start;
      pos = start + ((pos - start) % loopLen);
    } else if (durSec > 1) {
      pos = Math.min(pos, durSec);
    }
    return pos;
  }

  private tick(): void {
    const now = performance.now();
    const dt = Math.min(0.5, (now - this.lastTick) / 1000);
    this.lastTick = now;
    const speakerGain = this.deps.getSpeakerGain();

    for (const [key, v] of this.voices) {
      const it = v.item;
      const expected = this.expectedPosition(v);
      let target = it.muted || it.fading_out || v.removing || expected === null ? 0 : it.volume;
      const fadeMs = v.removing ? v.removeFadeMs : Math.max(150, it.fade_ms || 400);
      const step = dt / (fadeMs / 1000);
      v.gain = v.gain < target ? Math.min(target, v.gain + step) : Math.max(target, v.gain - step);
      target = v.gain * this.deps.getDuckGain(v.channel) * speakerGain;

      if (v.removing && v.gain <= 0.001) {
        try {
          v.player?.destroy();
        } catch {
          // ignore
        }
        v.host.remove();
        this.voices.delete(key);
        continue;
      }
      if (!v.ready && !v.error && now - v.createdAt > READY_TIMEOUT_MS) {
        v.error = 'The YouTube player did not start (network or a browser blocker?)';
        this.lastError = v.error;
      }
      if (!v.player || !v.ready) continue;

      v.player.setVolume(Math.round(Math.max(0, Math.min(1, target)) * 100));

      if (!v.reportedDuration) {
        const d = v.player.getDuration();
        if (d > 0) {
          v.reportedDuration = true;
          this.deps.reportDuration(it.track_id, Math.round(d * 1000));
        }
      }

      if (expected === null) {
        if (v.player.getPlayerState() === 1) v.player.pauseVideo();
        continue;
      }
      const st = v.player.getPlayerState();
      if (st === 1 && !v.mutedFallback) v.playRequestedAt = 0; // playing: nothing pending
      if (st === 1 && v.mutedFallback && !v.player.isMuted()) {
        v.mutedFallback = false;
        v.blocked = false;
        this.refreshHostClass(v);
      }
      if (!v.blocked && st !== 1 && st !== 3 && v.playRequestedAt > 0 && now - v.playRequestedAt > AUTOPLAY_GRACE_MS) {
        // autoplay with sound refused: play muted (always allowed) to stay in sync, ask for a tap
        v.blocked = true;
        v.mutedFallback = true;
        v.player.mute();
        v.player.playVideo();
        v.playRequestedAt = now;
        this.refreshHostClass(v);
      }
      if (now - v.lastSyncCheck > 2000) {
        v.lastSyncCheck = now;
        if (st !== 1 && st !== 3) {
          v.player.playVideo();
          if (!v.playRequestedAt) v.playRequestedAt = now;
        }
        const cur = v.player.getCurrentTime();
        const dur = v.player.getDuration();
        let diff = Math.abs(cur - expected);
        if (dur > 0) diff = Math.min(diff, Math.abs(diff - (dur - (it.start_sec || 0))));
        if (diff > SYNC_TOLERANCE_SEC && st !== 3) v.player.seekTo(expected + SEEK_COMPENSATION_SEC, true);
      }
    }
    this.emitIssue();
  }

  /** Current problem worth showing to the user (blocked autoplay wins over errors). */
  issue(): YouTubeIssue {
    const vs = [...this.voices.values()].filter((v) => !v.removing);
    if (vs.some((v) => v.blocked)) {
      return { kind: 'blocked', message: 'The browser blocked YouTube from starting with sound – tap “Start YouTube”' };
    }
    const err = vs.find((v) => v.error);
    return err ? { kind: 'error', message: err.error as string } : null;
  }

  private emitIssue(): void {
    const issue = this.issue();
    const key = issue ? `${issue.kind}:${issue.message}` : '';
    if (key === this.lastIssueKey) return;
    this.lastIssueKey = key;
    this.deps.onIssueChange?.(issue);
  }

  /** Call from a user gesture (click): starts / unmutes every blocked player. */
  kick(): void {
    for (const v of this.voices.values()) {
      if (!v.player || !v.ready) continue;
      v.player.unMute();
      v.player.playVideo();
      v.playRequestedAt = performance.now();
      v.lastSyncCheck = 0;
    }
  }

  private refreshHostClass(v: Voice): void {
    v.host.classList.toggle('yt-blocked', v.blocked);
    const label = v.host.querySelector('.yt-dock-label');
    if (label) {
      label.textContent = v.blocked
        ? '▶ Tap here to start'
        : `${v.channel === 'music' ? '♫' : '≈'} ${v.item.title}`;
    }
  }

  hasActive(): boolean {
    return this.voices.size > 0;
  }

  debugInfo(): Record<string, unknown>[] {
    return [...this.voices.values()].map((v) => ({
      key: v.key,
      ready: v.ready,
      gain: +v.gain.toFixed(3),
      state: v.player && v.ready ? v.player.getPlayerState() : null,
      blocked: v.blocked,
      mutedFallback: v.mutedFallback,
      time: v.player && v.ready ? +v.player.getCurrentTime().toFixed(2) : null,
      expected: this.expectedPosition(v),
      error: v.error,
    }));
  }

  destroy(): void {
    if (this.timer !== null) window.clearInterval(this.timer);
    this.timer = null;
    for (const v of this.voices.values()) {
      try {
        v.player?.destroy();
      } catch {
        // ignore
      }
      v.host.remove();
    }
    this.voices.clear();
    this.dock?.remove();
    this.dock = null;
  }
}
