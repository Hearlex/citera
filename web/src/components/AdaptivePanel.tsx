import React, { useEffect, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, ListOrdered, Lock, Mic, Repeat, RotateCcw, Trash2, VolumeX, X } from 'lucide-react';
import { MOOD_AXES, ROLE_LABELS, STEM_LABELS } from '../types';
import type { AdaptiveState, DeckTrackItem, MoodValues, PlacePreset, StemRole } from '../types';
import { locate } from '../audio/sequencer';
import { DEFAULT_MOOD, normalizeMood } from '../audio/MusicVoice';

const ROLE_ORDER: StemRole[] = ['rhythm', 'low', 'melody', 'harmony', 'texture'];

const FALLBACK_PLACES: PlacePreset[] = [
  { id: 'kocsma', name: 'Tavern', energy: 0.85, space: 0.2, color: 0.65, focus: 0.5 },
  { id: 'tabortuz', name: 'Campfire', energy: 0.3, space: 0.05, color: 0.6, focus: 0.75 },
  { id: 'erdo_ejjel', name: 'Night forest', energy: 0.35, space: 0.3, color: 0.15, focus: 0.2 },
  { id: 'barlang', name: 'Cave', energy: 0.45, space: 0.95, color: 0.2, focus: 0.35 },
  { id: 'kripta', name: 'Crypt', energy: 0.1, space: 0.65, color: 0.05, focus: 0.1 },
  { id: 'templom', name: 'Temple', energy: 0.4, space: 0.9, color: 0.8, focus: 0.6 },
  { id: 'tronterem', name: 'Throne room', energy: 0.75, space: 0.7, color: 0.85, focus: 0.8 },
  { id: 'hegycsucs', name: 'Mountain peak', energy: 0.6, space: 0.75, color: 0.95, focus: 0.5 },
  { id: 'csatater', name: 'Battlefield', energy: 1, space: 0.45, color: 0.5, focus: 0.9 },
];

const AXIS_HINTS: Record<keyof MoodValues, string> = {
  energy: 'Top (default) is the original song · going down, the busiest instruments fall silent first, then rhythm and bass drop out',
  space: 'Bottom (default) has no reverb · going up, from a small room to a huge hall, with a wider stereo image',
  color: 'Middle (default) leaves the tone unchanged · down is duller and darker · up is brighter · past the marked limits, minor / major sections are preferred',
  focus: 'Middle (default) keeps the original balance · down moves the melody back (making room for narration) · up brings it forward',
};

/** Throttled sender: at most one message per `ms`, always flushing the last value. */
function useThrottledSend(send: (p: Record<string, unknown>) => void, ms = 120) {
  const last = useRef(0);
  const pending = useRef<Record<string, unknown> | null>(null);
  const timer = useRef<number | null>(null);
  useEffect(() => () => {
    if (timer.current) window.clearTimeout(timer.current);
  }, []);
  return (payload: Record<string, unknown>) => {
    pending.current = { ...(pending.current || {}), ...payload };
    const flush = () => {
      timer.current = null;
      last.current = Date.now();
      if (pending.current) send(pending.current);
      pending.current = null;
    };
    const wait = ms - (Date.now() - last.current);
    if (wait <= 0) flush();
    else if (!timer.current) timer.current = window.setTimeout(flush, wait);
  };
}

const fmt = (sec: number) => `${Math.floor(sec / 60)}:${String(Math.floor(sec % 60)).padStart(2, '0')}`;

interface AdaptivePanelProps {
  mode: 'now' | 'next';
  music: DeckTrackItem | null;
  accent: string;
  send: (payload: Record<string, unknown>) => void;
  getServerTimeMs: () => number;
  onOpenOrder: () => void;
}

