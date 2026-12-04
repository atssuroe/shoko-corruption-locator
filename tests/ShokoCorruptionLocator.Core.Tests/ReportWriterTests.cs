using System;
using System.IO;
using System.Text;
using Xunit;

namespace ShokoCorruptionLocator.Core.Tests;

public class ReportWriterTests
{
    private static readonly DateTimeOffset Start = new(2026, 12, 4, 7, 36, 42, TimeSpan.Zero);

    private static ScanReport Sample(FileOperation operation = FileOperation.None)
    {
        var report = new ScanReport
        {
            StartedAt = Start,
            FinishedAt = Start.AddMinutes(3),
            Settings = new ScanSettings { Folders = ["Anime Movies"], Mode = CheckMode.Live, Operation = operation, Destination = operation == FileOperation.None ? null : "/quarantine" },
            Tested = 4,
            Total = 4,
        };
        report.Failed.Add(new FailedFile
        {
            Item = new ScanItem(1, 1, "Anime Movies", "/share/Anime Movies",
                "Crusher Joe The Movie (1983)/Crusher Joe The Movie (1983) (BDRip 1440x1080p x265 HEVC DTS-HD MA, AC-3 4.0+2.0)(Dual Audio)[sxales](v2).mkv",
                "/share/Anime Movies/Crusher Joe The Movie (1983)/Crusher Joe The Movie (1983) (BDRip 1440x1080p x265 HEVC DTS-HD MA, AC-3 4.0+2.0)(Dual Audio)[sxales](v2).mkv",
                5_368_709_120),
            Reason = FailureReason.MediaInfoUnreadable,
            Outcome = operation == FileOperation.Move ? OperationOutcome.Moved : OperationOutcome.None,
            NewPath = operation == FileOperation.Move ? "/quarantine/a|b.mkv" : null,
        });
        return report;
    }

    [Fact]
    public void Markdown_keeps_release_group_brackets_as_text()
    {
        var text = ReportWriter.Render(Sample(), ReportFormat.Markdown);

        Assert.Contains("`Crusher Joe The Movie (1983) (BDRip 1440x1080p x265 HEVC DTS-HD MA, AC-3 4.0+2.0)(Dual Audio)[sxales](v2).mkv`", text);
        Assert.Contains("| MediaInfo could not read the file | 1 |", text);
        Assert.Contains("5.0 GB", text);
        Assert.DoesNotContain("New location", text);
    }

    [Fact]
    public void Markdown_lists_the_action_and_escapes_pipes_when_files_moved()
    {
        var text = ReportWriter.Render(Sample(FileOperation.Move), ReportFormat.Markdown);

        Assert.Contains("| Moved to | `/quarantine` |", text);
        Assert.Contains("`/quarantine/a\\|b.mkv`", text);
        Assert.Contains("| Moved |", text);
    }

    [Fact]
    public void Csv_quotes_fields_with_commas()
    {
        var lines = ReportWriter.Render(Sample(), ReportFormat.Csv).Split("\r\n", StringSplitOptions.RemoveEmptyEntries);

        Assert.Equal(2, lines.Length);
        Assert.StartsWith("Folder,RelativePath,FileName,FullPath,SizeBytes,", lines[0]);
        Assert.Contains("\"Crusher Joe The Movie (1983) (BDRip 1440x1080p x265 HEVC DTS-HD MA, AC-3 4.0+2.0)(Dual Audio)[sxales](v2).mkv\"", lines[1]);
        Assert.Contains(",5368709120,", lines[1]);
    }

    [Fact]
    public void Text_is_one_path_per_line_after_comments()
    {
        var lines = ReportWriter.Render(Sample(), ReportFormat.Text).TrimEnd('\n').Split('\n');

        Assert.All(lines[..^1], line => Assert.StartsWith("#", line));
        Assert.StartsWith("/share/Anime Movies/Crusher Joe", lines[^1]);
    }

    [Fact]
    public void An_empty_scan_says_so()
        => Assert.Contains("No file failed the check.", ReportWriter.Render(new ScanReport { StartedAt = Start, Settings = new ScanSettings() }, ReportFormat.Markdown));

    [Fact]
    public void Write_names_the_file_by_start_time_and_never_overwrites()
    {
        using var temp = new TempFolder();
        var first = ReportWriter.Write(Sample(), ReportFormat.Csv, Path.Combine(temp.Path, "reports"));
        var second = ReportWriter.Write(Sample(), ReportFormat.Csv, Path.Combine(temp.Path, "reports"));

        Assert.Equal("corruption-report-20261204-073642.csv", Path.GetFileName(first));
        Assert.Equal("corruption-report-20261204-073642-1.csv", Path.GetFileName(second));
        var bytes = File.ReadAllBytes(first);
        Assert.Equal(Encoding.UTF8.GetPreamble(), bytes[..3]);
    }

    [Fact]
    public void Markdown_has_no_byte_order_mark()
    {
        using var temp = new TempFolder();
        var path = ReportWriter.Write(Sample(), ReportFormat.Markdown, temp.Path);
        Assert.Equal((byte)'#', File.ReadAllBytes(path)[0]);
    }
}
