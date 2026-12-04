using System.ComponentModel.DataAnnotations;

namespace ShokoCorruptionLocator.Core;

/// <summary>How each file is tested.</summary>
public enum CheckMode
{
    /// <summary>
    ///   Read the file's MediaInfo again now, the same read that logs "failed to read MediaInfo" in Shoko's log.
    ///   Exact, but opens every file, so it takes a while on a large library.
    /// </summary>
    [Display(Name = "Live: read MediaInfo now")]
    Live,

    /// <summary>
    ///   Use what Shoko saved at import: a file with no MediaInfo stored is reported. Fast, opens no file, but only
    ///   as current as Shoko's last read.
    /// </summary>
    [Display(Name = "Quick: use Shoko's stored MediaInfo")]
    Stored,
}

/// <summary>What happens to the files that fail.</summary>
public enum FileOperation
{
    /// <summary>Leave them where they are.</summary>
    [Display(Name = "Leave in place")]
    None,

    /// <summary>Copy them to the destination folder; the originals stay.</summary>
    [Display(Name = "Copy to destination")]
    Copy,

    /// <summary>Move them to the destination folder.</summary>
    [Display(Name = "Move to destination")]
    Move,
}

/// <summary>Which report file to write, if any.</summary>
public enum ReportFormat
{
    /// <summary>No report file.</summary>
    [Display(Name = "No report")]
    None,

    /// <summary>A Markdown document with a summary and a table.</summary>
    [Display(Name = "Markdown (.md)")]
    Markdown,

    /// <summary>Comma-separated values, one row per file, for a spreadsheet.</summary>
    [Display(Name = "CSV (.csv)")]
    Csv,

    /// <summary>Plain text: one full path per line, for scripts.</summary>
    [Display(Name = "Text (.txt)")]
    Text,
}

/// <summary>What to do when a file of the same name is already at the destination.</summary>
public enum ConflictMode
{
    /// <summary>Leave both files alone and report the file as skipped.</summary>
    [Display(Name = "Skip")]
    Skip,

    /// <summary>Add " (1)", " (2)" … to the new file's name.</summary>
    [Display(Name = "Keep both (rename)")]
    Rename,

    /// <summary>Replace the file at the destination.</summary>
    [Display(Name = "Overwrite")]
    Overwrite,
}

/// <summary>Why a file is in the results.</summary>
public enum FailureReason
{
    /// <summary>MediaInfo could not read the file (the log's "failed to read MediaInfo").</summary>
    MediaInfoUnreadable,

    /// <summary>Shoko has no MediaInfo stored for the file (quick check).</summary>
    NoStoredMediaInfo,

    /// <summary>MediaInfo read the file but found no video stream (strict check).</summary>
    NoVideoStream,

    /// <summary>MediaInfo read the file but its duration is zero (strict check).</summary>
    ZeroDuration,

    /// <summary>Shoko knows the file, but it is not on disk.</summary>
    FileMissing,

    /// <summary>Reading the file threw an error (permissions, I/O error, timeout).</summary>
    ReadError,
}

/// <summary>What was done with a failed file.</summary>
public enum OperationOutcome
{
    /// <summary>Nothing was asked for.</summary>
    None,

    /// <summary>Copied.</summary>
    Copied,

    /// <summary>Moved.</summary>
    Moved,

    /// <summary>A file of that name was already at the destination; nothing was done.</summary>
    SkippedExists,

    /// <summary>Not attempted: the file is missing, or the scan was cancelled.</summary>
    NotAttempted,

    /// <summary>The copy or move failed; the detail says why.</summary>
    Failed,
}
