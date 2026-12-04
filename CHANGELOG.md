# Changelog

## Unreleased

- `tools/corruption_locator3.py`: backs up the header data of every video that reads correctly (`backupto`), checks
  files against those backups (`verifyfrom`), and writes a saved header back into damaged files (`restorefrom`),
  keeping the damaged bytes and undoing the restore if the file still does not read as it did. `--archive
  zip|tar.xz|7z|rar` packs each run's backups into an archive (RAR with a recovery record) and `--par2 PERCENT` adds
  PAR2 recovery files; `verifyfrom` tests the archives too.
- Both terminal scripts skip hidden files and folders, which includes macOS's `._name.mkv` AppleDouble files (Mac
  metadata, not video: they always failed the check and were moved), and NAS system folders such as `@eaDir` and
  `#recycle`. `--include-hidden` tests them too.
- `tools/corruption_locator.py`: the same MediaInfo check from a terminal, without Shoko, writing a Markdown report.
- `tools/corruption_locator2.py`: the same, plus `moveto DEST` / `copyto DEST` to move or copy the files that fail,
  with a confirmation question (or `--yes`), `--dry-run`, folder structure or `--flat`, companion files and
  `--on-exist`. Files keep their whole original path under the destination by default (`/a/b/c/file.ext` →
  `DEST/a/b/c/file.ext`; `--layout relative` or `--flat` for the others). It uses one CPU core by default
  (`--cores N`, `0` for no limit).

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
