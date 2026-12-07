import type { LiveState } from '../types';

export type ClientRole = 'controller' | 'speaker';
export type ConnectionStatus = 'connecting' | 'connected' | 'disconnected' | 'unauthorized';

interface ClockSample {
  rtt: number;
  offset: number;
}

export interface AnalysisProgressEvent {
  track_id: string;
  status: 'pending' | 'analyzing' | 'ready' | 'error';
  step: string;
  progress: number;
  error?: string;
}

export class ClientSync {
  private ws: WebSocket | null = null;
  private role: ClientRole;
  private sessionCode: string;
  private speakerName: string;
  private destroyed = false;
  private reconnectAttempt = 0;
  private reconnectTimer: number | null = null;
  private pingTimer: number | null = null;
  private pingSeq = 0;
  private clockSamples: ClockSample[] = [];
  private clockOffsetMs = 0;
  private medianRttMs = 0;
  public clientId: string | null = null;

  private onStateCb: (state: LiveState) => void;
  private onLibraryUpdatedCb: () => void;
  private onAnalysisProgressCb?: (evt: AnalysisProgressEvent) => void;
  private onStatusCb: (status: ConnectionStatus, syncInfo: { offsetMs: number; rttMs: number }) => void;

  constructor(opts: {
    role: ClientRole;
    sessionCode: string;
    speakerName?: string;
    onState: (state: LiveState) => void;
    onLibraryUpdated: () => void;
    onAnalysisProgress?: (evt: AnalysisProgressEvent) => void;
    onStatus: (status: ConnectionStatus, syncInfo: { offsetMs: number; rttMs: number }) => void;
  }) {
    this.role = opts.role;
    this.sessionCode = opts.sessionCode;
    this.speakerName = opts.speakerName || '';
    this.onStateCb = opts.onState;
    this.onLibraryUpdatedCb = opts.onLibraryUpdated;
    this.onAnalysisProgressCb = opts.onAnalysisProgress;
    this.onStatusCb = opts.onStatus;
  }

  public connect(): void {
    this.destroyed = false;
    this.openSocket();
  }

  public destroy(): void {
    this.destroyed = true;
    if (this.reconnectTimer !== null) window.clearTimeout(this.reconnectTimer);
    if (this.pingTimer !== null) window.clearInterval(this.pingTimer);
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
  }

  public getServerTimeMs(): number {
    return Date.now() + this.clockOffsetMs;
  }

  public getSyncMetrics(): { offsetMs: number; rttMs: number } {
    return { offsetMs: Math.round(this.clockOffsetMs), rttMs: Math.round(this.medianRttMs) };
  }

  public send(payload: Record<string, unknown>): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload));
    }
  }

  private openSocket(): void {
    if (this.destroyed) return;
    this.onStatusCb('connecting', this.getSyncMetrics());

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const qs = new URLSearchParams({
      role: this.role,
      code: this.sessionCode,
      name: this.speakerName,
    });
    const url = `${proto}//${window.location.host}/ws?${qs.toString()}`;
    const ws = new WebSocket(url);
    this.ws = ws;

    ws.onopen = () => {
      this.reconnectAttempt = 0;
      this.onStatusCb('connected', this.getSyncMetrics());
      this.runInitialClockBurst();
      if (this.pingTimer !== null) window.clearInterval(this.pingTimer);
      this.pingTimer = window.setInterval(() => this.sendClockPing(), 5000);
    };

    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data as string);
        if (msg.type === 'clock_pong') {
          this.handleClockPong(msg.client_send_ms, msg.server_ms);
          return;
        }
        if (msg.type === 'welcome') {
          this.clientId = msg.client_id;
          if (msg.state) this.onStateCb(msg.state as LiveState);
          return;
        }
        if (msg.type === 'state' && msg.state) {
          this.onStateCb(msg.state as LiveState);
          return;
        }
        if (msg.type === 'library_updated') {
          this.onLibraryUpdatedCb();
          return;
        }
        if (msg.type === 'analysis_progress') {
          this.onAnalysisProgressCb?.(msg as AnalysisProgressEvent);
        }
      } catch {
        // ignore malformed frames
      }
    };

    ws.onclose = (evt) => {
      if (this.pingTimer !== null) {
        window.clearInterval(this.pingTimer);
        this.pingTimer = null;
      }
      if (evt.code === 4401) {
        this.onStatusCb('unauthorized', this.getSyncMetrics());
        return;
      }
      this.onStatusCb('disconnected', this.getSyncMetrics());
      if (!this.destroyed) {
        const delay = Math.min(5000, 400 * Math.pow(1.6, this.reconnectAttempt++));
        this.reconnectTimer = window.setTimeout(() => this.openSocket(), delay);
      }
    };

    ws.onerror = () => {
      ws.close();
    };
  }

  private runInitialClockBurst(): void {
    this.clockSamples = [];
    for (let i = 0; i < 6; i++) {
      window.setTimeout(() => this.sendClockPing(), i * 90);
    }
  }

  private sendClockPing(): void {
    this.pingSeq += 1;
    this.send({
      type: 'clock_ping',
      seq: this.pingSeq,
      client_send_ms: Date.now(),
    });
  }

  private handleClockPong(clientSendMs: number, serverMs: number): void {
    const now = Date.now();
    const rtt = Math.max(0, now - clientSendMs);
    const midpoint = clientSendMs + rtt / 2;
    const offset = serverMs - midpoint;

    this.clockSamples.push({ rtt, offset });
    if (this.clockSamples.length > 16) {
      this.clockSamples.shift();
    }

    // Use the lowest-RTT 50% of samples to reject internet jitter spikes
    const sortedByRtt = [...this.clockSamples].sort((a, b) => a.rtt - b.rtt);
    const best = sortedByRtt.slice(0, Math.max(1, Math.ceil(sortedByRtt.length / 2)));
    const avgOffset = best.reduce((acc, s) => acc + s.offset, 0) / best.length;
    const midRtt = best[Math.floor(best.length / 2)].rtt;

    this.clockOffsetMs = avgOffset;
    this.medianRttMs = midRtt;
    this.onStatusCb('connected', this.getSyncMetrics());

    if (this.role === 'speaker') {
      this.send({
        type: 'speaker_update',
        clock_offset_ms: Math.round(this.clockOffsetMs),
        rtt_ms: Math.round(this.medianRttMs),
      });
    }
  }
}
