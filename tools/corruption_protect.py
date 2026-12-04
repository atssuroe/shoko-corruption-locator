#!/usr/bin/env python3
"""Shoko Corruption Locator: corruption_protect.py. Protect videos: back up headers and parity, verify, repair, salvage.

A video whose header is damaged is unplayable even though almost all of its data is fine. This script saves the
header data of every video that still reads correctly, so a header damaged later (bit rot, a bad write, a partial
overwrite) can be written back.

    python3 corruption_protect.py backupto "/backup/headers"                     # back up the current folder
    python3 corruption_protect.py "/media/Movies" "/media/TV Shows" backupto "/backup/headers"
    python3 corruption_protect.py verifyfrom "/backup/headers"                   # check every backed-up file
    python3 corruption_protect.py restorefrom "/backup/headers"                  # repair the damaged ones
    python3 corruption_protect.py backupto "/backup/headers" --archive 7z --par2 10  # also a packed copy with parity
    python3 corruption_protect.py backupto "/backup/headers" --par2-videos 10    # also parity for the whole videos
    python3 corruption_protect.py verifyfrom "/backup/headers" --full            # also read whole files against parity

What is saved per file ("regions"):
  MKV/WebM   everything before the first cluster (EBML header, segment info, tracks, chapters, attachments such
             as fonts, ...), plus the cues, tags and other elements the seek head points to further on
  MP4/MOV    every top-level box except the media data (ftyp, moov wherever it is, ...)
  AVI        every chunk except the movie data (hdrl, idx1, ...)
  any file   the first and last MiB as well (--head / --tail), so formats without a known layout are covered too

Backups mirror the file's whole path: /a/b/c/file.mkv is saved as DEST/a/b/c/file.mkv.sclhdr. Re-running backupto
only reads files that changed (size or modification time), so it is quick after the first run. Only files that pass
the MediaInfo check are backed up, and a backup is never replaced by one taken from a file that now fails.

restorefrom only touches a file when its size is unchanged, its saved regions differ, and it looks damaged: MediaInfo
cannot read it, or sees a different format or different tracks than when it was backed up, or its header changed
although the file was not modified since (disk damage leaves the modification time alone; edits do not). A file that
was edited and still reads as before is left alone (--force restores it anyway). The damaged bytes are saved next to the backup first, and the file is
tested again afterwards: if it still fails, the damaged bytes are put back, leaving the file exactly as it was.

Header backups protect headers. For the rest of the file there are two more tools:
  --par2-videos PERCENT   PAR2 parity for whole videos (kept under DEST next to the header backups): restorefrom rebuilds
                          a file that was cut short or damaged anywhere, as long as no more than about PERCENT % of it is
                          lost. Needs par2cmdline-turbo (used when installed; about 8x faster) or
                          par2cmdline. Creating it reads every byte, so the first run over a big library takes long;
                          later runs only do new or changed files.
  salvage                 a file that was cut short and cannot be rebuilt gets a playable copy up to the cut, in
                          DEST/_salvaged/<whole path>: saved header regions written back, an MP4 index that was at the end
                          (and so was lost) put back from the backup, and, with ffmpeg installed, a clean remux.
                          The original is never changed by a salvage.
None of this is a substitute for a real backup.

Needs Python 3.9+ and the MediaInfo command-line tool (`mediainfo`). Optional: par2cmdline-turbo or par2cmdline for
parity, ffmpeg for tidy salvaged copies, 7-Zip or rar for those archive formats.

Exit status: 0 all fine, 1 problems found (failed/damaged files), 2 could not run, 3 some restore did not succeed.
"""

import argparse
import concurrent.futures
import datetime
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time

__version__ = "3.0.0"

DEFAULT_EXTENSIONS = "mkv,mp4,avi,ogm,ogv,wmv,m4v,mov,webm,ts,m2ts,mts,flv,mpg,mpeg,vob,divx,rm,rmvb,3gp,f4v,asf,wtv"
BACKUP_SUFFIX = ".sclhdr"
MAGIC = b"SCLHDR1\n"
MIB = 1024 * 1024

COMMANDS = {"backupto": "backup", "backup-to": "backup", "verifyfrom": "verify", "verify-from": "verify",
            "restorefrom": "restore", "restore-from": "restore"}
VALUE_OPTIONS = ("-o", "--output", "-c", "--contains", "-e", "--extensions", "-j", "--jobs", "-t", "--timeout",
                 "--mediainfo", "--cores", "--head", "--tail", "--max-size")

SYSTEM_FOLDERS = {"@eadir", "#recycle", "#snapshot", "@recycle", "@recently-snapshot", ".@__thumb", "$recycle.bin",
                  "system volume information", "lost+found"}


# ---- Files ----------------------------------------------------------------------------------------------------------

def is_hidden(name):
    return name.startswith(".") or name.lower() in SYSTEM_FOLDERS


def is_inside(path, folder):
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def find_files(roots, extensions, contains, skip_folder=None, include_hidden=False):
    """Every video file under the roots, as absolute paths in path order; and how many hidden files were skipped."""
    found, skipped = [], 0
    for root in roots:
        if os.path.isfile(root):
            found.append(os.path.abspath(root))
            continue
        for folder, subfolders, names in os.walk(root, onerror=lambda error: print(f"warning: {error}", file=sys.stderr)):
            subfolders[:] = sorted(name for name in subfolders
                                   if (include_hidden or not is_hidden(name))
                                   and not (skip_folder and is_inside(os.path.join(folder, name), skip_folder)))
            for name in sorted(names):
                if os.path.splitext(name)[1][1:].lower() not in extensions:
                    continue
                if not include_hidden and is_hidden(name):
                    skipped += 1
                    continue
                path = os.path.join(folder, name)
                if contains and contains.lower() not in os.path.relpath(path, root).lower():
                    continue
                found.append(os.path.abspath(path))
    return found, skipped


def full_path_parts(path, pathmod=os.path):
    """/a/b/c/file.mkv -> a, b, c, file.mkv; C:\\a\\file.mkv -> C, a, file.mkv; \\\\nas\\share\\f.mkv -> nas, share, f.mkv."""
    drive, rest = pathmod.splitdrive(pathmod.abspath(path))
    for separator in {pathmod.sep, pathmod.altsep} - {None, "/"}:
        drive, rest = drive.replace(separator, "/"), rest.replace(separator, "/")
    parts = [part.rstrip(":") for part in drive.split("/") if part.rstrip(":")]
    return parts + [part for part in rest.split("/") if part not in ("", ".", "..")]


def safe_part(name):
    forbidden = '<>:"/\\|?*' if os.name == "nt" else "/"
    cleaned = "".join("_" if character in forbidden or character == "\0" or (os.name == "nt" and ord(character) < 32) else character for character in name)
    return cleaned if cleaned.strip() else "_"


def backup_path(destination, video):
    return os.path.join(destination, *[safe_part(part) for part in full_path_parts(video)]) + BACKUP_SUFFIX


# ---- MediaInfo check -----------------------------------------------------------------------------------------------

