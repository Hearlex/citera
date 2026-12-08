import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  ArrowRight,
  BookmarkPlus,
  Eraser,
  FolderInput,
  ListMusic,
  Lock,
  Pencil,
  Play,
  Plus,
  QrCode,
  RefreshCw,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import type { ChannelKind, DeckState, LibraryData, LiveState, Playlist, ThemeId, Track } from '../types';
import { PlaylistEditorModal, PlaylistStrip } from './Playlists';
import { ChannelFader } from './ChannelFader';
import { EffectsView } from './EffectsView';
import { AnalysisEditorModal } from './AnalysisEditorModal';
import { AdaptivePanel, LoopCurrentButton, MasterColumn, SectionOrderModal } from './AdaptivePanel';
import { YouTubeModal } from './YouTubeModal';
import { SessionModal, TrackEditModal, UploadModal } from './Modals';
import { createScene, deletePlaylist, deleteScene, importLocalFolder, reanalyzeAll, triggerTrackAnalysis } from '../sync/api';
import type { ConnectionStatus } from '../sync/ClientSync';

interface ControllerViewProps {
  sessionCode: string;
  state: LiveState | null;
  library: LibraryData;
  status: ConnectionStatus;
  theme: ThemeId;
  onChangeTheme: (t: ThemeId) => void;
  onChangeSessionCode: (c: string) => void;
  sendCommand: (payload: Record<string, unknown>) => void;
  onRefreshLibrary: () => void;
  getServerTimeMs: () => number;
}

