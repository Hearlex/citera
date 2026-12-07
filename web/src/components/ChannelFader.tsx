import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Sliders, Trash2, Volume2, VolumeX } from 'lucide-react';

interface ChannelFaderProps {
  label: string;
  volume: number;
  muted: boolean;
  fadeMs: number;
  fadingOut?: boolean;
  accentColor: string;
  badge?: string;
  onChangeVolume: (vol: number) => void;
  onToggleMute: () => void;
  onChangeFadeMs: (ms: number) => void;
  onRemove: (fadeMs: number) => void;
}

export const ChannelFader: React.FC<ChannelFaderProps> = ({
  label,
  volume,
  muted,
  fadeMs,
  fadingOut,
  accentColor,
  badge,
  onChangeVolume,
  onToggleMute,
  onChangeFadeMs,
  onRemove,
}) => {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const menuBtnRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const [menuPos, setMenuPos] = useState<{ left: number; top: number } | null>(null);

  // The menu lives in a portal (fixed position) so scrolling / overflow:hidden parents cannot clip it.
  useLayoutEffect(() => {
    if (!menuOpen) {
      setMenuPos(null);
      return;
    }
    const place = () => {
      const btn = menuBtnRef.current?.getBoundingClientRect();
      const menu = menuRef.current?.getBoundingClientRect();
      if (!btn) return;
      const w = menu?.width ?? 144;
      const h = menu?.height ?? 160;
      const margin = 8;
      let left = btn.left + btn.width / 2 - w / 2;
      left = Math.max(margin, Math.min(window.innerWidth - w - margin, left));
      let top = btn.top - h - 6;
      if (top < margin) top = Math.min(window.innerHeight - h - margin, btn.bottom + 6);
      setMenuPos({ left, top });
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [menuOpen]);

  useEffect(() => {
    if (!menuOpen) return;
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node;
      if (menuRef.current?.contains(t) || menuBtnRef.current?.contains(t)) return;
      setMenuOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setMenuOpen(false);
    document.addEventListener('pointerdown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [menuOpen]);

  const updateFromClientY = (clientY: number) => {
    const el = trackRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const ratio = 1 - (clientY - rect.top) / rect.height;
    const clamped = Math.max(0, Math.min(1, ratio));
    onChangeVolume(Math.round(clamped * 100) / 100);
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    updateFromClientY(e.clientY);
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.buttons !== 1 && e.pointerType === 'mouse') return;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      updateFromClientY(e.clientY);
    }
  };

  const pct = Math.round(volume * 100);

  return (
    <div className="fader-strip" style={{ opacity: fadingOut ? 0.5 : 1 }}>
      <span className="fader-pct">{muted ? 'MUTE' : `${pct}%`}</span>

      <div
        ref={trackRef}
        className="fader-track-wrap"
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        title={`${label}: ${pct}%`}
      >
        <div
          className="fader-fill"
          style={{
            height: `${muted ? 0 : pct}%`,
            background: accentColor,
            opacity: muted ? 0.3 : 1,
          }}
        />
      </div>

      <div className="fader-label" title={label}>
        {label} {badge || ''}
      </div>

      <div className="fader-actions rv">
        <button
          type="button"
          className={`icon-mini-btn ${muted ? 'active' : ''}`}
          onClick={onToggleMute}
          title={muted ? 'Unmute' : 'Mute'}
        >
          {muted ? <VolumeX size={12} /> : <Volume2 size={12} />}
        </button>
        <button
          type="button"
          ref={menuBtnRef}
          className="icon-mini-btn"
          onClick={() => setMenuOpen((o) => !o)}
          title="Fade time and removal"
        >
          <Sliders size={12} />
        </button>
      </div>

      {menuOpen && createPortal(
        <div
          ref={menuRef}
          style={{
            position: 'fixed',
            left: menuPos?.left ?? -9999,
            top: menuPos?.top ?? -9999,
            zIndex: 200,
            background: 'var(--bg-panel)',
            border: '1px solid var(--border-strong)',
            borderRadius: 10,
            padding: 8,
            width: 144,
            display: 'flex',
            flexDirection: 'column',
            gap: 6,
            boxShadow: '0 8px 24px rgba(0,0,0,0.55)',
          }}
        >
          <div style={{ fontSize: 11, color: 'var(--text-secondary)', fontWeight: 600 }}>Fade time</div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 4 }}>
            {[500, 2000, 5000, 10000].map((ms) => (
              <button
                key={ms}
                type="button"
                className={`btn ${fadeMs === ms ? 'btn-now' : ''}`}
                style={{ padding: '3px 6px', fontSize: 11 }}
                onClick={() => onChangeFadeMs(ms)}
              >
                {ms < 1000 ? `${ms / 1000}s` : `${ms / 1000} mp`}
              </button>
            ))}
          </div>
          <button
            type="button"
            className="btn btn-danger"
            style={{ padding: '4px 6px', fontSize: 11 }}
            onClick={() => {
              setMenuOpen(false);
              onRemove(fadeMs);
            }}
          >
            <Trash2 size={12} /> Fade out / Remove
          </button>
          <button
            type="button"
            className="btn"
            style={{ padding: '3px 6px', fontSize: 11 }}
            onClick={() => setMenuOpen(false)}
          >
            Close
          </button>
        </div>,
        document.body,
      )}
    </div>
  );
};
