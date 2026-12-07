import React, { useMemo, useState } from 'react';
import { ArrowDown, ArrowUp, ListMusic, Plus, SkipBack, SkipForward, X } from 'lucide-react';
import type { DeckPlaylist, Playlist, Track } from '../types';
import { createPlaylist, updatePlaylist } from '../sync/api';

/** The playlist on a deck: which song plays, which comes next; on Most: step, jump, reorder, add, remove. */
export const PlaylistStrip: React.FC<{
  mode: 'now' | 'next';
  playlist: DeckPlaylist | null | undefined;
  tracks: Track[];
  send: (payload: Record<string, unknown>) => void;
}> = ({ mode, playlist, tracks, send }) => {
  const [adding, setAdding] = useState(false);
  const byId = useMemo(() => new Map(tracks.map((t) => [t.id, t])), [tracks]);
  if (!playlist) return null;
  const ids = playlist.track_ids;
  const n = ids.length;
  const nextIdx = n > 1 ? (playlist.index + 1) % n : null;
  const setTracks = (next: string[]) => send({ type: 'playlist_set_tracks', target: mode, track_ids: next });
  const move = (i: number, d: number) => {
    const j = i + d;
    if (j < 0 || j >= n) return;
    const next = [...ids];
    [next[i], next[j]] = [next[j], next[i]];
    setTracks(next);
  };
  const candidates = tracks.filter((t) => t.kind === 'music' && !ids.includes(t.id));

  return (
    <div className="playlist-strip">
      <div className="playlist-head">
        <ListMusic size={13} />
        <span className="playlist-name">{playlist.name || 'Playlist'}</span>
        <span className="playlist-meta">
          {playlist.index + 1}/{n}
          {n === 1 ? ' · repeats' : ' · restarts at the end'}
        </span>
        <span style={{ flex: 1 }} />
        <button
          type="button"
          className="icon-mini-btn"
          disabled={n < 2}
          title="Previous song"
          onClick={() => send({ type: 'playlist_step', target: mode, delta: -1 })}
        >
          <SkipBack size={11} />
        </button>
        <button
          type="button"
          className="icon-mini-btn"
          disabled={n < 2}
          title="Next song (crossfade)"
          onClick={() => send({ type: 'playlist_step', target: mode, delta: 1 })}
        >
          <SkipForward size={11} />
        </button>
        <button type="button" className="icon-mini-btn" title="Add a song to this playlist" onClick={() => setAdding((a) => !a)}>
          <Plus size={11} />
        </button>
      </div>
      {adding && (
        <TrackPicker
          candidates={candidates}
          onPick={(id) => setTracks([...ids, id])}
          onClose={() => setAdding(false)}
        />
      )}
      <ol className="playlist-items">
        {ids.map((id, i) => {
          const t = byId.get(id);
          const current = i === playlist.index;
          return (
            <li key={`${id}-${i}`} className={`playlist-row ${current ? 'current' : ''} ${i === nextIdx ? 'upcoming' : ''}`}>
              <button
                type="button"
                className="playlist-title"
                title={current ? 'Playing now' : 'Jump to this song (crossfade)'}
                onClick={() => !current && send({ type: 'playlist_goto', target: mode, index: i })}
              >
                <span className="playlist-num">{current ? '▶' : i + 1}</span>
                <span className="playlist-text">{t?.title ?? '(deleted song)'}</span>
              </button>
              {i === nextIdx && <span className="playlist-tag">up next</span>}
              <span className="playlist-row-actions rv">
                <button type="button" className="icon-mini-btn" disabled={i === 0} title="Move up" onClick={() => move(i, -1)}>
                  <ArrowUp size={10} />
                </button>
                <button type="button" className="icon-mini-btn" disabled={i === n - 1} title="Move down" onClick={() => move(i, 1)}>
                  <ArrowDown size={10} />
                </button>
                <button
                  type="button"
                  className="icon-mini-btn"
                  disabled={n < 2 || current}
                  title={current ? 'The song playing now cannot be removed' : 'Remove from the playlist'}
                  onClick={() => setTracks(ids.filter((_, k) => k !== i))}
                >
                  <X size={10} />
                </button>
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
};

/** Search box + filtered list: adds songs without scrolling a long dropdown. Stays open for several picks. */
const TrackPicker: React.FC<{ candidates: Track[]; onPick: (id: string) => void; onClose: () => void }> = ({
  candidates,
  onPick,
  onClose,
}) => {
  const [q, setQ] = useState('');
  const needle = q.trim().toLowerCase();
  const shown = candidates
    .filter((t) => !needle || t.title.toLowerCase().includes(needle) || (t.artist ?? '').toLowerCase().includes(needle) || t.tags.some((g) => g.toLowerCase().includes(needle)))
    .slice(0, 50);
  return (
    <div className="track-picker">
      <input
        className="input-control"
        autoFocus
        placeholder="Search songs by name or tag…"
        value={q}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Escape') onClose();
          if (e.key === 'Enter' && shown[0]) {
            onPick(shown[0].id);
            setQ('');
          }
        }}
      />
      <ul className="track-picker-list">
        {shown.length === 0 && <li className="playlist-empty">No matches.</li>}
        {shown.map((t) => (
          <li key={t.id}>
            <button type="button" className="track-picker-item" title="Add to the end of the playlist" onClick={() => onPick(t.id)}>
              <Plus size={11} />
              <span className="playlist-text">{t.title}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
};

/** Light editor: the library on the right with "+" buttons, the list on the left (order, remove, name). */
export const PlaylistEditorModal: React.FC<{
  sessionCode: string;
  playlist: Playlist | null;
  tracks: Track[];
  onClose: () => void;
  onSaved: () => void;
}> = ({ sessionCode, playlist, tracks, onClose, onSaved }) => {
  const [name, setName] = useState(playlist?.name ?? 'New playlist');
  const [ids, setIds] = useState<string[]>(playlist?.track_ids ?? []);
  const [query, setQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const music = tracks.filter((t) => t.kind === 'music');
  const byId = new Map(music.map((t) => [t.id, t]));
  const q = query.trim().toLowerCase();
  const shown = music.filter((t) => !q || t.title.toLowerCase().includes(q) || (t.artist ?? '').toLowerCase().includes(q) || t.tags.some((g) => g.toLowerCase().includes(q)));
  const move = (i: number, d: number) => {
    const j = i + d;
    if (j < 0 || j >= ids.length) return;
    const next = [...ids];
    [next[i], next[j]] = [next[j], next[i]];
    setIds(next);
  };

  const save = async () => {
    setBusy(true);
    try {
      if (playlist) await updatePlaylist(sessionCode, playlist.id, { name: name.trim() || playlist.name, track_ids: ids });
      else await createPlaylist(sessionCode, name.trim() || 'New playlist', ids);
      onSaved();
      onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card playlist-editor" onClick={(e) => e.stopPropagation()}>
        <div className="modal-title">{playlist ? 'Edit playlist' : 'New playlist'}</div>
        <input className="input-control" value={name} onChange={(e) => setName(e.target.value)} placeholder="Playlist name" />
        <div className="playlist-editor-cols">
          <div className="playlist-editor-col">
            <div className="col-title">PLAYLIST ({ids.length})</div>
            {ids.length === 0 && <div className="playlist-empty">Add songs with the “+” buttons on the right.</div>}
            <ol className="playlist-items">
              {ids.map((id, i) => (
                <li key={`${id}-${i}`} className="playlist-row">
                  <span className="playlist-title static">
                    <span className="playlist-num">{i + 1}</span>
                    {byId.get(id)?.title ?? '(deleted song)'}
                  </span>
                  <span className="playlist-row-actions">
                    <button type="button" className="icon-mini-btn" disabled={i === 0} title="Move up" onClick={() => move(i, -1)}>
                      <ArrowUp size={10} />
                    </button>
                    <button type="button" className="icon-mini-btn" disabled={i === ids.length - 1} title="Move down" onClick={() => move(i, 1)}>
                      <ArrowDown size={10} />
                    </button>
                    <button type="button" className="icon-mini-btn" title="Remove" onClick={() => setIds(ids.filter((_, k) => k !== i))}>
                      <X size={10} />
                    </button>
                  </span>
                </li>
              ))}
            </ol>
          </div>
          <div className="playlist-editor-col">
            <div className="col-title">LIBRARY · MUSIC</div>
            <input className="input-control" placeholder="search by name or tag…" value={query} onChange={(e) => setQuery(e.target.value)} />
            <ul className="playlist-items">
              {shown.map((t) => {
                const count = ids.filter((x) => x === t.id).length;
                return (
                  <li key={t.id} className="playlist-row">
                    <span className="playlist-title static">
                      {t.title}
                      {count > 0 && <span className="playlist-tag">on list{count > 1 ? ` ×${count}` : ''}</span>}
                    </span>
                    <button type="button" className="btn btn-add-next playlist-plus" title="Add to the end of the playlist" onClick={() => setIds([...ids, t.id])}>
                      <Plus size={12} />
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
        </div>
        <div className="modal-actions">
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="btn btn-now" disabled={busy || ids.length === 0} onClick={save}>
            Save
          </button>
        </div>
      </div>
    </div>
  );
};
