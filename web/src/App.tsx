import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Radio, Sliders } from 'lucide-react';
import type { LibraryData, LiveState, ThemeId } from './types';
import { fetchLibrary, verifySessionCode } from './sync/api';
import { ClientSync, type ClientRole, type ConnectionStatus } from './sync/ClientSync';
import { CiteraAudioEngine } from './audio/Engine';
import { ControllerView } from './components/ControllerView';
import { SpeakerView } from './components/SpeakerView';

function resolveInitialRole(): ClientRole | null {
  const path = window.location.pathname.toLowerCase();
  if (path.startsWith('/controller')) return 'controller';
  if (path.startsWith('/speaker')) return 'speaker';
  return null;
}

export const App: React.FC = () => {
  const [theme, setTheme] = useState<ThemeId>(() => {
    return (localStorage.getItem('citera_theme') as ThemeId) || 'tavern';
  });

  const [role, setRole] = useState<ClientRole | null>(resolveInitialRole);
  const [sessionCode, setSessionCode] = useState<string>(() => {
    const params = new URLSearchParams(window.location.search);
    const urlCode = params.get('code');
    if (urlCode) {
      const clean = urlCode.trim().toUpperCase();
      localStorage.setItem('citera_session_code', clean);
      return clean;
    }
    return localStorage.getItem('citera_session_code') || '';
  });
  const [codeInput, setCodeInput] = useState(sessionCode || 'KOCSMA-42');
  const [verified, setVerified] = useState(false);
  const [authError, setAuthError] = useState('');

  const [liveState, setLiveState] = useState<LiveState | null>(null);
  const [library, setLibrary] = useState<LibraryData>({ tracks: [], effect_groups: [], scenes: [] });
  const [status, setStatus] = useState<ConnectionStatus>('disconnected');
  const [syncMetrics, setSyncMetrics] = useState({ offsetMs: 0, rttMs: 0 });
  const [speakerName, setSpeakerName] = useState(() => localStorage.getItem('citera_speaker_name') || 'Living room speaker');

  const syncRef = useRef<ClientSync | null>(null);
  const engine = useMemo(() => new CiteraAudioEngine(() => syncRef.current?.getServerTimeMs() ?? Date.now()), []);
  useEffect(() => {
    (window as unknown as { citeraDebug: () => unknown }).citeraDebug = () => engine.debugInfo();
    engine.onTrackMeta((trackId, durationMs) => syncRef.current?.send({ type: 'track_meta', track_id: trackId, duration_ms: durationMs }));
  }, [engine]);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('citera_theme', theme);
  }, [theme]);

  // Try auto-verify if session code already present from URL/localStorage
  useEffect(() => {
    if (!sessionCode) return;
    verifySessionCode(sessionCode)
      .then(() => setVerified(true))
      .catch(() => setVerified(false));
  }, [sessionCode]);

  const refreshLibrary = useCallback(() => {
    if (!verified || !sessionCode) return;
    fetchLibrary(sessionCode).then(setLibrary).catch(() => undefined);
  }, [verified, sessionCode]);

  useEffect(() => {
    if (!verified || !sessionCode || !role) return;

    refreshLibrary();

    const sync = new ClientSync({
      role,
      sessionCode,
      speakerName,
      onState: (nextState) => {
        setLiveState(nextState);
        if (role === 'speaker') {
          void engine.applyState(nextState);
        }
      },
      onLibraryUpdated: () => {
        if (role === 'controller') {
          refreshLibrary();
        }
      },
      onAnalysisProgress: (evt) => {
        if (role !== 'controller') return;
        setLibrary((prev) => ({
          ...prev,
          tracks: prev.tracks.map((t) =>
            t.id === evt.track_id
              ? {
                  ...t,
                  analysis_status: evt.status,
                  analysis_step: evt.step,
                  analysis_progress: evt.progress,
                  analysis_error: evt.error || '',
                }
              : t,
          ),
        }));
      },
      onStatus: (nextStatus, metrics) => {
        setStatus(nextStatus);
        setSyncMetrics(metrics);
        if (nextStatus === 'unauthorized') {
          setVerified(false);
          setAuthError('Invalid or changed session code');
        }
      },
    });
    syncRef.current = sync;
    sync.connect();

    return () => {
      sync.destroy();
      syncRef.current = null;
    };
  }, [verified, sessionCode, role, refreshLibrary, engine]);

  useEffect(() => {
    return () => engine.destroy();
  }, [engine]);

  const selectRole = (nextRole: ClientRole) => {
    setRole(nextRole);
    const qs = sessionCode ? `?code=${encodeURIComponent(sessionCode)}` : '';
    window.history.pushState({}, '', `/${nextRole}${qs}`);
  };

  const handleVerify = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError('');
    try {
      const res = await verifySessionCode(codeInput);
      const clean = res.session_code;
      localStorage.setItem('citera_session_code', clean);
      setSessionCode(clean);
      setVerified(true);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : 'Wrong session code');
    }
  };

  if (!verified || !role) {
    return (
      <div className="citera-app" style={{ alignItems: 'center', justifyContent: 'center', padding: 20 }}>
        <div className="modal-card" style={{ maxWidth: 420 }}>
          <div style={{ textAlign: 'center' }}>
            <div className="brand" style={{ fontSize: 28 }}>CITERA</div>
            <div style={{ fontSize: 13, color: 'var(--text-secondary)', marginTop: 4 }}>
              RPG soundscape manager and synchronized player
            </div>
          </div>

          {!verified ? (
            <form onSubmit={handleVerify} style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span>Session code</span>
                <input
                  className="input-control"
                  value={codeInput}
                  onChange={(e) => setCodeInput(e.target.value.toUpperCase())}
                  placeholder="e.g. TAVERN-42"
                />
              </label>
              {authError && <div style={{ fontSize: 12, color: 'var(--danger)' }}>{authError}</div>}
              <button type="submit" className="btn btn-now" style={{ padding: 11 }}>
                Sign in
              </button>
            </form>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <div style={{ fontSize: 13, color: 'var(--text-secondary)', textAlign: 'center' }}>
                Active session: <strong>{sessionCode}</strong> · Choose a role:
              </div>
              <button
                type="button"
                className="btn btn-now"
                style={{ padding: 14, justifyContent: 'flex-start' }}
                onClick={() => selectRole('controller')}
              >
                <Sliders size={18} />
                <div style={{ textAlign: 'left' }}>
                  <div>Game master desk (/controller)</div>
                  <div style={{ fontSize: 11, opacity: 0.85, fontWeight: 400 }}>
                    Controls music, ambience, effects and scenes (plays no sound)
                  </div>
                </div>
              </button>
              <button
                type="button"
                className="btn btn-next"
                style={{ padding: 14, justifyContent: 'flex-start' }}
                onClick={() => selectRole('speaker')}
              >
                <Radio size={18} />
                <div style={{ textAlign: 'left' }}>
                  <div>Speaker (/speaker)</div>
                  <div style={{ fontSize: 11, opacity: 0.85, fontWeight: 400 }}>
                    Synchronized playback on a speaker or TV
                  </div>
                </div>
              </button>
            </div>
          )}
        </div>
      </div>
    );
  }

  if (role === 'speaker') {
    return (
      <SpeakerView
        sessionCode={sessionCode}
        state={liveState}
        status={status}
        syncMetrics={syncMetrics}
        engine={engine}
        speakerName={speakerName}
        onChangeSpeakerName={(n) => {
          setSpeakerName(n);
          localStorage.setItem('citera_speaker_name', n);
        }}
        sendCommand={(payload) => syncRef.current?.send(payload)}
      />
    );
  }

  return (
    <ControllerView
      sessionCode={sessionCode}
      state={liveState}
      library={library}
      status={status}
      theme={theme}
      onChangeTheme={setTheme}
      onChangeSessionCode={(newCode) => {
        localStorage.setItem('citera_session_code', newCode);
        setSessionCode(newCode);
      }}
      sendCommand={(payload) => syncRef.current?.send(payload)}
      onRefreshLibrary={refreshLibrary}
      getServerTimeMs={() => syncRef.current?.getServerTimeMs() ?? Date.now()}
    />
  );
};
