#!/usr/bin/env python3
"""Shoko Corruption Locator, terminal edition.

Finds the video files that MediaInfo cannot read (what Shoko logs as "failed to read MediaInfo") and writes a
Markdown report of them. Needs Python 3.9+ and the MediaInfo command-line tool (`mediainfo`); nothing else.

    python3 corruption_locator.py "/share/Public/Anime/Anime Movies" -o report.md
    python3 corruption_locator.py /anime/movies /anime/series --strict --jobs 4 -o /reports/

Exit status: 0 when every file passed, 1 when some failed, 2 when the scan could not run.
"""

import argparse
import concurrent.futures
import datetime
import json
import os
import shutil
import subprocess
import sys
import threading
import time

__version__ = "0.2.0"

# Shoko's default video extensions.
DEFAULT_EXTENSIONS = "mkv,mp4,avi,ogm,ogv,wmv,m4v,mov,webm,ts,m2ts,mts,flv,mpg,mpeg,vob,divx,rm,rmvb,3gp,f4v,asf,wtv"

REASONS = {
    "unreadable": "MediaInfo could not read the file",
    "no-video": "No video stream found",
    "zero-duration": "Duration is zero",
    "error": "Error while reading the file",
    "timeout": "MediaInfo timed out",
}


# Never media: hidden files and folders (macOS "._name" AppleDouble metadata, .DS_Store, .AppleDouble, .Trashes …)
# and the system folders NAS boxes and Windows keep next to the media.
SYSTEM_FOLDERS = {"@eadir", "#recycle", "#snapshot", "@recycle", "@recently-snapshot", ".@__thumb", "$recycle.bin",
                  "system volume information", "lost+found"}


def is_hidden(name):
    return name.startswith(".") or name.lower() in SYSTEM_FOLDERS


def find_files(roots, extensions, contains, include_hidden=False):
    """Every video file under the roots, as (root, path) pairs, in path order."""
    found = []
    skipped = 0
    for root in roots:
        if os.path.isfile(root):
            found.append((os.path.dirname(root) or ".", root))
            continue
        for folder, subfolders, names in os.walk(root, onerror=lambda error: print(f"warning: {error}", file=sys.stderr)):
            if not include_hidden:
                subfolders[:] = [name for name in subfolders if not is_hidden(name)]
            subfolders.sort()
            for name in sorted(names):
                if os.path.splitext(name)[1][1:].lower() not in extensions:
                    continue
                if not include_hidden and is_hidden(name):
                    skipped += 1
                    continue
                path = os.path.join(folder, name)
                if contains and contains.lower() not in os.path.relpath(path, root).lower():
                    continue
                found.append((root, path))
    return found, skipped


