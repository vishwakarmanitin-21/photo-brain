# PhotoBrain Desktop

A local-first Windows desktop application for cleaning and organizing large batches of personal photos. PhotoBrain scans your photo folders, detects duplicates, judges every photo, and shows you what it would keep and what it would set aside. You do one final check; nothing moves before that, and nothing is uploaded to the cloud.

## Features

- **Clutter apart** — lists screenshots, documents and forwarded graphics on their own, and gives them their own folder
- **Videos too** — keeps your videos, sets aside copies, accidental ones and those that show nothing, and plays them in the app
- **Duplicate Detection** — finds exact duplicates (SHA256) and near-duplicates (perceptual hash)
- **Quality Scoring** — judges focus, light, faces, open eyes and smiles. It does not judge composition or beauty
- **Face Detection** — finds close-up faces and small ones in group and event photos
- **Expression Analysis** — checks open eyes and smiles, and how squarely people face the camera
- **Subject Isolation** — penalizes photos with random background bystanders (group photos are not penalized)
- **Event Grouping** — groups photos into time-based events using EXIF date/time
- **Shortlist and Final Check** — decides on every photo, says why, and shows you the closest decisions first
- **Visual Review** — browse clusters of similar photos with color-coded thumbnails
- **Keyboard-Driven** — fast review workflow with single-key shortcuts (K/A/D/R)
- **Three Verdicts** — KEEP (organized folder), ARCHIVE (safe move), DELETE (Recycle Bin)
- **A number, if you like** — keep the best 200, for example, with some from every event
- **Compare faces** — everybody's face enlarged, shot under shot, to see who blinked
- **Copy instead of move** — copy the photos you keep to another folder, by event if you like
- **Readable for everyone** — light, dark and Windows' contrast themes, keyboard and screen reader
- **Full Undo** — reverse the last apply operation with one click
- **Session Persistence** — close the app and resume your review session later
- **Quick to scan again** — looks only at new and changed photos, and keeps what you decided. A stopped scan goes on where it was
- **Performance** — 10,000 photos in one go: the first scan took 17 minutes on a 24-core PC, a second scan of the same folder 8 seconds

## Requirements

- Python 3.12 – 3.13 (the pinned numpy/scipy require 3.12+; developed and
  tested on 3.13). End users of the packaged .exe need no Python at all.
- Windows 10/11 (64-bit)

## Installation

```bash
# Clone or download the repository
cd photo-brain

# Create a virtual environment
python -m venv venv

# Activate it
venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

## Running

```bash
venv\Scripts\python run.py
```

Or with the virtual environment activated:

```bash
python run.py
```

## Building a Standalone Executable

Create a distributable package that runs without Python installed:

```bash
# Install build tools (one-time)
venv\Scripts\pip install -r requirements-dev.txt