export const ControllerView: React.FC<ControllerViewProps> = ({
  sessionCode,
  state,
  library,
  status,
  theme,
  onChangeTheme,
  onChangeSessionCode,
  sendCommand,
  onRefreshLibrary,
  getServerTimeMs,
}) => {
  const [orderModalTarget, setOrderModalTarget] = useState<'now' | 'next' | null>(null);
  const [activeTab, setActiveTab] = useState<'pult' | 'effektek'>('pult');
  const [mobilePane, setMobilePane] = useState<'library' | 'now' | 'next' | 'master'>('now');
  const [search, setSearch] = useState('');
  const [importing, setImporting] = useState(false);
  const [libKind, setLibKind] = useState<'all' | 'music' | 'ambience' | 'playlists'>('all');
  /** playlist editor: an existing list, 'new', or closed (null) */
  const [editingPlaylist, setEditingPlaylist] = useState<Playlist | 'new' | null>(null);

  const [uploadOpen, setUploadOpen] = useState(false);
  const [youtubeOpen, setYoutubeOpen] = useState(false);
  const [uploadInitialKind, setUploadInitialKind] = useState<ChannelKind>('music');
  const [sessionModalOpen, setSessionModalOpen] = useState(false);
  const [editingTrack, setEditingTrack] = useState<Track | null>(null);
  const [analyzingTrackId, setAnalyzingTrackId] = useState<string | null>(null);
  const [saveSceneOpen, setSaveSceneOpen] = useState(false);

  // Space = Élesbe (two-phase scene change stays: you prepare Következő, Space sends it live)
  const goLiveRef = useRef<() => void>(() => {});
  const modalOpenRef = useRef(false);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.code !== 'Space' || e.repeat || e.metaKey || e.ctrlKey || e.altKey) return;
      const el = e.target as HTMLElement | null;
      const tag = el?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el?.isContentEditable) return;
      if (modalOpenRef.current) return;
      e.preventDefault();
      goLiveRef.current();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const analyzingTrack = useMemo(
    () => library.tracks.find((t) => t.id === analyzingTrackId) || null,
    [library.tracks, analyzingTrackId],
  );

  // Hotkeys 0-9 for effect groups
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (uploadOpen || youtubeOpen || sessionModalOpen || editingTrack || saveSceneOpen || analyzingTrack) return;
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (/^[0-9]$/.test(e.key)) {
        const match = library.effect_groups.find((g) => g.hotkey === e.key);
        if (match) {
          e.preventDefault();
          sendCommand({
            type: 'trigger_sfx',
            group_id: match.id,
            loop: match.loopable,
          });
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [library.effect_groups, sendCommand, uploadOpen, youtubeOpen, sessionModalOpen, editingTrack, saveSceneOpen]);

  const filteredLibrary = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (libKind === 'playlists') return [];
    return library.tracks.filter((tr) => {
      if (tr.kind === 'sfx') return false;
      if (libKind !== 'all' && tr.kind !== libKind) return false;
      if (!q) return true;
      return (
        tr.title.toLowerCase().includes(q) ||
        (tr.artist ?? '').toLowerCase().includes(q) ||
        tr.tags.some((t) => t.toLowerCase().includes(q))
      );
    });
  }, [library.tracks, search, libKind]);

  const playlists = useMemo(() => {
    if (libKind !== 'all' && libKind !== 'playlists') return [];
    const q = search.trim().toLowerCase();
    return (library.playlists || []).filter((pl) => !q || pl.name.toLowerCase().includes(q));
  }, [library.playlists, libKind, search]);

  if (!state) {
    return (
      <div className="citera-app" style={{ alignItems: 'center', justifyContent: 'center' }}>
        <div style={{ color: 'var(--text-secondary)' }}>Connecting to the Citera server... ({status})</div>
      </div>
    );
  }

  const nextHasContent = Boolean(
    state.next_deck.music || state.next_deck.ambience.length > 0 || state.next_deck.loop_effects.length > 0,
  );
  const nowHasContent = Boolean(
    state.now_deck.music || state.now_deck.ambience.length > 0 || state.now_deck.loop_effects.length > 0,
  );
  const nowAdaptive = state.now_deck.music?.adaptive;
  const nowAdaptiveLive = Boolean(nowAdaptive?.enabled && !state.now_deck.music?.fading_out && !nowAdaptive?.end);
  const selectedSection = nowAdaptive?.sections.find((s) => s.id === nowAdaptive.selected_section_id);
  const orderModalAdaptive =
    orderModalTarget === 'now' ? nowAdaptive : orderModalTarget === 'next' ? state.next_deck.music?.adaptive : undefined;

  modalOpenRef.current = Boolean(
    uploadOpen || youtubeOpen || sessionModalOpen || editingTrack || saveSceneOpen || analyzingTrack || orderModalTarget || editingPlaylist || activeTab !== 'pult',
  );
  const goLive = () => {
    if (!nextHasContent) return;
    sendCommand({
      type: 'transition_to_now',
      mode: state.next_deck.transition_fade_ms === 0 ? 'cut' : 'fade',
      fade_ms: state.next_deck.transition_fade_ms,
    });
  };
  goLiveRef.current = goLive;


  return (
    <div className="citera-app">
      {/* Top Bar */}
      <header className="topbar">
        <div className="topbar-left">
          <span className="brand">CITERA</span>
          <button
            type="button"
            className="session-pill"
            onClick={() => setSessionModalOpen(true)}
            title="QR code and connected speakers"
          >
            <QrCode size={13} />
            <span>
              {state.session_code} · {state.speakers.length} {state.speakers.length === 1 ? 'speaker' : 'speakers'}
            </span>
          </button>
          {state.speakers.some((sp) => sp.youtube_issue) && (
            <button
              type="button"
              className="yt-issue-pill"
              onClick={() => setSessionModalOpen(true)}
              title={state.speakers
                .filter((sp) => sp.youtube_issue)
                .map((sp) => `${sp.name}: ${sp.youtube_issue}`)
                .join(' · ')}
            >
              ⚠ YouTube: {state.speakers.filter((sp) => sp.youtube_issue).map((sp) => sp.name).join(', ')}
            </button>
          )}

          <div className="nav-tabs">
            <button
              type="button"
              className={`nav-tab ${activeTab === 'pult' ? 'active' : ''}`}
              onClick={() => setActiveTab('pult')}
            >
              Desk
            </button>
            <button
              type="button"
              className={`nav-tab ${activeTab === 'effektek' ? 'active' : ''}`}
              onClick={() => setActiveTab('effektek')}
            >
              Effects
            </button>
          </div>
        </div>

        <div className="topbar-right">
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--text-secondary)' }}>
            <span>Theme</span>
            <select
              className="select-control"
              value={theme}
              onChange={(e) => onChangeTheme(e.target.value as ThemeId)}
            >
              <option value="tavern">Tavern wood and brass</option>
              <option value="crypt">Dark crypt and silver</option>
              <option value="midnight">Midnight blue and gold</option>
            </select>
          </label>

        </div>
      </header>

      {activeTab === 'pult' ? (
        <>
          {/* Mobile Sub-tabs */}
          <div className="mobile-subtabs">
            <button
              type="button"
              className={`btn ${mobilePane === 'library' ? 'btn-now' : ''}`}
              style={{ flex: 1 }}
              onClick={() => setMobilePane('library')}
            >
              Library
            </button>
            <button
              type="button"
              className={`btn ${mobilePane === 'now' ? 'btn-now' : ''}`}
              style={{ flex: 1 }}
              onClick={() => setMobilePane('now')}
            >
              Now
            </button>
            <button
              type="button"
              className={`btn ${mobilePane === 'next' ? 'btn-next' : ''}`}
              style={{ flex: 1 }}
              onClick={() => setMobilePane('next')}
            >
              Next
            </button>
            <button
              type="button"
              className={`btn ${mobilePane === 'master' ? 'btn-now' : ''}`}
              style={{ flex: 1 }}
              onClick={() => setMobilePane('master')}
            >
              Master
            </button>
          </div>

          <div className="pult-grid">
            {/* Left: Library */}
            <aside className={`panel-card hv ${mobilePane !== 'library' ? 'mobile-hidden' : ''}`}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 6, marginBottom: 8 }}>
                <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-muted)', letterSpacing: '0.06em' }}>
                  LIBRARY
                </span>
                <div className="rv" style={{ display: 'flex', gap: 6, flexWrap: 'wrap', justifyContent: 'flex-end', minWidth: 0 }}>
                  <button
                    type="button"
                    className="btn"
                    style={{ padding: '4px 8px', fontSize: 11 }}
                    disabled={importing}
                    title="Import every new file from the server's soundpacks/ folder, with its citera.json settings"
                    onClick={async () => {
                      setImporting(true);
                      try {
                        const r = await importLocalFolder(sessionCode);
                        const pads = (r.effect_groups_created ?? 0) + (r.effect_groups_updated ?? 0);
                        const errs = r.errors?.length
                          ? `\n\n${r.errors.length} problem(s):\n${r.errors.slice(0, 8).join('\n')}`
                          : '';
                        window.alert(
                          `Imported ${r.imported_count} new file(s), ${pads} effect pad(s) created or extended, ${r.skipped_count} already in the library.${errs}`,
                        );
                      } catch (err) {
                        window.alert(`Import failed: ${err instanceof Error ? err.message : String(err)}`);
                      } finally {
                        setImporting(false);
                        onRefreshLibrary();
                      }
                    }}
                  >
                    <FolderInput size={12} /> {importing ? 'Importing…' : 'Import'}
                  </button>
                  <button
                    type="button"
                    className="btn"
                    style={{ padding: '4px 8px', fontSize: 11 }}
                    title="Re-analyse every song with the latest analyser (can take a long time)"
                    onClick={async () => {
                      if (!window.confirm('Re-analyse every song? This can take a few minutes per song.')) return;
                      await reanalyzeAll(sessionCode);
                      onRefreshLibrary();
                    }}
                  >
                    <RefreshCw size={12} /> Re-analyse all
                  </button>
                  <button
                    type="button"
                    className="btn"
                    style={{ padding: '4px 8px', fontSize: 11 }}
                    onClick={() => setYoutubeOpen(true)}
                    title="Add a YouTube video as a stream source"
                  >
                    <span className="yt-badge">▶</span> YouTube
                  </button>
                  <button
                    type="button"
                    className="btn btn-now"
                    style={{ padding: '4px 8px', fontSize: 11 }}
                    onClick={() => {
                      setUploadInitialKind('music');
                      setUploadOpen(true);
                    }}
                  >
                    <Upload size={12} /> Upload
                  </button>
                </div>
              </div>

              <div className="lib-search-row">
                <input
                  className="input-control"
                  placeholder="tag or name..."
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
                <button type="button" className="btn lib-new-list" onClick={() => setEditingPlaylist('new')} title="New playlist">
                  <ListMusic size={12} /> New playlist
                </button>
              </div>

              <div className="lib-kind-row" role="tablist">
                {(
                  [
                    ['all', 'All'],
                    ['music', 'Music'],
                    ['ambience', 'Ambience'],
                    ['playlists', 'Playlists'],
                  ] as const
                ).map(([k, label]) => (
                  <button key={k} type="button" role="tab" aria-selected={libKind === k} className={`lib-kind ${libKind === k ? 'active' : ''}`} onClick={() => setLibKind(k)}>
                    {label}
                  </button>
                ))}
              </div>

              <div className="library-list">
                {playlists.map((pl) => (
                  <div key={pl.id} className="library-item playlist-item hv">
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 6 }}>
                      <div>
                        <div style={{ fontSize: 13, fontWeight: 600, display: 'flex', alignItems: 'center', gap: 5 }}>
                          <ListMusic size={13} /> {pl.name}
                        </div>
                        <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                          playlist · {pl.track_ids.length} songs
                          {pl.track_ids.length > 0 &&
                            ` · ${pl.track_ids
                              .slice(0, 3)
                              .map((id) => library.tracks.find((t) => t.id === id)?.title ?? '?')
                              .join(', ')}${pl.track_ids.length > 3 ? '…' : ''}`}
                        </div>
                      </div>
                      <div className="rv" style={{ display: 'flex', gap: 4 }}>
                        <button type="button" className="icon-mini-btn" title="Edit playlist" onClick={() => setEditingPlaylist(pl)}>
                          <Pencil size={11} />
                        </button>
                        <button
                          type="button"
                          className="icon-mini-btn"
                          title="Delete playlist (the songs stay)"
                          onClick={async () => {
                            if (!window.confirm(`Delete the playlist “${pl.name}”? The songs stay in the library.`)) return;
                            await deletePlaylist(sessionCode, pl.id);
                            onRefreshLibrary();
                          }}
                        >
                          <Trash2 size={11} />
                        </button>
                      </div>
                    </div>
                    <div className="rv" style={{ display: 'flex', gap: 6 }}>
                      <button
                        type="button"
                        className="btn btn-add-next"
                        style={{ flex: 1, padding: '4px 6px', fontSize: 11 }}
                        disabled={pl.track_ids.length === 0}
                        onClick={() => sendCommand({ type: 'load_playlist', target: 'next', playlist_id: pl.id })}
                      >
                        + Next
                      </button>
                      <button
                        type="button"
                        className="btn"
                        style={{ padding: '4px 8px', fontSize: 11 }}
                        disabled={pl.track_ids.length === 0}
                        onClick={() => sendCommand({ type: 'load_playlist', target: 'now', playlist_id: pl.id })}
                        title="Straight to the Now deck"
                      >
                        <Play size={11} /> Now
                      </button>
                    </div>
                  </div>
                ))}
                {libKind === 'playlists' && playlists.length === 0 && (
                  <div style={{ fontSize: 12, color: 'var(--text-muted)', padding: '14px 4px', textAlign: 'center' }}>
                    No playlists yet. Click <strong>New playlist</strong>!
                  </div>
                )}
                {libKind !== 'playlists' && filteredLibrary.length === 0 && (
                  <div style={{ fontSize: 12, color: 'var(--text-muted)', padding: '14px 4px', textAlign: 'center' }}>
                    The library is empty. Click <strong>Upload</strong> or <strong>YouTube</strong>!
                  </div>
                )}

                {filteredLibrary.map((track) => {
                  const isAnalyzing =
                    track.analysis_status === 'pending' || track.analysis_status === 'analyzing';
                  const isReady = track.analysis_status === 'ready';
                  const isYouTube = track.source === 'youtube';
                  return (
                    <div key={track.id} className="library-item hv">
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 6 }}>
                        <div title={track.credit || undefined}>
                          <div style={{ fontSize: 13, fontWeight: 600, display: 'flex', alignItems: 'center', gap: 5 }}>
                            {isYouTube && <span className="yt-badge" title="YouTube stream source">▶ YT</span>}
                            {track.title}
                          </div>
                          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                            {track.kind === 'music' ? 'music' : 'ambience'}
                            {track.artist ? ` · ${track.artist}` : ''}
                            {track.tags.length > 0 ? ` · ${track.tags.join(', ')}` : ''}
                          </div>
                          {track.kind === 'music' && !isYouTube && (
                            <div style={{ fontSize: 10, marginTop: 2, color: isReady ? 'var(--accent-next)' : track.analysis_status === 'error' ? 'var(--danger)' : 'var(--accent-now)' }}>
                              {isReady
                                ? track.sam_status === 'done'
                                  ? '● Analysed (stems + sections + instruments)'
                                  : track.sam_status === 'running'
                                  ? '● Analysed (stems + sections) · instruments in progress…'
                                  : track.sam_status === 'pending'
                                  ? '● Analysed (stems + sections) · instruments queued'
                                  : '● Analysed (stems + sections)'
                                : isAnalyzing
                                ? `◌ Analysing: ${track.analysis_step || '...'} ${track.analysis_progress || 0}%`
                                : track.analysis_status === 'error'
                                ? '✕ Analysis failed'
                                : '○ Waiting for analysis'}
                            </div>
                          )}
                        </div>
                        <div className="rv" style={{ display: 'flex', gap: 4 }}>
                          {track.kind === 'music' && !isYouTube && (
                            <button
                              type="button"
                              className="icon-mini-btn"
                              disabled={isAnalyzing}
                              onClick={async () => {
                                await triggerTrackAnalysis(sessionCode, track.id);
                                onRefreshLibrary();
                              }}
                              title="Re-analyse"
                            >
                              <RefreshCw size={11} />
                            </button>
                          )}
                          {track.kind === 'music' && !isYouTube && (
                            <button
                              type="button"
                              className="icon-mini-btn"
                              onClick={() => setAnalyzingTrackId(track.id)}
                              title="AI analysis, tag and section editor"
                              style={{
                                borderColor: isReady ? 'var(--accent-next)' : undefined,
                                color: isReady ? 'var(--accent-next)' : undefined,
                              }}
                            >
                              <Activity size={11} />
                            </button>
                          )}
                          <button
                            type="button"
                            className="icon-mini-btn"
                            onClick={() => setEditingTrack(track)}
                            title="Edit details"
                          >
                            <Pencil size={11} />
                          </button>
                        </div>
                      </div>
                      <div className="rv" style={{ display: 'flex', gap: 6 }}>
                        <button
                          type="button"
                          className="btn btn-add-next"
                          style={{ flex: 1, padding: '4px 6px', fontSize: 11 }}
                          onClick={() => sendCommand({ type: 'load_track', target: 'next', track_id: track.id })}
                        >
                          + Next
                        </button>
                        <button
                          type="button"
                          className="btn"
                          style={{ padding: '4px 8px', fontSize: 11 }}
                          onClick={() => sendCommand({ type: 'load_track', target: 'now', track_id: track.id })}
                          title="Straight to the Now deck"
                        >
                          <Play size={11} /> Now
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </aside>

            <main className="deck-pair">
            {/* Center: MOST deck */}
            <DeckPanel
              mode="now"
              deck={state.now_deck}
              visible={mobilePane === 'now'}
              hasContent={nowHasContent}
              onUpdateChannel={(payload) => sendCommand({ type: 'update_channel', target: 'now', ...payload })}
              tracks={library.tracks}
              send={sendCommand}
              getServerTimeMs={getServerTimeMs}
              onOpenOrder={() => setOrderModalTarget('now')}
              footer={
                <div className="deck-footer">
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    <LoopCurrentButton
                      adaptive={nowAdaptive}
                      live={nowAdaptiveLive}
                      send={sendCommand}
                      getServerTimeMs={getServerTimeMs}
                    />
                    <button
                      type="button"
                      className="btn btn-now-outline rv"
                      disabled={!nowAdaptiveLive}
                      title="Jump to the selected section at the next bar line (select: click a section)"
                      onClick={() => sendCommand({ type: 'adaptive_jump' })}
                    >
                      {!nowAdaptiveLive && <Lock size={12} />} Jump ▸{selectedSection ? ` ${selectedSection.label}` : ''}
                    </button>
                  </div>
                </div>
              }
            />

            {/* Right: KÖVETKEZŐ deck */}
            <DeckPanel
              mode="next"
              deck={state.next_deck}
              visible={mobilePane === 'next'}
              hasContent={nextHasContent}
              onUpdateChannel={(payload) => sendCommand({ type: 'update_channel', target: 'next', ...payload })}
              tracks={library.tracks}
              send={sendCommand}
              getServerTimeMs={getServerTimeMs}
              onOpenOrder={() => setOrderModalTarget('next')}
              footer={
                <div className="deck-footer">
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                    <select
                      className="select-control"
                      value={state.next_deck.transition_fade_ms}
                      onChange={(e) =>
                        sendCommand({
                          type: 'set_next_transition',
                          fade_ms: Number(e.target.value),
                        })
                      }
                    >
                      <option value={0}>Cut (0 s)</option>
                      <option value={2000}>Crossfade 2 s</option>
                      <option value={4000}>Crossfade 4 s</option>
                      <option value={6000}>Crossfade 6 s</option>
                      <option value={10000}>Crossfade 10 s</option>
                    </select>
                    <button
                      type="button"
                      className="btn rv"
                      disabled={!nextHasContent}
                      onClick={() => sendCommand({ type: 'clear_next' })}
                      title="Clear the Next deck"
                    >
                      <Eraser size={14} />
                    </button>
                  </div>

                  <button
                    type="button"
                    className="btn btn-next btn-golive"
                    disabled={!nextHasContent}
                    onClick={goLive}
                    title="Go live (Space)"
                  >
                    GO LIVE <ArrowRight size={15} /> <span className="kbd">Space</span>
                  </button>
                </div>
              }
            />
            </main>

            <MasterColumn
              music={state.now_deck.music}
              places={state.presets.places}
              narrationActive={state.ducking.narration_active}
              nowHasContent={nowHasContent}
              className={mobilePane !== 'master' ? 'mobile-hidden' : ''}
              send={sendCommand}
            />
          </div>

          {/* Bottom Scenes Bar */}
          <footer className="scenes-bar">
            <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-muted)', letterSpacing: '0.06em' }}>
              SCENES
            </span>
            {library.scenes.map((scene) => {
              const isNow = state.now_deck.scene_id === scene.id;
              const isNext = state.next_deck.scene_id === scene.id;
              return (
                <div
                  key={scene.id}
                  className={`scene-pill ${isNow ? 'is-now' : ''} ${isNext ? 'is-next' : ''}`}
                >
                  <span
                    onClick={() => sendCommand({ type: 'load_scene', target: 'next', scene_id: scene.id })}
                    style={{ cursor: 'pointer' }}
                    title="Load onto the Next deck"
                  >
                    {scene.name}
                  </span>
                  <button
                    type="button"
                    className="icon-mini-btn"
                    style={{ width: 18, height: 18, border: 'none', background: 'transparent' }}
                    onClick={async () => {
                      await deleteScene(sessionCode, scene.id);
                      onRefreshLibrary();
                    }}
                    title="Delete scene"
                  >
                    <Trash2 size={11} />
                  </button>
                </div>
              );
            })}
            <button
              type="button"
              className="btn"
              style={{ padding: '6px 12px', fontSize: 12 }}
              onClick={() => setSaveSceneOpen(true)}
            >
              <Plus size={13} /> New
            </button>
          </footer>
        </>
      ) : (
        <EffectsView
          sessionCode={sessionCode}
          state={state}
          effectGroups={library.effect_groups}
          sendCommand={sendCommand}
          onOpenUploadSfx={() => {
            setUploadInitialKind('sfx');
            setUploadOpen(true);
          }}
          onRefreshLibrary={onRefreshLibrary}
        />
      )}

      {uploadOpen && (
        <UploadModal
          sessionCode={sessionCode}
          initialKind={uploadInitialKind}
          onClose={() => setUploadOpen(false)}
          onUploaded={onRefreshLibrary}
        />
      )}

      {youtubeOpen && (
        <YouTubeModal sessionCode={sessionCode} onClose={() => setYoutubeOpen(false)} onAdded={onRefreshLibrary} />
      )}

      {sessionModalOpen && (
        <SessionModal
          sessionCode={sessionCode}
          state={state}
          onUpdateCode={onChangeSessionCode}
          onClose={() => setSessionModalOpen(false)}
        />
      )}

      {editingTrack && (
        <TrackEditModal
          sessionCode={sessionCode}
          track={editingTrack}
          onClose={() => setEditingTrack(null)}
          onSaved={onRefreshLibrary}
        />
      )}

      {editingPlaylist && (
        <PlaylistEditorModal
          sessionCode={sessionCode}
          playlist={editingPlaylist === 'new' ? null : editingPlaylist}
          tracks={library.tracks}
          onClose={() => setEditingPlaylist(null)}
          onSaved={() => {
            onRefreshLibrary();
            setLibKind((k) => (k === 'all' ? k : 'playlists'));
          }}
        />
      )}

      {saveSceneOpen && (
        <SaveSceneModal
          sessionCode={sessionCode}
          nowDeck={state.now_deck}
          nextDeck={state.next_deck}
          onClose={() => setSaveSceneOpen(false)}
          onSaved={onRefreshLibrary}
        />
      )}

      {orderModalTarget && orderModalAdaptive && (
        <SectionOrderModal
          adaptive={orderModalAdaptive}
          onClose={() => setOrderModalTarget(null)}
          onSave={(order) => {
            sendCommand({ type: 'adaptive_order', target: orderModalTarget, order });
            setOrderModalTarget(null);
          }}
        />
      )}

      {analyzingTrack && (
        <AnalysisEditorModal
          sessionCode={sessionCode}
          track={analyzingTrack}
          onClose={() => setAnalyzingTrackId(null)}
          onSaved={onRefreshLibrary}
        />
      )}
    </div>
  );
};

