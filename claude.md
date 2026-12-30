# CLAUDE.md — PhotoBrain Desktop

Local-first Windows GUI for cleaning and organizing large photo batches. Python 3.10+ + PySide6 + SQLite + mediapipe + imagehash.

## Shared Nitin second brain

The shared cross-tool context lives in the Obsidian vault at `D:\Wealducate Ecosystem\Wealducate Vault`. For non-trivial work for Nitin, read `D:\Wealducate Ecosystem\Wealducate Vault\00-Maps\Home.md` plus the small notes in `D:\Wealducate Ecosystem\Wealducate Vault\Context\` (`profile.md`, `governance.md`, `glossary.md`, `decisions.md`) before acting.

Follow the vault governance: durable knowledge, decisions, research, and non-code tasks live in the vault; code and app backlog stay in this repo. Do not duplicate repo backlog into the vault. At the end of any substantive session, append a short Daily log in the vault and route durable outcomes to the canonical files there.

## OpenClaw Project Memory

For full project history, decisions, and current state, read `C:/Users/Nitin/.openclaw/workspace/memory/projects/photo-brain.md` at the start of non-trivial sessions. That file is the canonical durable record maintained by OpenClaw agents. Local Claude Code memory (auto-managed) captures codebase patterns and conventions — complementary, not competing.

### Reverse Bridge: Direct Session → OpenClaw Memory
When this session makes significant decisions (architecture changes, config fixes, workflow changes), write a handoff note to `C:/Users/Nitin/.openclaw/workspace/memory/handoff.md` so OpenClaw's midnight tracker can incorporate it. Format: date, decisions, config changes, memory updates, Lobster action needed.

## Running

```bash
python -m venv venv
venv\Scripts\pip install -r requirements.txt
venv\Scripts\python run.py
```

## Architecture (see .claude/rules/architecture.md for full detail)

Strict separation:
- `app/core/` — pure logic, NO Qt imports
- `app/ui/` — PySide6 widgets ONLY, no processing
- `app/workers/` — QThread subclasses (scan + thumbnail generation)

## Current Status

- Schema version: **14** (v11 adds `face_prints`: what tells people apart; private, never log or export it. v12 adds a video's length and the frame shown for it. v13 adds `clutter`: how surely a picture is no photo. v14 adds `file_notes`, `findings` and `known_prints`: what earlier scans found, so a new scan only looks at new photos; `known_prints` is private like `face_prints`)
- What a scan finds in a photo is remembered by content (`app/core/findings.py`). When a change makes a scan find something else in the same photo, raise `ANALYSIS_VERSION` there; a test notices
- Videos are `Photo`s with `is_video`: open their picture with `photo.picture_at`; they are only grouped as copies, never with photos
- The final check (`app/ui/final_check_view.py`) is the only screen with decisions; the detailed review was removed in 0.12.0 (UX-33)
- Verdicts: KEEP (move to 03_KEEP), ARCHIVE (move to `04_DUPLICATES`, `05_SET_ASIDE` or, for clutter, `06_NOT_PHOTOS`), DELETE (Recycle Bin — NOT reversible; no screen sets it any more, and an old mark is loaded as set aside)

## Key Technical Rules

- mediapipe: use `mp.tasks.vision.FaceDetector` — NOT deprecated `mp.solutions`
- `QDialog.Accepted` — class-level only, never instance-level
- All inputs sorted deterministically, filepath as tiebreaker
- pHash clustering is O(n²) — suitable up to ~5000 photos
- No cloud/API calls — everything local

## Quality Score

All terms normalized to [0,1]; score is in [0,1]. Sharpness is contrast-normalized (a darker exposure of the same frame must not read as blurrier), log-compressed, capped at reference 1000. Exposure peaks at mid-gray 128.

`0.45 * min(1, log(sharp_cnorm+1)/log(1001)) + 0.13 * (1-|brightness-128|/128) + 0.10 * (min(face_count,3)/3) + 0.12 * eyes_open + 0.09 * smile + 0.05 * isolation + 0.04 * expression + 0.02 * frontal`

The weighted sum is then multiplied by an **exposure usability gate** (`_exposure_usability`): 1.0 across the normal range, ramping to 0 for a pitch-black or blown-out frame so a near-black-but-in-focus shot can't ride the sharpness term into the keep set. Photos below `LOW_QUALITY_THRESHOLD` (0.25) — including a similar/dup group whose *best* frame is below the bar — are flagged **REVIEW** (surfaced, not auto-kept, not auto-moved), never ARCHIVE/DELETE. A clearly-worse near-dup of a *good* keeper is still ARCHIVE (redundancy, not junk).

## Post-Change Checklist

- [ ] Code runs without errors (`venv\Scripts\python run.py`)
- [ ] Schema version incremented if DB columns changed
- [ ] Separation respected — no Qt in core/, no processing in ui/
- [ ] No cloud/API calls introduced
