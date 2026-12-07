import React, { useEffect, useState } from 'react';
import { Copy, FolderInput, QrCode, Upload, X } from 'lucide-react';
import type { ChannelKind, LiveState, Track } from '../types';
import {
  fetchQrSvg,
  fetchSessionInfo,
  importLocalFolder,
  updateSessionCode,
  updateTrack,
  uploadAudioFiles,
  deleteTrack,
} from '../sync/api';

interface UploadModalProps {
  sessionCode: string;
  initialKind?: ChannelKind;
  onClose: () => void;
  onUploaded: () => void;
}

export const UploadModal: React.FC<UploadModalProps> = ({
  sessionCode,
  initialKind = 'music',
  onClose,
  onUploaded,
}) => {
  const [kind, setKind] = useState<ChannelKind>(initialKind);
  const [files, setFiles] = useState<File[]>([]);
  const [title, setTitle] = useState('');
  const [tags, setTags] = useState('');
  const [artist, setArtist] = useState('');
  const [category, setCategory] = useState('Combat');
  const [hotkey, setHotkey] = useState('');
  const [loopable, setLoopable] = useState<'auto' | 'true' | 'false'>('auto');
  const [duckEnabled, setDuckEnabled] = useState(true);
  const [folderPath, setFolderPath] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const handleUpload = async () => {
    if (files.length === 0) {
      setError('Choose at least one audio file!');
      return;
    }
    setBusy(true);
    setError('');
    try {
      await uploadAudioFiles(sessionCode, {
        files,
        kind,
        title,
        tags,
        artist,
        loopable,
        category,
        hotkey,
        duck_enabled: duckEnabled,
      });
      onUploaded();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Upload failed');
    } finally {
      setBusy(false);
    }
  };

  const handleFolderImport = async () => {
    setBusy(true);
    setError('');
    try {
      await importLocalFolder(sessionCode, folderPath.trim() || undefined, kind);
      onUploaded();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Import failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <h3 style={{ margin: 0, fontFamily: 'var(--font-serif)' }}>Upload / import audio</h3>
          <button type="button" className="icon-mini-btn" onClick={onClose}><X size={14} /></button>
        </div>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Channel type</span>
          <select className="select-control" value={kind} onChange={(e) => setKind(e.target.value as ChannelKind)}>
            <option value="music">Music</option>
            <option value="ambience">Ambience (background layer)</option>
            <option value="sfx">Effect (several files = random variations)</option>
          </select>
        </label>

        <div
          style={{
            border: '1.5px dashed var(--border-strong)',
            borderRadius: 10,
            padding: 14,
            textAlign: 'center',
            background: 'var(--bg-input)',
          }}
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => {
            e.preventDefault();
            const dropped = Array.from(e.dataTransfer.files);
            if (dropped.length > 0) setFiles(dropped);
          }}
        >
          <input
            type="file"
            multiple
            accept="audio/*"
            onChange={(e) => setFiles(Array.from(e.target.files || []))}
          />
          <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 6 }}>
            {files.length > 0
              ? `${files.length} files selected (${files.map((f) => f.name).join(', ')})`
              : 'Drop audio files here (mp3, wav, ogg, flac, m4a) — converted to OGG in the background'}
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span>Title (optional)</span>
            <input
              className="input-control"
              placeholder={kind === 'sfx' ? 'e.g. Sword strike' : 'From the file name if empty'}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span>Tags (comma separated)</span>
            <input
              className="input-control"
              placeholder="e.g. celtic, cheerful, tavern"
              value={tags}
              onChange={(e) => setTags(e.target.value)}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span>Artist</span>
            <input
              className="input-control"
              placeholder="optional, e.g. Kevin MacLeod"
              value={artist}
              onChange={(e) => setArtist(e.target.value)}
            />
          </label>
        </div>

        {kind === 'sfx' && (
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 90px 1fr', gap: 8, alignItems: 'end' }}>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
              <span>Category</span>
              <select className="select-control" value={category} onChange={(e) => setCategory(e.target.value)}>
                {['Combat', 'Magic', 'Environment', 'Monsters', 'Town'].map((c) => (
                  <option key={c} value={c}>{c}</option>
                ))}
              </select>
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
              <span>Key</span>
              <input
                className="input-control"
                maxLength={1}
                placeholder="0-9"
                value={hotkey}
                onChange={(e) => setHotkey(e.target.value.replace(/[^0-9]/g, ''))}
              />
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, paddingBottom: 6 }}>
              <input type="checkbox" checked={duckEnabled} onChange={(e) => setDuckEnabled(e.target.checked)} />
              Duck the music under it
            </label>
          </div>
        )}

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Loop behaviour</span>
          <select className="select-control" value={loopable} onChange={(e) => setLoopable(e.target.value as 'auto' | 'true' | 'false')}>
            <option value="auto">Automatic (music/ambience loop, effects play once)</option>
            <option value="true">Always loopable</option>
            <option value="false">Play once</option>
          </select>
        </label>

        {error && <div style={{ color: 'var(--danger)', fontSize: 12 }}>{error}</div>}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="button" className="btn btn-now" disabled={busy} onClick={handleUpload}>
            <Upload size={14} /> {busy ? 'Processing...' : 'Upload'}
          </button>
        </div>

        <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 10, marginTop: 4 }}>
          <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginBottom: 6 }}>
            Or read a local folder on the server (empty: the <code>soundpacks/</code> folder):
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <input
              className="input-control"
              style={{ flex: 1 }}
              placeholder="e.g. D:\Sounds\RPG (optional)"
              value={folderPath}
              onChange={(e) => setFolderPath(e.target.value)}
            />
            <button type="button" className="btn" disabled={busy} onClick={handleFolderImport}>
              <FolderInput size={14} /> Import
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};