def probe(path, mediainfo, timeout):
    """
    Runs MediaInfo on one file. Returns (problem, fingerprint, duration): problem is None when it reads; the
    fingerprint is the container format and the tracks MediaInfo sees, e.g. "Matroska: Video x1, Audio x2, Text x3";
    the duration is in seconds, when known.
    """
    try:
        result = subprocess.run([mediainfo, "--Output=JSON", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return f"MediaInfo timed out after {timeout} s", None, None
    except OSError as error:
        return f"error while reading: {error}", None, None
    if result.returncode != 0:
        return "MediaInfo could not read the file", None, None
    try:
        tracks = (json.loads(result.stdout.decode("utf-8", "replace") or "null") or {}).get("media", {}).get("track", [])
    except (ValueError, AttributeError):
        return "MediaInfo could not read the file", None, None
    general = next((track for track in tracks if track.get("@type") == "General"), None)
    if not general or not any(track.get("@type") != "General" for track in tracks):
        return "MediaInfo could not read the file", None, None
    counts = {}
    for track in tracks:
        if track.get("@type") not in ("General", None):
            counts[track["@type"]] = counts.get(track["@type"], 0) + 1
    try:
        duration = float(general.get("Duration")) if general.get("Duration") else None
    except ValueError:
        duration = None
    return None, f"{general.get('Format', '?')}: " + ", ".join(f"{kind} x{count}" for kind, count in sorted(counts.items())), duration


def health(path, mediainfo, timeout, info):
    """Why the file looks damaged compared with its backup, or None when it looks as it did."""
    problem, fingerprint, _ = probe(path, mediainfo, timeout)
    if problem:
        return problem
    if info.get("fingerprint") and fingerprint != info["fingerprint"]:
        return f"MediaInfo now sees \"{fingerprint}\", when backed up \"{info['fingerprint']}\""
    return None


# ---- Finding the header regions ------------------------------------------------------------------------------------

def read_vint(handle, keep_marker):
    """A Matroska variable-length integer: (value, length), value None for 'unknown size'."""
    first = handle.read(1)
    if not first:
        raise EOFError
    byte = first[0]
    length = 1
    mask = 0x80
    while length <= 8 and not byte & mask:
        mask >>= 1
        length += 1
    if length > 8:
        raise ValueError("bad EBML number")
    rest = handle.read(length - 1)
    if len(rest) != length - 1:
        raise EOFError
    value = byte if keep_marker else byte & (mask - 1)
    for extra in rest:
        value = (value << 8) | extra
    if not keep_marker and value == (1 << (7 * length)) - 1:
        return None, length
    return value, length


def read_element_header(handle, position):
    handle.seek(position)
    element_id, id_length = read_vint(handle, keep_marker=True)
    size, size_length = read_vint(handle, keep_marker=False)
    return element_id, size, id_length + size_length


def matroska_regions(handle, file_size, limit):
    """Regions of a Matroska/WebM file: everything before the first cluster, and what the seek head points to after it."""
    EBML, SEGMENT, CLUSTER, SEEKHEAD, SEEK, SEEKID, SEEKPOSITION = 0x1A45DFA3, 0x18538067, 0x1F43B675, 0x114D9B74, 0x4DBB, 0x53AB, 0x53AC
    element_id, size, header = read_element_header(handle, 0)
    if element_id != EBML or size is None:
        return []
    position = header + size
    element_id, segment_size, header = read_element_header(handle, position)
    if element_id != SEGMENT:
        return []
    segment_start = position + header
    segment_end = file_size if segment_size is None else min(file_size, segment_start + segment_size)

    head_end, seek_positions = segment_start, []
    position = segment_start
    while position < segment_end and position < limit:
        element_id, size, header = read_element_header(handle, position)
        if element_id == CLUSTER or size is None:
            head_end = position
            break
        if element_id == SEEKHEAD and size < 4 * MIB:
            seek_positions += parse_seek_head(handle, position + header, size, SEEK, SEEKID, SEEKPOSITION)
        position += header + size
        head_end = position
    regions = [(0, min(head_end, limit, file_size))]

    seen = set()
    for relative in seek_positions:
        start = segment_start + relative
        if start < head_end or start >= file_size or start in seen:
            continue
        seen.add(start)
        try:
            element_id, size, header = read_element_header(handle, start)
        except (EOFError, ValueError):
            continue
        if element_id == CLUSTER or size is None:
            continue
        # A second seek head (often near the end) lists more elements.
        if element_id == SEEKHEAD and size < 4 * MIB:
            for more in parse_seek_head(handle, start + header, size, SEEK, SEEKID, SEEKPOSITION):
                if more not in seek_positions:
                    seek_positions.append(more)
        regions.append((start, min(header + size, file_size - start)))
    return regions


def parse_seek_head(handle, start, size, seek, seek_id, seek_position):
    positions = []
    position, end = start, start + size
    while position < end:
        element_id, length, header = read_element_header(handle, position)
        if length is None:
            break
        if element_id == seek:
            inner, inner_end = position + header, position + header + length
            while inner < inner_end:
                child_id, child_size, child_header = read_element_header(handle, inner)
                if child_size is None:
                    break
                if child_id == seek_position and child_size <= 8:
                    handle.seek(inner + child_header)
                    positions.append(int.from_bytes(handle.read(child_size), "big"))
                inner += child_header + child_size
        position += header + length
    return positions


def mp4_regions(handle, file_size):
    """Every top-level box of an MP4/MOV file except the media data."""
    regions, position = [], 0
    for _ in range(10000):
        if position + 8 > file_size:
            break
        handle.seek(position)
        size, kind = struct.unpack(">I4s", handle.read(8))
        header = 8
        if size == 1:
            size = struct.unpack(">Q", handle.read(8))[0]
            header = 16
        elif size == 0:
            size = file_size - position
        if size < header:
            break
        if kind != b"mdat":
            regions.append((position, min(size, file_size - position)))
        else:
            regions.append((position, header))
        position += size
    return regions


def riff_regions(handle, file_size):
    """Every chunk of an AVI file except the movie data."""
    regions, position = [], 0
    for _ in range(1000):
        if position + 12 > file_size:
            break
        handle.seek(position)
        kind, size, form = struct.unpack("<4sI4s", handle.read(12))
        if kind not in (b"RIFF", b"LIST"):
            break
        end = min(file_size, position + 8 + size)
        regions.append((position, 12))
        inner = position + 12
        for _ in range(100000):
            if inner + 8 > end:
                break
            handle.seek(inner)
            chunk, chunk_size = struct.unpack("<4sI", handle.read(8))
            sub = handle.read(4)
            length = 8 + chunk_size + (chunk_size & 1)
            regions.append((inner, 12) if chunk == b"LIST" and sub == b"movi" else (inner, min(length, end - inner)))
            inner += length
        position = end + (size & 1)
    return regions


def header_regions(path, file_size, head, tail, limit):
    """The byte ranges to save for one file, merged and sorted, and whether the size limit cut them short."""
    regions = [(0, min(head, file_size)), (max(0, file_size - tail), min(tail, file_size))]
    try:
        with open(path, "rb") as handle:
            start = handle.read(16)
            if start[:4] == b"\x1a\x45\xdf\xa3":
                regions += matroska_regions(handle, file_size, limit)
            elif start[4:8] in (b"ftyp", b"moov", b"wide", b"free", b"mdat", b"skip", b"pnot"):
                regions += mp4_regions(handle, file_size)
            elif start[:4] == b"RIFF":
                regions += riff_regions(handle, file_size)
    except (EOFError, ValueError, struct.error):
        pass  # An unexpected layout: the head and tail still cover it.

    merged = []
    for start, length in sorted((start, length) for start, length in regions if length > 0):
        if merged and start <= merged[-1][0] + merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], start + length - merged[-1][0]))
        else:
            merged.append((start, length))
    kept, total, cut = [], 0, False
    for start, length in merged:
        if total + length > limit:
            length = limit - total
            cut = True
        if length <= 0:
            break
        kept.append((start, length))
        total += length
    return kept, cut


def container_name(path):
    with open(path, "rb") as handle:
        start = handle.read(12)
    if start[:4] == b"\x1a\x45\xdf\xa3":
        return "Matroska"
    if start[4:8] in (b"ftyp", b"moov", b"wide", b"free", b"mdat", b"skip", b"pnot"):
        return "MP4/MOV"
    if start[:4] == b"RIFF":
        return "AVI/RIFF"
    return "other"


# ---- Backup files ----------------------------------------------------------------------------------------------------

def write_backup(target, info, chunks):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    meta = json.dumps(info, ensure_ascii=False).encode("utf-8")
    temporary = target + ".tmp"
    with open(temporary, "wb") as out:
        out.write(MAGIC + struct.pack(">Q", len(meta)) + meta)
        for chunk in chunks:
            out.write(chunk)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, target)


def read_backup_info(target):
    with open(target, "rb") as handle:
        if handle.read(len(MAGIC)) != MAGIC:
            raise ValueError("not a header backup")
        length = struct.unpack(">Q", handle.read(8))[0]
        return json.loads(handle.read(length).decode("utf-8")), handle.tell()


def read_backup_chunks(target):
    info, offset = read_backup_info(target)
    chunks = []
    with open(target, "rb") as handle:
        handle.seek(offset)
        for region in info["regions"]:
            data = handle.read(region["length"])
            if len(data) != region["length"] or hashlib.sha256(data).hexdigest() != region["sha256"]:
                raise ValueError("the backup itself is damaged")
            chunks.append(data)
    return info, chunks