/** Section strip of a deck: click = select, double click = jump, right click = loop on/off. */
export const AdaptivePanel: React.FC<AdaptivePanelProps> = ({ mode, music, accent, send, getServerTimeMs, onOpenOrder }) => {
  const ad = music?.adaptive;
  const enabled = Boolean(ad?.enabled && !music?.fading_out);
  const ended = Boolean(ad?.end);
  const [, setTick] = useState(0);

  // Playhead refresh (Most pult)
  useEffect(() => {
    if (mode !== 'now' || !enabled) return;
    const id = window.setInterval(() => setTick((t) => t + 1), 250);
    return () => window.clearInterval(id);
  }, [mode, enabled]);

  if (!ad || !enabled) {
    if (!music) return null;
    return (
      <div className="phase-locked-strip" title="Adaptive control: active once the song has been analysed">
        <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
          {music.source === 'youtube'
            ? '▶ YouTube source: every speaker plays it in its own player – no sections or mood, but fades and ducking work'
            : 'Adaptive music: the analysis runs automatically, then the sections appear'}
        </div>
      </div>
    );
  }

  const target = mode;
  const now = getServerTimeMs();
  const loc = mode === 'now' ? locate(ad, now) : null;
  const total = ad.duration_sec || 1;
  const loopId = ad.loop_section_id ?? null;
  // the order the timeline really follows (Szín may leave out minor or major sections)
  const liveOrder = ad.epochs[ad.epochs.length - 1]?.order ?? ad.order;

  return (
    <div className="adaptive-panel">
      <div
        className="section-timeline"
        title="Click: select (target of Jump) · Double click: jump at the next bar · Right click: loop on/off"
      >
        {ad.sections.map((s) => {
          const isCurrent = loc?.sectionId === s.id;
          const isSelected = ad.selected_section_id === s.id;
          const isLooped = loopId === s.id;
          const inOrder = liveOrder.includes(s.id);
          const tone = s.mode === 'minor' ? ' · minor' : s.mode === 'major' ? ' · major' : '';
          const skippedByColor = ad.order.includes(s.id) && !inOrder;
          return (
            <button
              key={s.id}
              type="button"
              className={`section-seg ${isCurrent ? 'current' : ''} ${isSelected ? 'selected' : ''} ${isLooped ? 'looped' : ''} ${inOrder || isLooped ? '' : 'skipped'}`}
              style={{ flexGrow: Math.max(0.4, s.end - s.start), borderColor: isLooped ? undefined : isSelected ? accent : undefined }}
              disabled={ended}
              title={`${s.label} · ${fmt(s.start)}–${fmt(s.end)}${tone}${skippedByColor ? ' · skipped by Color now' : ''}${isLooped ? ' · looping (right click: off)' : ' · right click: loop'}`}
              onClick={() => send({ type: 'adaptive_select', target, section_id: s.id })}
              onDoubleClick={() => mode === 'now' && send({ type: 'adaptive_jump', section_id: s.id })}
              onContextMenu={(e) => {
                e.preventDefault();
                send({ type: 'adaptive_loop', target, section_id: isLooped ? null : s.id });
              }}
            >
              <span>{isLooped ? '⟲ ' : ''}{s.label}</span>
              {isCurrent && loc && (
                <i
                  className="section-playhead"
                  style={{ left: `${Math.min(100, Math.max(0, ((loc.pos - s.start) / Math.max(0.01, s.end - s.start)) * 100))}%`, background: accent }}
                />
              )}
            </button>
          );
        })}
      </div>
      <div className="adaptive-meta">
        <span className="rv">
          {ad.bpm ? `${Math.round(ad.bpm * ad.rate)} BPM` : '–'}
          {loc ? ` · ${fmt(loc.pos)} / ${fmt(total)}` : ''}
        </span>
        {ad.end ? (
          <span style={{ color: 'var(--danger)' }}>
            {ad.end.mode === 'outro' ? 'Musical ending' : 'Abrupt end'} · {Math.max(0, Math.ceil((ad.end.stop_at_ms - now) / 1000))} s
          </span>
        ) : (
          <span style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            {loopId && (
              <span style={{ color: 'var(--accent-next)' }}>
                ⟲ {ad.sections.find((s) => s.id === loopId)?.label} looping
              </span>
            )}
            <button type="button" className="link-btn rv" onClick={onOpenOrder}>
              <ListOrdered size={11} /> Order ({ad.order.length}/{ad.sections.length})
            </button>
          </span>
        )}
      </div>

      {Object.keys(ad.stems).length > 0 && (
        <div className="stem-chips rv">
          {Object.keys(ad.stems)
            .sort((x, y) => ROLE_ORDER.indexOf(ad.stem_roles?.[x] ?? 'harmony') - ROLE_ORDER.indexOf(ad.stem_roles?.[y] ?? 'harmony'))
            .map((stem) => {
              const muted = Boolean(ad.stem_mutes[stem]);
              const role = ad.stem_roles?.[stem];
              return (
                <button
                  key={stem}
                  type="button"
                  className={`stem-chip ${muted ? 'muted' : ''}`}
                  style={{ borderColor: muted ? undefined : accent }}
                  onClick={() => send({ type: 'adaptive_stem', target, stem, muted: !muted })}
                  title={`${STEM_LABELS[stem] || stem} · role: ${role ? ROLE_LABELS[role] : '–'} · ${muted ? 'muted' : 'playing'}${ad.lead_stem === stem ? ' · main melody stem' : ''}`}
                >
                  {STEM_LABELS[stem] || stem}
                  {role && <span className="stem-role">{ROLE_LABELS[role]}</span>}
                  {ad.lead_stem === stem ? ' ★' : ''}
                </button>
              );
            })}
        </div>
      )}
    </div>
  );
};

