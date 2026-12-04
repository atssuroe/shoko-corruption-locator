using System;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using Xunit;

namespace ShokoCorruptionLocator.Core.Tests;

public class ScanRunnerTests
{
    private static ScanItem Item(TempFolder temp, int id, string relative)
        => new(id, 1, "Anime", Path.Combine(temp.Path, "lib"), relative, Path.Combine(temp.Path, "lib", relative), 10);

    [Fact]
    public async Task Tests_moves_and_reports_independently()
    {
        using var temp = new TempFolder();
        temp.File("lib/good.mkv");
        temp.File("lib/Show/bad.mkv");
        temp.File("lib/boom.mkv");
        var items = new[] { Item(temp, 1, "good.mkv"), Item(temp, 2, "Show/bad.mkv"), Item(temp, 3, "boom.mkv"), Item(temp, 4, "gone.mkv") };
        var progress = new ScanProgress();

        var report = await ScanRunner.RunAsync(new ScanJob
        {
            Items = items,
            Probe = (item, _) => item.FileId switch
            {
                2 => new ProbeResult(FailureReason.MediaInfoUnreadable),
                3 => throw new IOException("disk on fire"),
                _ => ProbeResult.Passed,
            },
            Settings = new ScanSettings { Operation = FileOperation.Move },
            Relocation = new RelocationOptions { Operation = FileOperation.Move, Destination = Path.Combine(temp.Path, "q") },
            Report = ReportFormat.Markdown,
            ReportFolder = Path.Combine(temp.Path, "reports"),
        }, progress, CancellationToken.None);

        Assert.Equal(4, report.Tested);
        Assert.Equal(["Show/bad.mkv", "boom.mkv"], report.Failed.Select(file => file.Item.RelativePath).Order().ToArray());
        Assert.Equal(FailureReason.ReadError, report.Failed.Single(file => file.Item.FileId == 3).Reason);
        Assert.Contains("disk on fire", report.Failed.Single(file => file.Item.FileId == 3).Detail);
        Assert.All(report.Failed, file => Assert.Equal(OperationOutcome.Moved, file.Outcome));
        Assert.True(File.Exists(Path.Combine(temp.Path, "q", "Anime", "Show", "bad.mkv")));
        Assert.True(File.Exists(Path.Combine(temp.Path, "lib", "good.mkv")));
        Assert.NotNull(report.ReportPath);
        Assert.True(File.Exists(report.ReportPath));
        Assert.Equal(ScanPhase.Done, progress.Phase);
        Assert.Equal(1m, progress.Fraction);
    }

    [Fact]
    public async Task Missing_files_are_listed_only_when_asked_and_never_moved()
    {
        using var temp = new TempFolder();
        var job = new ScanJob
        {
            Items = [Item(temp, 1, "gone.mkv")],
            Probe = (_, _) => throw new InvalidOperationException("never called for a missing file"),
            Settings = new ScanSettings(),
            IncludeMissing = true,
            Relocation = new RelocationOptions { Operation = FileOperation.Copy, Destination = Path.Combine(temp.Path, "q") },
        };

        var report = await ScanRunner.RunAsync(job, new ScanProgress(), CancellationToken.None);
        var file = Assert.Single(report.Failed);
        Assert.Equal(FailureReason.FileMissing, file.Reason);
        Assert.Equal(OperationOutcome.NotAttempted, file.Outcome);

        var without = await ScanRunner.RunAsync(new ScanJob { Items = job.Items, Probe = job.Probe, Settings = job.Settings }, new ScanProgress(), CancellationToken.None);
        Assert.Empty(without.Failed);
    }

    [Fact]
    public async Task A_cancelled_scan_moves_nothing_and_still_writes_a_partial_report()
    {
        using var temp = new TempFolder();
        var items = Enumerable.Range(1, 50).Select(id => { temp.File($"lib/{id}.mkv"); return Item(temp, id, $"{id}.mkv"); }).ToList();
        using var cancel = new CancellationTokenSource();
        var seen = 0;

        var report = await ScanRunner.RunAsync(new ScanJob
        {
            Items = items,
            Probe = (_, _) =>
            {
                if (Interlocked.Increment(ref seen) == 5)
                    cancel.Cancel();
                return new ProbeResult(FailureReason.MediaInfoUnreadable);
            },
            Parallelism = 1,
            Settings = new ScanSettings(),
            Relocation = new RelocationOptions { Operation = FileOperation.Move, Destination = Path.Combine(temp.Path, "q") },
            Report = ReportFormat.Text,
            ReportFolder = temp.Path,
        }, new ScanProgress(), cancel.Token);

        Assert.True(report.Cancelled);
        Assert.InRange(report.Tested, 1, 49);
        Assert.All(report.Failed, file => Assert.Equal(OperationOutcome.NotAttempted, file.Outcome));
        Assert.False(Directory.Exists(Path.Combine(temp.Path, "q")));
        Assert.Contains("partial", File.ReadAllText(report.ReportPath!));
    }

    [Fact]
    public async Task An_unwritable_report_folder_is_reported_not_thrown()
    {
        using var temp = new TempFolder();
        var blocker = temp.File("not-a-folder");

        var report = await ScanRunner.RunAsync(new ScanJob
        {
            Items = [],
            Probe = (_, _) => ProbeResult.Passed,
            Settings = new ScanSettings(),
            Report = ReportFormat.Csv,
            ReportFolder = Path.Combine(blocker, "reports"),
        }, new ScanProgress(), CancellationToken.None);

        Assert.Null(report.ReportPath);
        Assert.NotNull(report.ReportError);
    }

    [Theory]
    [InlineData(false, null, null, false, FailureReason.MediaInfoUnreadable)]
    [InlineData(true, false, 10, false, null)]
    [InlineData(true, false, 10, true, FailureReason.NoVideoStream)]
    [InlineData(true, true, 0, true, FailureReason.ZeroDuration)]
    [InlineData(true, true, 10, true, null)]
    public void Classify(bool read, bool? video, int? seconds, bool strict, FailureReason? expected)
        => Assert.Equal(expected, ScanEngine.Classify(read, video, seconds is { } s ? TimeSpan.FromSeconds(s) : null, strict, FailureReason.MediaInfoUnreadable).Reason);
}