# Build the application
venv\Scripts\python scripts\build.py
```

This produces:
- `dist/PhotoBrain/` — folder with `PhotoBrain.exe` and all dependencies
- `dist/PhotoBrain.zip` — zip archive (~200 MB) ready to share

**To distribute:** Send the zip file to users. They extract it and run
`PhotoBrain/PhotoBrain.exe` — no Python installation required. The face
detection models are bundled, so everything works fully offline. (The
download size is dominated by the on-device face-analysis engine — that's
what keeps your photos on your PC.)

### First run on a fresh PC

- **Windows SmartScreen** may show "Windows protected your PC" because the
  exe is not yet code-signed. Click **More info → Run anyway**. (Code
  signing is on the roadmap.)
- If the app fails to start with a DLL error, install the
  [Microsoft Visual C++ 2015–2022 Redistributable (x64)](https://aka.ms/vs/17/release/vc_redist.x64.exe).

## How It Works

### 1. Select a Folder

Choose a folder containing your photos (JPEG, PNG, WEBP, HEIC/HEIF) and click **Find my best photos**. Folders inside it are included. If there are videos, *Sort the videos too* decides whether they are sorted or stay where they are.

### 2. Scan

The scan pipeline runs in the background with live progress:

0. **Before it starts** — if photos are only online (OneDrive), it says how many and how large, and asks before Windows downloads them
1. **Collect** — finds all photos and, if you want, videos. Of a video it looks at 8 frames spread over its length
2. **Hash** — computes SHA256 for exact duplicate detection
3. **Perceptual Hash** — computes pHash for near-duplicate detection
4. **Score** — measures sharpness and brightness for each photo
5. **Face Detection** — searches the whole photo for close-ups, then overlapping parts of it for small faces
6. **Expression Analysis** — eyes-open and smile scoring for the main faces in a photo, each read on its own; small background faces are left out
7. **EXIF Events** — groups photos by time proximity using EXIF timestamps
8. **Cluster** — groups near-duplicates by perceptual-hash similarity **and** capture-time proximity: two photos are only grouped if their pHashes are close **and** they were taken within ~30 minutes of each other, so a coincidental hash collision between shots from different days/occasions no longer lands them in the same group. (Exact byte-identical duplicates are grouped regardless of time.)
9. **Shortlist** — picks the best shot of every moment, by how the people in it look, and gives each photo a verdict and a reason

### 3. Final check

PhotoBrain opens on its own result: every photo is decided already, and nothing has moved yet. If it looks right, press **Accept and sort**. Every photo is in exactly one list, and the few that PhotoBrain is not sure of stand first in their list, marked *Please check*.

- **Similar shots** — each moment you photographed more than once, side by side. The kept shot has a green frame and stands first. Click another one to keep that instead; *Keep all* keeps the whole moment. Under each shot stand the faces, cut out large and in the same order, and in a few words what is weaker about it ("Eyes less open", "Faces less sharp", "Much the same"). A red frame marks a face that is better in another shot.
- **Single photos kept** — photos without a similar one.
- **Others set aside** — faulty shots, exact copies and, with *My family*, photos without your family. A file that can't be read is here too, not decided.
- **Not photos** — screenshots, photographed or scanned papers, greetings and other graphics, the least certain first. The list is only there if some were found. They move to `06_NOT_PHOTOS`, because a bill or an ID card can matter. PhotoBrain recognises them by their even areas and strokes, not by reading them, so a colourful greeting or a crumpled paper may be missed.

The button at the top right ("Everyone, balanced") opens these choices:

- **Whose photos** — *Everyone*, or *My family* to keep only the photos your family is in. The first time, PhotoBrain shows the faces it sees most and asks "Who is this?": click a relation (*Wife*, *Son*, *Mom*…), type a name, or choose *Not family* or *Skip*. You can also just click people without naming them. It recognises them in the next folders, and two looks with the same name (from the side, years apart) become one person. *Name people…* opens this again. Photos are then judged by how *they* look, not by strangers in the crowd. A photo they *may* be in is kept and marked *Please check*, never silently set aside.
- **Look at** — a button for everybody you named, with the number of photos they are in. Click one to see only that person's photos; it changes no decision, and *Accept and sort* still sorts everything. In the large view the names are in the title, and `F` shows them on the faces.
- **How many to keep** — *Keep more*, *Balanced* or *Only the best*, each showing how many photos it keeps. Your own changes are never overwritten.

Click a photo's coloured button (or press `K` / `A`) to change it. **Double-click any photo to see it large**: that decides nothing, `←`/`→` go to the next shot at the same zoom, and buttons keep it or set it aside. The `−` and `+` at the top right, `Ctrl` with the mouse wheel, or `Ctrl` with `+`, `−` and `0`, make the whole screen larger or smaller; pictures are loaded again from the photos, so they stay sharp. Among similar shots, `Space` or a number keeps that shot instead, `C` compares them large and `Ctrl+Z` takes a change back. **Accept and sort** then moves the kept photos to `03_KEEP` and the rest to `05_SET_ASIDE`. It never deletes anything, and one click puts everything back.

**Videos** are kept, except exact copies, smaller copies (as WhatsApp makes them), those under 2 seconds and those that are black, white or blurred throughout. PhotoBrain does not choose between two different videos. With *My family* it keeps those with somebody of your family in one of the frames it looked at; it can miss somebody seen only briefly. Double-click a video, then press `Space` to play it.

A photo that is the only one of its moment but has a fault is always marked *Please check*.

**What PhotoBrain knows about faces stays on your PC.** It describes faces only after you use *My family*. A description is a list of numbers; no pictures are kept with it. Descriptions are stored in the `.photobrain` folder beside your photos and in your own Windows profile, and the names you give only in your profile; neither is ever in logs or exports. *Name people… → Forget everyone* erases them all.

*My family* needs a face-matching file that is not part of this repository: `face_recognition_sface_2021dec.onnx` from the [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface), saved in `assets/models/`. Without it the choice is hidden and everything else works.

### 4. Detailed review (optional)

For going through a folder group by group, open **More → Detailed review** in the final check. Similar photos are shown in a visual grid:

Each thumbnail shows its decision as a coloured border **and** a corner letter badge (colour-blind safe):

- **Green / `K`** = KEEP
- **Orange / `A`** = SET ASIDE
- **Red / `D`** = DELETE
- **Gray / `?`** = undecided (REVIEW)

**Zoom Controls:** Drag the zoom slider (120–800px), hold `Ctrl` and turn the mouse wheel over the grid, or use the `+`/`-` keys to adjust thumbnail size; `0` resets to the default. The grid reflows its column count to fit (also when you resize the window), and above the cached thumbnail size it loads high-quality images from the originals. Images are prepared for your screen's scaling (125%, 150%…), so they are drawn sharp, not stretched.

**Full-size view:** press `Space` or `Enter`, or double-click a photo, to see it filling the window. Double-click (or `Space`) toggles between *fit* and *100%* — one photo pixel per screen pixel, the honest way to check focus and eyes — the mouse wheel zooms around the pointer and dragging pans. `←`/`→` step through the grid, `K`/`A`/`D`/`R` decide and `Ctrl+Z` undoes, just like in the grid; `F` shows the faces it found, `O` opens the photo in the Windows viewer and `Esc` returns to the grid on the photo you were last looking at. A photo smaller than the screen is shown at its true size, never enlarged.

**Compare:** `C` shows the photos you selected (`Ctrl`+click) — or the current group — side by side, up to 8. Zoom or pan one and the others follow, so you compare the same spot on every shot. Tick **Show the faces PhotoBrain found** to see each face it looked at and what it thinks is wrong with it.

**Multi-select:** `Ctrl`+click toggles individual photos, `Shift`+click selects a range, or hit **Select All Shown**. A **selection bar** under the grid then shows **"N photos selected"** with one-click **Keep Selected / Set Selected Aside / Delete Selected** (and **Clear**); the `K`/`A`/`D` keys and the on-card buttons apply to the whole selection too. It all undoes as a single step.

**Hover Preview:** Hold `Alt` over a thumbnail to see the photo large beside the mouse, and let go to close it. You can also press `Alt` when the mouse is already on a photo.

**Tooltips:** Hover any thumbnail to see detailed metrics: quality score, sharpness, brightness, face count, eyes open %, smile %, isolation %, expression naturalness %, and head pose frontal %.

**Filters:** Filter by face distance, low-quality photos (every flagged junk shot across all groups), **expression** (smiling / eyes-open / blinking / looking-away — for sorting people photos by what makes them good), **duplicate type** (exact / near / unique), or events; hide single-photo auto-keeps; search by filename. An "N of M groups reviewed" indicator tracks progress, and **Export CSV** saves the full decision list before you apply.

**Sort:** by quality (best first), date, size, or — for people photos — **most smiling / eyes-open / most natural / facing camera**.

**View — Groups vs All photos (ranked):** switch from reviewing one similar/duplicate group at a time to the whole batch laid out in a single quality order. In the all-photos view the three **"…All Shown"** buttons act on the entire filtered set — so *Low Quality* + *Delete All Shown* sweeps every flagged junk photo in one pass (reversible, undoable, count-confirmed). A near-black or blown-out photo you can't even see is scored as the junk it is and is left **flagged (undecided)** — never silently kept, never moved on its own.

**Duplicates:** the **Resolve Exact Dups** button keeps the best copy of every byte-identical group and archives the rest across the whole batch in one click.

**Best-of shortlist (O2):** **Keep Best/Event** marks the single best photo from each event as KEEP, and **Export Keepers…** copies every KEEP photo into a folder you choose — your originals stay exactly where they are.

### 5. Where photos go

| Decision | Destination |
|----------|-------------|
| KEEP | `03_KEEP/` |
| Set aside (exact duplicate) | `04_DUPLICATES/` |
| Set aside (weaker shot or low quality) | `05_SET_ASIDE/` |
| DELETE | Recycle Bin (via send2trash) |

A detailed log (CSV + JSON) is written for every apply operation.

**Delete Marked Now (interim):** you don't have to finish the whole batch before reclaiming space. The red **"Delete Marked (N)"** button sends *just* the photos marked for deletion to the Recycle Bin right away — your other decisions stay pending — so a huge folder can be cleared gradually as you go. It confirms the count first (and warns if any is the only copy), and the recycled photos drop out of the review so they never come back as broken tiles.

### 6. Undo

Changed your mind? Click **Put photos back** after sorting, or **Undo Last Apply** in the detailed review, to restore all moved files to their original locations. (Recycle Bin deletes cannot be undone from the app.)

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `K` | Mark selected photo(s) as KEEP |
| `A` | Set selected photo(s) aside |
| `D` | Mark selected photo(s) as DELETE |
| `R` | Reset selected photo(s) to undecided |
| `Left` / `Right` | Previous / next photo in the group |
| `Up` / `Down` | Move up / down a row in the photo grid |
| `J` / `PageDown` / `PageUp` | Next / previous group |
| `Ctrl` / `Shift` + click | Select several photos at once |
| `C` | Compare the selected photos (or the group) side by side, with linked zoom |
| `Space` / `Enter` / double-click | View the photo full size: 100% zoom, pan, `←`/`→`, `K`/`A`/`D` |
| `+` / `=` / `-` | Zoom in / out |
| `0` | Reset zoom to default |
| `Ctrl` + mouse wheel | Bigger / smaller photo tiles |
| `Alt` + hover | Show full-size preview |
| `Ctrl+Z` | Undo your last decision |
| `Ctrl+Shift+Z` | Undo the last Apply (restore moved files) |
| `Ctrl+Enter` | Apply changes |
| `F1` / `?` | Show the shortcuts list |

## Settings

Accessible from the home screen:

| Setting | Default | Description |
|---------|---------|-------------|
| Group in detailed review | Similar shots | How alike photos must be to appear as one group there: *Only near-identical* (8), *Similar shots* (11), or *Loose grouping* (24). The exact limit (1–30) can be set too. |
| New event after | 4 hours | A gap this long between photos starts a new event. |
| Look for faces | On | Judge focus, open eyes and smiles on the people in each photo. |
| How sure before it counts | 50% | How sure the app must be before counting something as a face. Higher = fewer false faces; lower = catches fainter/distant faces. |

Window size, zoom level, the hide-single-photos toggle, and these settings are all remembered between launches. The app follows your Windows light/dark theme.

## Quality Score Formula

Every component is normalized to [0, 1] before weighting, so the score is
itself in [0, 1] and the weights mean exactly what they say:

```
score = 0.45 * sharpness_norm      # min(1, log(sharpness+1) / log(1001))
      + 0.13 * exposure            # 1 - |brightness - 128| / 128
      + 0.10 * (min(face_count, 3) / 3)
      + 0.12 * eyes_open_score
      + 0.09 * smile_score
      + 0.05 * subject_isolation
      + 0.04 * expression_naturalness
      + 0.02 * head_pose_frontal