/** "⟲ Ezt ismételd": loops the section that is playing right now (seamless, on the section boundary). */
export const LoopCurrentButton: React.FC<{
  adaptive?: AdaptiveState;
  live: boolean;
  send: (p: Record<string, unknown>) => void;
  getServerTimeMs: () => number;
}> = ({ adaptive, live, send, getServerTimeMs }) => {
  const [, setTick] = useState(0);
  useEffect(() => {
    if (!live) return;
    const id = window.setInterval(() => setTick((t) => t + 1), 500);
    return () => window.clearInterval(id);
  }, [live]);
  const loopId = adaptive?.loop_section_id ?? null;
  const current = live && adaptive ? locate(adaptive, getServerTimeMs()).sectionId : null;
  const on = Boolean(loopId);
  const label = !on
    ? '⟲ Loop this'
    : loopId === current
    ? '⟲ Looping ON'
    : `⟲ Looping: ${adaptive?.sections.find((s) => s.id === loopId)?.label ?? ''}`;
  return (
    <button
      type="button"
      className={`btn btn-loop ${on ? 'active' : ''}`}
      disabled={!live}
      title={on ? 'Click: loop off – the song carries on in its usual order' : 'The section playing now repeats seamlessly until you switch it off'}
      onClick={() => send({ type: 'adaptive_loop', target: 'now', section_id: on ? null : current })}
    >
      {!live && <Lock size={12} />} {label}
    </button>
  );
};

interface MasterColumnProps {
  music: DeckTrackItem | null;
  places?: PlacePreset[];
  narrationActive: boolean;
  nowHasContent: boolean;
  className?: string;
  send: (payload: Record<string, unknown>) => void;
}

type FaderKey = keyof MoodValues | 'tempo';

