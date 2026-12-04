# Changelog

## Unreleased

Terminal scripts in `tools/`:

- `corruption_identification.py` finds the video files MediaInfo cannot read and writes a Markdown report; `moveto DEST`
  / `copyto DEST` move or copy them, keeping their whole path under DEST by default (`--layout relative`, `--flat`),
  with a confirmation question (or `--yes`), `--dry-run`, companion files, `--on-exist`, one CPU core by default
  (`--cores`), and hidden files and NAS system folders skipped (`--include-hidden`).
- `corruption_protect.py` protects the files that are still good: `backupto` saves each video's header regions (MKV,
  MP4/MOV, AVI aware), `verifyfrom` compares files with them, `restorefrom` writes them back into damaged files (keeping
  the damaged bytes, undoing the restore if it does not help). `--par2-videos PERCENT` adds PAR2 parity for whole
  videos, which `restorefrom` uses to rebuild files that were cut short or damaged anywhere (`--full` reads whole
  files). Files cut short beyond repair get a playable copy up to the cut in `DEST/_salvaged` (an MP4 index lost at the
  end is put back from the backup; ffmpeg remuxes when installed). `--archive zip|tar.xz|7z|rar` and `--par2 PERCENT`
  pack the header backups into archives with parity. PAR2 work uses par2cmdline-turbo when it is installed (found
  among every `par2` on the PATH by its version; `--par2-path` to choose), else par2cmdline.

## 0.2.0

- **Copy or move from the results.** Tick files in the results (or select all), choose Copy or Move and a
  destination, and optionally write a new report. Files already moved are taken from where they are now. The step 2
  options (folder structure, companion files, name clashes, telling Shoko) apply.
- **Fixed: a scan with Move never started** from the plugin's page inside Shoko. Shoko embeds the page in a frame
  that does not allow pop-ups, so the browser silently refused the "Move these files?" question. It is now asked on
  the page.
- A destination inside a managed folder is allowed (with a warning), and the warning now says whether Shoko watches
  that folder for new files.
- After a move, Shoko is told only about the old location, never the new one, so files moved into an unwatched
  managed folder are not imported.

## 0.1.0 (unreleased)

First version.

- Scans one, several or all of Shoko's managed folders, optionally only paths containing some text.
- **Live check:** reads every file's MediaInfo again through Shoko (`IVideoService.ReadMediaInfoFromPath`), the same
  read that logs `failed to read MediaInfo`. **Quick check:** lists the files Shoko saved no MediaInfo for, without
  opening any file.
- **Strict** option: also flags files that read but have no video stream or a zero duration. Optionally lists files
  Shoko knows that are missing from disk.
- Files that fail can be **copied** or **moved** to any folder, keeping the managed folder's structure or flat, with
  their subtitles and other same-named files. Name clashes: skip, keep both, or overwrite. After a move, Shoko is
  told about the old location.
- **Report**: Markdown, CSV or text, written to its own folder or the destination. Independent of copy/move. The last
  results are kept across restarts and can be downloaded from the page in any of the three formats.
- Its own page under Settings → Plugins, with live progress and cancel, and a scheduled action that runs the saved
  settings.
