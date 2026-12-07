// Phase 3 – deterministic adaptive-music sequencer.
// Mirror of backend/adaptive.py: every speaker derives the same playback runs
// from the server-authored epochs, so no position data needs to be streamed.
import type { AdaptiveEpoch, AdaptiveSection, AdaptiveState } from '../types';

const EPS = 1e-3;

export type BoundaryKind = 'start' | 'epoch' | 'jump' | 'loop' | 'final';

export interface PlaybackRun {
  /** Stable id: epoch start + run index inside the epoch. */
  key: string;
  startMs: number;
  endMs: number;
  /** Buffer position (seconds) at startMs. */
  posStart: number;
  /** Buffer position (seconds) at endMs. */
  posEnd: number;
  rate: number;
  startKind: BoundaryKind;
  endKind: BoundaryKind;
}

function sectionMap(ad: AdaptiveState): Map<string, AdaptiveSection> {
  return new Map(ad.sections.map((s) => [s.id, s]));
}

export function nextSectionId(
  ad: AdaptiveState,
  secs: Map<string, AdaptiveSection>,
  current: string,
  order?: string[],
  loop?: string | null,
): string {
  if (loop && loop === current && secs.has(loop)) return current; // section loop
  let ord = (order ?? ad.order).filter((id) => secs.has(id));
  if (ord.length === 0) ord = [ad.sections[0].id];
  const idx = ord.indexOf(current);
  return idx >= 0 ? ord[(idx + 1) % ord.length] : ord[0];
}

export function locate(ad: AdaptiveState, tMs: number): { sectionId: string; pos: number; rate: number; ended: boolean } {
  const secs = sectionMap(ad);
  let ep: AdaptiveEpoch = ad.epochs[0];
  for (const e of ad.epochs) {
    if (e.from_ms <= tMs) ep = e;
    else break;
  }
  let sid = ep.section_id;
  let pos = ep.pos;
  const rate = ep.rate;
  if (tMs <= ep.from_ms) return { sectionId: sid, pos, rate, ended: false };
  let remaining = ((tMs - ep.from_ms) / 1000) * rate;
  for (let guard = 0; guard < 100000; guard++) {
    const sec = secs.get(sid) ?? ad.sections[0];
    const left = sec.end - pos;
    if (remaining < left - 1e-9) return { sectionId: sid, pos: pos + remaining, rate, ended: false };
    if (ep.final) return { sectionId: sid, pos: sec.end, rate, ended: true };
    remaining -= Math.max(left, 0);
    sid = nextSectionId(ad, secs, sid, ep.order, ep.loop);
    pos = secs.get(sid)!.start;
  }
  return { sectionId: sid, pos, rate, ended: false };
}

/** Runs (continuous stretches of buffer playback) overlapping [fromMs, untilMs]. */
export function computeRuns(ad: AdaptiveState, fromMs: number, untilMs: number): PlaybackRun[] {
  const secs = sectionMap(ad);
  const out: PlaybackRun[] = [];
  const epochs = ad.epochs;
  for (let i = 0; i < epochs.length; i++) {
    const ep = epochs[i];
    const nextFrom = i + 1 < epochs.length ? epochs[i + 1].from_ms : Number.POSITIVE_INFINITY;
    if (nextFrom <= fromMs) continue;
    if (ep.from_ms > untilMs) break;

    let sid = ep.section_id;
    let t = ep.from_ms;
    let runStartMs = t;
    let runPos = ep.pos;
    let pos = ep.pos;
    let n = 0;
    let startKind: BoundaryKind = i === 0 ? 'start' : 'epoch';

    for (let guard = 0; guard < 100000; guard++) {
      const sec = secs.get(sid) ?? ad.sections[0];
      const segEnd = t + ((sec.end - pos) / ep.rate) * 1000;

      const emit = (endMs: number, endKind: BoundaryKind) => {
        if (endMs >= fromMs && runStartMs <= untilMs && endMs > runStartMs) {
          out.push({
            key: `${ep.from_ms}:${n}`,
            startMs: runStartMs,
            endMs,
            posStart: runPos,
            posEnd: runPos + ((endMs - runStartMs) / 1000) * ep.rate,
            rate: ep.rate,
            startKind,
            endKind,
          });
        }
      };

      if (segEnd >= nextFrom) {
        emit(nextFrom, 'epoch');
        break;
      }
      if (ep.final) {
        emit(segEnd, 'final');
        break;
      }
      const nextSid = nextSectionId(ad, secs, sid, ep.order, ep.loop);
      const nextSec = secs.get(nextSid)!;
      const contiguous = Math.abs(nextSec.start - sec.end) < EPS && nextSid !== sid;
      if (!contiguous) {
        const kind: BoundaryKind = nextSid === sid ? 'loop' : 'jump';
        emit(segEnd, kind);
        n += 1;
        runStartMs = segEnd;
        runPos = nextSec.start;
        startKind = kind;
      }
      t = segEnd;
      sid = nextSid;
      pos = nextSec.start;
      // keep walking until the run that overlaps the window has ended
      if (runStartMs > untilMs) break;
    }
  }
  return out;
}

export function sectionAt(ad: AdaptiveState, tMs: number): AdaptiveSection | null {
  const loc = locate(ad, tMs);
  return ad.sections.find((s) => s.id === loc.sectionId) ?? null;
}
