using System;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;

namespace ShokoCorruptionLocator.Core;

/// <summary>Renders a scan's results as Markdown, CSV or plain text, and writes them to a folder.</summary>
public static class ReportWriter
{
    private static readonly CultureInfo Invariant = CultureInfo.InvariantCulture;

    /// <summary>The report's file extension, with its dot.</summary>
    public static string Extension(ReportFormat format) => format switch
    {
        ReportFormat.Markdown => ".md",
        ReportFormat.Csv => ".csv",
        ReportFormat.Text => ".txt",
        _ => throw new ArgumentOutOfRangeException(nameof(format), format, "No report format chosen."),
    };

    /// <summary>The report's file name, from when the scan started: <c>corruption-report-20261204-073642.md</c>.</summary>
    public static string FileName(ReportFormat format, DateTimeOffset startedAt)
        => $"corruption-report-{startedAt.ToString("yyyyMMdd-HHmmss", Invariant)}{Extension(format)}";

    /// <summary>Writes the report into <paramref name="folder"/> (created if needed) and returns its path.</summary>
    public static string Write(ScanReport report, ReportFormat format, string folder)
    {
        Directory.CreateDirectory(folder);
        var path = Path.Combine(folder, FileName(format, report.StartedAt));
        for (var number = 1; File.Exists(path); number++)
            path = Path.Combine(folder, Path.GetFileNameWithoutExtension(FileName(format, report.StartedAt)) + $"-{number}" + Extension(format));

        // CSV gets a byte order mark, so Excel reads Japanese and other non-ASCII names correctly.
        var encoding = new UTF8Encoding(encoderShouldEmitUTF8Identifier: format == ReportFormat.Csv);
        File.WriteAllText(path, Render(report, format), encoding);
        return path;
    }

    /// <summary>The report's text.</summary>
    public static string Render(ScanReport report, ReportFormat format) => format switch
    {
        ReportFormat.Markdown => Markdown(report),
        ReportFormat.Csv => Csv(report),
        ReportFormat.Text => Text(report),
        _ => throw new ArgumentOutOfRangeException(nameof(format), format, "No report format chosen."),
    };

    /// <summary>A short description of a failure, for people.</summary>
    public static string Describe(FailureReason reason) => reason switch
    {
        FailureReason.MediaInfoUnreadable => "MediaInfo could not read the file",
        FailureReason.NoStoredMediaInfo => "Shoko has no MediaInfo for the file",
        FailureReason.NoVideoStream => "No video stream found",
        FailureReason.ZeroDuration => "Duration is zero",
        FailureReason.FileMissing => "File is missing from disk",
        FailureReason.ReadError => "Error while reading the file",
        _ => reason.ToString(),
    };

    /// <summary>A short description of what was done with a file, for people.</summary>
    public static string Describe(OperationOutcome outcome) => outcome switch
    {
        OperationOutcome.None => "Left in place",
        OperationOutcome.Copied => "Copied",
        OperationOutcome.Moved => "Moved",
        OperationOutcome.SkippedExists => "Skipped (already at destination)",
        OperationOutcome.NotAttempted => "Not attempted",
        OperationOutcome.Failed => "Failed",
        _ => outcome.ToString(),
    };

    /// <summary>A size for people: 1.5 GB, 700 MB.</summary>
    public static string HumanSize(long bytes)
    {
        string[] units = ["B", "KB", "MB", "GB", "TB"];
        double value = bytes;
        var unit = 0;
        while (value >= 1024 && unit < units.Length - 1)
        {
            value /= 1024;
            unit++;
        }

        return unit == 0 ? $"{bytes} B" : value.ToString(value >= 100 ? "0" : "0.0#", Invariant) + " " + units[unit];
    }