```

| Component | Weight | Description |
|-----------|--------|-------------|
| **Sharpness** | 45% | Focus, as contrast-normalized variance of the Laplacian. With faces in the photo, three quarters of it is measured on the main faces, so a shot focused on the background loses. The whole photo is judged by its sharpest areas, at one fixed size and lightly smoothed, so a small copy or grain does not read as sharper. Log-compressed and capped at a reference of 1000. |
| **Exposure** | 13% | Peaks at mid-gray (128). Overexposed (blown-out) frames are penalized exactly like underexposed ones. |
| **Face count** | 10% | Number of detected faces, capped at 3, scaled to [0, 1]. |
| **Eyes open** | 12% | Eyes-open score of the main faces, leaning to the worst one so a single blink counts (0 = closed, 1 = open). |
| **Smile** | 9% | Smile score of the main faces, leaning to the worst one (0 = neutral, 1 = smiling). |
| **Subject isolation** | 5% | 1.0 for clean portraits and uniform groups, < 1.0 when small background bystanders are detected. |
| **Expression naturalness** | 4% | Penalizes awkward/unflattering expressions (squinting, frowning, mid-speech, jaw tension). 1.0 = natural/relaxed, lower = awkward. |
| **Head pose frontal** | 2% | Rewards frontal, flattering head angles. 1.0 = frontal (yaw≈0, pitch≈0, roll≈0), lower = extreme angles (profile, looking up/down). |

Expression naturalness and head pose weigh so little that they rarely change a pick.

The upshot: between two acceptably sharp frames of the same people, the one
with open eyes and a smile wins — a blink is no longer rescued by a slightly
crisper frame, while a genuinely blurred frame still loses to a sharp one.
Photos without faces are judged on sharpness and exposure alone, scaled so that
scenery is not marked down for having nobody in it. Unreadable
files are left "undecided" for manual review instead of being auto-kept.

## Measuring the ranking (scorecard)

How good are the picks, really? The **ranking scorecard** answers that with a
number instead of an opinion, by comparing the app's choices with yours on
your own photos. Everything stays on your computer.

1. **Label a sample of your photos — blind.**
   ```
   venv\Scripts\python scripts\label_photos.py "D:\Path\To\Photos"
   ```
   A window shows one burst (photos taken seconds apart) at a time, with no
   app scores on screen. Star the shot you would keep (**1** or click), mark
   weaker near-copies **Redundant** (**3**) and bad shots **Junk** (**4**);
   anything unmarked counts as Keep. **Enter** saves and moves on. Bursts come
   in a shuffled order across the whole folder, so even 30 minutes gives a fair
   sample; single photos follow. Labels save as you go to
   `<folder>\.photobrain\ranking-labels.json` — stop and resume any time.
2. **Run the scorecard.**
   ```
   venv\Scripts\python scripts\eval_ranking.py "D:\Path\To\Photos"
   ```
   It runs the app's real scan pipeline over the labelled photos (read-only;
   about 1 s per photo) and reports, in plain words: how often the app's top
   photo in a burst is one you starred (with what a random pick would score),
   how often it orders photo pairs the way you did, how much of your junk it
   flags, how many photos you'd keep it would wrongly flag or set aside, and
   how many of its top picks you starred.
3. **Changing the scoring?** Re-run with `--update-baseline` and commit
   `docs/ranking-baseline.json` (aggregate numbers only — no file names). The
   test suite fails if scoring code changes without a fresh baseline, and the
   script refuses to record a result that got worse on the same labels unless
   you pass `--accept-regression` and say why.

## Project Structure

```
photo-brain/
  requirements.txt              # PySide6, opencv-python, Pillow, imagehash, mediapipe, send2trash, scipy
  run.py                        # Entry point
  assets/
    photobrain.ico              # Application icon
    photobrain_256.png          # 256x256 icon image
    photobrain.svg              # The same icon for any size (all drawn by scripts/generate_icon.py)
  app/
    main.py                     # QApplication bootstrap
    core/
      models.py                 # Data models (Photo, Cluster, Event, SessionState + enums)
      hashing.py                # SHA256 + perceptual hash computation
      clustering.py             # Union-Find clustering algorithm
      scoring.py                # Image quality scoring (sharpness + brightness + faces + isolation)
      moments.py                # Which shots stand side by side, and how they differ
      auto_shortlist.py         # What to keep and what to set aside, and why
      review_rules.py           # How the detailed review filters, sorts and names photos
      arrange.py                # Folders for sorted photos: together, by event, or as they were
      copy_out.py               # Copies chosen photos to another folder, originals untouched
      companions.py             # RAW files, notes and Live Photo clips that go with a photo
      face_columns.py           # The same person in the same column when comparing
      scanner.py                # Scan phase functions (hash, score, faces, dates, cluster, verdicts)
      pipeline.py               # The scan pipeline, shared by the app and the ranking scorecard
      ranking_eval.py           # Ranking scorecard: moments, labels, metrics, baseline gate
      faces.py                  # Face detection (whole photo + tiles) + expression analysis (mediapipe)
      events.py                 # EXIF date/time extraction + event grouping
      clutter.py                # Tells screenshots, documents and graphics from photos
      video.py                  # Frames, length, date and fingerprints of a video
      thumbnails.py             # Thumbnail cache management
      session_store.py          # SQLite persistence layer (schema v14)
      findings.py               # What earlier scans found, so a new scan only looks at new photos
      people.py                 # Tells people apart: groups the faces of a folder
      family.py                 # Which photos the family is in, and how they look there
      known_people.py           # Remembers the family on this PC, and forgets it
      file_ops.py               # File move operations + undo
    ui/
      main_window.py            # Main window with screen navigation
      setup_view.py             # Home screen / folder selection
      scan_view.py              # Scan progress screen with live stats
      final_check_view.py       # The final check: what is kept and set aside, and why
      moment_rows.py            # Similar shots side by side, for the final check
      review_view.py            # Detailed review with filters
      photo_card.py             # One photo in the detailed review
      key_guards.py             # Which control gets a key press in the detailed review
      compare_dialog.py         # Shots side by side
      face_strip.py             # Everybody's face enlarged, shot under shot
      copy_dialog.py            # "Copy to a folder…"
      theme.py                  # Colours for light, dark and Windows' contrast themes
      video_pane.py             # Plays a video in the full-size view
      people_dialog.py          # "Who is in your family?"
      name_card.py              # "Who is this?": a name or relation for one person
      dialogs.py                # Settings, confirmation, and result dialogs
      ranking_label_window.py   # Blind labelling window for the ranking scorecard
    workers/
      scan_worker.py            # Background scan thread
      thumb_worker.py           # Background thumbnail generation thread
      label_index_worker.py     # Background photo indexing for the labelling window
    util/
      paths.py                  # Path utilities and constants
      logging_util.py           # Logging configuration