def read_regions(path, regions):
    chunks = []
    with open(path, "rb") as handle:
        for start, length in regions:
            handle.seek(start)
            chunks.append(handle.read(length))
    return chunks


# ---- The three commands ----------------------------------------------------------------------------------------------

def backup_one(video, destination, args, mediainfo):
    """Backs up one file. Returns (status, detail, bytes saved)."""
    target = backup_path(destination, video)
    try:
        stat = os.stat(video)
    except OSError as error:
        return "error", str(error), 0
    old = None
    if os.path.exists(target):
        try:
            old, _ = read_backup_info(target)
        except (OSError, ValueError):
            old = None
        if old and not args.recheck and old["size"] == stat.st_size and old["mtime_ns"] == stat.st_mtime_ns:
            return "unchanged", None, 0

    problem, fingerprint, duration = probe(video, mediainfo, args.timeout)
    if problem:
        if old:
            return "failed-kept", f"{problem}; the earlier backup from {old['saved']} is kept and may repair it", 0
        return "failed", problem, 0

    regions, cut = header_regions(video, stat.st_size, args.head * MIB, args.tail * MIB, args.max_size * MIB)
    chunks = read_regions(video, regions)
    if os.stat(video).st_mtime_ns != stat.st_mtime_ns:
        return "error", "the file changed while it was read; try again", 0
    info = {
        "version": 1, "path": video, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
        "container": container_name(video), "fingerprint": fingerprint, "duration": duration, "saved": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "cut_short": cut,
        "regions": [{"offset": start, "length": len(chunk), "sha256": hashlib.sha256(chunk).hexdigest()} for (start, _), chunk in zip(regions, chunks)],
    }
    if not args.dry_run:
        if old:
            # The file changed, yet still reads. Usually an edit, but keep the previous backup in case it was damage
            # MediaInfo does not notice.
            shutil.copy2(target, target + ".prev")
        write_backup(target, info, chunks)
    saved = sum(len(chunk) for chunk in chunks)
    detail = f"{fingerprint}; {len(regions)} region{'s' if len(regions) != 1 else ''}, {human_size(saved)}" + (" (cut at --max-size)" if cut else "")
    if old and old["size"] != stat.st_size:
        detail += (f". Size changed since the last backup ({old['size']} -> {stat.st_size} bytes){'; it may have been cut short' if stat.st_size < old['size'] else ''}; "
                   f"the previous backup is kept as {os.path.basename(target)}.prev")
    elif old and old.get("fingerprint") and old["fingerprint"] != fingerprint:
        detail += f". Tracks changed since the last backup (was \"{old['fingerprint']}\"); the previous backup is kept as {os.path.basename(target)}.prev"
    return ("updated" if old else "new"), detail, saved


def compare_one(target, roots):
    """Compares a file with its backup. Returns (path, status, detail, info) or None when outside the folders asked for."""
    try:
        info, _ = read_backup_info(target)
    except (OSError, ValueError) as error:
        return target, "bad-backup", str(error), None
    video = info["path"]
    if roots and not any(is_inside(video, root) for root in roots):
        return None
    if not os.path.exists(video):
        return video, "missing", "the file is not there any more", info
    size = os.path.getsize(video)
    if size != info["size"]:
        return video, "size-changed", f"{info['size']} bytes when backed up, {size} now" + (" (cut short)" if size < info["size"] else ""), info
    differing = []
    for region, chunk in zip(info["regions"], read_regions(video, [(r["offset"], r["length"]) for r in info["regions"]])):
        if hashlib.sha256(chunk).hexdigest() != region["sha256"]:
            differing.append(region)
    if differing:
        changed = sum(region["length"] for region in differing)
        return video, "differs", f"{len(differing)} of {len(info['regions'])} saved regions differ ({human_size(changed)})", info
    return video, "ok", None, info


