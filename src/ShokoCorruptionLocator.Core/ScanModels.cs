using System;
using System.Collections.Generic;

namespace ShokoCorruptionLocator.Core;

/// <summary>One file to test: where Shoko keeps it, and its path.</summary>
/// <param name="FileId">Shoko's ID of the file location.</param>
/// <param name="FolderId">The managed folder's ID.</param>
/// <param name="FolderName">The managed folder's name.</param>
/// <param name="FolderPath">The managed folder's absolute path.</param>
/// <param name="RelativePath">The file's path inside the managed folder.</param>
/// <param name="FullPath">The file's absolute path.</param>
/// <param name="Size">The size Shoko recorded, in bytes.</param>
public sealed record ScanItem(int FileId, int FolderId, string FolderName, string FolderPath, string RelativePath, string FullPath, long Size)
{
    /// <summary>The file's name, without its folder.</summary>
    public string FileName => System.IO.Path.GetFileName(FullPath);
}

/// <summary>The result of testing one file: <c>null</c> reason means it passed.</summary>
/// <param name="Reason">Why it failed, or <c>null</c>.</param>
/// <param name="Detail">More about the failure (an error message), if any.</param>
public sealed record ProbeResult(FailureReason? Reason, string? Detail = null)
{
    /// <summary>The file passed.</summary>
    public static readonly ProbeResult Passed = new((FailureReason?)null);
}

/// <summary>A file that failed, and what was done with it.</summary>
public sealed class FailedFile
{
    /// <summary>The file.</summary>
    public required ScanItem Item { get; init; }

    /// <summary>Why it failed.</summary>
    public required FailureReason Reason { get; init; }

    /// <summary>More about the failure, if any.</summary>
    public string? Detail { get; init; }

    /// <summary>What the copy or move did.</summary>
    public OperationOutcome Outcome { get; set; } = OperationOutcome.None;

    /// <summary>Where the file was copied or moved to.</summary>
    public string? NewPath { get; set; }

    /// <summary>Where the file is now: its original path until it is moved.</summary>
    public string? MovedTo { get; set; }

    /// <summary>The file's present location.</summary>
    [System.Text.Json.Serialization.JsonIgnore]
    public string CurrentPath => MovedTo ?? Item.FullPath;

    /// <summary>Why the copy or move failed or was skipped.</summary>
    public string? OutcomeDetail { get; set; }

    /// <summary>Subtitles and other files with the same name that went with it.</summary>
    public List<string> Companions { get; } = [];
}

/// <summary>What one scan was asked to do (and the last copy or move done with its results), for the report.</summary>
public sealed record ScanSettings
{
    /// <summary>Names of the managed folders scanned (all of them when the scan covered every folder).</summary>
    public IReadOnlyList<string> Folders { get; init; } = [];

    /// <summary>Only files whose relative path contains this text were tested.</summary>
    public string? PathFilter { get; init; }

    /// <summary>How files were tested.</summary>
    public CheckMode Mode { get; init; }

    /// <summary>Also flag files with no video stream or a zero duration.</summary>
    public bool Strict { get; init; }

    /// <summary>Copy, move or nothing.</summary>
    public FileOperation Operation { get; init; }

    /// <summary>Where files were copied or moved to.</summary>
    public string? Destination { get; init; }
}

/// <summary>Everything a finished (or cancelled) scan found.</summary>
public sealed class ScanReport
{
    /// <summary>When the scan started (UTC).</summary>
    public DateTimeOffset StartedAt { get; init; }

    /// <summary>When it ended (UTC).</summary>
    public DateTimeOffset FinishedAt { get; set; }

    /// <summary>What it was asked to do; after a copy or move from the results, that action.</summary>
    public required ScanSettings Settings { get; set; }

    /// <summary>When the results last changed: the end of the scan, or of a later copy or move.</summary>
    public DateTimeOffset UpdatedAt { get; set; }

    /// <summary>How many files were tested.</summary>
    public int Tested { get; set; }

    /// <summary>How many files there were to test.</summary>
    public int Total { get; set; }

    /// <summary>True when the scan was stopped before every file was tested.</summary>
    public bool Cancelled { get; set; }

    /// <summary>The files that failed, in folder and path order.</summary>
    public List<FailedFile> Failed { get; } = [];

    /// <summary>Where the report file was written, if one was.</summary>
    public string? ReportPath { get; set; }

    /// <summary>Why the report file could not be written, if it could not.</summary>
    public string? ReportError { get; set; }
}