```

## Data Storage

PhotoBrain stores all session data locally in a `.photobrain` folder inside your selected source folder:

```
your-photos/
  .photobrain/
    session.db          # SQLite database (session state, photo metadata, clusters, events)
    thumbs/             # Cached 200x200 thumbnails
    logs/               # Apply operation logs (CSV + JSON)
  03_KEEP/              # Output: kept photos
  04_DUPLICATES/        # Output: exact copies of a kept photo
  05_SET_ASIDE/         # Output: weaker shots and low-quality photos
  06_NOT_PHOTOS/        # Output: screenshots, documents and graphics
```

## Supported Formats

- JPEG (`.jpg`, `.jpeg`)
- PNG (`.png`)
- WEBP (`.webp`)
- HEIC / HEIF (`.heic`, `.heif`) — the default iPhone format, via `pillow-heif`

- Videos: MP4, MOV and the other types listed in `app/util/paths.py` (`VIDEO_EXTENSIONS`)

## Known Limitations

- **pHash clustering is O(n^2)** — works well for ~5,000 photos but may be slow for very large collections (50,000+)
- **Single undo level** — only the most recent apply operation can be undone
- **No RAW support** — JPEG, PNG, WEBP, and HEIC/HEIF are supported; camera RAW is not
- **Flat output structure** — files moved to output folders do not preserve their original subdirectory hierarchy
- **Faces turned fully away, mostly covered or narrower than about 2% of the photo** may not be found, and a face whose features can't be made out gets no expression score
- **Windows only** — built and tested for Windows 10/11

## License

MIT — see [LICENSE](LICENSE). Free to use, modify, and share.