/** B layout right column: narration, place palettes, the five master faders, end menu. */
export const MasterColumn: React.FC<MasterColumnProps> = ({ music, places, narrationActive, nowHasContent, className, send }) => {
  const ad = music?.adaptive;
  const live = Boolean(ad?.enabled && !music?.fading_out && !ad?.end);
  const serverMood = ad ? normalizeMood(ad.mood as unknown as Record<string, number>) : DEFAULT_MOOD;
  const [local, setLocal] = useState<(MoodValues & { tempo: number }) | null>(null);
  const dragging = useRef(false);
  const [endOpen, setEndOpen] = useState(false);
  const endRef = useRef<HTMLDivElement | null>(null);
  const throttled = useThrottledSend((p) => send({ type: 'adaptive_mood', ...p }));

  useEffect(() => {
    if (dragging.current) return;
    setLocal({ ...serverMood, tempo: ad?.tempo ?? 1 });
  }, [serverMood.energy, serverMood.space, serverMood.color, serverMood.focus, ad?.tempo]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!endOpen) return;
    const onDown = (e: PointerEvent) => {
      if (!endRef.current?.contains(e.target as Node)) setEndOpen(false);
    };
    document.addEventListener('pointerdown', onDown);
    return () => document.removeEventListener('pointerdown', onDown);
  }, [endOpen]);

  const values = local || { ...serverMood, tempo: ad?.tempo ?? 1 };
  const set = (patch: Partial<Record<FaderKey, number>>) => {
    setLocal((prev) => ({ ...(prev || values), ...patch }));
    throttled({ target: 'now', ...patch });
  };
  const placeList = places && places.length ? places : FALLBACK_PLACES;
  const near = (a: number | undefined, b: number) => a === undefined || Math.abs(a - b) < 0.02;
  const activePlace = placeList.find(
    (p) => near(p.energy, values.energy) && near(p.space, values.space) && near(p.color, values.color) && near(p.focus, values.focus),
  );
  const atHome = MOOD_AXES.every((a) => Math.abs(values[a.key] - a.home) < 0.005) && Math.abs(values.tempo - 1) < 0.005;
  const [toneLo, toneHi] = (ad?.prefer_tone as number[] | undefined) ?? [0.2, 0.8];
  const toneMode = values.color <= toneLo ? 'minor' : values.color >= toneHi ? 'major' : null;
  const placeMood = (p: PlacePreset) => {
    const patch: Partial<Record<FaderKey, number>> = { space: p.space, color: p.color };
    if (p.energy !== undefined) patch.energy = p.energy;
    if (p.focus !== undefined) patch.focus = p.focus;
    return patch;
  };

  const faders: {
    key: FaderKey;
    label: string;
    title: string;
    min: number;
    max: number;
    reset: number;
    text: string;
    low: string;
    high: string;
    /** Alapállás as a 0…1 position on the fader */
    home: number;
  }[] = [
    ...MOOD_AXES.map((a) => ({
      key: a.key as FaderKey,
      label: a.label,
      title: `${a.label}: ${a.low} ↔ ${a.high} · ${AXIS_HINTS[a.key]} · double click: default`,
      min: 0,
      max: 1,
      reset: DEFAULT_MOOD[a.key],
      text: String(Math.round(values[a.key] * 100)),
      low: a.low,
      high: a.high,
      home: a.home,
    })),
    {
      key: 'tempo',
      label: 'Tempo',
      title: 'Tempo without changing the pitch · middle (default) is 100% · double click: default',
      min: 0.8,
      max: 1.2,
      reset: 1,
      text: `${Math.round(values.tempo * 100)}%`,
      low: 'slower',
      high: 'faster',
      home: 0.5,
    },
  ];
  const resetAll = () => {
    const patch: Partial<Record<FaderKey, number>> = { tempo: 1 };
    for (const a of MOOD_AXES) patch[a.key as FaderKey] = a.home;
    set(patch);
  };

  return (
    <aside className={`panel-card master-col ${className || ''}`}>
      <div className="col-title">MASTER</div>
      <button
        type="button"
        className={`btn btn-narration master-narr ${narrationActive ? 'active' : ''}`}
        onClick={() => send({ type: 'update_ducking', narration_active: !narrationActive })}
        title="During narration, music and ambience softly duck over 3 s"
      >
        <Mic size={15} /> {narrationActive ? 'Narration ON' : 'Narration'}
      </button>

      <div className="master-sub">Place palettes</div>
      <div className="place-grid">
        {placeList.map((p) => (
          <button
            key={p.id}
            type="button"
            className={`place-btn ${activePlace?.id === p.id ? 'active' : ''}`}
            disabled={!live}
            title={MOOD_AXES.map((a) => {
              const v = placeMood(p)[a.key as FaderKey];
              return v === undefined ? null : `${a.label} ${Math.round(v * 100)}`;
            })
              .filter(Boolean)
              .join(' · ')}
            onClick={() => set(placeMood(p))}
          >
            {p.name}
          </button>
        ))}
      </div>

      <div className="master-faders">
        {faders.map((f) => (
          <label key={f.key} className="vfader" title={f.title}>
            <span className="vfader-val">{f.text}</span>
            <span className="vfader-end">{f.high}</span>
            <span className="vfader-track">
              <input
                type="range"
                className="vfader-input"
                min={f.min}
                max={f.max}
                step={0.01}
                value={values[f.key]}
                disabled={!live}
                onPointerDown={() => (dragging.current = true)}
                onPointerUp={() => (dragging.current = false)}
                onChange={(e) => set({ [f.key]: Number(e.target.value) })}
                onDoubleClick={() => set({ [f.key]: f.reset })}
              />
              {/* Alapállás marker: a tick at the edge, or a two-way mark in the middle */}
              <i
                className={`vfader-home ${f.home > 0 && f.home < 1 ? 'mid' : f.home >= 1 ? 'top' : 'bottom'}`}
                style={{ bottom: `calc(8px + (100% - 16px) * ${f.home})` }}
                title="Default: the original song"
              >
                {f.home > 0 && f.home < 1 ? '⇕' : '◂'}
              </i>
              {f.key === 'color' &&
                [toneLo, toneHi].map((t, i) => (
                  <i
                    key={i}
                    className="vfader-limit"
                    style={{ bottom: `calc(8px + (100% - 16px) * ${t})` }}
                    title={i === 0 ? 'Below this, minor sections are preferred' : 'Above this, major sections are preferred'}
                  />
                ))}
            </span>
            <span className="vfader-end">{f.low}</span>
            <span className={`vfader-label ${f.key === 'energy' ? 'primary' : ''}`}>{f.label}</span>
            {f.key === 'color' && <span className={`vfader-badge ${toneMode ? 'on' : ''}`}>{toneMode ? `${toneMode} sections` : ' '}</span>}
          </label>
        ))}
      </div>
      <button
        type="button"
        className={`btn btn-home ${atHome ? 'is-home' : ''}`}
        disabled={!live || atHome}
        title="All faders back to default: the original song plays exactly as it is"
        onClick={resetAll}
      >
        <RotateCcw size={14} /> Default {atHome ? '· original song' : ''}
      </button>
      {!live && <div className="master-hint">{music ? 'Mood works on an analysed song on the Now deck' : 'No music on the Now deck'}</div>}

      <div ref={endRef} style={{ position: 'relative', marginTop: 'auto' }}>
        <button type="button" className="btn btn-end" onClick={() => setEndOpen((o) => !o)}>
          End ▾
        </button>
        {endOpen && (
          <div className="end-menu">
            <button
              type="button"
              className="btn"
              disabled={!nowHasContent}
              onClick={() => {
                setEndOpen(false);
                send({ type: 'fade_out_now', fade_ms: 3000 });
              }}
            >
              <VolumeX size={14} /> Fade out (3 s)
            </button>
            <button
              type="button"
              className="btn"
              disabled={!live}
              title="At the next bar line, crossfade to the outro, then stop at the end of the song"
              onClick={() => {
                setEndOpen(false);
                send({ type: 'end_music', mode: 'outro' });
              }}
            >
              Musical ending (outro) {!live && <Lock size={12} />}
            </button>
            <button
              type="button"
              className="btn"
              disabled={!live}
              title="At the next bar line, jump to the song's last bars with a short fade"
              onClick={() => {
                setEndOpen(false);
                send({ type: 'end_music', mode: 'abrupt' });
              }}
            >
              Abrupt end {!live && <Lock size={12} />}
            </button>
          </div>
        )}
      </div>
    </aside>
  );
};

