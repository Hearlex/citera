import React, { useMemo, useState } from 'react';
import { Youtube, X } from 'lucide-react';
import { addYouTubeSource } from '../sync/api';

interface YouTubeModalProps {
  sessionCode: string;
  onClose: () => void;
  onAdded: () => void;
}

const ID_RE = /(?:v=|youtu\.be\/|shorts\/|embed\/|live\/)([A-Za-z0-9_-]{11})|^([A-Za-z0-9_-]{11})$/;

export const YouTubeModal: React.FC<YouTubeModalProps> = ({ sessionCode, onClose, onAdded }) => {
  const [url, setUrl] = useState('');
  const [title, setTitle] = useState('');
  const [kind, setKind] = useState<'music' | 'ambience'>('music');
  const [tags, setTags] = useState('');
  const [loopable, setLoopable] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const previewId = useMemo(() => {
    const m = url.trim().match(ID_RE);
    return m ? m[1] || m[2] : null;
  }, [url]);

  const handleAdd = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await addYouTubeSource(sessionCode, {
        url: url.trim(),
        title: title.trim() || undefined,
        kind,
        tags: tags.split(',').map((t) => t.trim()).filter(Boolean),
        loopable,
      });
      onAdded();
      if (res.duplicate) {
        setNotice(`Already in the library: “${res.track.title}”.`);
        return;
      }
      if (res.warning) {
        setNotice(res.warning);
        return;
      }
      onClose();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 480 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <h3 style={{ margin: 0, fontFamily: 'var(--font-serif)', display: 'flex', alignItems: 'center', gap: 8 }}>
            <Youtube size={18} /> Add a YouTube source
          </h3>
          <button type="button" className="icon-mini-btn" onClick={onClose}><X size={14} /></button>
        </div>
        <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
          The video is not downloaded or analysed: every speaker plays it in its own embedded YouTube player,
          synced to the server clock. Fades, ducking and narration work; adaptive control (sections, faders) does not.
        </div>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>YouTube link</span>
          <input
            className="input-control"
            placeholder="https://www.youtube.com/watch?v=…  (a &t=90 start time works too)"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            autoFocus
          />
        </label>

        {previewId && (
          <img
            src={`https://i.ytimg.com/vi/${previewId}/mqdefault.jpg`}
            alt="Preview"
            style={{ width: 200, borderRadius: 8, border: '1px solid var(--border-subtle)' }}
          />
        )}

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Title (empty: the YouTube title)</span>
          <input className="input-control" value={title} onChange={(e) => setTitle(e.target.value)} />
        </label>

        <div style={{ display: 'flex', gap: 10 }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12, flex: 1 }}>
            <span>Channel</span>
            <select className="select-control" value={kind} onChange={(e) => setKind(e.target.value as 'music' | 'ambience')}>
              <option value="music">Music</option>
              <option value="ambience">Ambience</option>
            </select>
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, marginTop: 18 }}>
            <input type="checkbox" checked={loopable} onChange={(e) => setLoopable(e.target.checked)} />
            Repeat at the end
          </label>
        </div>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Tags (comma separated)</span>
          <input className="input-control" placeholder="tavern, celtic, calm" value={tags} onChange={(e) => setTags(e.target.value)} />
        </label>

        {error && <div style={{ fontSize: 12, color: 'var(--danger)' }}>✕ {error}</div>}
        {notice && <div style={{ fontSize: 12, color: 'var(--accent-next)' }}>{notice}</div>}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button type="button" className="btn" onClick={onClose}>{notice ? 'Close' : 'Cancel'}</button>
          <button type="button" className="btn btn-now" disabled={busy || !url.trim()} onClick={handleAdd}>
            {busy ? 'Checking…' : 'Add'}
          </button>
        </div>
      </div>
    </div>
  );
};
