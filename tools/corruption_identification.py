#!/usr/bin/env python3
"""Shoko Corruption Locator: corruption_identification.py. Find unreadable videos, then move or copy them.

Finds the video files that MediaInfo cannot read (what Shoko logs as "failed to read MediaInfo"), optionally moves
or copies them to another folder, and writes a Markdown report of what it found and did. Needs Python 3.9+ and the
MediaInfo command-line tool (`mediainfo`); nothing else.

    python3 corruption_identification.py moveto "/filedestination/newfolder"            # scan the current folder
    # /a/b/c/file.ext is moved to /filedestination/newfolder/a/b/c/file.ext (--layout relative or --flat for others)
    python3 corruption_identification.py "/media/Movies" moveto "/media/_Corrupt"
    python3 corruption_identification.py /anime/movies /anime/series copyto /mnt/backup/bad --strict
    python3 corruption_identification.py "/media/TV Shows"                                 # report only

`moveto DEST` / `copyto DEST` may stand anywhere among the arguments (or use --move-to / --copy-to). Without either,
nothing is moved or copied. Before moving or copying, the script lists the files and asks; pass --yes to skip the
question (needed when it runs without a terminal, e.g. from cron).

Exit status: 0 when every file passed, 1 when some failed, 2 when the scan could not run, 3 when some failed file
could not be moved or copied.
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

__version__ = "2.0.0"

# Shoko's default video extensions.
DEFAULT_EXTENSIONS = "mkv,mp4,avi,ogm,ogv,wmv,m4v,mov,webm,ts,m2ts,mts,flv,mpg,mpeg,vob,divx,rm,rmvb,3gp,f4v,asf,wtv"

REASONS = {
    "unreadable": "MediaInfo could not read the file",
    "no-video": "No video stream found",
    "zero-duration": "Duration is zero",
    "error": "Error while reading the file",
    "timeout": "MediaInfo timed out",
}

OUTCOMES = {
    "moved": "Moved",
    "copied": "Copied",
    "would-move": "Would move (dry run)",
    "would-copy": "Would copy (dry run)",
    "exists": "Skipped (already at destination)",
    "not-attempted": "Not attempted",
    "failed": "Failed",
}

ACTION_WORDS = ("moveto", "copyto", "move-to", "copy-to")

# Options followed by a value: a "moveto" right after one of these is that value, not the action.
VALUE_OPTIONS = ("--layout", "-o", "--output", "-c", "--contains", "-e", "--extensions", "-j", "--jobs", "-t", "--timeout",
                 "--mediainfo", "--on-exist", "--move-to", "--copy-to")


# ---- Finding and testing files ------------------------------------------------------------------------------------

# Never media: hidden files and folders (macOS "._name" AppleDouble metadata, .DS_Store, .AppleDouble, .Trashes …)
# and the system folders NAS boxes and Windows keep next to the media.
SYSTEM_FOLDERS = {"@eadir", "#recycle", "#snapshot", "@recycle", "@recently-snapshot", ".@__thumb", "$recycle.bin",
                  "system volume information", "lost+found"}


def is_hidden(name):
    return name.startswith(".") or name.lower() in SYSTEM_FOLDERS


def find_files(roots, extensions, contains, skip_folder=None, include_hidden=False):
    """Every video file under the roots, as (root, path) pairs, in path order. Nothing inside skip_folder."""
    found = []
    skipped = 0
    skip = os.path.realpath(skip_folder) if skip_folder else None
    for root in roots:
        if os.path.isfile(root):
            found.append((os.path.dirname(root) or ".", root))
            continue
        for folder, subfolders, names in os.walk(root, onerror=lambda error: print(f"warning: {error}", file=sys.stderr)):
            if skip:
                subfolders[:] = [name for name in subfolders if not is_inside(os.path.join(folder, name), skip)]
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


def is_inside(path, folder):
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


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


# ---- Moving and copying -----------------------------------------------------------------------------------------

def safe_part(name):
    """A folder or file name as the destination's system allows it: unchanged, except what it cannot store."""
    forbidden = '<>:"/\\|?*' if os.name == "nt" else "/"
    cleaned = "".join("_" if character in forbidden or character == "\0" or (os.name == "nt" and ord(character) < 32) else character for character in name)
    return cleaned if cleaned.strip() else "_"


