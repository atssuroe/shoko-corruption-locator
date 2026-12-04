<p align="center"><img src="assets/social-banner.png" alt="Shoko Corruption Locator: find the video files MediaInfo can't read"></p>

# Shoko Corruption Locator

A [Shoko Server](https://shokoanime.com) 6 plugin that finds the video files in your library that MediaInfo cannot
read: the files behind lines like these in Shoko's log:

```
VideoService --- File /media/Movies/Example Movie (1999)/Example Movie (1999).mkv failed to read MediaInfo
```

Shoko logs the failure and moves on, so the broken files are easy to miss in a big library. This plugin tests the files
on purpose, lists every one that fails, and can then:

- **copy** or **move** them to a folder of your choice, and/or
- write a **report** (Markdown, CSV or plain text) of what failed and what was done.

The two are independent. For example:

| You want to… | Folders | Action | Report |
|---|---|---|---|
| Check one folder and keep copies of the bad files to inspect | *Movies* | Copy | none |
| Quarantine every bad file in the library, with a record of where each came from | all | Move | Markdown, written next to the moved files |
| Just get a list to look at | *TV Shows* | Leave | CSV or text, in a folder you choose |

## How it tests a file

| Check | What it does | When to use it |
|---|---|---|
| **Live** (default) | Asks Shoko to read the file's MediaInfo again, exactly as its import does (`IVideoService.ReadMediaInfoFromPath`). A file fails when the read returns nothing. | The real test. It opens every file, so a large library takes a while; lower *Files at once* on network shares. |
| **Quick** | Lists the files for which Shoko has no MediaInfo stored. Opens nothing. | A fast first look. A file Shoko has not read yet also shows up here, so check with Live before moving. |

Options:

- **Strict**: also report files MediaInfo *can* read but that have no video stream or a duration of zero.
- **Report missing files**: also list files Shoko knows about that are no longer on disk (never copied or moved).
- **Path contains**: only test files whose path inside the managed folder contains some text, e.g. `Show Name`.

A file that cannot be opened at all (permissions, I/O error) is listed as *Error while reading*, with the error.

## Copying and moving

- **Destination folder**: any absolute path on the Shoko server, created if needed, including a managed folder. The
  page warns when it is inside one: a folder Shoko *watches* for new files imports whatever lands there and tries to
  read it again; a managed folder with *watch for new files* turned off (or a folder outside Shoko) keeps them out of
  the library.
- **Keep folder structure** (default on): `destination/Movies/Example Movie (1984)/Example Movie (1984).mkv`. Off: every
  file directly in the destination.
- **Include companion files** (default on): files next to the video that start with its name, such as
  `Show - 01.en.ass` or `Show - 01.nfo`, go with it. Other videos (`Show - 01.v2.mkv`) never do.
- **If the file exists**: *Skip* (default; safe to run again), *Keep both* (adds ` (1)`), or *Overwrite*.
- **Tell Shoko about moved files** (default on): after a move, Shoko is asked to look at the old path so it drops the
  record straight away instead of waiting for the next scan. The new path is never announced, and your AniDB MyList
  is left alone.
- Moves across drives work (the file is copied, then the original deleted). Nothing is copied or moved after a scan is
  cancelled.

### Later, from the results

A scan with *Leave* is a safe first pass. Afterwards, tick files in the results table (or tick the header box for all),
choose **Copy** or **Move** and a destination at the bottom, and optionally **write a new report** (in the format and
folder from step 3) recording every file and where it went. The options above apply; a file that was already moved is
taken from its new place, so you can copy it or move it on again. Files missing from disk cannot be selected.

## Reports

| Format | Contents |
|---|---|
| Markdown (`.md`) | Settings and counts, a summary by problem, and a table of every file: name, managed folder, full path, size, problem, and (when copying/moving) the outcome and new location. File names are code-formatted so `[group](v2)` stays text. |
| CSV (`.csv`) | One row per file: `Folder, RelativePath, FileName, FullPath, SizeBytes, Problem, Detail, Action, ActionDetail, NewPath, CompanionFiles`. UTF-8 with a byte order mark, so Excel shows Japanese names correctly. |
| Text (`.txt`) | A few `#` comment lines, then one full (original) path per line, for scripts. |

Reports are named after the scan's start time, `corruption-report-20261204-073642.md`, and never overwrite an older
one. The *Report folder* defaults to the destination folder. Whether or not a report file was written, the last
results stay on the plugin's page (also after a restart) and can be downloaded there in any of the three formats.

## Using it

1. Install the plugin (below) and restart Shoko.
2. Open **Settings → Plugins → Shoko Corruption Locator**.
3. Tick the folders to scan (none = all), choose the check, what to do with failures, and the report.
4. **Run scan**. Progress shows on the page; **Cancel scan** stops after the files being read at that moment.
   A Move asks for confirmation on the page first.
5. Optionally tick files in the results and copy or move them from there (see above).
6. **Save as defaults** stores the form. The saved settings are also what the scheduled action
   **Shoko Corruption Locator: Scan With Saved Settings** runs, so you can schedule a regular check from Shoko's
   scheduled actions (it is manual-only until you do).

Only one scan runs at a time. The page and its API (`/api/plugin/shoko-corruption-locator/…`) are for administrators.

## Without Shoko: the terminal scripts

Two scripts in [`tools/`](tools) do the same MediaInfo check from a terminal on any machine with Python 3.9+ and
MediaInfo's command-line tool (`apt install mediainfo`, `brew install media-info`, or
[mediaarea.net](https://mediaarea.net/en/MediaInfo/Download)): **`corruption_identification.py`** finds the files that
fail and can move or copy them; **`corruption_protect.py`** protects the files that are still good, so damage found later
can be repaired.

A file fails when MediaInfo exits with an error, times out, or finds nothing in the file but the file itself. Hidden
files and folders are skipped: macOS's `._name.mkv` files (AppleDouble metadata a Mac writes next to files it copies to
a NAS or other non-Mac drive; a few KB, no video), `.DS_Store`, `.Trashes` and the like, and NAS system folders such as
Synology's `@eaDir` and `#recycle`. `--include-hidden` tests them too. Ctrl-C stops a
run cleanly and still writes its report. Both scripts can run unattended (cron, a scheduled task); their exit statuses
are listed in `--help`.

### corruption_identification.py: find, then move or copy

[`tools/corruption_identification.py`](tools/corruption_identification.py) writes a Markdown report of the files that fail
the check and can also move or copy them. Put `moveto DEST` or `copyto DEST` anywhere on the command line; the folders to scan default to the current
folder:

```bash
cd "/media/Movies"
python3 corruption_identification.py moveto "/filedestination/newfolder"
```

```bash
python3 corruption_identification.py "/media/Movies" "/media/TV Shows" copyto /mnt/backup/bad --strict
```

By default each file keeps its whole path under the destination, so `/media/Movies/Show/file.mkv`
moved to `/filedestination/newfolder` ends up at
`/filedestination/newfolder/media/Movies/Show/file.mkv`: you can always tell where it came from,
and moving it back is the same path without the destination in front.

After testing, it lists the failed files and asks `Move these N files to DEST? [y/N]`. Nothing is moved before you
answer `y`. To run it without a terminal (cron, a scheduled task), add `--yes`; without it, the script refuses to start
rather than wait for an answer nobody gives.

| Option | Meaning |
|---|---|
| `moveto DEST`, `copyto DEST` | Move or copy the failed files to DEST, created if needed (also `--move-to DEST` / `--copy-to DEST`) |
| `-y`, `--yes` | Do it without asking |
| `-n`, `--dry-run` | Show and report what would be moved or copied; change nothing |
| `--layout full` | **Default.** Each file keeps its whole original path under DEST: `/a/b/c/file.ext` moved to `/d/e/destination` becomes `/d/e/destination/a/b/c/file.ext` (on Windows `C:\a\file.ext` becomes `DEST\C\a\file.ext`) |
| `--layout relative` | `DEST/<scanned folder>/<path below it>`, e.g. `DEST/Movies/Show (1995)/file.mkv` |
| `--flat` | Every file directly in DEST (same as `--layout flat`) |
| `--no-companions` | Leave subtitles, NFOs and other files that share the video's name behind (by default they go with it) |
| `--cores N` | CPU cores the scan may use: **1 by default**, `0` for no limit. On Linux the script and every `mediainfo` it starts are pinned to that many cores (the last ones, leaving core 0 to the system); on Windows the same when `psutil` is installed; elsewhere (macOS) it tests at most N files at a time instead |
| `--on-exist skip\|rename\|overwrite` | When DEST already has the file: skip it (default; safe to run again), keep both (`file (1).mkv`), or overwrite |

Also: `--strict` (also report files with no video stream or a zero duration), `-j N` (files tested at once, default
2), `-t SECONDS` (MediaInfo timeout, default 60), `-c TEXT` (only paths containing TEXT), `-e mkv,mp4,…` (extensions),
`--mediainfo PATH`, `-o PATH` (report file or folder), `-q` (quiet), `--always-write` (a report even when nothing
failed), `--include-hidden`. The report goes into DEST when files were moved or copied (unless `-o` says otherwise), and records the
original path, what was done and the new location of every file. A destination inside a scanned folder is left out
of the scan, so files moved there are not tested again. Moves across drives work (copy, then delete); a copy cut
short by Ctrl-C is removed, and the files not reached yet stay where they are. The exit status is 0 when every file passed,
1 when some failed, 2 when the scan could not run and 3 when some failed file could not be moved or copied.

### corruption_protect.py: back up headers and parity, verify, repair, salvage

A video whose header is damaged is unplayable even though almost all of its data is fine.
[`tools/corruption_protect.py`](tools/corruption_protect.py) saves the header data of every video that reads
correctly, checks the files against those backups later, and writes a saved header back into a file whose header was
damaged.

```bash
python3 corruption_protect.py "/media/Movies" "/media/TV Shows" backupto "/backup/headers"
python3 corruption_protect.py verifyfrom "/backup/headers"
python3 corruption_protect.py restorefrom "/backup/headers"
```

What is saved for each file: for **MKV/WebM** everything before the first block of video (EBML header, segment info,
tracks, chapters, attached fonts), plus the cues, tags and other elements the seek head points to further on; for
**MP4/MOV** every top-level box except the media data (so the `moov` index is saved wherever it is, also at the end);
for **AVI** every chunk except the movie data (`hdrl`, `idx1`); and for every file the first and last MiB too
(`--head`, `--tail`), so other formats are covered. That is usually 1–2 MiB per file, more for MKVs with many fonts
(at most `--max-size`, 64 MiB). Backups mirror the whole path: `/a/b/c/file.mkv` is saved as
`DEST/a/b/c/file.mkv.sclhdr`, which also records the file's size, modification time, a SHA-256 of every saved region
and what MediaInfo saw (format and tracks).

- **`backupto`** only backs up files that pass the MediaInfo check, and re-reads only files whose size or modification
  time changed, so regular runs (e.g. nightly from cron; backing up asks nothing) are quick. A file that now
  fails keeps its earlier backup; when a changed file is backed up again, the previous backup is kept as `.prev`.
- **`verifyfrom`** reads only the saved regions of each file and compares them; it needs no MediaInfo and changes
  nothing. Folders after the command limit it; without them it checks every file in the backup.
- **`restorefrom`** writes the saved regions back only into files that are the same size as when backed up, whose
  saved regions differ, and that look damaged: MediaInfo cannot read them, or sees a different format or different
  tracks than at backup time, or their header changed although the file was not modified since (disk damage leaves the
  modification time alone; edits do not). A file that was edited and still reads as before is left alone
  (`--force` restores it anyway). The damaged bytes are saved next to the backup first (`.damaged-<time>`), and the
  file is tested again afterwards; if it does not read as it did, the damaged bytes are put back and the file is left
  exactly as it was. It asks before changing anything (`--yes` to skip, `--dry-run` to only see).

**A packed copy with parity.** `backupto` can also pack the backups it wrote into
`DEST/_archives/headers-<time>.<ext>` and protect that archive against damage:

```bash
python3 corruption_protect.py "/media/Movies" backupto "/backup/headers" --archive 7z --par2 10
```

| Option | Meaning |
|---|---|
| `--archive zip` / `tar.xz` | Made by Python itself; nothing to install |
| `--archive 7z` | Needs 7-Zip (`7z`, `7zz` or `7za`) |
| `--archive rar` | Needs RARLAB's `rar` (shareware; nothing free can create RAR files). Gets RAR's own recovery record, `--recovery` percent (default 5), which `rar r` uses to repair the archive |
| `--par2 PERCENT` | Creates PAR2 recovery files next to the archive with par2cmdline-turbo when installed, else [par2cmdline](https://github.com/Parchive/par2cmdline) (`apt install par2`, `brew install par2`), able to repair damage to about PERCENT % of it. Implies `--archive zip` when no format is given |
| `--archive-all` | Pack every backup, not only the ones written this run (the first run writes them all) |

Each run makes a new archive of what it wrote, so the archives together hold every version; the loose `.sclhdr` files
stay, since `verifyfrom` and `restorefrom` use them. `verifyfrom` also tests every archive (with its PAR2 files when
there are some) and prints the command that repairs a damaged one (`par2 repair …` or `rar r …`); extracting an
archive into DEST puts its backups back where they belong. Header backups compress only somewhat (video headers are
mostly binary; fonts and subtitles compress well). PAR2 is not part of a Synology's DSM: it needs a package from a
third-party source (Entware, Docker), or can be made on another computer from the archives.

**Parity for whole videos (`--par2-videos PERCENT`).** Header backups cannot help a file that was cut short or damaged
in the middle. With `--par2-videos 10`, `backupto` also creates [PAR2](https://github.com/Parchive/par2cmdline) parity
for every video that passes the check, under DEST next to its header backup (`DEST/a/b/c/file.mkv.par2` and one
recovery volume). It can rebuild the whole file, byte for byte, as long as no more than about 10 % of it is missing or
damaged, including a cut-off end.

```bash
python3 corruption_protect.py "/media/Movies" backupto "/backup/headers" --par2-videos 10
```

- **Space:** about PERCENT % of the videos' size (10 % of a 10 TB library is about 1 TB).
- **Time:** creating parity reads every byte. The script uses
  [par2cmdline-turbo](https://github.com/animetosho/par2cmdline-turbo) when it is installed, and plain par2cmdline
  otherwise; in a test on one core, turbo was about 8× faster (roughly 120–150 MB/s against 15–20 MB/s), which turns
  days for a big library into hours. Later runs only do new or changed files: an unchanged library is checked in a
  moment. `--cores` gives par2 more cores.
- **Which par2:** turbo usually installs as plain `par2` too, so the script asks every `par2` on the PATH for its version
  and prefers turbo wherever it is (also under the names `par2cmdline-turbo`, `par2turbo`); `--par2-path PATH` picks one.
  The run says which it used. Parity made by either can be checked and repaired by the other. To install turbo: a
  release from its [GitHub page](https://github.com/animetosho/par2cmdline-turbo/releases) (a single program file, also
  for ARM NAS boxes), or `pip install par2cmdline-turbo` (a third-party Python packaging of it).
- **Same rules as the header backups:** only files that pass the check get parity, a file that now fails keeps its
  earlier parity, and a file that changed and still reads gets new parity.
- **`verifyfrom`** checks parity for files whose size changed (it can tell whether they can be rebuilt). `--full` reads
  every file that has parity, which finds damage anywhere, also in the middle, but takes as long as creating it.
- **`restorefrom`** rebuilds files from parity in place: files whose size changed, files whose header could not be
  restored, and, with `--full`, files with damage anywhere. The damaged file par2 replaces is deleted once the repair is
  done (`--keep-damaged` keeps it under DEST).

**Salvaging files that were cut short.** A file that was cut short and has no parity, or lost more than its parity
covers, cannot be rebuilt. `restorefrom` then makes a **playable copy up to the cut**, in `DEST/_salvaged/<whole
original path>` (or `--salvage-to DIR`), and never changes the original:

- saved header regions that are still inside the file are written back;
- an MP4/MOV whose index (`moov`) was at the end has lost it, which makes the whole file unplayable; the index from the
  header backup is put back after the remaining data, so the part before the cut plays;
- with ffmpeg installed (`--ffmpeg PATH`; recommended), the copy is remuxed so players see a clean file with the right
  length. Without it, the copy plays up to the cut but still announces the full length.

The report says how much of the video survived (e.g. `0:41:12 of 0:47:30 (87%) playable`). `--no-salvage` turns this
off.

**Limits.** Header backups repair damaged headers; parity repairs anything up to its percentage; salvage keeps what is
left. A real backup is still the only protection against losing a disk, the NAS or a whole folder; on a Synology,
Btrfs snapshots (Snapshot Replication) also undo truncation and deletion in seconds.

Options shared with corruption_identification.py: `-j`, `--cores` (one core by default; par2 and ffmpeg follow it), `-t`,
`-e`, `-c`, `--include-hidden`, `--mediainfo`, `-o`, `-q`.

## Installing

Requires Shoko Server 6.0 or later.

- **From the plugin browser**: add this repository's manifest as a plugin source in Shoko:
  `https://raw.githubusercontent.com/atssuroe/shoko-corruption-locator/metadata/manifest.json`
  (the repository must be public for Shoko to read it).
- **By hand**: download `ShokoCorruptionLocator-vX.Y.Z-any.zip` from the
  [releases](https://github.com/atssuroe/shoko-corruption-locator/releases), unzip it into a folder in Shoko's
  `plugins` folder, and restart Shoko.

## Building

```bash
dotnet test ShokoCorruptionLocator.slnx
```

The .NET 10 SDK is needed. `src/ShokoCorruptionLocator.Core` holds the scan engine, copy/move and report writers and
does not reference Shoko; `src/ShokoCorruptionLocator.Plugin` is the Shoko-facing half (settings, scan service,
scheduled action, page and API).

### Releasing

Push an annotated version tag (`git tag -a v0.1.0 -m "notes"` then `git push origin v0.1.0`) or publish a GitHub
release with a version tag. The `release` workflow runs the tests, builds the zip with `shoko-build`, attaches it to
the release, and records it in `manifest.json` on the `metadata` branch, which Shoko's plugin browser reads.
Tags with a suffix (`v0.2.0-beta.1`) go to the Dev channel.

## Licence

MIT. See [LICENSE](LICENSE) and [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