def probe(path, mediainfo, timeout, strict):
    """Runs MediaInfo on one file. Returns None when it passed, else (reason, detail)."""
    try:
        result = subprocess.run(
            [mediainfo, "--Output=JSON", path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return "timeout", f"no answer after {timeout} s"
    except OSError as error:
        return "error", str(error)

    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        return "unreadable", detail or f"mediainfo exited with status {result.returncode}"
    try:
        tracks = (json.loads(result.stdout.decode("utf-8", "replace") or "null") or {}).get("media", {}).get("track", [])
    except (ValueError, AttributeError):
        return "unreadable", "MediaInfo's output could not be read"

    general = next((track for track in tracks if track.get("@type") == "General"), None)
    # What Shoko treats as a failed read: no media at all, or nothing in it but the file itself.
    if not general or not any(track.get("@type") != "General" for track in tracks):
        return "unreadable", None
    if strict:
        if not any(track.get("@type") == "Video" for track in tracks):
            return "no-video", None
        try:
            if float(general.get("Duration") or 0) <= 0:
                return "zero-duration", None
        except ValueError:
            return "zero-duration", f"duration '{general.get('Duration')}'"
    return None


def human_size(size):
    value, unit = float(size), 0
    units = ["B", "KB", "MB", "GB", "TB"]
    while value >= 1024 and unit < len(units) - 1:
        value /= 1024
        unit += 1
    return f"{size} B" if unit == 0 else f"{value:.0f} {units[unit]}" if value >= 100 else f"{value:.1f} {units[unit]}"


def code(text):
    """A path as inline code, so "[group](v2)" stays text; pipes are escaped for the table."""
    text = text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")
    return f"`` {text} ``" if "`" in text else f"`{text}`"


def cell(text):
    for old, new in (("\\", "\\\\"), ("|", "\\|"), ("\r", " "), ("\n", " "), ("[", "\\["), ("*", "\\*"), ("_", "\\_"), ("<", "&lt;")):
        text = text.replace(old, new)
    return text


def markdown(failed, roots, tested, total, started, finished, args, interrupted, version):
    lines = ["# Shoko Corruption Locator report", ""]
    if interrupted:
        lines += ["> **The scan was interrupted.** Only the files tested before it stopped are listed.", ""]
    lines += ["| | |", "|---|---|"]
    lines.append(f"| Started | {started:%Y-%m-%d %H:%M:%S %z} |")
    lines.append(f"| Finished | {finished:%Y-%m-%d %H:%M:%S %z} |")
    lines.append("| Folders | " + "<br>".join(code(os.path.abspath(root)) for root in roots) + " |")
    if args.contains:
        lines.append(f"| Path filter | {code(args.contains)} |")
    lines.append(f"| Check | MediaInfo {cell(version)}{', strict' if args.strict else ''} |")
    lines.append(f"| Files tested | {tested} of {total} |")
    lines.append(f"| Files that failed | {len(failed)} |")
    lines.append("")

    if not failed:
        lines.append("No file failed the check.")
        return "\n".join(lines) + "\n"

    lines += ["## Summary", "", "| Problem | Files |", "|---|---:|"]
    for reason in REASONS:
        count = sum(1 for entry in failed if entry["reason"] == reason)
        if count:
            lines.append(f"| {REASONS[reason]} | {count} |")
    lines += ["", "## Files", "", "| # | File | Folder | Path | Size | Problem |", "|---:|---|---|---|---:|---|"]
    for number, entry in enumerate(failed, 1):
        problem = REASONS[entry["reason"]] + (f": {entry['detail']}" if entry["detail"] else "")
        lines.append(f"| {number} | {code(os.path.basename(entry['path']))} | {cell(entry['folder'])} | {code(os.path.abspath(entry['path']))} "
                     f"| {human_size(entry['size'])} | {cell(problem)} |")
    return "\n".join(lines) + "\n"


def report_path(output, started):
    name = f"corruption-report-{started:%Y%m%d-%H%M%S}.md"
    if output is None:
        return name
    if os.path.isdir(output) or output.endswith(("/", os.sep)):
        os.makedirs(output, exist_ok=True)
        return os.path.join(output, name)
    folder = os.path.dirname(output)
    if folder:
        os.makedirs(folder, exist_ok=True)
    return output


class Progress:
    """One updating line on stderr when it is a terminal; nothing otherwise."""

    def __init__(self, total, enabled):
        self.total, self.enabled, self.done, self.failed = total, enabled and sys.stderr.isatty(), 0, 0
        self.started = time.monotonic()
        self.lock = threading.Lock()

    def tick(self, failed, path):
        with self.lock:
            self.done += 1
            self.failed += failed
            if not self.enabled:
                return
            width = shutil.get_terminal_size((100, 20)).columns
            elapsed = time.monotonic() - self.started
            eta = elapsed / self.done * (self.total - self.done)
            head = f"\r[{self.done}/{self.total}] {self.failed} failed, ~{eta:.0f}s left  "
            name = os.path.basename(path)
            room = max(width - len(head) - 1, 10)
            sys.stderr.write(head + (name if len(name) <= room else name[: room - 1] + "…").ljust(room))
            sys.stderr.flush()

    def end(self):
        if self.enabled:
            sys.stderr.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Find video files that MediaInfo cannot read and write a Markdown report of them.",
        epilog="Example: %(prog)s \"/share/Public/Anime/Anime Movies\" -o ~/reports/")
    parser.add_argument("folders", nargs="+", help="folders (searched recursively) or single files to test")
    parser.add_argument("-o", "--output", help="report file, or a folder to put corruption-report-<time>.md in (default: current folder)")
    parser.add_argument("-s", "--strict", action="store_true", help="also report files that read but have no video stream or a zero duration")
    parser.add_argument("-j", "--jobs", type=int, default=2, help="files tested at once (default 2; keep it low on network shares)")
    parser.add_argument("-t", "--timeout", type=int, default=60, help="seconds to wait for MediaInfo on one file (default 60)")
    parser.add_argument("-e", "--extensions", default=DEFAULT_EXTENSIONS, help="comma-separated video extensions to test")
    parser.add_argument("-c", "--contains", help="only test files whose path (below the folder given) contains this text, case ignored")
    parser.add_argument("--mediainfo", default=os.environ.get("MEDIAINFO", "mediainfo"), help="the mediainfo program (default: mediainfo on PATH)")
    parser.add_argument("--include-hidden", action="store_true", help="also test hidden files and folders (names starting with '.', such as macOS '._' files) and NAS system folders such as @eaDir")
    parser.add_argument("--always-write", action="store_true", help="write the report even when no file failed")
    parser.add_argument("-q", "--quiet", action="store_true", help="no progress line and no list of failures on screen")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    mediainfo = shutil.which(args.mediainfo)
    if not mediainfo:
        print(f"error: '{args.mediainfo}' was not found. Install MediaInfo's command-line tool "
              "(apt install mediainfo, brew install media-info, or https://mediaarea.net/en/MediaInfo/Download), "
              "or pass its path with --mediainfo.", file=sys.stderr)
        return 2
    missing = [folder for folder in args.folders if not os.path.exists(folder)]
    if missing:
        print("error: not found: " + ", ".join(missing), file=sys.stderr)
        return 2
    try:
        version = subprocess.run([mediainfo, "--Version"], stdout=subprocess.PIPE, timeout=15, check=False).stdout.decode().strip().splitlines()[-1]
        version = version.split(" - ")[-1].replace("MediaInfoLib", "").strip() or version
    except (OSError, subprocess.TimeoutExpired, IndexError):
        version = "(version unknown)"

    extensions = {extension.strip().lower().lstrip(".") for extension in args.extensions.split(",") if extension.strip()}
    started = datetime.datetime.now().astimezone()
    files, hidden = find_files(args.folders, extensions, args.contains, include_hidden=args.include_hidden)
    if hidden and not args.quiet:
        print(f"Skipping {hidden} hidden file{'s' if hidden != 1 else ''} (such as macOS '._' metadata files); --include-hidden tests them too.", file=sys.stderr)
    if not args.quiet:
        print(f"Testing {len(files)} files with MediaInfo {version}, {max(args.jobs, 1)} at a time…", file=sys.stderr)

    progress = Progress(len(files), not args.quiet)
    failed, tested, interrupted = [], 0, False
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(args.jobs, 1))
    try:
        futures = {pool.submit(probe, path, mediainfo, args.timeout, args.strict): (root, path) for root, path in files}
        for future in concurrent.futures.as_completed(futures):
            root, path = futures[future]
            result = future.result()
            tested += 1
            if result:
                reason, detail = result
                try:
                    size = os.path.getsize(path)
                except OSError:
                    size = 0
                failed.append({"path": path, "folder": os.path.basename(os.path.abspath(root)) or root, "reason": reason, "detail": detail, "size": size})
            progress.tick(bool(result), path)
    except KeyboardInterrupt:
        interrupted = True
        pool.shutdown(wait=False, cancel_futures=True)
    finally:
        pool.shutdown(wait=not interrupted)
    progress.end()

    failed.sort(key=lambda entry: entry["path"].lower())
    finished = datetime.datetime.now().astimezone()
    if not args.quiet:
        for entry in failed:
            print(f"FAILED  {entry['path']}  ({REASONS[entry['reason']]})", file=sys.stderr)
        print(f"{len(failed)} of {tested} files failed{' (interrupted)' if interrupted else ''}.", file=sys.stderr)

    if failed or args.always_write:
        path = report_path(args.output, started)
        with open(path, "w", encoding="utf-8", newline="\n") as report:
            report.write(markdown(failed, args.folders, tested, len(files), started, finished, args, interrupted, version))
        print(f"Report: {os.path.abspath(path)}", file=sys.stderr)
    elif not args.quiet:
        print("No report written: nothing failed (use --always-write to write one anyway).", file=sys.stderr)

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
