# Changelog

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