interface SectionOrderModalProps {
  adaptive: AdaptiveState;
  onClose: () => void;
  onSave: (order: string[]) => void;
}

export const SectionOrderModal: React.FC<SectionOrderModalProps> = ({ adaptive, onClose, onSave }) => {
  const [order, setOrder] = useState<string[]>(adaptive.order);
  const byId = new Map(adaptive.sections.map((s) => [s.id, s]));

  const move = (idx: number, dir: -1 | 1) => {
    const next = [...order];
    const j = idx + dir;
    if (j < 0 || j >= next.length) return;
    [next[idx], next[j]] = [next[j], next[idx]];
    setOrder(next);
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 520 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <h3 style={{ margin: 0, fontFamily: 'var(--font-serif)', display: 'flex', alignItems: 'center', gap: 8 }}>
            <ListOrdered size={18} /> Section order
          </h3>
          <button type="button" className="icon-mini-btn" onClick={onClose}><X size={14} /></button>
        </div>
        <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
          Playback follows this order and wraps around at the end. The change takes effect at the next section boundary,
          and the current section plays to its end undisturbed.
        </div>

        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <button type="button" className="btn" onClick={() => setOrder(adaptive.sections.map((s) => s.id))}>
            <RotateCcw size={12} /> Original
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => {
              const loopable = adaptive.sections.filter((s) => s.loopable && !['intro', 'outro', 'csend', 'silence'].includes(s.label.toLowerCase()));
              if (loopable.length) setOrder(loopable.map((s) => s.id));
            }}
          >
            <Repeat size={12} /> Loopable only
          </button>
        </div>

        <div className="order-list">
          {order.map((id, idx) => {
            const s = byId.get(id);
            if (!s) return null;
            return (
              <div key={`${id}-${idx}`} className="order-row">
                <span className="order-idx">{idx + 1}.</span>
                <span style={{ flex: 1 }}>
                  <strong>{s.label}</strong>{' '}
                  <span style={{ color: 'var(--text-muted)', fontSize: 11 }}>{fmt(s.start)}–{fmt(s.end)}</span>
                </span>
                <button type="button" className="icon-mini-btn" title="Loop only this" onClick={() => setOrder([id])}>
                  <Repeat size={11} />
                </button>
                <button type="button" className="icon-mini-btn" onClick={() => move(idx, -1)} disabled={idx === 0}><ArrowUp size={11} /></button>
                <button type="button" className="icon-mini-btn" onClick={() => move(idx, 1)} disabled={idx === order.length - 1}><ArrowDown size={11} /></button>
                <button
                  type="button"
                  className="icon-mini-btn"
                  onClick={() => setOrder(order.filter((_, k) => k !== idx))}
                  disabled={order.length <= 1}
                >
                  <Trash2 size={11} />
                </button>
              </div>
            );
          })}
        </div>

        <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>Add to the end:</div>
        <div className="section-pills">
          {adaptive.sections.map((s) => (
            <button key={s.id} type="button" className="section-pill" style={{ cursor: 'pointer' }} onClick={() => setOrder([...order, s.id])}>
              + {s.label} <span style={{ color: 'var(--text-muted)' }}>{fmt(s.start)}</span>
            </button>
          ))}
        </div>

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="button" className="btn btn-now" onClick={() => onSave(order)} disabled={order.length === 0}>
            Apply order
          </button>
        </div>
      </div>
    </div>
  );
};
