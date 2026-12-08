import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Merge,
  Play,
  Plus,
  RefreshCw,
  Repeat,
  Scissors,
  Square,
  Tag,
  X,
} from 'lucide-react';
import { ROLE_LABELS, STEM_LABELS } from '../types';
import type { SectionItem, StemRole, Track, TrackAnalysis } from '../types';
import { fetchTrackAnalysis, triggerSamRefine, triggerSplitOther, triggerTrackAnalysis, updateTrackAnalysis } from '../sync/api';

const STEP_LABELS: Record<string, string> = {
  '': 'Waiting',
  várakozik: 'Queued...',
  queued: 'Queued...',
  stems: 'Stem separation (BS-RoFormer-SW · 6 stems)',
  beats: 'Detecting beats and BPM (Beat This!)',
  sections: 'Finding section boundaries (SongFormer)',
  tagging: 'Style and mood tagging (MAEST + Music2Emo)',
  sam: 'Orchestral stems (SAM Audio)',
  split: 'Splitting the Other stem (percussion / low / mid / high)',
  done: 'Analysis done',
  error: 'Something went wrong',
};


const SAM_STATUS_LABELS: Record<string, string> = {
  none: 'not run',
  pending: 'queued (runs after every song has its basic analysis)',
  skipped: 'not needed (the “other” stem is not dominant)',
  unavailable: 'SAM Audio model not available',
  done: 'done',
  no_match: 'ran, found no separate instrument group',
  off: 'off (BS-Roformer stems only)',
};

const SECTION_COLORS = [
  'rgba(223, 164, 70, 0.35)',
  'rgba(108, 194, 168, 0.35)',
  'rgba(154, 184, 217, 0.35)',
  'rgba(217, 132, 95, 0.35)',
  'rgba(176, 146, 214, 0.35)',
];

function fmtTime(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  const d = Math.floor((sec % 1) * 10);
  return `${m}:${String(s).padStart(2, '0')}.${d}`;
}

interface AnalysisEditorModalProps {
  sessionCode: string;
  track: Track;
  onClose: () => void;
  onSaved: () => void;
}