    private static string Markdown(ScanReport report)
    {
        var text = new StringBuilder();
        var settings = report.Settings;
        text.Append("# Shoko Corruption Locator report\n\n");
        if (report.Cancelled)
            text.Append("> **The scan was cancelled.** Only the files tested before it stopped are listed, and no file was copied or moved after it stopped.\n\n");

        text.Append("| | |\n|---|---|\n");
        Row("Started", Time(report.StartedAt));
        Row("Finished", Time(report.FinishedAt));
        Row("Folders", settings.Folders.Count == 0 ? "All managed folders" : string.Join(", ", settings.Folders.Select(Cell)));
        if (!string.IsNullOrWhiteSpace(settings.PathFilter))
            Row("Path filter", Code(settings.PathFilter));
        Row("Check", (settings.Mode == CheckMode.Live ? "Live MediaInfo read" : "Shoko's stored MediaInfo") + (settings.Strict ? ", strict" : ""));
        Row("Files tested", $"{report.Tested.ToString(Invariant)} of {report.Total.ToString(Invariant)}");
        Row("Files that failed", report.Failed.Count.ToString(Invariant));
        if (settings.Operation != FileOperation.None)
            Row(settings.Operation == FileOperation.Move ? "Moved to" : "Copied to", Code(settings.Destination ?? ""));
        text.Append('\n');

        if (report.Failed.Count == 0)
        {
            text.Append("No file failed the check.\n");
            return text.ToString();
        }

        var summary = report.Failed.GroupBy(file => file.Reason).OrderBy(group => group.Key);
        text.Append("## Summary\n\n| Problem | Files |\n|---|---:|\n");
        foreach (var group in summary)
            text.Append($"| {Describe(group.Key)} | {group.Count().ToString(Invariant)} |\n");
        text.Append('\n');

        text.Append("## Files\n\n");
        var showAction = settings.Operation != FileOperation.None;
        text.Append(showAction
            ? "| # | File | Folder | Path | Size | Problem | Action | New location |\n|---:|---|---|---|---:|---|---|---|\n"
            : "| # | File | Folder | Path | Size | Problem |\n|---:|---|---|---|---:|---|\n");
        var index = 0;
        foreach (var file in report.Failed)
        {
            index++;
            var problem = Cell(Describe(file.Reason) + (string.IsNullOrWhiteSpace(file.Detail) ? "" : $": {file.Detail}"));
            text.Append($"| {index.ToString(Invariant)} | {Code(file.Item.FileName)} | {Cell(file.Item.FolderName)} | {Code(file.Item.FullPath)} | {HumanSize(file.Item.Size)} | {problem} |");
            if (showAction)
            {
                var action = Describe(file.Outcome) + (string.IsNullOrWhiteSpace(file.OutcomeDetail) ? "" : $": {file.OutcomeDetail}");
                if (file.Companions.Count > 0)
                    action += $" (+{file.Companions.Count.ToString(Invariant)} companion file{(file.Companions.Count == 1 ? "" : "s")})";
                text.Append($" {Cell(action)} | {(file.NewPath is null ? "" : Code(file.NewPath))} |");
            }

            text.Append('\n');
        }

        return text.ToString();

        void Row(string name, string value) => text.Append($"| {name} | {value} |\n");
    }

    private static string Csv(ScanReport report)
    {
        var text = new StringBuilder();
        text.Append("Folder,RelativePath,FileName,FullPath,SizeBytes,Problem,Detail,Action,ActionDetail,NewPath,CompanionFiles\r\n");
        foreach (var file in report.Failed)
        {
            string[] fields =
            [
                file.Item.FolderName,
                file.Item.RelativePath,
                file.Item.FileName,
                file.Item.FullPath,
                file.Item.Size.ToString(Invariant),
                Describe(file.Reason),
                file.Detail ?? "",
                Describe(file.Outcome),
                file.OutcomeDetail ?? "",
                file.NewPath ?? "",
                string.Join(" | ", file.Companions),
            ];
            text.Append(string.Join(',', fields.Select(CsvField))).Append("\r\n");
        }

        return text.ToString();
    }

    private static string Text(ScanReport report)
    {
        var text = new StringBuilder();
        text.Append("# Shoko Corruption Locator: files that failed the MediaInfo check\n");
        text.Append($"# Started {Time(report.StartedAt)}; {report.Failed.Count.ToString(Invariant)} of {report.Tested.ToString(Invariant)} tested files failed");
        text.Append(report.Cancelled ? " (scan cancelled; partial list)\n" : "\n");
        if (report.Settings.Operation != FileOperation.None)
            text.Append($"# Original paths; the files were {(report.Settings.Operation == FileOperation.Move ? "moved" : "copied")} to {report.Settings.Destination}\n");
        foreach (var file in report.Failed)
            text.Append(file.Item.FullPath).Append('\n');
        return text.ToString();
    }

    private static string Time(DateTimeOffset at) => at.ToString("yyyy-MM-dd HH:mm:ss zzz", Invariant);

    // Plain text in a table cell: pipes and line breaks would end the cell or the row.
    private static string Cell(string value)
        => value.Replace("\\", "\\\\", StringComparison.Ordinal).Replace("|", "\\|", StringComparison.Ordinal)
            .Replace("\r", " ", StringComparison.Ordinal).Replace("\n", " ", StringComparison.Ordinal)
            .Replace("[", "\\[", StringComparison.Ordinal).Replace("*", "\\*", StringComparison.Ordinal)
            .Replace("_", "\\_", StringComparison.Ordinal).Replace("<", "&lt;", StringComparison.Ordinal);

    // Paths and file names as code, so "[group](v2)" stays text instead of becoming a link. A pipe still needs its
    // backslash inside a table, even in code.
    private static string Code(string value)
    {
        var clean = value.Replace("|", "\\|", StringComparison.Ordinal).Replace("\r", " ", StringComparison.Ordinal).Replace("\n", " ", StringComparison.Ordinal);
        return clean.Contains('`', StringComparison.Ordinal) ? $"`` {clean} ``" : $"`{clean}`";
    }

    private static string CsvField(string value)
        => value.IndexOfAny([',', '"', '\r', '\n']) >= 0 || value.StartsWith(' ') || value.EndsWith(' ')
            ? "\"" + value.Replace("\"", "\"\"", StringComparison.Ordinal) + "\""
            : value;
}
