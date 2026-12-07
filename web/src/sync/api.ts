import type { ChannelKind, EffectGroup, LibraryData, Playlist, Scene, SectionItem, Track, TrackAnalysis } from '../types';

function headers(code: string, extra?: Record<string, string>): HeadersInit {
  return {
    'X-Citera-Code': code,
    ...(extra || {}),
  };
}

async function handleJson<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (body?.detail) msg = body.detail;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export async function verifySessionCode(code: string): Promise<{ ok: boolean; session_code: string }> {
  const res = await fetch(`/api/auth/verify?code=${encodeURIComponent(code)}`);
  return handleJson(res);
}

export async function fetchSessionInfo(code: string): Promise<{
  session_code: string;
  speaker_join_urls: string[];
  join_urls: string[];
}> {
  const res = await fetch('/api/session/info', { headers: headers(code) });
  return handleJson(res);
}

export async function updateSessionCode(code: string, newCode: string): Promise<{ session_code: string }> {
  const res = await fetch('/api/session/code', {
    method: 'PUT',
    headers: headers(code, { 'Content-Type': 'application/json' }),
    body: JSON.stringify({ session_code: newCode }),
  });
  return handleJson(res);
}

export async function fetchQrSvg(code: string, url: string): Promise<string> {
  const res = await fetch(`/api/qr?url=${encodeURIComponent(url)}`, { headers: headers(code) });
  if (!res.ok) throw new Error('QR request failed');
  return res.text();
}

export async function fetchLibrary(code: string): Promise<LibraryData> {
  const res = await fetch('/api/library', { headers: headers(code) });
  return handleJson(res);
}

export async function uploadAudioFiles(
  code: string,
  params: {
    files: File[];
    kind: ChannelKind;
    title: string;
    tags: string;
    artist?: string;
    loopable: 'auto' | 'true' | 'false';
    category?: string;
    hotkey?: string;
    duck_enabled?: boolean;
  },
): Promise<{ tracks: Track[]; effect_group: EffectGroup | null }> {
  const fd = new FormData();
  for (const f of params.files) {
    fd.append('files', f);
  }
  fd.append('kind', params.kind);
  fd.append('title', params.title);
  fd.append('tags', params.tags);
  if (params.artist) fd.append('artist', params.artist);
  fd.append('loopable', params.loopable);
  if (params.category) fd.append('category', params.category);
  if (params.hotkey) fd.append('hotkey', params.hotkey);
  fd.append('duck_enabled', params.duck_enabled === false ? 'false' : 'true');
  fd.append('create_effect_group', params.kind === 'sfx' ? 'true' : 'false');

  const res = await fetch('/api/library/upload', {
    method: 'POST',
    headers: headers(code),
    body: fd,
  });
  return handleJson(res);
}

export async function importLocalFolder(
  code: string,
  folderPath?: string,
  defaultKind: ChannelKind = 'music',
): Promise<{
  folder: string;
  imported_count: number;
  skipped_count: number;
  effect_groups_created?: number;
  effect_groups_updated?: number;
  errors?: string[];
}> {
  const res = await fetch('/api/library/import', {
    method: 'POST',
    headers: headers(code, { 'Content-Type': 'application/json' }),
    body: JSON.stringify({ folder_path: folderPath || null, default_kind: defaultKind }),
  });
  return handleJson(res);
}