export const AnalysisEditorModal: React.FC<AnalysisEditorModalProps> = ({
  sessionCode,
  track,
  onClose,
  onSaved,
}) => {
  const [analysis, setAnalysis] = useState<TrackAnalysis | null>(null);
  const [sections, setSections] = useState<SectionItem[]>([]);
  const [tags, setTags] = useState<string[]>(track.tags);
  const [newTag, setNewTag] = useState('');
  const [bpmInput, setBpmInput] = useState<string>('');
  const [snapToBeats, setSnapToBeats] = useState(true);
  const [selectedIdx, setSelectedIdx] = useState<number>(0);
  const [busy, setBusy] = useState(false);
  const [samBusy, setSamBusy] = useState(false);
  const [splitBusy, setSplitBusy] = useState(false);
  const [roles, setRoles] = useState<Record<string, StemRole>>({});
  const [previewPlaying, setPreviewPlaying] = useState(false);

  const timelineRef = useRef<HTMLDivElement | null>(null);
  const draggingBoundaryRef = useRef<number | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  const loadData = () => {
    fetchTrackAnalysis(sessionCode, track.id)
      .then((data) => {
        setAnalysis(data);
        setSections(data.sections || []);
        setBpmInput(data.bpm ? String(data.bpm) : '');
        setRoles(data.stem_roles || {});
      })
      .catch(() => undefined);
  };

  useEffect(() => {
    loadData();
  }, [sessionCode, track.id, track.analysis_status, track.analysis_progress]);

  useEffect(() => {
    setTags(track.tags);
  }, [track.tags]);

  useEffect(() => {
    return () => {
      if (audioRef.current) {
        audioRef.current.pause();
        audioRef.current = null;
      }
    };
  }, []);

  const totalDurSec = useMemo(() => {
    if (sections.length > 0) return Math.max(1, sections[sections.length - 1].end);
    return Math.max(1, (track.duration_ms || 1000) / 1000);
  }, [sections, track.duration_ms]);

  const snapIfNeeded = (rawSec: number): number => {
    if (!snapToBeats || !analysis) return Math.round(rawSec * 100) / 100;
    const grid = analysis.downbeats.length > 0 ? analysis.downbeats : analysis.beats;
    if (grid.length === 0) return Math.round(rawSec * 100) / 100;
    let best = rawSec;
    let bestDist = 1.2;
    for (const b of grid) {
      const dist = Math.abs(b - rawSec);
      if (dist < bestDist) {
        bestDist = dist;
        best = b;
      }
    }
    return Math.round(best * 1000) / 1000;
  };

  const handleTimelinePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const idx = draggingBoundaryRef.current;
    if (idx === null || !timelineRef.current) return;
    const rect = timelineRef.current.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const rawTime = ratio * totalDurSec;

    setSections((prev) => {
      if (idx < 0 || idx >= prev.length - 1) return prev;
      const minStart = prev[idx].start + 0.8;
      const maxEnd = prev[idx + 1].end - 0.8;
      if (maxEnd <= minStart) return prev;
      const snapped = snapIfNeeded(rawTime);
      const clamped = Math.max(minStart, Math.min(maxEnd, snapped));
      const next = prev.map((s) => ({ ...s }));
      next[idx].end = clamped;
      next[idx + 1].start = clamped;
      return next;
    });
  };

  const stopPreview = () => {
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current = null;
    }
    setPreviewPlaying(false);
  };

  const playSectionPreview = (sec: SectionItem) => {
    stopPreview();
    const audio = new Audio(track.audio_url);
    audio.currentTime = Math.max(0, sec.start);
    audio.ontimeupdate = () => {
      if (audio.currentTime >= sec.end) {
        if (sec.loopable) {
          audio.currentTime = sec.start;
        } else {
          stopPreview();
        }
      }
    };
    audio.onended = () => setPreviewPlaying(false);
    audioRef.current = audio;
    void audio.play();
    setPreviewPlaying(true);
  };

  const handleAddTag = (raw: string) => {
    const clean = raw.trim().toLowerCase();
    if (!clean || tags.includes(clean)) return;
    setTags((prev) => [...prev, clean]);
    setNewTag('');
  };

  const handleSave = async () => {
    setBusy(true);
    try {
      await updateTrackAnalysis(sessionCode, track.id, {
        sections,
        bpm: bpmInput ? Number(bpmInput) : undefined,
        tags,
        snap_to_beats: false,
        stem_roles: roles,
      });
      onSaved();
      onClose();
    } finally {
      setBusy(false);
    }
  };

  const handleStartAnalysis = async () => {
    setBusy(true);
    try {
      await triggerTrackAnalysis(sessionCode, track.id);
      onSaved();
    } finally {
      setBusy(false);
    }
  };

  const aiSuggestedTags = useMemo(() => {
    if (!analysis) return [];
    const all = [
      ...(analysis.style_tags || []),
      ...(analysis.mood_tags || []),
      ...(analysis.instrument_tags || []),
    ];
    return [...new Set(all)].filter((t) => !tags.includes(t));
  }, [analysis, tags]);

  const currentSec = sections[selectedIdx] || null;
  const isRunning = track.analysis_status === 'pending' || track.analysis_status === 'analyzing';

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-card"
        style={{ maxWidth: 820 }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
          <div>
            <h3 style={{ margin: 0, fontFamily: 'var(--font-serif)', display: 'flex', alignItems: 'center', gap: 8 }}>
              <Activity size={18} color="var(--accent-now)" />
              {track.title} · AI analysis and section timeline
            </h3>
            <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 2 }}>
              Duration: {fmtTime(totalDurSec)}
              {analysis?.bpm ? ` · ${analysis.bpm} BPM` : ''}
              {analysis?.analysis_time_sec ? ` · Processed in ${analysis.analysis_time_sec} s` : ''}
            </div>
          </div>

          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <button
              type="button"
              className="btn btn-now"
              disabled={busy || isRunning}
              onClick={handleStartAnalysis}
            >
              <RefreshCw size={14} />
              {isRunning
                ? 'Analysing...'
                : track.analysis_status === 'ready'
                ? 'Re-analyse'
                : 'Start AI analysis'}
            </button>
            <button type="button" className="icon-mini-btn" onClick={onClose}>
              <X size={14} />
            </button>
          </div>
        </div>

        {/* Live Progress */}
        {(isRunning || track.analysis_status === 'error') && (
          <div
            style={{
              background: 'var(--bg-card)',
              border: '1px solid var(--border-subtle)',
              borderRadius: 10,
              padding: 10,
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, marginBottom: 6 }}>
              <span>
                {STEP_LABELS[track.analysis_step || ''] || track.analysis_step || 'Processing...'}
              </span>
              <strong>{track.analysis_progress || 0}%</strong>
            </div>
            <div className="mood-bar" style={{ height: 6 }}>
              <span style={{ width: `${track.analysis_progress || 0}%` }} />
            </div>
            {track.analysis_error && (
              <div style={{ color: 'var(--danger)', fontSize: 12, marginTop: 6 }}>
                Hiba: {track.analysis_error}
              </div>
            )}
          </div>
        )}

        {/* Interactive Section Timeline */}
        <div
          style={{
            background: 'var(--bg-card)',
            border: '1px solid var(--border-subtle)',
            borderRadius: 12,
            padding: 12,
            display: 'flex',
            flexDirection: 'column',
            gap: 10,
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
            <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-secondary)' }}>
              SECTION TIMELINE (drag the boundaries!)
            </span>
            <div style={{ display: 'flex', gap: 12, alignItems: 'center', fontSize: 12 }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: 5, cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={snapToBeats}
                  onChange={(e) => setSnapToBeats(e.target.checked)}
                />
                Snap to beats
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                <span>BPM:</span>
                <input
                  className="input-control"
                  style={{ width: 68, padding: '3px 6px', fontSize: 12 }}
                  value={bpmInput}
                  onChange={(e) => setBpmInput(e.target.value)}
                />
              </label>
            </div>
          </div>

          {sections.length === 0 ? (
            <div style={{ fontSize: 12, color: 'var(--text-muted)', padding: '12px 0' }}>
              No section boundaries yet. Start the AI analysis above, or create a basic section:
              <button
                type="button"
                className="btn"
                style={{ marginLeft: 10, padding: '4px 8px', fontSize: 11 }}
                onClick={() =>
                  setSections([
                    {
                      id: 'sec_0',
                      label: 'Verse',
                      raw_label: 'verse',
                      start: 0,
                      end: Math.round(totalDurSec * 100) / 100,
                      loopable: true,
                    },
                  ])
                }
              >
                + Alapszakasz
              </button>
            </div>
          ) : (
            <>
              <div
                ref={timelineRef}
                style={{
                  position: 'relative',
                  height: 58,
                  background: 'var(--bg-input)',
                  borderRadius: 10,
                  border: '1px solid var(--border-subtle)',
                  overflow: 'hidden',
                  userSelect: 'none',
                  touchAction: 'none',
                }}
                onPointerMove={handleTimelinePointerMove}
                onPointerUp={() => {
                  draggingBoundaryRef.current = null;
                }}
                onPointerLeave={() => {
                  draggingBoundaryRef.current = null;
                }}
              >
                {/* Downbeat tick markers */}
                {(analysis?.downbeats || []).map((db, idx) => (
                  <div
                    key={idx}
                    style={{
                      position: 'absolute',
                      left: `${(db / totalDurSec) * 100}%`,
                      top: 0,
                      bottom: 0,
                      width: 1,
                      background: 'rgba(255,255,255,0.08)',
                      pointerEvents: 'none',
                    }}
                  />
                ))}

                {/* Section blocks */}
                {sections.map((sec, idx) => {
                  const leftPct = (sec.start / totalDurSec) * 100;
                  const widthPct = ((sec.end - sec.start) / totalDurSec) * 100;
                  const isSel = idx === selectedIdx;
                  return (
                    <React.Fragment key={sec.id}>
                      <div
                        onClick={() => setSelectedIdx(idx)}
                        style={{
                          position: 'absolute',
                          left: `${leftPct}%`,
                          width: `${widthPct}%`,
                          top: 2,
                          bottom: 2,
                          background: SECTION_COLORS[idx % SECTION_COLORS.length],
                          border: isSel ? '2px solid var(--accent-now)' : '1px solid rgba(255,255,255,0.14)',
                          borderRadius: 6,
                          padding: '4px 6px',
                          cursor: 'pointer',
                          overflow: 'hidden',
                          display: 'flex',
                          flexDirection: 'column',
                          justifyContent: 'space-between',
                        }}
                      >
                        <div style={{ fontSize: 11, fontWeight: 700, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                          {sec.label} {sec.loopable ? '↻' : ''}
                        </div>
                        <div style={{ fontSize: 10, color: 'var(--text-secondary)' }}>
                          {fmtTime(sec.start)}
                        </div>
                      </div>

                      {idx < sections.length - 1 && (
                        <div
                          onPointerDown={(e) => {
                            e.stopPropagation();
                            e.currentTarget.parentElement?.setPointerCapture(e.pointerId);
                            draggingBoundaryRef.current = idx;
                          }}
                          title="Drag boundary"
                          style={{
                            position: 'absolute',
                            left: `calc(${((sec.end / totalDurSec) * 100)}% - 5px)`,
                            top: 0,
                            bottom: 0,
                            width: 10,
                            cursor: 'ew-resize',
                            zIndex: 10,
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                          }}
                        >
                          <div style={{ width: 3, height: 28, borderRadius: 2, background: 'var(--text-primary)' }} />
                        </div>
                      )}
                    </React.Fragment>
                  );
                })}
              </div>

              {/* Selected Section Controls */}
              {currentSec && (
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', fontSize: 12 }}>
                  <select
                    className="select-control"
                    value={currentSec.label}
                    onChange={(e) => {
                      const val = e.target.value;
                      setSections((prev) =>
                        prev.map((s, i) => (i === selectedIdx ? { ...s, label: val, raw_label: val.toLowerCase() } : s)),
                      );
                    }}
                  >
                    {['Intro', 'Verse', 'Chorus', 'Bridge', 'Outro', 'Instrumental', 'Solo'].map((lbl) => (
                      <option key={lbl} value={lbl}>{lbl}</option>
                    ))}
                    {!['Intro', 'Verse', 'Chorus', 'Bridge', 'Outro', 'Instrumental', 'Solo'].includes(currentSec.label) && (
                      <option value={currentSec.label}>{currentSec.label}</option>
                    )}
                  </select>

                  <input
                    className="input-control"
                    style={{ width: 130 }}
                    value={currentSec.label}
                    onChange={(e) => {
                      const val = e.target.value;
                      setSections((prev) =>
                        prev.map((s, i) => (i === selectedIdx ? { ...s, label: val } : s)),
                      );
                    }}
                  />

                  <button
                    type="button"
                    className={`btn ${currentSec.loopable ? 'btn-now' : ''}`}
                    style={{ padding: '5px 9px', fontSize: 12 }}
                    onClick={() =>
                      setSections((prev) =>
                        prev.map((s, i) => (i === selectedIdx ? { ...s, loopable: !s.loopable } : s)),
                      )
                    }
                  >
                    <Repeat size={13} /> Loopable
                  </button>

                  <button
                    type="button"
                    className="btn"
                    style={{ padding: '5px 9px', fontSize: 12 }}
                    onClick={() => (previewPlaying ? stopPreview() : playSectionPreview(currentSec))}
                  >
                    {previewPlaying ? <Square size={12} /> : <Play size={12} />}
                    {previewPlaying ? 'Stop' : 'Preview'}
                  </button>

                  <button
                    type="button"
                    className="btn"
                    style={{ padding: '5px 9px', fontSize: 12 }}
                    onClick={() => {
                      if (currentSec.end - currentSec.start < 2.0) return;
                      const mid = snapIfNeeded((currentSec.start + currentSec.end) / 2);
                      const copy = [...sections];
                      copy.splice(
                        selectedIdx,
                        1,
                        { ...currentSec, end: mid },
                        {
                          id: `sec_${Date.now()}`,
                          label: currentSec.label,
                          raw_label: currentSec.raw_label,
                          start: mid,
                          end: currentSec.end,
                          loopable: currentSec.loopable,
                        },
                      );
                      setSections(copy);
                    }}
                    title="Split the section in the middle"
                  >
                    <Scissors size={12} /> Split
                  </button>

                  {selectedIdx < sections.length - 1 && (
                    <button
                      type="button"
                      className="btn"
                      style={{ padding: '5px 9px', fontSize: 12 }}
                      onClick={() => {
                        const copy = [...sections];
                        copy[selectedIdx] = { ...currentSec, end: copy[selectedIdx + 1].end };
                        copy.splice(selectedIdx + 1, 1);
                        setSections(copy);
                      }}
                      title="Merge with the next section"
                    >
                      <Merge size={12} /> Merge
                    </button>
                  )}

                  <span style={{ color: 'var(--text-muted)', marginLeft: 'auto' }}>
                    {fmtTime(currentSec.start)} – {fmtTime(currentSec.end)}
                  </span>
                </div>
              )}
            </>
          )}
        </div>

        {/* Tag Editor & Mood */}
        <div
          style={{
            background: 'var(--bg-card)',
            border: '1px solid var(--border-subtle)',
            borderRadius: 12,
            padding: 12,
            display: 'flex',
            flexDirection: 'column',
            gap: 8,
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-secondary)', display: 'flex', alignItems: 'center', gap: 6 }}>
              <Tag size={13} /> TAG EDITOR
            </span>
            {analysis?.valence != null && analysis?.arousal != null && (
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                Valencia: {Math.round(analysis.valence * 100)}% · Arousal: {Math.round(analysis.arousal * 100)}%
              </span>
            )}
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {tags.map((tg) => (
              <span
                key={tg}
                className="tag-pill active"
                style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
              >
                {tg}
                <X
                  size={11}
                  style={{ cursor: 'pointer' }}
                  onClick={() => setTags((prev) => prev.filter((t) => t !== tg))}
                />
              </span>
            ))}
          </div>

          <div style={{ display: 'flex', gap: 8 }}>
            <input
              className="input-control"
              style={{ flex: 1 }}
              placeholder="New custom tag (e.g. Vahan, battle)..."
              value={newTag}
              onChange={(e) => setNewTag(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  handleAddTag(newTag);
                }
              }}
            />
            <button type="button" className="btn" onClick={() => handleAddTag(newTag)}>
              <Plus size={14} /> Add
            </button>
          </div>

          {aiSuggestedTags.length > 0 && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, alignItems: 'center' }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>AI-javaslatok:</span>
              {aiSuggestedTags.map((tg) => (
                <button
                  key={tg}
                  type="button"
                  className="tag-pill"
                  onClick={() => handleAddTag(tg)}
                >
                  + {tg}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Separated Stems Summary */}
        {analysis && Object.keys(analysis.stems || {}).length > 0 && (
          <div
            style={{
              background: 'var(--bg-card)',
              border: '1px solid var(--border-subtle)',
              borderRadius: 12,
              padding: 12,
            }}
          >
            <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-secondary)', marginBottom: 8 }}>
              SEPARATED STEMS ({Object.keys(analysis.stems).length} stems · for adaptive mixing)
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, fontSize: 11, color: 'var(--text-muted)', marginBottom: 8 }}>
              <span title={analysis.sam_error || undefined}>
                SAM Audio (strings / brass / choir / woodwinds): {SAM_STATUS_LABELS[analysis.sam_status || 'none'] || analysis.sam_status}
              </span>
              <button
                type="button"
                className="btn"
                style={{ padding: '3px 8px', fontSize: 11 }}
                disabled={samBusy}
                onClick={async () => {
                  setSamBusy(true);
                  try {
                    const res = await triggerSamRefine(sessionCode, track.id);
                    setAnalysis((prev) => (prev ? { ...prev, stems: res.stems, sam_status: res.sam_status as TrackAnalysis['sam_status'], sam_error: res.sam_error } : prev));
                    onSaved();
                  } finally {
                    setSamBusy(false);
                  }
                }}
              >
                {samBusy ? 'SAM running...' : 'Run SAM'}
              </button>
            </div>
            {'other' in analysis.stems && (
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, fontSize: 11, color: 'var(--text-muted)', marginBottom: 8 }}>
                <span>
                  Splits the “Other” stem without a model into percussion / low / mid / high parts – for unusual instrumentation
                  it gives more layers to work with.
                </span>
                <button
                  type="button"
                  className="btn"
                  style={{ padding: '3px 8px', fontSize: 11, whiteSpace: 'nowrap' }}
                  disabled={splitBusy}
                  onClick={async () => {
                    setSplitBusy(true);
                    try {
                      const res = await triggerSplitOther(sessionCode, track.id);
                      setAnalysis((prev) =>
                        prev
                          ? { ...prev, stems: res.stems, stem_energies: res.stem_energies, split_status: res.split_status as TrackAnalysis['split_status'] }
                          : prev,
                      );
                      setRoles(res.stem_roles as Record<string, StemRole>);
                      onSaved();
                    } finally {
                      setSplitBusy(false);
                    }
                  }}
                >
                  {splitBusy ? 'Splitting (~1 min)...' : 'Split the Other stem'}
                </button>
              </div>
            )}
            <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 8 }}>
              The mood faders act on each stem's <strong>role</strong>: Energy lowers Rhythm and Low first, then the busiest stems ·
              Focus moves the Melody forward or back · the other roles follow the song's own balance.
              If the suggested role does not fit the sound, change it.
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))', gap: 8 }}>
              {Object.entries(analysis.stems).map(([stemKey, url]) => {
                const energyPct = Math.min(100, Math.round((analysis.stem_energies?.[stemKey] || 0) * 220));
                return (
                  <div
                    key={stemKey}
                    style={{
                      background: 'var(--bg-input)',
                      border: '1px solid var(--border-subtle)',
                      borderRadius: 8,
                      padding: 8,
                      fontSize: 11,
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                      <strong>{STEM_LABELS[stemKey] || stemKey}</strong>
                      <a href={url} target="_blank" rel="noreferrer" style={{ color: 'var(--accent-next)' }}>
                        .ogg
                      </a>
                    </div>
                    <div className="mood-bar">
                      <span style={{ width: `${energyPct}%`, background: 'var(--accent-next)' }} />
                    </div>
                    <select
                      className="select-control"
                      style={{ width: '100%', marginTop: 6, fontSize: 11, padding: '2px 4px' }}
                      value={roles[stemKey] || 'harmony'}
                      onChange={(e) => setRoles((prev) => ({ ...prev, [stemKey]: e.target.value as StemRole }))}
                      title="Musical role"
                    >
                      {(Object.keys(ROLE_LABELS) as StemRole[]).map((r) => (
                        <option key={r} value={r}>{ROLE_LABELS[r]}</option>
                      ))}
                    </select>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="button" className="btn btn-now" disabled={busy} onClick={handleSave}>
            Save changes
          </button>
        </div>
      </div>
    </div>
  );
};
