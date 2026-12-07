// Thin wrapper around Signalsmith Stretch (WASM AudioWorklet, MIT).
// Used in live-input mode as a pitch corrector: the stems are played with
// playbackRate = tempo and the stretch node shifts them back by
// -12·log2(rate) semitones, so tempo changes keep the original key.
// Loaded as an untouched asset: the library stringifies its own functions to
// build the AudioWorklet module, which breaks if the bundler minifies it.
import stretchModuleUrl from '../../node_modules/signalsmith-stretch/SignalsmithStretch.mjs?url';

type StretchFactory = (c: AudioContext, o?: unknown) => Promise<AudioWorkletNode>;
let factoryPromise: Promise<StretchFactory> | null = null;

function loadFactory(): Promise<StretchFactory> {
  if (!factoryPromise) {
    factoryPromise = import(/* @vite-ignore */ stretchModuleUrl).then((m: { default: StretchFactory }) => m.default);
  }
  return factoryPromise;
}

export interface StretchNode {
  node: AudioNode;
  latencySec: number;
  connect: (dest: AudioNode) => void;
  setSemitones: (semitones: number, atCtxTime: number) => void;
  dispose: () => void;
}

interface RawStretch extends AudioWorkletNode {
  start: (when?: unknown) => Promise<unknown>;
  schedule: (opts: Record<string, unknown>) => Promise<unknown>;
  latency: () => Promise<number>;
  configure: (cfg: Record<string, unknown>) => Promise<unknown>;
}

let disabledReason: string | null = null;

function withTimeout<T>(p: Promise<T>, ms: number): Promise<T> {
  return Promise.race([p, new Promise<T>((_, rej) => window.setTimeout(() => rej(new Error('timeout')), ms))]);
}

export function stretchUnavailableReason(): string | null {
  return disabledReason;
}

export async function createStretchNode(ctx: AudioContext): Promise<StretchNode | null> {
  if (disabledReason) return null;
  if (typeof AudioWorkletNode === 'undefined' || !ctx.audioWorklet) {
    disabledReason = 'AudioWorklet not available (HTTPS needed)';
    return null;
  }
  try {
    const SignalsmithStretch = await loadFactory();
    const raw = (await withTimeout(
      SignalsmithStretch(ctx, { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [2] }),
      6000,
    )) as RawStretch;
    await withTimeout(raw.start(), 3000);
    let latencySec = 0;
    try {
      latencySec = Number(await withTimeout(raw.latency(), 2000)) || 0;
    } catch {
      latencySec = 0;
    }
    return {
      node: raw,
      latencySec,
      connect: (dest) => raw.connect(dest),
      setSemitones: (semitones, at) => {
        void raw.schedule({ active: true, output: at, semitones });
      },
      dispose: () => {
        try {
          void raw.schedule({ active: false, output: ctx.currentTime });
          raw.disconnect();
        } catch {
          // ignore
        }
      },
    };
  } catch (err) {
    disabledReason = `Signalsmith Stretch hiba: ${String(err)}`;
    console.warn(disabledReason);
    return null;
  }
}
