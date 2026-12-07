# Citera

**A web-based soundscape manager for tabletop RPGs, with adaptive music.**

One computer runs the Citera server. The game master controls everything from a browser on a laptop, tablet or phone. Any number of other devices (a TV, a phone on a Bluetooth speaker, a second laptop) join as *speakers* and play the sound in sync.

Music is analysed by local AI models: separated into instrument stems, cut into sections, tagged and beat-tracked. The GM can then reshape a song live: drop the busy instruments for a quiet scene, add a large hall reverb in a cave, loop a section while the players decide, or jump to the climax on the next bar.

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Running](#running)
- [How to use](#how-to-use)
- [Configuration](#configuration)
- [Troubleshooting](#troubleshooting)
- [Third-party models and licences](#third-party-models-and-licences)
- [Licence](#licence)

---

## Features

**Playback and sync**
- Three channels: **Music**, **Ambience** (several layers at once) and **Effects**.
- Two decks:
  - **Now** is what the players hear.
  - **Next** is where you prepare the next scene in silence.
  - **Go live** (or <kbd>Space</kbd>) crossfades Next into Now.
- Speakers play in sync, using clock synchronisation with the server and a per-speaker latency correction.
- Several GM controllers can be connected at the same time, and they stay in sync.

**Library**
- Upload audio files (mp3, wav, ogg, flac, m4a, aac, opus, webm). They are converted to OGG in the background.
- Import whole sound packs at once from the `soundpacks/` folder, with credits, tags and pad settings from `citera.json`; duplicates are skipped.
- Add **YouTube** videos as stream sources. Every speaker plays the video in its own embedded player, synced to the server clock.
- Search by name or tag, and filter by All / Music / Ambience / Playlists.

**Scenes and playlists**
- **Scenes** save a deck: its music (or playlist), ambience layers, loop effects and default crossfade. One click loads a scene onto Next.
- **Playlists**:
  - The next song crossfades in when the current one ends, and the list wraps around at the end.
  - A one-song playlist simply repeats.
  - You can edit the list live on the deck: jump to a song, step back or forward, reorder, add or remove songs.

**Effects**
- Effect pads grouped by category (Combat, Magic, Environment, Monsters, Town), plus Favourites.
- One effect can have several variants; a random variant plays each time.
- Hotkeys <kbd>1</kbd>–<kbd>9</kbd> and <kbd>0</kbd>.
- Effects can play once or loop.
- Automatic ducking: music and ambience get quieter while an effect plays.
- A **Narration** button softly turns music and ambience down while you talk.

**Adaptive music** (on analysed songs)
- Five faders, applied live:

  | Fader | What it does |
  |---|---|
  | **Energy** | Lowering it takes out the busiest and brightest instruments first, then rhythm and bass. |
  | **Space** | Raising it goes from dry, through a small room, to a huge hall, with a wider stereo image. |
  | **Color** | Darker or brighter tone. Past the marked limits, minor or major sections are preferred. |
  | **Focus** | Moves the melody back (to make room for your voice) or forward. |
  | **Tempo** | 80–120 % speed without changing the pitch. |

- **Default** puts every fader back to the position where the song plays exactly as recorded.
- **Place palettes:** nine one-click mood presets (Tavern, Campfire, Night forest, Cave, Crypt, Temple, Throne room, Mountain peak, Battlefield).
- **Section control:**
  - The section strip shows where the song is.
  - Double click a section to jump to it on the next bar line.
  - Right click a section to loop it seamlessly.
  - **Loop this** repeats the section that is playing now.
  - **Jump** moves to the selected section at the next bar line.
  - **Order** lets you rearrange or skip sections.
- **End menu:**
  - **Fade out** fades the music out over 3 s.
  - **Musical ending** goes to the outro and stops at the song's end.
  - **Abrupt end** jumps to the last bars of the song.
- A new song starts with the faders where they are now. They do not jump back to Default.

**Analysis editor**
- Drag section boundaries, snap them to beats, and split or merge sections.
- Rename sections, mark them as loopable, and preview them.
- Edit tags.
- Change the musical role of each stem (rhythm, low, melody, harmony, texture), which decides how the faders treat it.
- Re-run the orchestral split (SAM Audio), or split the "Other" stem into percussion / low / mid / high without a model.

**Speakers**
- Join by QR code or link.
- Each speaker has its own:
  - name;
  - output device choice (Chrome/Edge over HTTPS);
  - volume and mute;
  - latency correction;
  - test tone;
  - optional "now playing" display.

---

## Requirements

### Software

| What | Version | Needed for |
|---|---|---|
| Windows 10 / 11 (64-bit) | – | Tested platform. The Python server is cross-platform, but the start script and the GPU stack were only tested on Windows. |
| [uv](https://docs.astral.sh/uv/) | 0.9+ | Python environment. It installs Python 3.11 for you. |
| [Node.js](https://nodejs.org/) | 20+ | Building the web interface. |
| [FFmpeg](https://ffmpeg.org/) | 6+ | Converting audio. It must be on `PATH`, e.g. `winget install Gyan.FFmpeg` or `choco install ffmpeg`. |
| Git | – | Installing SAM Audio from GitHub. |
| NVIDIA driver | supports CUDA 12.8 | AI analysis. |
| A modern browser | Chrome, Edge, Firefox, Safari | GM controller and speakers. |

### Accounts and permissions

- **Hugging Face account**, logged in on the server (`uv run hf auth login`). The analysis downloads its models from Hugging Face on first use.
- **SAM Audio access.** The `facebook/sam-audio-large` model is gated: request access on [its model page](https://huggingface.co/facebook/sam-audio-large) with the same account. Without access, everything else works; only the orchestral split (strings / brass / woodwinds / harp / choir) is skipped.
- **Windows Firewall:** allow Python to accept incoming connections on the private network (Windows asks on first start). Otherwise other devices cannot connect.
- **Browser:**
  - Speakers use a self-signed HTTPS certificate. Accept the warning once on every device (Advanced → Continue).
  - Each speaker must press **Enable sound and connect** once, because browsers only allow audio after a user action.
- **Internet** is needed on the server for the first model downloads (about 30 GB), and on the speakers for YouTube sources.

### Hardware

| | Minimum | Recommended (tested) |
|---|---|---|
| Server CPU / RAM | 4 cores, 8 GB | 8+ cores, 32 GB |
| GPU (for analysis) | NVIDIA, 8 GB VRAM, with `sam_mode` = `off` (see [Configuration](#configuration)) | NVIDIA RTX with **16 GB VRAM** (tested: RTX 4070 Ti SUPER) |
| Disk | ~5 GB + your library | ~40 GB: about 30 GB of model cache, plus your library |
| Network | Server and speakers on the same LAN / Wi-Fi | Wired server, 5 GHz Wi-Fi for speakers |

- **Without an NVIDIA GPU**, Citera still works as a soundscape player: all channels, scenes, playlists, effects, ducking and YouTube. Only the AI analysis is unavailable, so the adaptive controls stay locked.
- **Analysis time** on the tested machine: a full analysis with SAM Audio took 10–20 minutes per song. With `sam_mode` = `off` it is much shorter: the stem separation itself takes about 15 seconds per song, the other steps were not timed separately. Songs are analysed one by one in the background, so you can keep playing meanwhile.
- **Speakers and the GM controller** need no special hardware. Any phone, tablet, TV browser or laptop works.

---

## Installation

Run these in PowerShell in the folder where you want Citera:

```powershell
git clone https://github.com/<your-account>/citera.git
cd citera

# 1. Server (Python 3.11 is installed automatically)
uv sync

# 2. AI analysis stack – NVIDIA GPU only, a large download (~6 GB of packages)
uv pip install -r requirements-analysis.txt --index-strategy unsafe-best-match

# 3. Hugging Face login (paste a read token from https://huggingface.co/settings/tokens)
uv run hf auth login

# 4. Web interface
cd web
npm install
npm run build
cd ..
```

- **Skip step 2 and 3** if you have no NVIDIA GPU: playback works without them.
- **After step 2, do not run a plain `uv sync` again.** It would remove the analysis packages. If you need to re-sync, use `uv sync --inexact`.

---

## Running

```powershell
.\start_citera.ps1
```

The server prints its addresses, for example:

```
  Citera server starting (HTTPS):
  - Local:    https://localhost:8443/?code=KOCSMA-42
  - Network:  https://192.168.1.20:8443/?code=KOCSMA-42
  - Session:  KOCSMA-42
```

1. **GM:** open the *Network* address on the device you will control from, then choose **Game master desk**.
2. **Speakers:** on every speaker device, open the same address and choose **Speaker**. Alternatively, scan the QR code from the controller's top bar (the session badge).
3. **Session code:** the URL already contains it. You can change it in the QR window.

| Option | What it does |
|---|---|
| `.\start_citera.ps1 -Http` | Plain HTTP on port 8000 (no certificate warning). On speakers, pitch-preserving tempo and output-device choice need HTTPS and are off. |
| `.\start_citera.ps1 -Port 9443` | A different port. |
| `.\start_citera.ps1 -PublicHost citera.lan` | Adds a host name to the certificate. |

The certificate is created in `certs/` on first start. The database (`citera.db`) and the audio files (`library/`) stay on the server; none of them is uploaded anywhere.

---

## How to use

### 1. Build the library

- **Upload:** choose the channel type (Music, Ambience or Effect), drop files, and optionally add a title and tags.
  - For effects, several files become random variants of one pad. You can also set a category and a hotkey.
- **Sound packs (bulk import):** put packs in the `soundpacks/` folder (created on first start, not tracked by git), then press **Import** in the library header.
  - `soundpacks/music/<pack>/` → music, `ambience/<pack>/` → looping layers, `effects/<pack>/` → soundboard pads.
  - Numbered effect files (`footstep00.ogg` … `footstep09.ogg`) become variants of one pad.
  - A `citera.json` in any folder adds tags, the artist (shown on the card and searchable), an author/licence credit (shown on hover), loop, category, hotkey, ducking and per-file titles. It applies to everything below it. Full reference: `soundpacks/README.md`.
  - Files outside `music/`, `ambience/` and `effects/` are skipped and listed after the import.
  - Importing again is safe: files already in the library are skipped, and new variants join their existing pad.
  - The upload window can also read any other folder on the server.
- **YouTube:** paste a link; a `&t=90` start time works.
  - YouTube sources are not downloaded or analysed: fades, ducking and narration work, the adaptive faders do not.
- **Analysis:** music is analysed automatically in the background.
  - The library card shows the progress, and the song becomes adaptive when it reaches *Analysed*.
  - **Re-analyse all** runs the analysis again on every song, e.g. after changing `sam_mode`.

### 2. Prepare and go live

1. Click **+ Next** on a song, ambience or playlist, or click a scene in the bottom bar. This loads it onto the **Next** deck, which plays nothing yet.
2. Adjust volumes, ambience layers, loop effects and the crossfade time (Cut, 2, 4, 6 or 10 s).
3. Press **GO LIVE** or <kbd>Space</kbd>. Next crossfades into **Now**.

**Now** sends a card straight to the Now deck, without preparing it first.

On each channel fader:
- click the speaker icon to mute;
- open the sliders icon to set the fade time or to fade out and remove the layer.

### 3. Scenes

**+ New** in the bottom bar saves the Now or Next deck as a scene: its music or playlist, ambience, loop effects and default crossfade. Clicking a scene loads it onto Next.

### 4. Playlists

- **Create:** **New playlist** in the library opens the editor. Add songs with the **+** buttons, order them with ↑ ↓, and save.
- **Play:** load a playlist like a song, with **+ Next** or **Now**.
- **On the deck:**
  - ⏮ ⏭ step between songs with a crossfade;
  - click a song to jump to it;
  - ↑ ↓ ✕ reorder and remove songs;
  - **+** adds a song, with a search box.

  These live edits change only the deck's copy; the saved playlist is edited in the library.
- **Faders:** the fader settings carry over to the next song.
- **Loops:** if a section is looping, the playlist waits until you switch the loop off.

### 5. Shape the music live (Master column)

- **Faders:**
  - Every fader shows its two extremes above and below it.
  - A marker shows the Default position.
  - Double click a fader to return it to Default.
  - Changes glide in over about one and a half bars.
- **Place palettes:** set all four mood faders at once.
- **Default:** returns every fader at once. The song then sounds exactly like the original file.
- **Section strip on the Now deck:**
  - click to select a section;
  - double click to jump there at the next bar;
  - right click to loop it.
- **Loop this / Jump ▸ / Order:** loop the current section, jump to the selected one, or open the section order window to reorder or skip sections.
- **End ▾:** fade out, musical ending (outro), or abrupt end.
- **Narration:** ducks music and ambience while you speak.

### 6. Effects tab

- **Play:** click a pad or press its hotkey.
  - Loopable effects have a separate loop button.
  - **+ to Next deck** adds a loop effect to the prepared scene.
- **Active:** the panel lists what is playing, and you can stop any of them, or all.
- **Ducking:** a switch turns automatic ducking under effects on or off, separately for the music and ambience channels.

### 7. Analysis editor

Open it with the pulse icon (*AI analysis, tag and section editor*) on a music card. In it you can:
- adjust the section timeline: drag the boundaries, snap them to beats, and split or merge sections;
- rename sections and mark them as loopable;
- edit the tags;
- set the role of each separated stem;
- re-run the SAM split or the model-free split of the Other stem.

**Save changes** applies them; the edits are kept when the song plays.

### 8. Speakers

- **Settings:** press <kbd>S</kbd> or click the settings line on a speaker. There you can:
  - choose the output device;
  - set the volume;
  - correct the latency, if a Bluetooth speaker lags behind;
  - play a test tone;
  - show or hide "now playing".
- **The GM's view:** the controller's QR window lists every connected speaker with its volume, latency and connection quality.

---

## Configuration

### Environment variables

The start script sets most of these for you.

| Variable | Default | Meaning |
|---|---|---|
| `CITERA_HTTPS` | `1` | `0` = plain HTTP. |
| `CITERA_PORT` | `8443` (HTTPS) / `8000` (HTTP) | Port. |
| `CITERA_HOST` | `0.0.0.0` | Address to listen on. |
| `CITERA_PUBLIC_HOST` | – | Extra host name or IP for the certificate. |
| `CITERA_SESSION_CODE` | `KOCSMA-42` | Session code on first start. |
| `CITERA_AUTO_ANALYSIS` | `1` | `0` = do not analyse new music automatically. |
| `CITERA_CERT_FILE`, `CITERA_KEY_FILE` | `certs/cert.pem`, `certs/key.pem` | Use your own certificate. |
| `CITERA_SAM_MODEL` | `facebook/sam-audio-large` | SAM Audio model. |

### `presets.json`

`presets.json` holds the fade times, the ducking levels, the playlist crossfade (`playlist.crossfade_ms`), the mood mapping and the place palettes.

`separation.sam_mode` chooses how the "Other" stem is split into orchestral instruments:

| Value | Meaning |
|---|---|
| `mask` (default) | SAM Audio only decides which frequencies belong to which instrument. The stems are cut from the original stereo audio and add up exactly to the original song. |
| `generate` | SAM Audio's own generated (mono) audio becomes the stem. Not recommended: the stems no longer add up to the original. |
| `off` | No SAM Audio: only the six BS-Roformer stems (vocals, drums, bass, guitar, piano, other). Needs the least VRAM and time. |

After changing it, use **Re-analyse all** in the library.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| A speaker is silent | Press **Enable sound and connect** on it. Check its volume and mute. Play the test tone. |
| Other devices cannot connect | Allow Python in Windows Firewall (private network), and use the *Network* address, not `localhost`. |
| Certificate warning every time | Expected with the self-signed certificate. Accept it once per device, or start with `-Http`. |
| Analysis fails with "No access to the SAM Audio model" | Request access on the model page, log in with `uv run hf auth login`, then re-analyse. Or set `sam_mode` to `off`. |
| Analysis is very slow or runs out of memory | Set `sam_mode` to `off`, or close other GPU programs. |
| YouTube does not start on a speaker | Tap **Start YouTube** on that speaker. Some videos do not allow embedding. |
| A Bluetooth speaker is out of sync | Use the latency correction in that speaker's settings. |

### Tests

```powershell
uv run pytest
```

---

## Third-party models and licences

Citera does not include any model weights or music. The models are downloaded from Hugging Face or the original authors on first use, and each keeps its own licence. Check them before any non-private use.

| Model | Used for | Licence notes |
|---|---|---|
| BS-Roformer SW (via [audio-separator](https://github.com/nomadkaraoke/python-audio-separator)) | 6-stem separation | See the model and audio-separator licences. |
| [SAM Audio](https://huggingface.co/facebook/sam-audio-large) (Meta) | Orchestral instruments | Gated; SAM licence. |
| [Beat This!](https://github.com/CPJKU/beat_this) | Beats, bars, BPM | MIT. |
| [SongFormer](https://huggingface.co/ASLP-lab/SongFormer) | Section boundaries and labels | See the model card. |
| [MAEST](https://huggingface.co/mtg-upf/discogs-maest-30s-pw-129e) | Style tags | CC BY-NC-SA 4.0 (non-commercial). |
| [Music2Emo](https://huggingface.co/amaai-lab/music2emo) | Mood, valence and arousal | See the model card. |
| [Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch) | Pitch-preserving tempo in the browser | MIT. |

Only use music you have the right to play. Citera keeps your audio files on your own server.

---

## Licence

Copyright 2026 Hegedüs Alex. Licensed under the [Apache License, Version 2.0](LICENSE).

You may use, modify and redistribute Citera for any purpose, including commercial use. In return you must:
- keep the [LICENSE](LICENSE) and [NOTICE](NOTICE) files;
- mark the files you changed.