interface DeckPanelProps {
  mode: 'now' | 'next';
  deck: DeckState;
  visible: boolean;
  hasContent: boolean;
  onUpdateChannel: (payload: Record<string, unknown>) => void;
  tracks: Track[];
  footer: React.ReactNode;
  send: (payload: Record<string, unknown>) => void;
  getServerTimeMs: () => number;
  onOpenOrder: () => void;
}

const DeckPanel: React.FC<DeckPanelProps> = ({
  mode,
  deck,
  visible,
  hasContent,
  onUpdateChannel,
  tracks,
  footer,
  send,
  getServerTimeMs,
  onOpenOrder,
}) => {
  const isNow = mode === 'now';
  const musicColor = isNow ? 'var(--accent-now)' : 'var(--accent-next)';

  return (
    <section className={`panel-card hv ${isNow ? 'deck-now' : 'deck-next'} ${!visible ? 'mobile-hidden' : ''}`}>
      <div className="deck-header">
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <span className={`deck-badge ${mode}`}>
            {isNow ? '● Now' : '○ Next'}
          </span>
          <span className="deck-title">
            {deck.scene_name || deck.music?.title || (isNow ? 'Silence' : 'Nothing prepared')}
          </span>
        </div>
      </div>

      <div className="deck-subtitle">
        {deck.music
          ? `${deck.music.title} · ${
              deck.playlist && deck.playlist.track_ids.length > 1
                ? `playlist ${deck.playlist.index + 1}/${deck.playlist.track_ids.length}`
                : isNow
                ? 'looping'
                : 'ready to start'
            }${!isNow && deck.playlist && deck.playlist.track_ids.length > 1 ? ' · ready to start' : ''}${deck.music.bpm ? ` · ${deck.music.bpm} BPM` : ''}${deck.music.stems && Object.keys(deck.music.stems).length > 0 ? ` · ${Object.keys(deck.music.stems).length} stems ready` : ''}`
          : hasContent
          ? 'Ambience / effect layers only'
          : isNow
          ? 'Load sound from the Library or the Scenes'
          : 'Pick something from the Library or a Scene below'}
      </div>

      <PlaylistStrip mode={mode} playlist={deck.playlist} tracks={tracks} send={send} />

      {/* Phase 3 – adaptive music controls */}
      <AdaptivePanel
        mode={mode}
        music={deck.music}
        accent={musicColor}
        send={send}
        getServerTimeMs={getServerTimeMs}
        onOpenOrder={onOpenOrder}
      />

      {/* Faders */}
      <div className="fader-stage">
        {deck.music && (
          <ChannelFader
            label={deck.music.title}
            badge="♫"
            volume={deck.music.volume}
            muted={deck.music.muted}
            fadeMs={deck.music.fade_ms}
            fadingOut={deck.music.fading_out}
            accentColor={musicColor}
            onChangeVolume={(v) => onUpdateChannel({ channel: 'music', volume: v, fade_ms: 120 })}
            onToggleMute={() => onUpdateChannel({ channel: 'music', muted: !deck.music!.muted, fade_ms: 250 })}
            onChangeFadeMs={(ms) => onUpdateChannel({ channel: 'music', fade_ms: ms })}
            onRemove={(ms) => onUpdateChannel({ channel: 'music', remove: true, fade_ms: ms })}
          />
        )}

        {deck.ambience.map((amb) => (
          <ChannelFader
            key={amb.track_id}
            label={amb.title}
            volume={amb.volume}
            muted={amb.muted}
            fadeMs={amb.fade_ms}
            fadingOut={amb.fading_out}
            accentColor="var(--accent-ambience)"
            onChangeVolume={(v) =>
              onUpdateChannel({ channel: 'ambience', item_id: amb.track_id, volume: v, fade_ms: 120 })
            }
            onToggleMute={() =>
              onUpdateChannel({ channel: 'ambience', item_id: amb.track_id, muted: !amb.muted, fade_ms: 250 })
            }
            onChangeFadeMs={(ms) =>
              onUpdateChannel({ channel: 'ambience', item_id: amb.track_id, fade_ms: ms })
            }
            onRemove={(ms) =>
              onUpdateChannel({ channel: 'ambience', item_id: amb.track_id, remove: true, fade_ms: ms })
            }
          />
        ))}

        {deck.loop_effects.map((fx) => (
          <ChannelFader
            key={fx.group_id}
            label={fx.title}
            badge="↻"
            volume={fx.volume}
            muted={fx.muted}
            fadeMs={fx.fade_ms}
            fadingOut={fx.fading_out}
            accentColor={musicColor}
            onChangeVolume={(v) =>
              onUpdateChannel({ channel: 'loop_effect', item_id: fx.group_id, volume: v, fade_ms: 120 })
            }
            onToggleMute={() =>
              onUpdateChannel({ channel: 'loop_effect', item_id: fx.group_id, muted: !fx.muted, fade_ms: 250 })
            }
            onChangeFadeMs={(ms) =>
              onUpdateChannel({ channel: 'loop_effect', item_id: fx.group_id, fade_ms: ms })
            }
            onRemove={(ms) =>
              onUpdateChannel({ channel: 'loop_effect', item_id: fx.group_id, remove: true, fade_ms: ms })
            }
          />
        ))}
      </div>

      {footer}
    </section>
  );
};

