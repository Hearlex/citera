import React, { useEffect, useState } from 'react';
import { Bell, Minus, Plus, Settings, Volume2, VolumeX, X } from 'lucide-react';
import type { LiveState } from '../types';
import type { YouTubeIssue } from '../audio/YouTubeLayer';
import type { CiteraAudioEngine } from '../audio/Engine';
import type { ConnectionStatus } from '../sync/ClientSync';

interface SpeakerViewProps {
  sessionCode: string;
  state: LiveState | null;
  status: ConnectionStatus;
  syncMetrics: { offsetMs: number; rttMs: number };
  engine: CiteraAudioEngine;
  speakerName: string;
  onChangeSpeakerName: (name: string) => void;
  sendCommand: (payload: Record<string, unknown>) => void;
}

export const SpeakerView: React.FC<SpeakerViewProps> = ({
  sessionCode,
  state,
  status,
  syncMetrics,
  engine,
  speakerName,
  onChangeSpeakerName,
  sendCommand,
}) => {
  const [unlocked, setUnlocked] = useState(false);
  const [nameInput, setNameInput] = useState(speakerName || 'Living room speaker');
  const [volume, setVolume] = useState<number>(() => {
    const saved = localStorage.getItem('citera_speaker_vol');
    return saved ? Number(saved) : 0.8;
  });
  const [muted, setMuted] = useState(false);
  const [latencyMs, setLatencyMs] = useState<number>(() => {
    const saved = localStorage.getItem('citera_speaker_latency');
    return saved ? Number(saved) : 0;
  });
  const [showNowPlaying, setShowNowPlaying] = useState(true);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [selectedSinkId, setSelectedSinkId] = useState('default');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [isWide, setIsWide] = useState(() => window.innerWidth >= 900);
  const [ytIssue, setYtIssue] = useState<YouTubeIssue>(null);

  // Phase 4: YouTube autoplay blocked / player error -> banner here + report to the controller
  useEffect(
    () =>
      engine.onYouTubeIssue((issue) => {
        setYtIssue(issue);
        sendCommand({ type: 'speaker_update', youtube_issue: issue ? issue.message : null });
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [engine],
  );

  useEffect(() => {
    const onResize = () => setIsWide(window.innerWidth >= 900);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isWide || !unlocked) return;
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === 'INPUT' || tag === 'SELECT') return;
      if (e.key.toLowerCase() === 's') {
        setSettingsOpen((o) => !o);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isWide, unlocked]);

  useEffect(() => {
    engine.setLocalSettings({ volume, muted, latencyMs });
    localStorage.setItem('citera_speaker_vol', String(volume));
    localStorage.setItem('citera_speaker_latency', String(latencyMs));
  }, [engine, volume, muted, latencyMs]);

  const refreshDevices = async () => {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    try {
      const list = await navigator.mediaDevices.enumerateDevices();
      const outputs = list.filter((d) => d.kind === 'audiooutput');
      setDevices(outputs);
    } catch {
      setDevices([]);
    }
  };

  const handleUnlock = async () => {
    await engine.unlock();
    onChangeSpeakerName(nameInput.trim() || 'Speaker');
    setUnlocked(true);
    await refreshDevices();
    sendCommand({
      type: 'speaker_update',
      name: nameInput.trim() || 'Speaker',
      volume,
      muted,
      latency_ms: latencyMs,
      show_now_playing: showNowPlaying,
      audio_ready: true,
    });
  };

  const handleSelectSink = async (sinkId: string) => {
    setSelectedSinkId(sinkId);
    await engine.setSinkId(sinkId);
    const label = devices.find((d) => d.deviceId === sinkId)?.label || 'Default output';
    sendCommand({ type: 'speaker_update', output_label: label });
  };

  const currentOutputLabel =
    devices.find((d) => d.deviceId === selectedSinkId)?.label ||
    (window.isSecureContext && engine.supportsSinkId()
      ? 'Default speaker'
      : 'System default output');

  const nowDeck = state?.now_deck;
  const nowTitle = nowDeck?.scene_name || nowDeck?.music?.title || 'Silence';
  const nowLayers = [
    nowDeck?.music?.title,
    ...(nowDeck?.ambience.map((a) => a.title) || []),
    ...(nowDeck?.loop_effects.map((e) => e.title) || []),
  ].filter(Boolean);

  if (!unlocked) {
    return (
      <div className="speaker-shell" style={{ alignItems: 'center', justifyContent: 'center', padding: 20 }}>
        <div className="modal-card" style={{ maxWidth: 400 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span className="brand">CITERA</span>
            <span className="sync-badge">● {status === 'connected' ? 'szinkronban' : status}</span>
          </div>
          <h2 style={{ margin: '6px 0 0', fontFamily: 'var(--font-serif)' }}>Connect a speaker</h2>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--text-secondary)' }}>
            The browser only allows audio after a button press. Give this device a name:
          </p>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span>Speaker name</span>
            <input
              className="input-control"
              value={nameInput}
              onChange={(e) => setNameInput(e.target.value)}
            />
          </label>
          <button type="button" className="btn btn-next" style={{ padding: '12px 16px' }} onClick={handleUnlock}>
            <Volume2 size={16} /> Enable sound and connect
          </button>
        </div>
      </div>
    );
  }

  const controlsBlock = (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div className="panel-card" style={{ gap: 12 }}>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span style={{ color: 'var(--text-secondary)' }}>Speaker neve</span>
          <input
            className="input-control"
            value={nameInput}
            onChange={(e) => {
              setNameInput(e.target.value);
              onChangeSpeakerName(e.target.value);
              sendCommand({ type: 'speaker_update', name: e.target.value });
            }}
          />
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span style={{ color: 'var(--text-secondary)' }}>Output (speaker)</span>
          {window.isSecureContext && engine.supportsSinkId() && devices.length > 0 ? (
            <select
              className="select-control"
              value={selectedSinkId}
              onChange={(e) => handleSelectSink(e.target.value)}
            >
              <option value="default">Default output</option>
              {devices
                .filter((d) => d.deviceId !== 'default')
                .map((d) => (
                  <option key={d.deviceId} value={d.deviceId}>
                    {d.label || `Kimenet (${d.deviceId.slice(0, 6)})`}
                  </option>
                ))}
            </select>
          ) : (
            <div className="input-control" style={{ color: 'var(--text-secondary)' }}>
              {currentOutputLabel}
              <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 2 }}>
                On this device the browser uses the system default output (it can be chosen directly in Chrome/Edge over HTTPS).
              </div>
            </div>
          )}
          {(nowDeck?.music?.source === 'youtube' || nowDeck?.ambience.some((a) => a.source === 'youtube')) && (
            <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              ▶ A YouTube source is playing: the embedded player uses the browser's default output (the output picker
              does not apply to it), but volume, fades and ducking do.
            </div>
          )}
        </label>

        <div>
          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 13, marginBottom: 6 }}>
            <span style={{ color: 'var(--text-secondary)' }}>Volume</span>
            <strong>{Math.round(volume * 100)}%</strong>
          </div>
          <input
            type="range"
            min={0}
            max={100}
            value={Math.round(volume * 100)}
            onChange={(e) => {
              const v = Number(e.target.value) / 100;
              setVolume(v);
              sendCommand({ type: 'speaker_update', volume: v });
            }}
            style={{ width: '100%', accentColor: 'var(--accent-now)' }}
          />
        </div>

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span style={{ fontSize: 13, color: 'var(--text-secondary)' }}>Latency correction</span>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <button
              type="button"
              className="btn"
              style={{ padding: '4px 10px' }}
              onClick={() => {
                const next = Math.max(-1000, latencyMs - 10);
                setLatencyMs(next);
                sendCommand({ type: 'speaker_update', latency_ms: next });
              }}
            >
              <Minus size={14} />
            </button>
            <strong style={{ minWidth: 68, textAlign: 'center', fontSize: 13 }}>
              {latencyMs >= 0 ? `+${latencyMs}` : latencyMs} ms
            </strong>
            <button
              type="button"
              className="btn"
              style={{ padding: '4px 10px' }}
              onClick={() => {
                const next = Math.min(1000, latencyMs + 10);
                setLatencyMs(next);
                sendCommand({ type: 'speaker_update', latency_ms: next });
              }}
            >
              <Plus size={14} />
            </button>
          </div>
        </div>

        <label style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 13, cursor: 'pointer' }}>
          <span style={{ color: 'var(--text-secondary)' }}>Show what is playing</span>
          <input
            type="checkbox"
            checked={showNowPlaying}
            onChange={(e) => {
              setShowNowPlaying(e.target.checked);
              sendCommand({ type: 'speaker_update', show_now_playing: e.target.checked });
            }}
          />
        </label>
      </div>

      <button type="button" className="btn" style={{ padding: 11 }} onClick={() => engine.playTestTone()}>
        <Bell size={15} /> Play test tone
      </button>

      <button
        type="button"
        className={`btn ${muted ? 'btn-danger' : 'btn-now'}`}
        style={{ padding: 12 }}
        onClick={() => {
          const nextMuted = !muted;
          setMuted(nextMuted);
          sendCommand({ type: 'speaker_update', muted: nextMuted });
        }}
      >
        {muted ? <VolumeX size={16} /> : <Volume2 size={16} />}
        {muted ? 'Unmute' : 'Mute'}
      </button>
    </div>
  );

  const youtubeBanner = ytIssue && (
    <div className={`yt-banner ${ytIssue.kind}`} onClick={(e) => e.stopPropagation()}>
      <span>▶ {ytIssue.message}</span>
      {ytIssue.kind === 'blocked' && (
        <button type="button" className="btn btn-now" onClick={() => engine.kickYouTube()}>
          Start YouTube
        </button>
      )}
    </div>
  );

  // TV / Monitor Wide View
  if (isWide) {
    return (
      <div className="speaker-shell" onClick={() => setSettingsOpen(true)}>
        {youtubeBanner}
        <div className="speaker-tv">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 14 }}>
              <span className="brand" style={{ fontSize: 22 }}>Citera</span>
              <span style={{ color: 'var(--text-secondary)', fontSize: 14 }}>
                {nameInput} · {sessionCode}
              </span>
            </div>
            <span className="sync-badge">
              ● {status === 'connected' ? `szinkronban (${syncMetrics.rttMs} ms)` : status}
            </span>
          </div>

          <div className="speaker-tv-center">
            {showNowPlaying ? (
              <>
                <div style={{ fontSize: 13, letterSpacing: '0.18em', color: 'var(--accent-now)', fontWeight: 700 }}>
                  PLAYING NOW
                </div>
                <div className="speaker-tv-title">{nowTitle}</div>
                <div style={{ fontSize: 18, color: 'var(--text-secondary)' }}>
                  {nowLayers.length > 0 ? nowLayers.join(' · ') : 'Waiting for the game master’s scene'}
                </div>
              </>
            ) : (
              <div style={{ fontSize: 16, color: 'var(--text-muted)' }}>Display off</div>
            )}
          </div>

          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              borderTop: '1px solid var(--border-subtle)',
              paddingTop: 14,
              fontSize: 13,
              color: 'var(--text-secondary)',
              flexWrap: 'wrap',
              gap: 12,
            }}
          >
            <span>
              Kimenet: <strong style={{ color: 'var(--text-primary)' }}>{currentOutputLabel}</strong>
            </span>
            <span>
              Volume: <strong style={{ color: 'var(--text-primary)' }}>{muted ? 'MUTED' : `${Math.round(volume * 100)}%`}</strong>
            </span>
            <span>
              “Now playing” display: <strong style={{ color: 'var(--text-primary)' }}>{showNowPlaying ? 'on' : 'off'}</strong>
            </span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <Settings size={14} /> Settings: click or press S
            </span>
          </div>
        </div>

        {settingsOpen && (
          <div className="modal-backdrop" onClick={(e) => { e.stopPropagation(); setSettingsOpen(false); }}>
            <div className="modal-card" onClick={(e) => e.stopPropagation()}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <h3 style={{ margin: 0, fontFamily: 'var(--font-serif)' }}>Speaker settings</h3>
                <button type="button" className="icon-mini-btn" onClick={() => setSettingsOpen(false)}>
                  <X size={14} />
                </button>
              </div>
              {controlsBlock}
            </div>
          </div>
        )}
      </div>
    );
  }

  // Mobile Speaker View
  return (
    <div className="speaker-shell">
      {youtubeBanner}
      <div className="speaker-mobile-wrap">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span className="brand">Citera</span>
          <span className="sync-badge">● {status === 'connected' ? 'szinkronban' : status}</span>
        </div>

        <div className="panel-card" style={{ gap: 4 }}>
          <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-muted)', letterSpacing: '0.08em' }}>
            THIS SPEAKER
          </div>
          <div style={{ fontSize: 18, fontWeight: 700, fontFamily: 'var(--font-serif)' }}>{nameInput}</div>
          <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
            {sessionCode} · RTT {syncMetrics.rttMs} ms
          </div>
        </div>

        {showNowPlaying && (
          <div className="panel-card deck-now" style={{ gap: 4 }}>
            <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--accent-now)', letterSpacing: '0.08em' }}>
              PLAYING NOW
            </div>
            <div style={{ fontSize: 18, fontWeight: 700, fontFamily: 'var(--font-serif)' }}>{nowTitle}</div>
            <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
              {nowLayers.length > 0 ? nowLayers.join(' · ') : 'Nothing playing'}
            </div>
          </div>
        )}

        {controlsBlock}
      </div>
    </div>
  );
};