def restore_one(video, target, info, args, mediainfo, stamp):
    """Writes the saved regions back into one file. Returns (status, detail)."""
    backup_info, chunks = read_backup_chunks(target)
    regions = [(region["offset"], region["length"]) for region in backup_info["regions"]]
    current = read_regions(video, regions)
    differing = [index for index, (now, saved) in enumerate(zip(current, chunks)) if now != saved]
    if not differing:
        return "ok", "nothing to restore"
    damage = health(video, mediainfo, args.timeout, backup_info)
    unchanged_time = os.stat(video).st_mtime_ns == backup_info["mtime_ns"]
    if damage is None and not unchanged_time and not args.force:
        return "skipped", ("the file reads as it did when backed up and was modified since (an edit such as a new title or tags), "
                           "so it is left alone; --force restores anyway")
    reason = damage or ("its header changed although the file was not modified since the backup (disk damage)" if unchanged_time else "--force")
    if args.dry_run:
        return "would-restore", f"{len(differing)} region{'s' if len(differing) != 1 else ''} would be written back ({reason})"

    # Keep the damaged bytes first, so the restore can be undone by hand too.
    undo = f"{target}.damaged-{stamp}"
    write_backup(undo, dict(backup_info, regions=[dict(backup_info["regions"][index], sha256=hashlib.sha256(current[index]).hexdigest()) for index in differing],
                            note="damaged bytes replaced by a restore"), [current[index] for index in differing])
    stat = os.stat(video)
    with open(video, "r+b") as handle:
        for index in differing:
            handle.seek(regions[index][0])
            handle.write(chunks[index])
        handle.flush()
        os.fsync(handle.fileno())
    after = health(video, mediainfo, args.timeout, backup_info)
    if after is None:
        os.utime(video, ns=(stat.st_atime_ns, backup_info["mtime_ns"]))  # As when backed up, so the next backup run sees it unchanged.
        return "repaired", (f"{reason}. {len(differing)} region{'s' if len(differing) != 1 else ''} written back; it reads as when backed up "
                            f"(damaged bytes kept in {os.path.basename(undo)})")
    with open(video, "r+b") as handle:
        for index in differing:
            handle.seek(regions[index][0])
            handle.write(current[index])
        handle.flush()
        os.fsync(handle.fileno())
    os.utime(video, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    os.remove(undo)
    return "not-repaired", f"writing the header back did not help ({after}); the file was put back exactly as it was"


# ---- Parity for whole videos (PAR2) ---------------------------------------------------------------------------------

PARITY_INFO = ".par2.json"


PAR2_CHOICE = [None]  # --par2-path, set by main()
PAR2_NAMES = ("par2cmdline-turbo", "par2turbo", "par2-turbo")
_par2 = {}


def par2_version(path):
    try:
        run = subprocess.run([path, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    import re
    text = re.sub(r"\x1b\[[0-9;]*m", "", run.stdout.decode("utf-8", "replace"))
    match = re.search(r"(par2cmdline(?:-turbo)?) version (\S+)", text, re.IGNORECASE)
    return f"{match.group(1)} {match.group(2)}" if match else None


def par2_tool(explicit=None):
    """
    The par2 program to use, and its version: par2cmdline-turbo when it is installed (much faster, same commands),
    otherwise par2cmdline. Turbo usually installs as plain `par2` too, so every `par2` on the PATH is asked its
    version, and a turbo one wins wherever it is in the PATH. --par2-path chooses one explicitly.
    """
    key = explicit or ""
    if key in _par2:
        return _par2[key]
    candidates = []
    if explicit:
        candidates.append(shutil.which(explicit) or explicit)
    else:
        candidates += [shutil.which(name) for name in PAR2_NAMES]
        for folder in os.environ.get("PATH", "").split(os.pathsep):
            for name in ("par2", "par2.exe"):
                path = os.path.join(folder, name)
                if os.path.isfile(path) and os.access(path, os.X_OK):
                    candidates.append(path)
    found = (None, None)
    seen = set()
    for path in [candidate for candidate in candidates if candidate]:
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        version = par2_version(path)
        if not version:
            continue
        if "turbo" in version.lower():
            found = (path, version)
            break
        if found[0] is None:
            found = (path, version)
    _par2[key] = found
    return found


def parity_base(destination, video):
    """DEST/a/b/c/file.mkv for /a/b/c/file.mkv: its PAR2 index is that plus .par2, its recovery volumes .vol….par2."""
    return backup_path(destination, video)[: -len(BACKUP_SUFFIX)]


def parity_files(base):
    folder, name = os.path.split(base)
    try:
        entries = os.listdir(folder)
    except OSError:
        return []
    return sorted(os.path.join(folder, entry) for entry in entries
                  if entry == name + ".par2" or (entry.startswith(name + ".vol") and entry.endswith(".par2")))


def has_parity(destination, video):
    return os.path.exists(parity_base(destination, video) + ".par2")


def par2_root(video):
    """The -B base path for par2: the root of the video's drive, so par2 records the whole path."""
    drive = os.path.splitdrive(os.path.abspath(video))[0]
    return drive + os.sep if drive else os.sep


def run_par2(action, base, video, cores, extra=()):
    tool = par2_tool(PAR2_CHOICE[0])[0]
    command = [tool, action, "-q", "-q", f"-B{par2_root(video)}"] + ([f"-t{cores}"] if cores > 0 else []) + list(extra) + [base + ".par2"]
    if action == "create":
        command.append(os.path.abspath(video))
    return subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)


def parity_one(video, destination, args, header_status):
    """
    Creates or refreshes the PAR2 set of one video, when it passed the check. Returns (status, detail, bytes), or None
    when there is nothing to report (parity already current).
    """
    base = parity_base(destination, video)
    meta_path = base + PARITY_INFO
    try:
        stat = os.stat(video)
        meta = json.load(open(meta_path, encoding="utf-8")) if os.path.exists(meta_path) else None
    except (OSError, ValueError):
        meta = None
    current = meta and meta.get("size") == stat.st_size and meta.get("mtime_ns") == stat.st_mtime_ns and meta.get("percent") == args.par2_videos \
        and os.path.exists(base + ".par2")
    if header_status in ("failed", "failed-kept", "error"):
        if meta and os.path.exists(base + ".par2"):
            return "parity-kept", f"fails the check; its parity from {meta.get('created')} is kept and may repair it", 0
        return None
    if current:
        return None
    if args.dry_run:
        return "parity-new", f"would create {args.par2_videos}% parity", 0
    os.makedirs(os.path.dirname(base), exist_ok=True)
    for old in parity_files(base):
        os.remove(old)
    started = time.monotonic()
    result = run_par2("create", base, video, args.cores, [f"-r{args.par2_videos}", "-n1"])
    if result.returncode != 0:
        for partial in parity_files(base):
            os.remove(partial)
        return "parity-error", "par2 failed: " + result.stdout.decode("utf-8", "replace").strip()[-300:], 0
    if os.stat(video).st_mtime_ns != stat.st_mtime_ns:
        for partial in parity_files(base):
            os.remove(partial)
        return "parity-error", "the file changed while its parity was made; run again", 0
    with open(meta_path + ".tmp", "w", encoding="utf-8") as out:
        json.dump({"path": video, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "percent": args.par2_videos,
                   "created": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}, out)
    os.replace(meta_path + ".tmp", meta_path)
    size = sum(os.path.getsize(path) for path in parity_files(base))
    rate = stat.st_size / max(time.monotonic() - started, 0.001)
    return ("parity-updated" if meta else "parity-new"), f"{args.par2_videos}% parity, {human_size(size)} ({human_size(rate)}/s)", size


def parity_verify(destination, video, cores):
    """Reads the whole file against its PAR2 set. Returns (status, detail)."""
    run = run_par2("verify", parity_base(destination, video), video, cores)
    if run.returncode == 0:
        return "parity-ok", "matches its parity"
    if run.returncode == 1:
        return "parity-repairable", "damaged, and its parity can repair it (restorefrom)"
    return "parity-damaged", "damaged beyond what its parity can repair"


def parity_repair(destination, video, args, mediainfo, stamp):
    """Repairs a file in place from its PAR2 set. Returns (status, detail)."""
    base = parity_base(destination, video)
    meta = {}
    try:
        meta = json.load(open(base + PARITY_INFO, encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if args.dry_run:
        status, detail = parity_verify(destination, video, args.cores)
        return ("would-repair-parity", "its parity can repair it") if status == "parity-repairable" else (status, detail)
    run = run_par2("repair", base, video, args.cores)
    if run.returncode != 0:
        return "parity-damaged", "its parity could not repair it (too much is damaged or missing)"
    # par2 keeps the damaged file as <name>.1 next to the repaired one.
    damaged = os.path.abspath(video) + ".1"
    note = ""
    if os.path.exists(damaged):
        if args.keep_damaged:
            kept = parity_base(destination, video) + f".damaged-{stamp}"
            shutil.move(damaged, kept)
            note = f"; the damaged file is kept as {kept}"
        else:
            os.remove(damaged)
    if meta.get("mtime_ns"):
        stat = os.stat(video)
        os.utime(video, ns=(stat.st_atime_ns, meta["mtime_ns"]))
    problem = health(video, mediainfo, args.timeout, {}) if mediainfo else None
    return "repaired-parity", "rebuilt from its parity; it matches the file as it was" + (f" (but MediaInfo: {problem})" if problem else "") + note


# ---- Salvaging a file that was cut short ------------------------------------------------------------------------------

SALVAGE_FOLDER = "_salvaged"


def patch_mp4(path, saved_regions, original_size):
    """
    A truncated MP4/MOV whose index (moov) was at the end lost it. Puts the saved moov back at the new end and shrinks
    the media-data box to what is left, so players find the index and play up to the cut. Returns a note or None.
    """
    size = os.path.getsize(path)
    moov = None
    # The index may be saved inside a larger region (the last MiB of the file), so look for it inside each region:
    # a box called "moov" whose first child is the movie header "mvhd", that started beyond the cut.
    for offset, data in saved_regions:
        start = data.find(b"moov")
        while start != -1:
            box_start = start - 4
            if box_start >= 0 and offset + box_start >= size:
                box = struct.unpack(">I", data[box_start:start])[0]
                if 16 <= box <= len(data) - box_start and data[start + 8:start + 12] == b"mvhd":
                    moov = data[box_start:box_start + box]
            start = data.find(b"moov", start + 1)
    if moov is None:
        return None
    with open(path, "r+b") as handle:
        position = 0
        while position + 8 <= size:
            handle.seek(position)
            box, kind = struct.unpack(">I4s", handle.read(8))
            header = 8
            if box == 1:
                box, header = struct.unpack(">Q", handle.read(8))[0], 16
            elif box == 0:
                box = size - position
            if box < header:
                return None
            if kind == b"mdat" and position + box > size:
                remaining = size - position
                handle.seek(position)
                if header == 16:
                    handle.write(struct.pack(">I4sQ", 1, b"mdat", remaining))
                elif remaining < 2 ** 32:
                    handle.write(struct.pack(">I4s", remaining, b"mdat"))
                else:
                    return None
                handle.seek(size)
                handle.write(moov)
                return "the saved index (moov) was put back after the remaining data"
            position += box
    return None


def salvage(video, target, destination, args, mediainfo):
    """
    Makes a playable copy of a file that was cut short, up to the cut, without touching the file itself: copies it,
    writes back the saved header regions that are still inside it, puts back an MP4 index that was at the end, and
    (with ffmpeg) remuxes the result so players see a clean file. Returns (status, detail).
    """
    info, chunks = read_backup_chunks(target)
    size = os.path.getsize(video)
    if size >= info["size"]:
        return "size-changed", f"{info['size']} bytes when backed up, {size} now: it grew, so there is nothing to salvage"
    output = args.salvage_to or os.path.join(destination, SALVAGE_FOLDER)
    salvaged = os.path.join(os.path.abspath(output), *[safe_part(part) for part in full_path_parts(video)])
    if args.dry_run:
        return "would-salvage", f"a playable copy up to the cut would be made at {salvaged}"
    os.makedirs(os.path.dirname(salvaged), exist_ok=True)
    if shutil.disk_usage(os.path.dirname(salvaged)).free < size * 2 + 64 * MIB:
        return "salvage-failed", f"not enough free space in {os.path.dirname(salvaged)} for a copy of {human_size(size)}"
    working = salvaged + ".partial"
    shutil.copyfile(video, working)
    notes = []
    regions = [(region["offset"], chunk) for region, chunk in zip(info["regions"], chunks)]
    fixed = 0
    with open(working, "r+b") as handle:
        for offset, data in regions:
            if offset + len(data) <= size:
                handle.seek(offset)
                if handle.read(len(data)) != data:
                    handle.seek(offset)
                    handle.write(data)
                    fixed += 1
    if fixed:
        notes.append(f"{fixed} damaged header region{'s' if fixed != 1 else ''} written back")
    if info.get("container") == "MP4/MOV":
        note = patch_mp4(working, regions, info["size"])
        if note:
            notes.append(note)

    ffmpeg = find_tool(args.ffmpeg) if args.ffmpeg else None
    remuxed = False
    if ffmpeg:
        extension = os.path.splitext(video)[1]
        tidy = salvaged + ".remux" + extension
        subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-y", "-err_detect", "ignore_err", "-fflags", "+genpts+discardcorrupt",
                        "-i", working, "-map", "0", "-c", "copy", "-ignore_unknown", tidy],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        if os.path.exists(tidy) and os.path.getsize(tidy) > 0 and probe(tidy, mediainfo, args.timeout)[0] is None:
            os.replace(tidy, working)
            notes.append("remuxed with ffmpeg")
            remuxed = True
        elif os.path.exists(tidy):
            os.remove(tidy)
    os.replace(working, salvaged)

    problem, fingerprint, duration = probe(salvaged, mediainfo, args.timeout)
    if problem:
        return "salvage-failed", f"the copy at {salvaged} still does not read ({problem}); " + ("; ".join(notes) or "nothing could be fixed")
    length = ""
    if not remuxed:
        # Without a remux the header still describes the whole file: players stop at the cut.
        length = f", plays up to the cut (about {size / info['size']:.0%} of the data; install ffmpeg for a clean copy with the right length)"
    elif duration and info.get("duration"):
        length = f", {format_time(duration)} of {format_time(info['duration'])} ({min(duration / info['duration'], 1):.0%}) playable"
    elif duration:
        length = f", {format_time(duration)} playable"
    return "salvaged", f"{size} of {info['size']} bytes left; playable copy at {salvaged}{length}" + (f" ({'; '.join(notes)})" if notes else "")


def format_time(seconds):
    seconds = int(round(seconds))
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


# ---- Archives with parity -----------------------------------------------------------------------------------------

ARCHIVE_FOLDER = "_archives"
ARCHIVE_EXTENSIONS = {"zip": ".zip", "tar.xz": ".tar.xz", "7z": ".7z", "rar": ".rar"}


def find_tool(*names):
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def make_archive(destination, members, kind, stamp, recovery, cores):
    """
    Packs the backup files `members` (paths inside destination) into destination/_archives/headers-<stamp>.<ext>,
    keeping their paths, so extracting it into the destination puts them back. Returns the archive's path.
    """
    folder = os.path.join(destination, ARCHIVE_FOLDER)
    os.makedirs(folder, exist_ok=True)
    archive = os.path.join(folder, f"headers-{stamp}{ARCHIVE_EXTENSIONS[kind]}")
    number = 1
    while os.path.exists(archive):
        archive = os.path.join(folder, f"headers-{stamp}-{number}{ARCHIVE_EXTENSIONS[kind]}")
        number += 1
    relative = [os.path.relpath(member, destination) for member in members]
    threads = str(cores) if cores > 0 else None

    if kind == "zip":
        import zipfile
        with zipfile.ZipFile(archive + ".tmp", "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as out:
            for name in relative:
                out.write(os.path.join(destination, name), name)
    elif kind == "tar.xz":
        import tarfile
        with tarfile.open(archive + ".tmp", "w:xz") as out:
            for name in relative:
                out.add(os.path.join(destination, name), name)
    else:
        listing = archive + ".list"
        with open(listing, "w", encoding="utf-8") as out:
            out.write("\n".join(relative) + "\n")
        try:
            if kind == "7z":
                tool = find_tool("7z", "7zz", "7za")
                command = [tool, "a", "-t7z", "-mx=5", "-bd", "-y", "-scsUTF-8"] + ([f"-mmt={threads}"] if threads else []) + [archive + ".tmp", f"@{listing}"]
            else:
                tool = find_tool("rar")
                # -rr: RAR's own recovery record, the parity inside the archive. -ma5: RAR 5 format.
                command = [tool, "a", "-ma5", "-m3", "-idq", "-y", f"-rr{recovery}%", "-scfl"] \
                    + ([f"-mt{threads}"] if threads else []) + [archive + ".tmp.rar", f"@{listing}"]
            result = subprocess.run(command, cwd=destination, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
            if result.returncode != 0:
                raise OSError(f"{os.path.basename(tool)} failed: {result.stdout.decode('utf-8', 'replace').strip()[-500:]}")
            if kind == "rar":
                os.replace(archive + ".tmp.rar", archive + ".tmp")
        finally:
            os.remove(listing)
    os.replace(archive + ".tmp", archive)
    return archive


def make_par2(archive, percent, cores):
    """Creates PAR2 recovery files for the archive: with them, damage up to about `percent` of it can be repaired."""
    tool = par2_tool(PAR2_CHOICE[0])[0]
    folder, name = os.path.split(archive)
    command = [tool, "create", "-q", "-q", f"-r{percent}"] + ([f"-t{cores}"] if cores > 0 else []) + [name + ".par2", name]
    result = subprocess.run(command, cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    if result.returncode != 0:
        raise OSError(f"par2 failed: {result.stdout.decode('utf-8', 'replace').strip()[-500:]}")
    return sorted(os.path.join(folder, entry) for entry in os.listdir(folder) if entry.startswith(name) and entry.endswith(".par2"))


def check_archives(destination):
    """
    Tests every archive in destination/_archives: with its PAR2 files when it has them (and par2 is installed),
    otherwise by reading it through. Returns (path, status, detail) entries.
    """
    folder = os.path.join(destination, ARCHIVE_FOLDER)
    if not os.path.isdir(folder):
        return []
    results, par2 = [], par2_tool(PAR2_CHOICE[0])[0]
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        kind = next((kind for kind, extension in ARCHIVE_EXTENSIONS.items() if name.endswith(extension)), None)
        if not kind:
            continue
        if par2 and os.path.exists(path + ".par2"):
            run = subprocess.run([par2, "verify", "-q", "-q", name + ".par2"], cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
            if run.returncode == 0:
                results.append((path, "archive-ok", "PAR2 verified"))
            elif run.returncode == 1:
                results.append((path, "archive-repairable", f"damaged, and PAR2 can repair it: cd \"{folder}\" && par2 repair \"{name}.par2\""))
            else:
                results.append((path, "archive-damaged", "damaged beyond what its PAR2 files can repair"))
            continue
        try:
            if kind == "zip":
                import zipfile
                with zipfile.ZipFile(path) as archive:
                    bad = archive.testzip()
                ok, detail = bad is None, f"damaged member {bad}" if bad else "read through"
            elif kind == "tar.xz":
                import tarfile
                with tarfile.open(path, "r:xz") as archive:
                    for member in archive:
                        if member.isfile():
                            archive.extractfile(member).read()
                ok, detail = True, "read through"
            else:
                tool = find_tool("rar", "unrar") if kind == "rar" else find_tool("7z", "7zz", "7za")
                if not tool:
                    results.append((path, "archive-unchecked", f"no {kind} program to test it with"))
                    continue
                run = subprocess.run([tool, "t", "-idq" if kind == "rar" else "-bd", path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
                ok = run.returncode == 0
                detail = "tested" + (f" (its RAR recovery record can repair it: cd \"{os.path.dirname(path)}\" && rar r \"{name}\", which writes fixed.{name})" if kind == "rar" and not ok else "")
        except Exception as error:  # A damaged archive can fail in many ways; each is a failed test.
            ok, detail = False, f"{type(error).__name__}: {error}"
        results.append((path, "archive-ok" if ok else "archive-damaged", detail))
    return results


# ---- Output ------------------------------------------------------------------------------------------------------------

def human_size(size):
    value, unit = float(size), 0
    units = ["B", "KB", "MB", "GB", "TB"]
    while value >= 1024 and unit < len(units) - 1:
        value /= 1024
        unit += 1
    return f"{size} B" if unit == 0 else f"{value:.0f} {units[unit]}" if value >= 100 else f"{value:.1f} {units[unit]}"


def code(text):
    text = text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")
    return f"`` {text} ``" if "`" in text else f"`{text}`"


def cell(text):
    for old, new in (("\\", "\\\\"), ("|", "\\|"), ("\r", " "), ("\n", " "), ("[", "\\["), ("*", "\\*"), ("_", "\\_"), ("<", "&lt;")):
        text = text.replace(old, new)
    return text


LABELS = {
    "new": "Backed up", "updated": "Backup updated", "unchanged": "Unchanged", "failed": "Fails the check: not backed up",
    "failed-kept": "Fails the check: earlier backup kept", "error": "Error", "ok": "Header intact",
    "differs": "Header differs from the backup", "size-changed": "Size changed (cut short or grown)", "missing": "File missing",
    "bad-backup": "Backup unreadable", "repaired": "Repaired", "not-repaired": "Not repaired (file left as it was)",
    "skipped": "Skipped", "would-restore": "Would restore (dry run)",
    "parity-new": "Parity created", "parity-updated": "Parity updated", "parity-kept": "Fails the check: earlier parity kept",
    "parity-error": "Parity could not be made", "parity-ok": "Whole file matches its parity",
    "parity-repairable": "Damaged, repairable from parity", "parity-damaged": "Damaged beyond its parity",
    "repaired-parity": "Repaired from parity", "would-repair-parity": "Would repair from parity (dry run)",
    "salvaged": "Cut short: playable copy salvaged", "salvage-failed": "Cut short: could not be salvaged",
    "would-salvage": "Cut short: would salvage a playable copy (dry run)",
    "archive-ok": "Archive intact", "archive-repairable": "Archive damaged, repairable with PAR2",
    "archive-damaged": "Archive damaged", "archive-unchecked": "Archive not tested",
}
PROBLEMS = {"failed", "failed-kept", "error", "differs", "size-changed", "missing", "bad-backup", "not-repaired",
            "parity-kept", "parity-error", "parity-repairable", "parity-damaged", "salvaged", "salvage-failed",
            "archive-repairable", "archive-damaged"}


def write_report(path, title, command, results, started, roots, destination, extra):
    lines = [f"# Shoko Corruption Locator: {title}", "", "| | |", "|---|---|",
             f"| Started | {started:%Y-%m-%d %H:%M:%S %z} |",
             f"| Finished | {datetime.datetime.now().astimezone():%Y-%m-%d %H:%M:%S %z} |",
             "| Folders | " + ("<br>".join(code(os.path.abspath(root)) for root in roots) if roots else "every file in the backup") + " |",
             f"| Backup folder | {code(destination)} |"]
    lines += [f"| {name} | {value} |" for name, value in extra]
    lines += ["", "## Summary", "", "| Result | Files |", "|---|---:|"]
    for status in LABELS:
        count = sum(1 for _, result, _ in results if result == status)
        if count:
            lines.append(f"| {LABELS[status]} | {count} |")
    shown = [(path, status, detail) for path, status, detail in results if status not in ("unchanged", "ok", "parity-ok") or command == "restore"]
    if shown:
        lines += ["", "## Files", "", "| # | File | Path | Result | Detail |", "|---:|---|---|---|---|"]
        for number, (video, status, detail) in enumerate(sorted(shown, key=lambda entry: (entry[1] not in PROBLEMS, entry[0].lower())), 1):
            lines.append(f"| {number} | {code(os.path.basename(video))} | {code(video)} | {LABELS.get(status, status)} | {cell(detail or '')} |")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as report:
        report.write("\n".join(lines) + "\n")


def limit_cpu(cores):
    if cores <= 0:
        return "all cores", True
    if hasattr(os, "sched_setaffinity"):
        try:
            available = sorted(os.sched_getaffinity(0))
            chosen = available[-cores:] if cores < len(available) else available
            os.sched_setaffinity(0, chosen)
            return ("core " if len(chosen) == 1 else "cores ") + ", ".join(map(str, chosen)) + f" of {len(available)}", True
        except OSError:
            return "all cores (limit failed)", False
    try:
        import psutil  # type: ignore
        process = psutil.Process()
        available = sorted(process.cpu_affinity())
        chosen = available[-cores:] if cores < len(available) else available
        process.cpu_affinity(chosen)
        return ("core " if len(chosen) == 1 else "cores ") + ", ".join(map(str, chosen)) + f" of {len(available)}", True
    except Exception:
        return f"not pinned: at most {cores} file{'s' if cores != 1 else ''} at a time", False


class Progress:
    def __init__(self, total, enabled, verb):
        self.total, self.enabled, self.done, self.verb = total, enabled and sys.stderr.isatty(), 0, verb
        self.started, self.lock = time.monotonic(), threading.Lock()

    def tick(self, path):
        with self.lock:
            self.done += 1
            if not self.enabled:
                return
            width = shutil.get_terminal_size((100, 20)).columns
            eta = (time.monotonic() - self.started) / self.done * (self.total - self.done)
            head = f"\r[{self.done}/{self.total} {self.verb}] ~{eta:.0f}s left  "
            name = os.path.basename(path)
            room = max(width - len(head) - 1, 10)
            sys.stderr.write(head + (name if len(name) <= room else name[: room - 1] + "…").ljust(room))
            sys.stderr.flush()

    def end(self):
        if self.enabled:
            sys.stderr.write("\n")


def split_command(argv):
    rest, command, destination, index = [], None, None, 0
    while index < len(argv):
        word = argv[index]
        if word.lower() in COMMANDS and (index == 0 or argv[index - 1] not in VALUE_OPTIONS):
            if command:
                raise SystemExit("error: give only one of backupto / verifyfrom / restorefrom.")
            if index + 1 >= len(argv):
                raise SystemExit(f"error: '{word}' needs the backup folder after it, e.g. {word} \"/backup/headers\"")
            command, destination = COMMANDS[word.lower()], argv[index + 1]
            index += 2
            continue
        rest.append(word)
        index += 1
    if not command:
        raise SystemExit("error: say what to do: backupto DEST, verifyfrom DEST or restorefrom DEST (see --help).")
    return rest, command, destination


def ask(question):
    try:
        return input(question).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if any(word in ("-h", "--help", "--version") for word in argv):
        command, destination = None, None
    else:
        try:
            argv, command, destination = split_command(argv)
        except SystemExit as stop:
            print(stop, file=sys.stderr)
            return 2

    parser = argparse.ArgumentParser(
        prog=os.path.basename(sys.argv[0]) or "corruption_protect.py",
        usage="%(prog)s [FOLDER ...] (backupto | verifyfrom | restorefrom) BACKUP_FOLDER [options]",
        description=__doc__.split("\n\n")[1],
        epilog='Examples:\n  %(prog)s "/media/Movies" backupto "/backup/headers"\n  %(prog)s verifyfrom "/backup/headers"\n'
               '  %(prog)s restorefrom "/backup/headers" --dry-run\n\n'
               "backupto: FOLDER defaults to the current folder. verifyfrom / restorefrom: FOLDER limits them to files under it;\n"
               "without one they cover every file in the backup.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folders", nargs="*", metavar="FOLDER", help="folders (searched recursively) or single files")
    parser.add_argument("-y", "--yes", action="store_true", help="restore without asking first (needed without a terminal)")
    parser.add_argument("-n", "--dry-run", action="store_true", help="show and report what would be done; write nothing to the videos or the backup")
    parser.add_argument("--force", action="store_true", help="restore: also files that were edited since the backup and still read as before")
    parser.add_argument("--recheck", action="store_true", help="backup: read and test every file again, even unchanged ones")
    parser.add_argument("--head", type=int, default=1, metavar="MIB", help="also save the first MIB MiB of every file (default 1)")
    parser.add_argument("--tail", type=int, default=1, metavar="MIB", help="also save the last MIB MiB of every file (default 1)")
    parser.add_argument("--max-size", type=int, default=64, metavar="MIB", help="save at most this much per file (default 64; MKV fonts can be large)")
    parser.add_argument("--par2-videos", type=int, metavar="PERCENT", help="backupto: also create PAR2 parity for the whole video files, able to rebuild "
                        "about PERCENT%% of each file (a cut-off end, damage anywhere); kept under DEST like the header backups. Needs par2cmdline; "
                        "slow the first time (it reads every byte)")
    parser.add_argument("--par2-path", metavar="PATH", help="the par2 program to use (default: par2cmdline-turbo when installed, else par2cmdline)")
    parser.add_argument("--full", action="store_true", help="verifyfrom / restorefrom: also read whole files that have parity and check (and repair) them; slow")
    parser.add_argument("--no-salvage", action="store_true", help="restorefrom: do not make playable copies of files that were cut short and have no usable parity")
    parser.add_argument("--salvage-to", metavar="DIR", help="restorefrom: where salvaged copies go (default: DEST/_salvaged/<whole original path>)")
    parser.add_argument("--keep-damaged", action="store_true", help="restorefrom: keep the damaged file a parity repair replaces (DEST/…/<name>.damaged-<time>); "
                        "by default it is deleted once the repair is done")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="ffmpeg, used to tidy up salvaged copies when installed (default: ffmpeg on PATH; '' to not use it)")
    parser.add_argument("--archive", choices=sorted(ARCHIVE_EXTENSIONS), help="backupto: also pack the backups written this run into DEST/_archives/headers-<time>.<ext> "
                        "(zip and tar.xz need nothing else; 7z needs 7-Zip; rar needs RARLAB's rar and gets a recovery record)")
    parser.add_argument("--archive-all", action="store_true", help="backupto: pack every backup into the archive, not only the ones written this run")
    parser.add_argument("--par2", type=int, metavar="PERCENT", help="backupto: create PAR2 recovery files for the archive, able to repair damage to about PERCENT%% of it "
                        "(needs par2cmdline; implies --archive zip when no --archive is given)")
    parser.add_argument("--recovery", type=int, default=5, metavar="PERCENT", help="--archive rar: size of RAR's own recovery record (default 5)")
    parser.add_argument("-o", "--output", help="the report file, or a folder for it (default: the backup folder)")
    parser.add_argument("-j", "--jobs", type=int, default=2, help="files handled at once (default 2)")
    parser.add_argument("--cores", type=int, default=1, metavar="N", help="CPU cores to use (default 1; 0 = no limit)")
    parser.add_argument("-t", "--timeout", type=int, default=60, help="seconds to wait for MediaInfo on one file (default 60)")
    parser.add_argument("-e", "--extensions", default=DEFAULT_EXTENSIONS, help="comma-separated video extensions")
    parser.add_argument("-c", "--contains", help="only files whose path (below the folder given) contains this text, case ignored")
    parser.add_argument("--include-hidden", action="store_true", help="also hidden files (macOS '._' files) and NAS system folders such as @eaDir")
    parser.add_argument("--mediainfo", default=os.environ.get("MEDIAINFO", "mediainfo"), help="the mediainfo program (default: mediainfo on PATH)")
    parser.add_argument("-q", "--quiet", action="store_true", help="no progress line and no list on screen")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    destination = os.path.abspath(os.path.expanduser(destination))
    mediainfo = shutil.which(args.mediainfo)
    if not mediainfo and command != "verify":
        print(f"error: '{args.mediainfo}' was not found. Install MediaInfo's command-line tool (apt install mediainfo, "
              "brew install media-info, or https://mediaarea.net/en/MediaInfo/Download), or pass --mediainfo.", file=sys.stderr)
        return 2
    missing = [folder for folder in args.folders if not os.path.exists(folder)]
    if missing:
        print("error: not found: " + ", ".join(missing), file=sys.stderr)
        return 2
    if command != "backup" and not os.path.isdir(destination):
        print(f"error: the backup folder {destination} does not exist.", file=sys.stderr)
        return 2
    PAR2_CHOICE[0] = args.par2_path
    par2_path, par2_name = par2_tool(args.par2_path)
    if args.par2_path and not par2_path:
        print(f"error: --par2-path {args.par2_path} is not a working par2 program.", file=sys.stderr)
        return 2
    if (args.par2_videos is not None or args.full or args.par2 is not None) and not par2_path:
        print("error: --par2-videos, --full and --par2 need par2cmdline-turbo (fast; pip install par2cmdline-turbo, or "
              "https://github.com/animetosho/par2cmdline-turbo/releases) or par2cmdline (apt install par2, brew install par2).", file=sys.stderr)
        return 2
    if args.par2_videos is not None and not 1 <= args.par2_videos <= 100:
        print("error: --par2-videos takes a percentage from 1 to 100.", file=sys.stderr)
        return 2
    if args.par2 is not None and not args.archive:
        args.archive = "zip"
    if args.archive and command == "backup":
        needed = {"7z": ("7z", "7zz", "7za"), "rar": ("rar",)}.get(args.archive)
        if needed and not find_tool(*needed):
            print(f"error: --archive {args.archive} needs the {needed[0]} program, which was not found"
                  + (" (RARLAB's rar is shareware: https://www.rarlab.com/download.htm)" if args.archive == "rar" else " (apt install p7zip-full, or https://7-zip.org)") + ".", file=sys.stderr)
            return 2
        if args.par2 is not None and not 1 <= args.par2 <= 100:
            print("error: --par2 takes a percentage from 1 to 100.", file=sys.stderr)
            return 2
    if command == "restore" and not args.yes and not args.dry_run and not sys.stdin.isatty():
        print("error: to restore without a terminal to answer the question, add --yes (or --dry-run to only see what would happen).", file=sys.stderr)
        return 2

    cpu, pinned = limit_cpu(args.cores)
    if not pinned and args.cores > 0:
        args.jobs = min(args.jobs, args.cores)
    jobs = max(args.jobs, 1)
    started = datetime.datetime.now().astimezone()
    stamp = f"{started:%Y%m%d-%H%M%S}"
    say = (lambda *parts: None) if args.quiet else (lambda *parts: print(*parts, file=sys.stderr))
    results, status = [], 0

    if command == "backup":
        roots = args.folders or ["."]
        extensions = {extension.strip().lower().lstrip(".") for extension in args.extensions.split(",") if extension.strip()}
        files, hidden = find_files(roots, extensions, args.contains, skip_folder=destination, include_hidden=args.include_hidden)
        if hidden:
            say(f"Skipping {hidden} hidden file{'s' if hidden != 1 else ''} (such as macOS '._' metadata files).")
        say(f"Backing up the headers of {len(files)} files to {destination}, {jobs} at a time ({cpu})…")
        if par2_path and (args.par2_videos is not None or args.par2 is not None):
            say(f"Parity with {par2_name} ({par2_path})" + ("" if "turbo" in par2_name.lower() else "; par2cmdline-turbo would be much faster: pip install par2cmdline-turbo") + ".")
        progress, saved, written = Progress(len(files), not args.quiet, "checked"), 0, []
        parity_results, parity_saved = [], 0
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
                def work(video):
                    outcome = backup_one(video, destination, args, mediainfo)
                    return outcome, (parity_one(video, destination, args, outcome[0]) if args.par2_videos else None)

                futures = {pool.submit(work, video): video for video in files}
                for future in concurrent.futures.as_completed(futures):
                    video = futures[future]
                    (result, detail, size), parity = future.result()
                    saved += size
                    if parity:
                        parity_results.append((video,) + parity[:2])
                        parity_saved += parity[2]
                    if result in ("new", "updated"):
                        written.append(backup_path(destination, video))
                    results.append((video, result, detail))
                    progress.tick(video)
        except KeyboardInterrupt:
            progress.end()
            say("Interrupted: the files done so far are backed up; run it again to carry on.")
            return 1
        progress.end()
        counts = {key: sum(1 for _, result, _ in results if result == key) for key in LABELS}
        for video, result, detail in sorted(results):
            if result in PROBLEMS:
                say(f"{LABELS[result].upper()}  {video}  ({detail})")
        say(f"{counts['new']} new, {counts['updated']} updated, {counts['unchanged']} unchanged; "
            f"{counts['failed'] + counts['failed-kept']} failed the check, {counts['error']} errors. {human_size(saved)} saved this run.")
        if args.par2_videos:
            made = sum(1 for _, result, _ in parity_results if result in ("parity-new", "parity-updated"))
            say(f"Parity ({args.par2_videos}%): {made} files protected this run, {human_size(parity_saved)}; "
                f"{sum(1 for _, r, _ in parity_results if r == 'parity-error')} errors.")
            for video, result, detail in sorted(parity_results):
                if result in PROBLEMS:
                    say(f"{LABELS[result].upper()}  {video}  ({detail})")
        results += parity_results
        extra = ([("Parity this run", f"{human_size(parity_saved)} at {args.par2_videos}% with {par2_name}")] if args.par2_videos else []) + [("Saved this run", human_size(saved)), ("CPU", cell(cpu))] + ([("Dry run", "nothing was written")] if args.dry_run else [])
        if args.archive and not args.dry_run:
            members = written
            if args.archive_all:
                members = []
                for folder, subfolders, names in os.walk(destination):
                    subfolders[:] = sorted(name for name in subfolders if name != ARCHIVE_FOLDER)
                    members += [os.path.join(folder, name) for name in sorted(names) if name.endswith(BACKUP_SUFFIX)]
            if not members:
                say("No backup was written this run, so no archive was made (--archive-all packs every backup).")
            else:
                try:
                    say(f"Packing {len(members)} backups into a {args.archive} archive…")
                    archive = make_archive(destination, members, args.archive, stamp, args.recovery, args.cores)
                    extra.append(("Archive", f"{code(archive)} ({len(members)} backups, {human_size(os.path.getsize(archive))})"
                                  + (f", RAR recovery record {args.recovery}%" if args.archive == "rar" else "")))
                    say(f"Archive: {archive} ({human_size(os.path.getsize(archive))})")
                    if args.par2 is not None:
                        say(f"Creating PAR2 recovery files ({args.par2}%)…")
                        parity = make_par2(archive, args.par2, args.cores)
                        extra.append(("PAR2", f"{len(parity)} files, {human_size(sum(os.path.getsize(path) for path in parity))}, {args.par2}% recovery"))
                        say(f"PAR2: {len(parity)} files next to the archive, {human_size(sum(os.path.getsize(path) for path in parity))}.")
                except OSError as error:
                    print(f"error: the archive could not be made: {error}", file=sys.stderr)
                    extra.append(("Archive", cell(f"failed: {error}")))
                    status = 3
        title = "header backup"
        status = max(status, 1 if any(result in PROBLEMS for _, result, _ in results) else 0)

    else:
        roots = [os.path.abspath(root) for root in args.folders]
        backups = []
        for folder, subfolders, names in os.walk(destination):
            subfolders.sort()
            backups += [os.path.join(folder, name) for name in sorted(names) if name.endswith(BACKUP_SUFFIX)]
        say(f"Comparing {len(backups)} backed-up headers with the files…")
        progress = Progress(len(backups), not args.quiet, "compared")
        compared = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
            for target, outcome in zip(backups, pool.map(lambda target: compare_one(target, roots), backups)):
                progress.tick(target)
                if outcome:
                    compared.append((target,) + outcome)
        progress.end()

        par2_ready = bool(par2_path)
        parity_for = lambda video: par2_ready and has_parity(destination, video)
        shrank = lambda video, info: info is not None and os.path.exists(video) and os.path.getsize(video) < info["size"]
        full_checked = []
        if args.full:
            checkable = [(video, info) for _, video, result, _, info in compared if result in ("ok", "differs") and parity_for(video)]
            say(f"Reading {len(checkable)} whole files against their parity (--full)…")
            progress = Progress(len(checkable), not args.quiet, "read")
            for video, info in checkable:
                full_checked.append((video,) + parity_verify(destination, video, args.cores) + (info,))
                progress.tick(video)
            progress.end()

        if command == "verify":
            results = []
            for _, video, result, detail, info in compared:
                if result == "size-changed":
                    if parity_for(video):
                        detail += "; " + parity_verify(destination, video, args.cores)[1]
                    elif shrank(video, info):
                        detail += "; no parity, so restorefrom can only salvage a playable copy up to the cut"
                results.append((video, result, detail))
            results += [(video, status, detail) for video, status, detail, _ in full_checked]
            archives = check_archives(destination)
            results += archives
            if archives:
                say(f"{sum(1 for _, r, _ in archives if r == 'archive-ok')} of {len(archives)} archives intact.")
            for video, result, detail in sorted(results):
                if result in PROBLEMS:
                    say(f"{LABELS[result].upper()}  {video}  ({detail})")
            damaged = sum(1 for _, result, _ in results if result in ("differs", "parity-repairable"))
            say(f"{sum(1 for _, r, _ in results if r == 'ok')} intact, {damaged} differ from the backup, "
                f"{sum(1 for _, r, _ in results if r in ('size-changed', 'missing', 'bad-backup'))} cannot be compared.")
            if damaged:
                say(f"To repair them: restorefrom \"{destination}\" (files that were edited and still read as before are left alone).")
            extra, title = [], "header verification"
            status = 1 if any(result in PROBLEMS for _, result, _ in results) else 0
        else:
            candidates = [(target, video, info) for target, video, result, _, info in compared if result == "differs"]
            changed = [(target, video, info) for target, video, result, _, info in compared if result == "size-changed"]
            rebuild = [(video, info) for video, status, _, info in full_checked if status in ("parity-repairable", "parity-damaged")]
            results = [(video, result, detail) for _, video, result, detail, _ in compared if result in ("missing", "bad-backup")]
            plan = [(video, "write the saved header back if it looks damaged") for _, video, _ in candidates]
            for _, video, info in changed:
                plan.append((video, "rebuild it from its parity" + (", or salvage a playable copy if that fails" if shrank(video, info) and not args.no_salvage else "")
                             if parity_for(video) else "salvage a playable copy up to the cut" if shrank(video, info) and not args.no_salvage
                             else "nothing can be done (size changed, no parity)"))
            plan += [(video, "rebuild it from its parity (--full found it damaged)") for video, _ in rebuild]
            say(f"{len(plan)} file{'s' if len(plan) != 1 else ''} to look at.")
            if plan and not args.dry_run and not args.yes:
                for video, action in plan:
                    say(f"  {video}\n      -> {action}")
                if not ask(f"Go ahead with these {len(plan)} files? Originals are only changed by a header restore or a parity repair; salvaged copies go elsewhere. [y/N] "):
                    say("Nothing was restored.")
                    candidates, changed, rebuild = [], [], []

            def report(video, result, detail):
                results.append((video, result, detail))
                say(f"{LABELS.get(result, result).upper()}  {video}  ({detail})")

            for target, video, info in candidates:
                try:
                    result, detail = restore_one(video, target, info, args, mediainfo, stamp)
                    if result == "not-repaired" and parity_for(video):
                        result, more = parity_repair(destination, video, args, mediainfo, stamp)
                        detail = f"{detail}; then {more}"
                except (OSError, ValueError) as error:
                    result, detail = "not-repaired", str(error)
                report(video, result, detail)
            for target, video, info in changed:
                try:
                    result, detail = "size-changed", f"{info['size']} bytes when backed up, {os.path.getsize(video)} now; no parity, and it did not shrink"
                    if parity_for(video):
                        result, detail = parity_repair(destination, video, args, mediainfo, stamp)
                    if result not in ("repaired-parity", "would-repair-parity") and shrank(video, info) and not args.no_salvage:
                        first = detail if parity_for(video) else None
                        result, detail = salvage(video, target, destination, args, mediainfo)
                        if first:
                            detail = f"{first}; {detail}"
                except (OSError, ValueError) as error:
                    result, detail = "salvage-failed", str(error)
                report(video, result, detail)
            for video, info in rebuild:
                try:
                    report(video, *parity_repair(destination, video, args, mediainfo, stamp))
                except OSError as error:
                    report(video, "parity-damaged", str(error))
            extra = [("Dry run", "nothing was written")] if args.dry_run else []
            title = "header restore"
            status = 3 if any(result in ("not-repaired", "parity-damaged", "salvage-failed") for _, result, _ in results) else 1 if any(result in PROBLEMS for _, result, _ in results) else 0

    if not args.dry_run or command != "backup" or results:
        name = f"header-{command}-{stamp}.md"
        output = args.output or destination
        path = os.path.join(output, name) if (os.path.isdir(output) or output.endswith(("/", os.sep)) or not args.output) else output
        number = 1
        while not args.output and os.path.exists(path):
            path = os.path.join(output, f"header-{command}-{stamp}-{number}.md")
            number += 1
        try:
            write_report(path, title, command, results, started, args.folders if command != "backup" else (args.folders or ["."]), destination, extra)
            say(f"Report: {os.path.abspath(path)}")
        except OSError as error:
            print(f"error: the report could not be written: {error}", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