def target_path(entry, destination, layout):
    """
    Where a failed file goes:
      full      destination/<the file's whole path>   /a/b/c/file.ext -> destination/a/b/c/file.ext (default)
      relative  destination/<scanned folder>/<path below it>
      flat      destination/<file>
    """
    name = os.path.basename(entry["path"])
    if layout == "flat":
        return os.path.join(destination, name)
    if layout == "full":
        return os.path.join(destination, *[safe_part(part) for part in full_path_parts(entry["path"])])
    relative = os.path.relpath(entry["path"], entry["root"])
    parts = [part for part in relative.split(os.sep) if part not in ("", ".", "..")]
    return os.path.join(destination, safe_part(entry["folder"]), *parts)


def full_path_parts(path, pathmod=os.path):
    """
    The folders and name of a file's whole path, for mirroring it under the destination: /a/b/c/file.ext gives
    a, b, c, file.ext; C:\\a\\file.ext gives C, a, file.ext; \\\\server\\share\\a\\file.ext gives server, share, a, file.ext.
    """
    drive, rest = pathmod.splitdrive(pathmod.abspath(path))
    separators = {pathmod.sep, pathmod.altsep} - {None}
    for separator in separators - {"/"}:
        drive, rest = drive.replace(separator, "/"), rest.replace(separator, "/")
    parts = [part.rstrip(":") for part in drive.split("/") if part.rstrip(":")]
    return parts + [part for part in rest.split("/") if part not in ("", ".", "..")]


def resolve_conflict(wanted, mode):
    """The path to write to, or None to skip because the name is taken."""
    if not os.path.lexists(wanted) or mode == "overwrite":
        return wanted
    if mode == "skip":
        return None
    stem, extension = os.path.splitext(wanted)
    for number in range(1, 10000):
        candidate = f"{stem} ({number}){extension}"
        if not os.path.lexists(candidate):
            return candidate
    return None


def companions(video, extensions):
    """Files next to the video whose name is the video's name plus more (Show - 01.en.ass), other than videos."""
    folder = os.path.dirname(video) or "."
    stem = os.path.splitext(os.path.basename(video))[0] + "."
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    return [os.path.join(folder, name) for name in names
            if name.lower().startswith(stem.lower())
            and name != os.path.basename(video)
            and os.path.splitext(name)[1][1:].lower() not in extensions
            and os.path.isfile(os.path.join(folder, name))]