export async function updateTrack(
  code: string,
  trackId: string,
  patch: Partial<Pick<Track, 'title' | 'tags' | 'loopable' | 'kind' | 'artist'>>,
): Promise<Track> {
  const res = await fetch(`/api/tracks/${encodeURIComponent(trackId)}`, {
    method: 'PATCH',
    headers: headers(code, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(patch),
  });
  return handleJson(res);
}

export async function deleteTrack(code: string, trackId: string): Promise<void> {
  const res = await fetch(`/api/tracks/${encodeURIComponent(trackId)}`, {
    method: 'DELETE',
    headers: headers(code),
  });
  await handleJson(res);
}

export async function updateEffectGroup(
  code: string,
  groupId: string,
  patch: Partial<Pick<EffectGroup, 'title' | 'category' | 'hotkey' | 'loopable' | 'duck_enabled' | 'favorite'>> & {
    clear_hotkey?: boolean;
  },
): Promise<EffectGroup> {
  const res = await fetch(`/api/effects/${encodeURIComponent(groupId)}`, {
    method: 'PATCH',
    headers: headers(code, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(patch),
  });
  return handleJson(res);
}

export async function deleteEffectGroup(code: string, groupId: string): Promise<void> {
  const res = await fetch(`/api/effects/${encodeURIComponent(groupId)}`, {
    method: 'DELETE',
    headers: headers(code),
  });
  await handleJson(res);
}

export async function createScene(
  code: string,
  payload: Omit<Scene, 'id' | 'sort_order' | 'created_at'>,
): Promise<Scene> {
  const res = await fetch('/api/scenes', {
    method: 'POST',
    headers: headers(code, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
  });
  return handleJson(res);
}

export async function updateScene(
  code: string,
  sceneId: string,
  payload: Omit<Scene, 'id' | 'sort_order' | 'created_at'>,
): Promise<Scene> {
  const res = await fetch(`/api/scenes/${encodeURIComponent(sceneId)}`, {
    method: 'PATCH',
    headers: headers(code, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
  });
  return handleJson(res);
}

export async function deleteScene(code: string, sceneId: string): Promise<void> {
  const res = await fetch(`/api/scenes/${encodeURIComponent(sceneId)}`, {
    method: 'DELETE',
    headers: headers(code),
  });
  await handleJson(res);
}

export async function createPlaylist(code: string, name: string, trackIds: string[] = []): Promise<Playlist> {
  const res = await fetch('/api/playlists', {
    method: 'POST',
    headers: headers(code, { 'Content-Type': 'application/json' }),
    body: JSON.stringify({ name, track_ids: trackIds }),
  });
  return handleJson(res);
}

export async function updatePlaylist(code: string, playlistId: string, patch: { name?: string; track_ids?: string[] }): Promise<Playlist> {
  const res = await fetch(`/api/playlists/${encodeURIComponent(playlistId)}`, {
    method: 'PATCH',
    headers: headers(code, { 'Content-Type': 'application/json' }),
    body: JSON.stringify({ name: patch.name ?? '', track_ids: patch.track_ids ?? null }),
  });
  return handleJson(res);
}

export async function deletePlaylist(code: string, playlistId: string): Promise<void> {
  const res = await fetch(`/api/playlists/${encodeURIComponent(playlistId)}`, {
    method: 'DELETE',
    headers: headers(code),
  });
  await handleJson(res);
}

export async function fetchTrackAnalysis(code: string, trackId: string): Promise<TrackAnalysis> {
  const res = await fetch(`/api/tracks/${encodeURIComponent(trackId)}/analysis`, {
    headers: headers(code),
  });
  return handleJson(res);
}

export async function triggerTrackAnalysis(
  code: string,
  trackId: string,
): Promise<{ enqueued: boolean }> {
  const res = await fetch(`/api/tracks/${encodeURIComponent(trackId)}/analyze`, {
    method: 'POST',
    headers: headers(code),
  });
  return handleJson(res);
}

export async function reanalyzeAll(code: string): Promise<{ enqueued: number }> {
  const res = await fetch('/api/library/reanalyze-all', { method: 'POST', headers: headers(code) });
  return handleJson(res);
}

export async function addYouTubeSource(
  code: string,
  payload: { url: string; title?: string; kind: 'music' | 'ambience'; tags: string[]; loopable: boolean },
): Promise<{ track: Track; duplicate: boolean; warning: string; author?: string }> {
  const res = await fetch('/api/library/youtube', {
    method: 'POST',
    headers: headers(code, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
  });
  return handleJson(res);
}

export async function triggerSplitOther(
  code: string,
  trackId: string,
): Promise<{ split_status: string; stems: Record<string, string>; stem_energies: Record<string, number>; stem_roles: Record<string, string> }> {
  const res = await fetch(`/api/tracks/${encodeURIComponent(trackId)}/split-other`, {
    method: 'POST',
    headers: headers(code),
  });
  return handleJson(res);
}

export async function triggerSamRefine(
  code: string,
  trackId: string,
): Promise<{ sam_status: string; sam_error?: string | null; stems: Record<string, string> }> {
  const res = await fetch(`/api/tracks/${encodeURIComponent(trackId)}/sam`, {
    method: 'POST',
    headers: headers(code),
  });
  return handleJson(res);
}

export async function updateTrackAnalysis(
  code: string,
  trackId: string,
  payload: {
    sections?: SectionItem[];
    bpm?: number;
    tags?: string[];
    snap_to_beats?: boolean;
    stem_roles?: Record<string, string>;
  },
): Promise<TrackAnalysis> {
  const res = await fetch(`/api/tracks/${encodeURIComponent(trackId)}/analysis`, {
    method: 'PATCH',
    headers: headers(code, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
  });
  return handleJson(res);
}
