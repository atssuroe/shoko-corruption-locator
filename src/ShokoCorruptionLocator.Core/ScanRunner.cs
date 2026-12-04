using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace ShokoCorruptionLocator.Core;

/// <summary>Everything one scan needs. The plugin fills it from the page's form or the saved settings.</summary>
public sealed class ScanJob
{
    /// <summary>The files to test.</summary>
    public required IReadOnlyList<ScanItem> Items { get; init; }

    /// <summary>Tests one file that is on disk.</summary>
    public required Func<ScanItem, CancellationToken, ProbeResult> Probe { get; init; }

    /// <summary>What the scan was asked to do, for the report.</summary>
    public required ScanSettings Settings { get; init; }

    /// <summary>How many files are tested at once.</summary>
    public int Parallelism { get; init; } = 2;

    /// <summary>Also list files Shoko knows that are not on disk.</summary>
    public bool IncludeMissing { get; init; }

    /// <summary>Copy, move or leave the failed files.</summary>
    public RelocationOptions Relocation { get; init; } = new();

    /// <summary>Which report file to write.</summary>
    public ReportFormat Report { get; init; } = ReportFormat.None;

    /// <summary>Where to write the report.</summary>
    public string? ReportFolder { get; init; }

    /// <summary>True for video file names (never taken as companions).</summary>
    public Func<string, bool>? IsVideoFile { get; init; }

    /// <summary>The clock (local time is used in report names).</summary>
    public TimeProvider Clock { get; init; } = TimeProvider.System;
}

/// <summary>Where a running scan is.</summary>
public enum ScanPhase
{
    /// <summary>Testing files.</summary>
    Testing,

    /// <summary>Copying or moving the files that failed.</summary>
    Relocating,

    /// <summary>Writing the report file.</summary>
    WritingReport,

    /// <summary>Finished.</summary>
    Done,
}

/// <summary>Live counters of a running scan, safe to read from another thread.</summary>
public sealed class ScanProgress
{
    private int tested;
    private int failed;
    private int relocated;

    /// <summary>Where the scan is.</summary>
    public ScanPhase Phase { get; internal set; } = ScanPhase.Testing;

    /// <summary>Files to test.</summary>
    public int Total { get; internal set; }

    /// <summary>Files tested so far.</summary>
    public int Tested => Volatile.Read(ref tested);

    /// <summary>Files that failed so far.</summary>
    public int Failed => Volatile.Read(ref failed);

    /// <summary>Failed files copied or moved so far.</summary>
    public int Relocated => Volatile.Read(ref relocated);

    /// <summary>Failed files to copy or move.</summary>
    public int RelocateTotal { get; internal set; }

    /// <summary>0 to 1, for a progress bar.</summary>
    public decimal Fraction => Phase switch
    {
        ScanPhase.Testing => Total == 0 ? 0 : 0.9m * Tested / Total,
        ScanPhase.Relocating => 0.9m + (RelocateTotal == 0 ? 0 : 0.09m * Relocated / RelocateTotal),
        ScanPhase.WritingReport => 0.99m,
        _ => 1m,
    };

    internal void CountTested(bool didFail)
    {
        Interlocked.Increment(ref tested);
        if (didFail)
            Interlocked.Increment(ref failed);
    }

    internal void CountRelocated() => Interlocked.Increment(ref relocated);
}

/// <summary>Runs a scan from start to end: test, copy or move, report.</summary>
public static class ScanRunner
{
    /// <summary>
    ///   Tests every file, then (unless cancelled) copies or moves the failures, then writes the report. The report is
    ///   written even when the scan was cancelled, marked as partial. Copy/move and report are independent: either,
    ///   both or neither may be asked for.
    /// </summary>
    public static async Task<ScanReport> RunAsync(ScanJob job, ScanProgress progress, CancellationToken token)
    {
        var report = new ScanReport { StartedAt = job.Clock.GetLocalNow(), Settings = job.Settings, Total = job.Items.Count };
        progress.Total = job.Items.Count;

        var outcome = await ScanEngine.RunAsync(job.Items, Probe, job.Parallelism, (_, result) => progress.CountTested(IsReported(result)), token);
        report.Tested = outcome.Results.Count;
        report.Cancelled = outcome.Cancelled;
        report.Failed.AddRange(outcome.Results
            .Where(entry => IsReported(entry.Result))
            .OrderBy(entry => entry.Item.FolderName, StringComparer.OrdinalIgnoreCase)
            .ThenBy(entry => entry.Item.RelativePath, StringComparer.OrdinalIgnoreCase)
            .Select(entry => new FailedFile { Item = entry.Item, Reason = entry.Result.Reason!.Value, Detail = entry.Result.Detail }));

        if (job.Relocation.Operation != FileOperation.None)
        {
            progress.Phase = ScanPhase.Relocating;
            var movable = report.Failed.Where(file => file.Reason != FailureReason.FileMissing).ToList();
            progress.RelocateTotal = movable.Count;
            foreach (var file in report.Failed)
            {
                if (file.Reason == FailureReason.FileMissing || report.Cancelled || token.IsCancellationRequested)
                {
                    report.Cancelled |= token.IsCancellationRequested;
                    file.Outcome = OperationOutcome.NotAttempted;
                    file.OutcomeDetail = file.Reason == FailureReason.FileMissing ? "The file is not on disk." : "The scan was cancelled.";
                    continue;
                }

                FileRelocator.Apply(file, job.Relocation, job.IsVideoFile);
                progress.CountRelocated();
            }
        }

        report.FinishedAt = job.Clock.GetLocalNow();
        if (job.Report != ReportFormat.None && !string.IsNullOrWhiteSpace(job.ReportFolder))
        {
            progress.Phase = ScanPhase.WritingReport;
            try
            {
                report.ReportPath = ReportWriter.Write(report, job.Report, job.ReportFolder);
            }
            catch (Exception exception) when (exception is System.IO.IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException)
            {
                report.ReportError = exception.Message;
            }
        }

        progress.Phase = ScanPhase.Done;
        return report;

        ProbeResult Probe(ScanItem item, CancellationToken itemToken)
            => ScanEngine.Exists(item.FullPath) ? job.Probe(item, itemToken) : new ProbeResult(FailureReason.FileMissing);

        bool IsReported(ProbeResult result)
            => result.Reason is { } reason && (reason != FailureReason.FileMissing || job.IncludeMissing);
    }
}