interface SessionModalProps {
  sessionCode: string;
  state: LiveState;
  onUpdateCode: (newCode: string) => void;
  onClose: () => void;
}

export const SessionModal: React.FC<SessionModalProps> = ({ sessionCode, state, onUpdateCode, onClose }) => {
  const [joinUrls, setJoinUrls] = useState<string[]>([]);
  const [selectedUrl, setSelectedUrl] = useState('');
  const [qrSvg, setQrSvg] = useState('');
  const [newCode, setNewCode] = useState(sessionCode);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    fetchSessionInfo(sessionCode)
      .then((info) => {
        setJoinUrls(info.speaker_join_urls);
        if (info.speaker_join_urls[0]) setSelectedUrl(info.speaker_join_urls[0]);
      })
      .catch(() => undefined);
  }, [sessionCode]);

  useEffect(() => {
    if (!selectedUrl) return;
    fetchQrSvg(sessionCode, selectedUrl).then(setQrSvg).catch(() => undefined);
  }, [sessionCode, selectedUrl]);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <h3 style={{ margin: 0, fontFamily: 'var(--font-serif)', display: 'flex', alignItems: 'center', gap: 8 }}>
            <QrCode size={18} /> Connect and speakers
          </h3>
          <button type="button" className="icon-mini-btn" onClick={onClose}><X size={14} /></button>
        </div>

        <div style={{ display: 'flex', gap: 14, alignItems: 'center', flexWrap: 'wrap' }}>
          {qrSvg && (
            <div
              style={{ background: '#fff', padding: 8, borderRadius: 10, width: 148, height: 148 }}
              dangerouslySetInnerHTML={{ __html: qrSvg }}
            />
          )}
          <div style={{ flex: 1, minWidth: 220, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>Speaker join link:</div>
            <select
              className="select-control"
              value={selectedUrl}
              onChange={(e) => setSelectedUrl(e.target.value)}
            >
              {joinUrls.map((u) => (
                <option key={u} value={u}>{u}</option>
              ))}
            </select>
            <button
              type="button"
              className="btn"
              onClick={() => {
                navigator.clipboard.writeText(selectedUrl).catch(() => undefined);
                setCopied(true);
                window.setTimeout(() => setCopied(false), 1500);
              }}
            >
              <Copy size={14} /> {copied ? 'Copied!' : 'Copy speaker link'}
            </button>
          </div>
        </div>

        <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 10 }}>
          <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginBottom: 6 }}>Change the session code</div>
          <div style={{ display: 'flex', gap: 8 }}>
            <input className="input-control" style={{ flex: 1 }} value={newCode} onChange={(e) => setNewCode(e.target.value.toUpperCase())} />
            <button
              type="button"
              className="btn btn-now"
              onClick={async () => {
                const res = await updateSessionCode(sessionCode, newCode);
                onUpdateCode(res.session_code);
              }}
            >
              Update code
            </button>
          </div>
        </div>

        <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 10 }}>
          <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginBottom: 6 }}>
            Csatlakozott Speakerek ({state.speakers.length}) · Pultok ({state.controllers_count})
          </div>
          {state.speakers.length === 0 ? (
            <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>No speakers connected yet.</div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {state.speakers.map((sp) => (
                <div
                  key={sp.client_id}
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    padding: '6px 10px',
                    background: 'var(--bg-card)',
                    borderRadius: 8,
                    fontSize: 12,
                  }}
                >
                  <div>
                    <strong>{sp.name}</strong>{' '}
                    <span style={{ color: 'var(--text-muted)' }}>· {sp.output_label}</span>
                    {sp.youtube_issue && (
                      <div style={{ color: 'var(--danger)', fontSize: 11, marginTop: 2 }}>▶ {sp.youtube_issue}</div>
                    )}
                  </div>
                  <div style={{ color: 'var(--text-secondary)' }}>
                    {sp.muted ? 'MUTE' : `${Math.round(sp.volume * 100)}%`} · {sp.latency_ms >= 0 ? `+${sp.latency_ms}` : sp.latency_ms} ms · RTT {sp.rtt_ms} ms
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

interface TrackEditModalProps {
  sessionCode: string;
  track: Track;
  onClose: () => void;
  onSaved: () => void;
}

export const TrackEditModal: React.FC<TrackEditModalProps> = ({ sessionCode, track, onClose, onSaved }) => {
  const [title, setTitle] = useState(track.title);
  const [tags, setTags] = useState(track.tags.join(', '));
  const [artist, setArtist] = useState(track.artist ?? '');
  const [kind, setKind] = useState<ChannelKind>(track.kind);
  const [busy, setBusy] = useState(false);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <h3 style={{ margin: 0, fontFamily: 'var(--font-serif)' }}>Edit audio</h3>
          <button type="button" className="icon-mini-btn" onClick={onClose}><X size={14} /></button>
        </div>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Title</span>
          <input className="input-control" value={title} onChange={(e) => setTitle(e.target.value)} />
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Tags (comma separated)</span>
          <input className="input-control" value={tags} onChange={(e) => setTags(e.target.value)} />
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Artist</span>
          <input className="input-control" value={artist} onChange={(e) => setArtist(e.target.value)} />
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Type</span>
          <select className="select-control" value={kind} onChange={(e) => setKind(e.target.value as ChannelKind)}>
            <option value="music">Music</option>
            <option value="ambience">Ambience</option>
            <option value="sfx">Effect</option>
          </select>
        </label>

        <div style={{ display: 'flex', justifyContent: 'space-between', marginTop: 6 }}>
          <button
            type="button"
            className="btn btn-danger"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              await deleteTrack(sessionCode, track.id);
              onSaved();
              onClose();
            }}
          >
            Delete
          </button>
          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="btn" onClick={onClose}>Cancel</button>
            <button
              type="button"
              className="btn btn-now"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                await updateTrack(sessionCode, track.id, {
                  title,
                  tags: tags.split(',').map((t) => t.trim()).filter(Boolean),
                  artist,
                  kind,
                });
                onSaved();
                onClose();
              }}
            >
              Save
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
