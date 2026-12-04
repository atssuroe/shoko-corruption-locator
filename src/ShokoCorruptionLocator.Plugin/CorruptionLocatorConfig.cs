using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.ComponentModel.DataAnnotations;
using System.IO;
using System.Linq;
using Shoko.Abstractions.Config;
using Shoko.Abstractions.UI.Attributes;
using Shoko.Abstractions.Video;
using ShokoCorruptionLocator.Core;

namespace ShokoCorruptionLocator.Plugin;

/// <summary>
///   One scan's settings. Saved, they are the defaults the page opens with and what the scheduled action runs; the
///   page can also send a changed copy for one scan without saving it.
/// </summary>
public class CorruptionLocatorConfig : IPluginConfiguration
{
    /// <summary>The managed folders to scan. Empty: all of them.</summary>
    [SectionName("What to scan")]
    [Display(Name = "Managed folders", Description = "Folder IDs to scan; none means every managed folder.")]
    public List<int> FolderIds { get; set; } = [];

    /// <summary>Only files whose path inside the managed folder contains this text.</summary>
    [SectionName("What to scan")]
    [Display(Name = "Path contains", Description = "Only test files whose path inside the managed folder contains this text (not case-sensitive). Empty: every file.")]
    public string PathFilter { get; set; } = "";

    /// <summary>How each file is tested.</summary>
    [SectionName("Check")]
    [Display(Name = "Check", Description = "Live reads every file's MediaInfo again, as Shoko's import does. Quick only lists files Shoko saved no MediaInfo for.")]
    [DefaultValue(CheckMode.Live)]
    public CheckMode Mode { get; set; } = CheckMode.Live;

    /// <summary>Also flag files MediaInfo reads with no video stream or a zero duration.</summary>
    [SectionName("Check")]
    [Display(Name = "Strict", Description = "Also report files MediaInfo can read but that have no video stream or a duration of zero.")]
    [DefaultValue(false)]
    public bool Strict { get; set; }

    /// <summary>Also list files Shoko knows that are not on disk.</summary>
    [SectionName("Check")]
    [Display(Name = "Report missing files", Description = "Also list files Shoko knows about that are no longer on disk. They are never copied or moved.")]
    [DefaultValue(false)]
    public bool IncludeMissing { get; set; }

    /// <summary>Files tested at once.</summary>
    [SectionName("Check")]
    [Display(Name = "Files at once", Description = "How many files are read at the same time. Raise it for fast local disks; keep it low for network shares.")]
    [DefaultValue(2)]
    [Range(1, 8)]
    public int Parallelism { get; set; } = 2;

    /// <summary>Copy, move or leave the failed files.</summary>
    [SectionName("Files that fail")]
    [Display(Name = "Copy or move", Description = "Copy or move the files that fail to the destination folder, or leave them where they are.")]
    [DefaultValue(FileOperation.None)]
    public FileOperation Operation { get; set; } = FileOperation.None;

    /// <summary>Where failed files go.</summary>
    [SectionName("Files that fail")]
    [Display(Name = "Destination folder", Description = "Absolute path on the Shoko server. Created if it does not exist.")]
    public string Destination { get; set; } = "";

    /// <summary>Keep the managed folder and sub-folders under the destination.</summary>
    [SectionName("Files that fail")]
    [Display(Name = "Keep folder structure", Description = "Put each file under its managed folder's name and its own folders in the destination, instead of all in one folder.")]
    [DefaultValue(true)]
    public bool KeepFolderStructure { get; set; } = true;

    /// <summary>Take subtitles and other same-named files along.</summary>
    [SectionName("Files that fail")]
    [Display(Name = "Include companion files", Description = "Also copy or move files next to the video that share its name, such as external subtitles and NFO files.")]
    [DefaultValue(true)]
    public bool IncludeCompanions { get; set; } = true;

    /// <summary>What to do when the destination has a file of that name.</summary>
    [SectionName("Files that fail")]
    [Display(Name = "If the file exists", Description = "What to do when the destination already has a file of the same name.")]
    [DefaultValue(ConflictMode.Skip)]
    public ConflictMode Conflict { get; set; } = ConflictMode.Skip;

    /// <summary>Tell Shoko a file was moved away, so it updates its records.</summary>
    [SectionName("Files that fail")]
    [Display(Name = "Tell Shoko about moved files", Description = "After a move, ask Shoko to look at the old (and new) location, so it forgets the old file without waiting for a scan.")]
    [DefaultValue(true)]
    public bool NotifyShoko { get; set; } = true;