def transfer(source, target, move, overwrite):
    """Moves or copies one file. A copy cut short by Ctrl-C is removed, so no half file is left behind."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if overwrite and os.path.lexists(target) and not os.path.isdir(target):
        os.remove(target)
    try:
        if move:
            shutil.move(source, target)  # A rename on the same drive; across drives a copy, then the original deleted.
        else:
            shutil.copy2(source, target)
    except BaseException:
        if os.path.exists(source) and os.path.exists(target) and not os.path.samefile(source, target):
            try:
                os.remove(target)
            except OSError:
                pass
        raise


def relocate(entry, destination, move, layout, with_companions, conflict, extensions, dry_run):
    """Moves or copies one failed file and its companions, recording the outcome on the entry."""
    wanted = target_path(entry, destination, layout)
    if os.path.realpath(wanted) == os.path.realpath(entry["path"]):
        entry.update(outcome="exists", detail_action="The file is already at the destination.")
        return
    target = resolve_conflict(wanted, conflict)
    if target is None:
        entry.update(outcome="exists", new_path=wanted, detail_action="A file of that name is already at the destination.")
        return

    extras = companions(entry["path"], extensions) if with_companions else []
    if dry_run:
        entry.update(outcome="would-move" if move else "would-copy", new_path=target, companions=extras)
        return

    try:
        transfer(entry["path"], target, move, conflict == "overwrite")
    except OSError as error:
        entry.update(outcome="failed", new_path=target, detail_action=str(error))
        return
    entry.update(outcome="moved" if move else "copied", new_path=target, companions=[])

    old_stem = os.path.splitext(os.path.basename(entry["path"]))[0]
    new_stem = os.path.splitext(os.path.basename(target))[0]
    left = []
    for extra in extras:
        name = os.path.basename(extra)
        extra_target = os.path.join(os.path.dirname(target), new_stem + name[len(old_stem):])
        if os.path.lexists(extra_target) and conflict != "overwrite":
            left.append(f"{name}: already at the destination")
            continue
        try:
            transfer(extra, extra_target, move, conflict == "overwrite")
            entry["companions"].append(extra_target)
        except OSError as error:
            left.append(f"{name}: {error}")
    if left:
        entry["detail_action"] = "Companion files left behind: " + "; ".join(left)


# ---- Report ---------------------------------------------------------------------------------------------------------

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


def markdown(failed, run):
    args = run["args"]
    lines = ["# Shoko Corruption Locator report", ""]
    if run["interrupted"]:
        lines += ["> **The scan was interrupted.** Only the files tested before it stopped are listed"
                  + (", and no file was moved or copied after it stopped." if run["action"] else "."), ""]
    if args.dry_run and run["action"]:
        lines += ["> **Dry run.** Nothing was moved or copied; the table shows what would have been done.", ""]
    lines += ["| | |", "|---|---|"]
    lines.append(f"| Started | {run['started']:%Y-%m-%d %H:%M:%S %z} |")
    lines.append(f"| Finished | {run['finished']:%Y-%m-%d %H:%M:%S %z} |")
    lines.append("| Folders | " + "<br>".join(code(os.path.abspath(root)) for root in run["roots"]) + " |")
    if args.contains:
        lines.append(f"| Path filter | {code(args.contains)} |")
    lines.append(f"| Check | MediaInfo {cell(run['version'])}{', strict' if args.strict else ''} |")
    lines.append(f"| CPU | {cell(run['cpu'])} |")
    lines.append(f"| Files tested | {run['tested']} of {run['total']} |")
    lines.append(f"| Files that failed | {len(failed)} |")
    if run["action"]:
        verb = "Moved to" if run["action"] == "move" else "Copied to"
        lines.append(f"| {verb} | {code(os.path.abspath(run['destination']))} |")
        done = sum(1 for entry in failed if entry.get("outcome") in ("moved", "copied", "would-move", "would-copy"))
        problems = sum(1 for entry in failed if entry.get("outcome") == "failed")
        lines.append(f"| {'Moved' if run['action'] == 'move' else 'Copied'} | {done} of {len(failed)}"
                     + (f" ({problems} failed)" if problems else "") + " |")
    lines.append("")

    if not failed:
        lines.append("No file failed the check.")
        return "\n".join(lines) + "\n"

    lines += ["## Summary", "", "| Problem | Files |", "|---|---:|"]
    for reason in REASONS:
        count = sum(1 for entry in failed if entry["reason"] == reason)
        if count:
            lines.append(f"| {REASONS[reason]} | {count} |")
    lines += ["", "## Files", ""]
    if run["action"]:
        lines += ["| # | File | Folder | Original path | Size | Problem | Action | New location |",
                  "|---:|---|---|---|---:|---|---|---|"]
    else:
        lines += ["| # | File | Folder | Path | Size | Problem |", "|---:|---|---|---|---:|---|"]
    for number, entry in enumerate(failed, 1):
        problem = REASONS[entry["reason"]] + (f": {entry['detail']}" if entry["detail"] else "")
        line = (f"| {number} | {code(os.path.basename(entry['path']))} | {cell(entry['folder'])} | {code(os.path.abspath(entry['path']))} "
                f"| {human_size(entry['size'])} | {cell(problem)} |")
        if run["action"]:
            action = OUTCOMES.get(entry.get("outcome"), "Not attempted")
            if entry.get("companions"):
                count = len(entry["companions"])
                action += f" (+{count} companion file{'s' if count != 1 else ''})"
            if entry.get("detail_action"):
                action += f": {entry['detail_action']}"
            line += f" {cell(action)} | {code(entry['new_path']) if entry.get('new_path') else ''} |"
        lines.append(line)
    return "\n".join(lines) + "\n"


def report_path(output, started):
    name = f"corruption-report-{started:%Y%m%d-%H%M%S}.md"
    if output is None:
        return name
    if os.path.isdir(output) or output.endswith(("/", os.sep)):
        os.makedirs(output, exist_ok=True)
        path = os.path.join(output, name)
    else:
        folder = os.path.dirname(output)
        if folder:
            os.makedirs(folder, exist_ok=True)
        return output
    stem, number = path[:-3], 1
    while os.path.exists(path):
        path = f"{stem}-{number}.md"
        number += 1
    return path


# ---- CPU limit -------------------------------------------------------------------------------------------------------

def limit_cpu(cores):
    """
    Keeps this script, and every mediainfo it starts, on `cores` CPU cores. Returns (description, pinned): pinned is
    False when the system offers no way to pin, and the caller then runs fewer files at once instead.
    """
    if cores <= 0:
        return "all cores", True
    if hasattr(os, "sched_setaffinity"):  # Linux: children inherit the affinity.
        try:
            available = sorted(os.sched_getaffinity(0))
            # The last cores, so the system's own work, which often lands on core 0, keeps it.
            chosen = available[-cores:] if cores < len(available) else available
            os.sched_setaffinity(0, chosen)
            return _describe(chosen, len(available)), True
        except OSError as error:
            print(f"warning: could not limit the CPU: {error}", file=sys.stderr)
            return "all cores (limit failed)", False
    try:  # Windows (and Linux) with psutil installed; new processes inherit the affinity on Windows too.
        import psutil  # type: ignore
        process = psutil.Process()
        available = sorted(process.cpu_affinity())
        chosen = available[-cores:] if cores < len(available) else available
        process.cpu_affinity(chosen)
        return _describe(chosen, len(available)), True
    except Exception:  # No psutil, or no affinity on this system (macOS).
        return f"not pinned: this system cannot pin to a core, so at most {cores} file{'s' if cores != 1 else ''} at a time", False


def _describe(chosen, available):
    names = ", ".join(str(core) for core in chosen)
    return (f"core {names}" if len(chosen) == 1 else f"cores {names}") + f" of {available}"


# ---- Terminal ---------------------------------------------------------------------------------------------------------

class Progress:
    """One updating line on stderr when it is a terminal; nothing otherwise."""

    def __init__(self, total, enabled, label="tested"):
        self.total, self.enabled, self.done, self.failed, self.label = total, enabled and sys.stderr.isatty(), 0, 0, label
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
            counts = f"{self.failed} failed, " if self.label == "tested" else ""
            head = f"\r[{self.done}/{self.total} {self.label}] {counts}~{eta:.0f}s left  "
            name = os.path.basename(path)
            room = max(width - len(head) - 1, 10)
            sys.stderr.write(head + (name if len(name) <= room else name[: room - 1] + "…").ljust(room))
            sys.stderr.flush()

    def end(self):
        if self.enabled:
            sys.stderr.write("\n")


def split_action(argv):
    """Takes `moveto DEST` / `copyto DEST` out of the arguments, wherever they are."""
    rest, action, destination = [], None, None
    index = 0
    while index < len(argv):
        word = argv[index]
        if word.lower() in ACTION_WORDS and (index == 0 or argv[index - 1] not in VALUE_OPTIONS):
            if action:
                raise SystemExit("error: give only one of moveto / copyto.")
            if index + 1 >= len(argv):
                raise SystemExit(f"error: '{word}' needs a destination folder after it, e.g. {word} \"/filedestination/newfolder\"")
            action, destination = ("move" if word.lower().startswith("move") else "copy"), argv[index + 1]
            index += 2
            continue
        rest.append(word)
        index += 1
    return rest, action, destination


def ask(question):
    try:
        return input(question).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        argv, action, destination = split_action(argv)
    except SystemExit as stop:
        print(stop, file=sys.stderr)
        return 2

    parser = argparse.ArgumentParser(
        prog=os.path.basename(sys.argv[0]) or "corruption_identification.py",
        usage="%(prog)s [FOLDER ...] [moveto DEST | copyto DEST] [options]",
        description="Find video files that MediaInfo cannot read, optionally move or copy them, and write a Markdown report.",
        epilog='Examples:\n  %(prog)s moveto "/filedestination/newfolder"\n  %(prog)s "/media/Movies" copyto /mnt/backup/bad --strict\n\n'
               "Without moveto/copyto nothing is moved or copied. FOLDER defaults to the current folder.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folders", nargs="*", metavar="FOLDER", help="folders (searched recursively) or single files to test; default: the current folder")
    parser.add_argument("--move-to", metavar="DEST", help="same as `moveto DEST`")
    parser.add_argument("--copy-to", metavar="DEST", help="same as `copyto DEST`")
    parser.add_argument("-y", "--yes", action="store_true", help="move or copy without asking first (needed without a terminal)")
    parser.add_argument("-n", "--dry-run", action="store_true", help="show and report what would be moved or copied, and change nothing")
    parser.add_argument("--layout", choices=("full", "relative", "flat"), default="full",
                        help="where files go in DEST: full = DEST/<whole original path> (default: /a/b/c/file.ext -> DEST/a/b/c/file.ext); "
                             "relative = DEST/<scanned folder>/<path below it>; flat = all directly in DEST")
    parser.add_argument("--flat", action="store_const", const="flat", dest="layout", help="same as --layout flat")
    parser.add_argument("--no-companions", action="store_true", help="leave subtitles and other files that share the video's name behind")
    parser.add_argument("--on-exist", choices=("skip", "rename", "overwrite"), default="skip", help="when DEST already has the file: skip (default), rename (keep both) or overwrite")
    parser.add_argument("-o", "--output", help="report file, or a folder for corruption-report-<time>.md (default: DEST when files were moved or copied, else the current folder)")
    parser.add_argument("-s", "--strict", action="store_true", help="also report files that read but have no video stream or a zero duration")
    parser.add_argument("-j", "--jobs", type=int, default=2, help="files tested at once (default 2; keep it low on network shares)")
    parser.add_argument("--cores", type=int, default=1, metavar="N", help="CPU cores the scan may use (default 1; 0 = no limit)")
    parser.add_argument("-t", "--timeout", type=int, default=60, help="seconds to wait for MediaInfo on one file (default 60)")
    parser.add_argument("-e", "--extensions", default=DEFAULT_EXTENSIONS, help="comma-separated video extensions to test")
    parser.add_argument("-c", "--contains", help="only test files whose path (below the folder given) contains this text, case ignored")
    parser.add_argument("--mediainfo", default=os.environ.get("MEDIAINFO", "mediainfo"), help="the mediainfo program (default: mediainfo on PATH)")
    parser.add_argument("--include-hidden", action="store_true", help="also test hidden files and folders (names starting with '.', such as macOS '._' files) and NAS system folders such as @eaDir")
    parser.add_argument("--always-write", action="store_true", help="write the report even when no file failed")
    parser.add_argument("-q", "--quiet", action="store_true", help="no progress line and no list of failures on screen")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    if args.move_to or args.copy_to:
        if action or (args.move_to and args.copy_to):
            print("error: give only one of moveto / copyto / --move-to / --copy-to.", file=sys.stderr)
            return 2
        action, destination = ("move", args.move_to) if args.move_to else ("copy", args.copy_to)
    roots = args.folders or ["."]
    cpu, pinned = limit_cpu(args.cores)
    if not pinned and args.cores > 0:
        # Without pinning, one mediainfo at a time keeps the scan to about one core per --cores.
        args.jobs = min(args.jobs, args.cores)

    mediainfo = shutil.which(args.mediainfo)
    if not mediainfo:
        print(f"error: '{args.mediainfo}' was not found. Install MediaInfo's command-line tool "
              "(apt install mediainfo, brew install media-info, or https://mediaarea.net/en/MediaInfo/Download), "
              "or pass its path with --mediainfo.", file=sys.stderr)
        return 2
    missing = [folder for folder in roots if not os.path.exists(folder)]
    if missing:
        print("error: not found: " + ", ".join(missing), file=sys.stderr)
        return 2
    if action:
        destination = os.path.abspath(os.path.expanduser(destination))
        if os.path.exists(destination) and not os.path.isdir(destination):
            print(f"error: the destination {destination} is a file, not a folder.", file=sys.stderr)
            return 2
        if not args.yes and not args.dry_run and not sys.stdin.isatty():
            print(f"error: to {action} files without a terminal to answer the question, add --yes (or --dry-run to only see what would happen).", file=sys.stderr)
            return 2
    try:
        version = subprocess.run([mediainfo, "--Version"], stdout=subprocess.PIPE, timeout=15, check=False).stdout.decode().strip().splitlines()[-1]
        version = version.split(" - ")[-1].replace("MediaInfoLib", "").strip() or version
    except (OSError, subprocess.TimeoutExpired, IndexError):
        version = "(version unknown)"

    extensions = {extension.strip().lower().lstrip(".") for extension in args.extensions.split(",") if extension.strip()}
    started = datetime.datetime.now().astimezone()
    # A destination inside a scanned folder is left out of the scan, so files moved there before are not tested again.
    files, hidden = find_files(roots, extensions, args.contains, skip_folder=destination if action else None, include_hidden=args.include_hidden)
    if hidden and not args.quiet:
        print(f"Skipping {hidden} hidden file{'s' if hidden != 1 else ''} (such as macOS '._' metadata files); --include-hidden tests them too.", file=sys.stderr)
    if not args.quiet:
        print(f"Testing {len(files)} files with MediaInfo {version}, {max(args.jobs, 1)} at a time ({cpu})…", file=sys.stderr)

    # ---- Test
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
                failed.append({"root": root, "path": path, "folder": os.path.basename(os.path.abspath(root)) or root,
                               "reason": reason, "detail": detail, "size": size, "companions": []})
            progress.tick(bool(result), path)
    except KeyboardInterrupt:
        interrupted = True
        pool.shutdown(wait=False, cancel_futures=True)
    finally:
        pool.shutdown(wait=not interrupted)
    progress.end()

    failed.sort(key=lambda entry: entry["path"].lower())
    if not args.quiet or (action and not args.yes and not args.dry_run):
        for entry in failed:
            print(f"FAILED  {entry['path']}  ({REASONS[entry['reason']]})", file=sys.stderr)
    if not args.quiet:
        print(f"{len(failed)} of {tested} files failed{' (interrupted)' if interrupted else ''}.", file=sys.stderr)

    # ---- Move or copy
    status = 1 if failed else 0
    relocated = False
    if action and failed:
        if interrupted:
            print(f"Nothing was {action}d: the scan was interrupted.", file=sys.stderr)
            for entry in failed:
                entry.update(outcome="not-attempted", detail_action="The scan was interrupted.")
        else:
            confirmed = args.yes or args.dry_run or ask(f"{action.capitalize()} these {len(failed)} files to {destination}? [y/N] ")
            if not confirmed:
                print(f"Nothing was {action}d.", file=sys.stderr)
                for entry in failed:
                    entry.update(outcome="not-attempted", detail_action="Not confirmed.")
            else:
                relocated = not args.dry_run
                moving = Progress(len(failed), not args.quiet, "moved" if action == "move" else "copied")
                stopped = False
                for entry in failed:
                    if stopped:
                        entry.update(outcome="not-attempted", detail_action="Stopped with Ctrl-C.")
                        continue
                    try:
                        relocate(entry, destination, action == "move", args.layout, not args.no_companions, args.on_exist, extensions, args.dry_run)
                    except KeyboardInterrupt:
                        stopped = True
                        entry.update(outcome="not-attempted", detail_action="Stopped with Ctrl-C; the file was left where it was.")
                        continue
                    moving.tick(False, entry["path"])
                moving.end()
                if stopped:
                    interrupted = True
                    print(f"Stopped: the rest were not {action}d.", file=sys.stderr)
                for entry in failed:
                    if entry.get("outcome") in ("failed", "exists") and not args.quiet:
                        print(f"{OUTCOMES[entry['outcome']].upper()}  {entry['path']}  {entry.get('detail_action', '')}", file=sys.stderr)
                done = sum(1 for entry in failed if entry.get("outcome") in ("moved", "copied", "would-move", "would-copy"))
                verb = {"move": "moved", "copy": "copied"}[action]
                print(f"{done} of {len(failed)} files {'would be ' + verb if args.dry_run else verb} to {destination}.", file=sys.stderr)
                if any(entry.get("outcome") == "failed" for entry in failed):
                    status = 3

    # ---- Report
    finished = datetime.datetime.now().astimezone()
    if failed or args.always_write:
        # The report goes with the files when they were moved or copied; otherwise to the current folder.
        output = args.output or (destination + os.sep if relocated else None)
        try:
            path = report_path(output, started)
            run = {"args": args, "roots": roots, "tested": tested, "total": len(files), "started": started, "finished": finished,
                   "interrupted": interrupted, "version": version, "cpu": cpu, "action": action, "destination": destination}
            with open(path, "w", encoding="utf-8", newline="\n") as report:
                report.write(markdown(failed, run))
            print(f"Report: {os.path.abspath(path)}", file=sys.stderr)
        except OSError as error:
            print(f"error: the report could not be written: {error}", file=sys.stderr)
            status = max(status, 2)
    elif not args.quiet:
        print("No report written: nothing failed (use --always-write to write one anyway).", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
