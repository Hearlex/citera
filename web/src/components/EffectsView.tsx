import React, { useEffect, useMemo, useState } from 'react';
import { Pencil, Play, Plus, Repeat, Star, Trash2, X } from 'lucide-react';
import type { EffectGroup, LiveState } from '../types';
import { deleteEffectGroup, updateEffectGroup } from '../sync/api';

const CATEGORIES = ['Combat', 'Magic', 'Environment', 'Monsters', 'Town', 'Favourites', 'All'];

interface EffectsViewProps {
  sessionCode: string;
  state: LiveState;
  effectGroups: EffectGroup[];
  sendCommand: (payload: Record<string, unknown>) => void;
  onOpenUploadSfx: () => void;
  onRefreshLibrary: () => void;
}

export const EffectsView: React.FC<EffectsViewProps> = ({
  sessionCode,
  state,
  effectGroups,
  sendCommand,
  onOpenUploadSfx,
  onRefreshLibrary,
}) => {
  const [selectedCat, setSelectedCat] = useState<string>('Combat');
  const [mobilePane, setMobilePane] = useState<'cats' | 'pads' | 'active'>('pads');
  const [editingGroup, setEditingGroup] = useState<EffectGroup | null>(null);
  const [nowTick, setNowTick] = useState<number>(() => Date.now());

  useEffect(() => {
    const id = window.setInterval(() => setNowTick(Date.now()), 250);
    return () => window.clearInterval(id);
  }, []);

  const counts = useMemo(() => {
    const map: Record<string, number> = { All: effectGroups.length, Favourites: 0 };
    for (const c of CATEGORIES) {
      if (!(c in map)) map[c] = 0;
    }
    for (const g of effectGroups) {
      map[g.category] = (map[g.category] || 0) + 1;
      if (g.favorite) map.Favourites += 1;
    }
    return map;
  }, [effectGroups]);

  const filtered = useMemo(() => {
    if (selectedCat === 'All') return effectGroups;
    if (selectedCat === 'Favourites') return effectGroups.filter((g) => g.favorite);
    return effectGroups.filter((g) => g.category === selectedCat);
  }, [effectGroups, selectedCat]);

  const activeLoopGroupIds = useMemo(
    () => new Set(state.active_sfx.filter((s) => s.loop).map((s) => s.group_id)),
    [state.active_sfx],
  );

  return (
    <div style={{ flex: 1, display: 'flex', flexDirection: 'column', minHeight: 0 }}>
      <div className="mobile-subtabs">
        <button
          type="button"
          className={`btn ${mobilePane === 'cats' ? 'btn-now' : ''}`}
          style={{ flex: 1 }}
          onClick={() => setMobilePane('cats')}
        >
          Categories
        </button>
        <button
          type="button"
          className={`btn ${mobilePane === 'pads' ? 'btn-now' : ''}`}
          style={{ flex: 1 }}
          onClick={() => setMobilePane('pads')}
        >
          Effects
        </button>
        <button
          type="button"
          className={`btn ${mobilePane === 'active' ? 'btn-now' : ''}`}
          style={{ flex: 1 }}
          onClick={() => setMobilePane('active')}
        >
          Active ({state.active_sfx.length})
        </button>
      </div>

      <div className="effects-grid-layout">
        {/* Categories */}
        <div className={`panel-card ${mobilePane !== 'cats' ? 'mobile-hidden' : ''}`}>
          <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-muted)', marginBottom: 8 }}>
            CATEGORIES
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            {CATEGORIES.map((cat) => (
              <button
                key={cat}
                type="button"
                className={`cat-item ${selectedCat === cat ? 'active' : ''}`}
                onClick={() => {
                  setSelectedCat(cat);
                  setMobilePane('pads');
                }}
              >
                <span>{cat}</span>
                <span style={{ color: 'var(--text-muted)', fontSize: 12 }}>{counts[cat] || 0}</span>
              </button>
            ))}
          </div>
        </div>

        {/* Effect Pads */}
        <div className={`pads-grid ${mobilePane !== 'pads' ? 'mobile-hidden' : ''}`}>
          {filtered.map((grp) => {
            const isLooping = activeLoopGroupIds.has(grp.id);
            const variantLabel = isLooping
              ? 'loop playing'
              : grp.loopable
              ? 'loopable'
              : grp.variant_track_ids.length > 1
              ? `${grp.variant_track_ids.length} variants`
              : '1 sound';

            return (
              <div key={grp.id} className={`effect-pad ${isLooping ? 'looping' : ''}`}>
                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 11, color: 'var(--text-muted)' }}>
                    <span>{grp.hotkey ? `[${grp.hotkey}]` : '·'}</span>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                      <span style={{ color: isLooping ? 'var(--accent-now)' : 'var(--text-muted)' }}>
                        {variantLabel}
                      </span>
                      <button
                        type="button"
                        className="icon-mini-btn"
                        onClick={() => setEditingGroup(grp)}
                        title="Edit effect"
                      >
                        <Pencil size={11} />
                      </button>
                    </div>
                  </div>
                  <div style={{ fontSize: 16, fontWeight: 600, marginTop: 6, display: 'flex', alignItems: 'center', gap: 6 }}>
                    {grp.title}
                    {grp.favorite && <Star size={12} fill="var(--accent-now)" color="var(--accent-now)" />}
                  </div>
                </div>

                <div className="effect-pad-btns">
                  <button
                    type="button"
                    className="btn"
                    onClick={() => sendCommand({ type: 'trigger_sfx', group_id: grp.id, loop: false })}
                    title="Play once"
                  >
                    <Play size={14} />
                  </button>
                  <button
                    type="button"
                    className={`btn ${isLooping ? 'btn-now' : ''}`}
                    onClick={() => sendCommand({ type: 'trigger_sfx', group_id: grp.id, loop: true })}
                    title={isLooping ? 'Stop loop' : 'Start loop'}
                  >
                    <Repeat size={14} />
                  </button>
                </div>
                {grp.loopable && (
                  <button
                    type="button"
                    className="btn"
                    style={{ padding: '4px 8px', fontSize: 11, width: '100%' }}
                    onClick={() =>
                      sendCommand({ type: 'load_loop_effect', target: 'next', group_id: grp.id })
                    }
                    title="Add to the Next deck's scene"
                  >
                    + to Next deck
                  </button>
                )}
              </div>
            );
          })}

          <div
            className="effect-pad"
            style={{ borderStyle: 'dashed', justifyContent: 'center', alignItems: 'center', cursor: 'pointer' }}
            onClick={onOpenUploadSfx}
          >
            <Plus size={22} color="var(--accent-now)" />
            <div style={{ fontWeight: 600 }}>+ New effect</div>
            <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>upload / variants</div>
          </div>
        </div>

        {/* Active SFX & Ducking */}
        <div className={`panel-card ${mobilePane !== 'active' ? 'mobile-hidden' : ''}`} style={{ justifyContent: 'space-between' }}>
          <div>
            <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-muted)', letterSpacing: '0.06em', marginBottom: 12 }}>
              PLAYING NOW · EFFECTS
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              {state.active_sfx.length === 0 && (
                <div style={{ fontSize: 13, color: 'var(--text-muted)' }}>
                  No active effects. Press a pad or the 1–9 / 0 hotkeys.
                </div>
              )}

              {state.active_sfx.map((sfx) => {
                const elapsed = Math.max(0, nowTick - sfx.started_server_ms);
                const pct = sfx.loop
                  ? ((elapsed % Math.max(400, sfx.duration_ms)) / Math.max(400, sfx.duration_ms)) * 100
                  : Math.min(100, (elapsed / Math.max(300, sfx.duration_ms)) * 100);

                return (
                  <div
                    key={sfx.instance_id}
                    style={{
                      background: 'var(--bg-card)',
                      border: '1px solid var(--border-subtle)',
                      borderRadius: 10,
                      padding: 10,
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                      <span style={{ fontSize: 13, fontWeight: 600 }}>
                        {sfx.title}
                        {sfx.variant_count > 1 ? ` (#${sfx.variant_index + 1})` : ''}
                      </span>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                        <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                          {sfx.loop ? 'loop' : 'egyszeri'}
                        </span>
                        <button
                          type="button"
                          className="icon-mini-btn"
                          onClick={() => sendCommand({ type: 'stop_sfx', instance_id: sfx.instance_id })}
                          title="Stop"
                        >
                          <X size={12} />
                        </button>
                      </div>
                    </div>
                    <div className="mood-bar" style={{ height: 5 }}>
                      <span style={{ width: `${pct}%` }} />
                    </div>
                  </div>
                );
              })}
            </div>

            <div style={{ marginTop: 18, paddingTop: 14, borderTop: '1px solid var(--border-subtle)', display: 'flex', flexDirection: 'column', gap: 8 }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={state.ducking.sfx_auto_duck}
                  onChange={(e) => sendCommand({ type: 'update_ducking', sfx_auto_duck: e.target.checked })}
                />
                <span>Automatic ducking under effects</span>
              </label>

              <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: 'var(--text-secondary)', cursor: 'pointer', paddingLeft: 18 }}>
                <input
                  type="checkbox"
                  checked={state.ducking.music_enabled}
                  onChange={(e) => sendCommand({ type: 'update_ducking', music_enabled: e.target.checked })}
                />
                <span>Music channel ducks</span>
              </label>

              <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: 'var(--text-secondary)', cursor: 'pointer', paddingLeft: 18 }}>
                <input
                  type="checkbox"
                  checked={state.ducking.ambience_enabled}
                  onChange={(e) => sendCommand({ type: 'update_ducking', ambience_enabled: e.target.checked })}
                />
                <span>Ambience channel ducks</span>
              </label>
            </div>
          </div>

          <button
            type="button"
            className="btn btn-now"
            style={{ width: '100%', padding: '11px 14px', marginTop: 14 }}
            onClick={() => sendCommand({ type: 'stop_sfx', all: true })}
          >
            Stop all effects
          </button>
        </div>
      </div>

      {editingGroup && (
        <EffectEditModal
          group={editingGroup}
          onClose={() => setEditingGroup(null)}
          onSave={async (patch) => {
            await updateEffectGroup(sessionCode, editingGroup.id, patch);
            setEditingGroup(null);
            onRefreshLibrary();
          }}
          onDelete={async () => {
            await deleteEffectGroup(sessionCode, editingGroup.id);
            setEditingGroup(null);
            onRefreshLibrary();
          }}
        />
      )}
    </div>
  );
};