interface SaveSceneModalProps {
  sessionCode: string;
  nowDeck: DeckState;
  nextDeck: DeckState;
  onClose: () => void;
  onSaved: () => void;
}

const SaveSceneModal: React.FC<SaveSceneModalProps> = ({
  sessionCode,
  nowDeck,
  nextDeck,
  onClose,
  onSaved,
}) => {
  const [name, setName] = useState(nowDeck.scene_name || nextDeck.scene_name || 'New scene');
  const [source, setSource] = useState<'now' | 'next'>(
    nowDeck.music || nowDeck.ambience.length > 0 || nowDeck.loop_effects.length > 0 ? 'now' : 'next',
  );
  const [fadeMs, setFadeMs] = useState(4000);
  const [busy, setBusy] = useState(false);

  const deck = source === 'now' ? nowDeck : nextDeck;

  const handleSave = async () => {
    if (!name.trim()) return;
    setBusy(true);
    try {
      await createScene(sessionCode, {
        name: name.trim(),
        music: deck.playlist?.id
          ? { playlist_id: deck.playlist.id, volume: deck.music?.volume ?? 0.8 }
          : deck.music
          ? { track_id: deck.music.track_id, volume: deck.music.volume }
          : null,
        ambience: deck.ambience.map((a) => ({ track_id: a.track_id, volume: a.volume })),
        loop_effects: deck.loop_effects.map((e) => ({ group_id: e.group_id, volume: e.volume })),
        default_fade_ms: fadeMs,
      });
      onSaved();
      onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <h3 style={{ margin: 0, fontFamily: 'var(--font-serif)', display: 'flex', alignItems: 'center', gap: 8 }}>
            <BookmarkPlus size={18} /> Save scene
          </h3>
          <button type="button" className="icon-mini-btn" onClick={onClose}><X size={14} /></button>
        </div>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Scene name</span>
          <input className="input-control" value={name} onChange={(e) => setName(e.target.value)} />
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Save the state of which deck?</span>
          <select className="select-control" value={source} onChange={(e) => setSource(e.target.value as 'now' | 'next')}>
            <option value="now">Now deck</option>
            <option value="next">Next deck</option>
          </select>
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Default crossfade</span>
          <select className="select-control" value={fadeMs} onChange={(e) => setFadeMs(Number(e.target.value))}>
            <option value={0}>0 s (cut)</option>
            <option value={2000}>2 s</option>
            <option value={4000}>4 s</option>
            <option value={6000}>6 s</option>
            <option value={10000}>10 s</option>
          </select>
        </label>

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="button" className="btn btn-now" disabled={busy} onClick={handleSave}>
            Save scene
          </button>
        </div>
      </div>
    </div>
  );
};