    /// <summary>Which report file to write.</summary>
    [SectionName("Report")]
    [Display(Name = "Report file", Description = "Write a list of the files that failed, and what was done with them.")]
    [DefaultValue(ReportFormat.Markdown)]
    public ReportFormat Report { get; set; } = ReportFormat.Markdown;

    /// <summary>Where the report goes; empty means the destination folder.</summary>
    [SectionName("Report")]
    [Display(Name = "Report folder", Description = "Absolute path on the Shoko server. Empty: the destination folder.")]
    public string ReportFolder { get; set; } = "";

    /// <summary>The folder the report is written to: the report folder, else the destination.</summary>
    public string? EffectiveReportFolder()
        => Report == ReportFormat.None ? null
            : !string.IsNullOrWhiteSpace(ReportFolder) ? ReportFolder.Trim()
            : !string.IsNullOrWhiteSpace(Destination) ? Destination.Trim()
            : null;

    /// <summary>Problems that stop a scan, by setting name, in the shape Shoko's own validation answers with.</summary>
    public Dictionary<string, List<string>> Problems(IReadOnlyList<IManagedFolder> managedFolders)
    {
        var problems = new Dictionary<string, List<string>>();
        void Add(string key, string message)
        {
            if (!problems.TryGetValue(key, out var list))
                problems[key] = list = [];
            list.Add(message);
        }

        foreach (var id in FolderIds.Where(id => managedFolders.All(folder => folder.ID != id)))
            Add(nameof(FolderIds), $"There is no managed folder with ID {id}.");
        if (managedFolders.Count == 0)
            Add(nameof(FolderIds), "Shoko has no managed folders to scan.");
        if (Parallelism is < 1 or > 8)
            Add(nameof(Parallelism), "Choose 1 to 8 files at once.");

        if (Operation != FileOperation.None)
        {
            if (string.IsNullOrWhiteSpace(Destination))
                Add(nameof(Destination), "Choose a destination folder to copy or move the files to.");
            else if (!Path.IsPathFullyQualified(Destination.Trim()))
                Add(nameof(Destination), "The destination must be an absolute path on the Shoko server.");
        }
        else if (!string.IsNullOrWhiteSpace(Destination) && !Path.IsPathFullyQualified(Destination.Trim()))
        {
            Add(nameof(Destination), "The destination must be an absolute path on the Shoko server.");
        }

        if (Report != ReportFormat.None)
        {
            if (EffectiveReportFolder() is not { } folder)
                Add(nameof(ReportFolder), "Choose a report folder (or a destination folder, which the report then goes to).");
            else if (!Path.IsPathFullyQualified(folder))
                Add(nameof(ReportFolder), "The report folder must be an absolute path on the Shoko server.");
        }

        return problems;
    }

    /// <summary>Things worth knowing before a scan that do not stop it.</summary>
    public List<string> Warnings(IReadOnlyList<IManagedFolder> managedFolders)
    {
        var warnings = new List<string>();
        if (Operation != FileOperation.None && !string.IsNullOrWhiteSpace(Destination) && Path.IsPathFullyQualified(Destination.Trim())
            && managedFolders.FirstOrDefault(folder => IsInside(Destination.Trim(), folder.Path)) is { } inside)
        {
            var verb = Operation == FileOperation.Move ? "moved" : "copied";
            warnings.Add(inside.WatchForNewFiles
                ? $"The destination is inside the managed folder '{inside.Name}', which Shoko watches for new files: Shoko will import the files {verb} there and try to read them again. This is allowed; turn off 'watch for new files' for that folder, or pick a folder outside Shoko's managed folders, to keep them out of the library."
                : $"The destination is inside the managed folder '{inside.Name}'. Shoko does not watch it for new files, so the files {verb} there stay out of the library until that folder is scanned or imported. This is allowed.");
        }

        if (Operation == FileOperation.Move && Mode == CheckMode.Stored)
            warnings.Add("Quick check with Move: a file is moved because Shoko has no MediaInfo stored for it, which can also mean Shoko has not read it yet. A Live check confirms the file really cannot be read.");
        return warnings;
    }

    /// <summary>True when <paramref name="path"/> is <paramref name="folder"/> or inside it.</summary>
    internal static bool IsInside(string path, string folder)
    {
        var comparison = OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal;
        var full = Path.TrimEndingDirectorySeparator(Path.GetFullPath(path));
        var root = Path.TrimEndingDirectorySeparator(Path.GetFullPath(folder));
        return full.Equals(root, comparison) || full.StartsWith(root + Path.DirectorySeparatorChar, comparison);
    }
}