interface EffectEditModalProps {
  group: EffectGroup;
  onClose: () => void;
  onSave: (patch: {
    title: string;
    category: string;
    hotkey: string | null;
    clear_hotkey: boolean;
    loopable: boolean;
    duck_enabled: boolean;
    favorite: boolean;
  }) => Promise<void>;
  onDelete: () => Promise<void>;
}

const EffectEditModal: React.FC<EffectEditModalProps> = ({ group, onClose, onSave, onDelete }) => {
  const [title, setTitle] = useState(group.title);
  const [category, setCategory] = useState(group.category);
  const [hotkey, setHotkey] = useState(group.hotkey || '');
  const [loopable, setLoopable] = useState(group.loopable);
  const [duckEnabled, setDuckEnabled] = useState(group.duck_enabled);
  const [favorite, setFavorite] = useState(group.favorite);
  const [busy, setBusy] = useState(false);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <h3 style={{ margin: 0, fontFamily: 'var(--font-serif)' }}>Edit effect</h3>
          <button type="button" className="icon-mini-btn" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          <span>Name</span>
          <input className="input-control" value={title} onChange={(e) => setTitle(e.target.value)} />
        </label>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 110px', gap: 10 }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span>Category</span>
            <select className="select-control" value={category} onChange={(e) => setCategory(e.target.value)}>
              {['Combat', 'Magic', 'Environment', 'Monsters', 'Town'].map((c) => (
                <option key={c} value={c}>{c}</option>
              ))}
            </select>
          </label>

          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span>Hotkey</span>
            <input
              className="input-control"
              maxLength={1}
              placeholder="0-9"
              value={hotkey}
              onChange={(e) => setHotkey(e.target.value.replace(/[^0-9]/g, ''))}
            />
          </label>
        </div>

        <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 13 }}>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <input type="checkbox" checked={loopable} onChange={(e) => setLoopable(e.target.checked)} />
            Loopable
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <input type="checkbox" checked={duckEnabled} onChange={(e) => setDuckEnabled(e.target.checked)} />
            Ducking
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <input type="checkbox" checked={favorite} onChange={(e) => setFavorite(e.target.checked)} />
            Favourite
          </label>
        </div>

        <div style={{ display: 'flex', justifyContent: 'space-between', marginTop: 8 }}>
          <button
            type="button"
            className="btn btn-danger"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              await onDelete();
            }}
          >
            <Trash2 size={14} /> Delete
          </button>
          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="btn" onClick={onClose}>Cancel</button>
            <button
              type="button"
              className="btn btn-now"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                await onSave({
                  title,
                  category,
                  hotkey: hotkey || null,
                  clear_hotkey: !hotkey,
                  loopable,
                  duck_enabled: duckEnabled,
                  favorite,
                });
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
