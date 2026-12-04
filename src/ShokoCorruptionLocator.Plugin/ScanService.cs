using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Extensions.Logging;
using Shoko.Abstractions.Plugin;
using Shoko.Abstractions.Video;
using Shoko.Abstractions.Video.Services;
using ShokoCorruptionLocator.Core;

namespace ShokoCorruptionLocator.Plugin;

/// <summary>A scan that is running: who started it, and its live counters.</summary>
/// <param name="StartedAt">When it started.</param>
/// <param name="StartedBy">"page" or "schedule".</param>
/// <param name="Progress">Live counters.</param>
/// <param name="Settings">What it was asked to do.</param>
public sealed record RunningScan(DateTimeOffset StartedAt, string StartedBy, ScanProgress Progress, ScanSettings Settings);

/// <summary>
///   Runs scans against Shoko's managed folders, one at a time. The page starts them in the background; the scheduled
///   action runs one on Shoko's queue. The last report is kept in memory and in the plugin's data folder.
/// </summary>
public sealed class ScanService
{
    internal static readonly JsonSerializerOptions StoreJson = new(JsonSerializerDefaults.Web)
    {
        Converters = { new JsonStringEnumConverter() },
        PreferredObjectCreationHandling = JsonObjectCreationHandling.Populate,
    };

    private readonly IVideoService videoService;
    private readonly ILogger<ScanService> logger;
    private readonly TimeProvider clock;
    private readonly Func<string> lastReportPath;
    private readonly Lock gate = new();
    private CancellationTokenSource? cancel;
    private ScanReport? last;
    private bool lastLoaded;

    /// <summary>Built by Shoko's container.</summary>
    public ScanService(IVideoService videoService, ILogger<ScanService> logger, TimeProvider clock, PluginPaths<CorruptionLocatorPlugin> paths)
        : this(videoService, logger, clock, () => paths.GetDatabaseFile("last-scan.json"))
    {
    }

    internal ScanService(IVideoService videoService, ILogger<ScanService> logger, TimeProvider clock, Func<string> lastReportPath)
    {
        this.videoService = videoService;
        this.logger = logger;
        this.clock = clock;
        this.lastReportPath = lastReportPath;
    }

    /// <summary>The scan that is running, if one is.</summary>
    public RunningScan? Current { get; private set; }

    /// <summary>The last finished scan's report, if any (also from before Shoko restarted).</summary>
    public ScanReport? Last
    {
        get
        {
            lock (gate)
            {
                if (!lastLoaded)
                {
                    lastLoaded = true;
                    last ??= LoadLast();
                }

                return last;
            }
        }
    }

    /// <summary>The managed folders, by name.</summary>
    public IReadOnlyList<IManagedFolder> ManagedFolders()
        => videoService.GetAllManagedFolders().OrderBy(folder => folder.Name, StringComparer.OrdinalIgnoreCase).ToList();

    /// <summary>Starts a scan in the background. Returns why not, or <c>null</c> when it started.</summary>
    public string? TryStart(CorruptionLocatorConfig settings)
    {
        var token = Reserve("page", settings, out var refusal, out var running);
        if (refusal is not null)
            return refusal;
        _ = Task.Run(() => RunReservedAsync(settings, running!, null, token));
        return null;
    }

    /// <summary>Runs a scan to the end (the scheduled action). Returns why it could not start, or <c>null</c>.</summary>
    public async Task<string?> RunAsync(CorruptionLocatorConfig settings, IProgress<decimal>? progress, CancellationToken token)
    {
        var own = Reserve("schedule", settings, out var refusal, out var running);
        if (refusal is not null)
            return refusal;
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(own, token);
        await RunReservedAsync(settings, running!, progress, linked.Token);
        return null;
    }

    /// <summary>Asks the running scan to stop. False when none is running.</summary>
    public bool Cancel()
    {
        lock (gate)
        {
            if (cancel is null)
                return false;
            cancel.Cancel();
            return true;
        }
    }

    /// <summary>Why the settings cannot run, or <c>null</c>.</summary>
    public string? Refusal(CorruptionLocatorConfig settings)
    {
        var problems = settings.Problems(ManagedFolders());
        return problems.Count == 0 ? null : string.Join(" ", problems.SelectMany(entry => entry.Value));
    }

    private CancellationToken Reserve(string startedBy, CorruptionLocatorConfig settings, out string? refusal, out RunningScan? running)
    {
        running = null;
        refusal = Refusal(settings);
        if (refusal is not null)
            return default;
        lock (gate)
        {
            if (Current is not null)
            {
                refusal = "A scan is already running.";
                return default;
            }

            cancel = new CancellationTokenSource();
            running = new RunningScan(clock.GetLocalNow(), startedBy, new ScanProgress(), Describe(settings));
            Current = running;
            return cancel.Token;
        }
    }

    private async Task RunReservedAsync(CorruptionLocatorConfig settings, RunningScan running, IProgress<decimal>? progress, CancellationToken token)
    {
        using var reporter = progress is null ? null : new Timer(_ => progress.Report(running.Progress.Fraction * 100), null, TimeSpan.Zero, TimeSpan.FromSeconds(1));
        try
        {
            var report = await ScanAsync(settings, running, token);
            lock (gate)
            {
                last = report;
                lastLoaded = true;
            }

            SaveLast(report);
            progress?.Report(100);
        }
        catch (Exception exception)
        {
            logger.LogError(exception, "Shoko Corruption Locator: the scan failed.");
        }
        finally
        {
            lock (gate)
            {
                Current = null;
                cancel?.Dispose();
                cancel = null;
            }
        }
    }

    private async Task<ScanReport> ScanAsync(CorruptionLocatorConfig settings, RunningScan running, CancellationToken token)
    {
        var folders = SelectedFolders(settings);
        var files = new Dictionary<int, IVideoFile>();
        var items = new List<ScanItem>();
        var filter = settings.PathFilter?.Trim() ?? "";
        foreach (var folder in folders)
        {
            foreach (var file in videoService.GetVideoFilesInManagedFolder(folder, null))
            {
                if (filter.Length > 0 && !file.RelativePath.Contains(filter, StringComparison.OrdinalIgnoreCase))
                    continue;
                if (!files.TryAdd(file.ID, file))
                    continue;
                items.Add(new ScanItem(file.ID, folder.ID, folder.Name, folder.Path, file.RelativePath, file.Path, file.Size));
            }
        }

        logger.LogInformation("Shoko Corruption Locator: testing {Count} files in {Folders} ({Mode} check).",
            items.Count, string.Join(", ", folders.Select(folder => folder.Name)), settings.Mode);

        var job = new ScanJob
        {
            Items = items,
            Probe = (item, _) => Probe(settings, files[item.FileId], item),
            Settings = running.Settings,
            Parallelism = settings.Parallelism,
            IncludeMissing = settings.IncludeMissing,
            Relocation = new RelocationOptions
            {
                Operation = settings.Operation,
                Destination = settings.Destination?.Trim() ?? "",
                KeepFolderStructure = settings.KeepFolderStructure,
                IncludeCompanions = settings.IncludeCompanions,
                Conflict = settings.Conflict,
            },
            Report = settings.Report,
            ReportFolder = settings.EffectiveReportFolder(),
            IsVideoFile = path => SafeIsVideo(path),
            Clock = clock,
        };

        var report = await ScanRunner.RunAsync(job, running.Progress, token);

        foreach (var file in report.Failed)
            logger.LogInformation("Shoko Corruption Locator: {Problem}: {Path}{Action}", ReportWriter.Describe(file.Reason), file.Item.FullPath,
                file.Outcome is OperationOutcome.None ? "" : $" ({ReportWriter.Describe(file.Outcome)}{(file.NewPath is null ? "" : " to " + file.NewPath)})");

        if (settings.Operation == FileOperation.Move && settings.NotifyShoko)
            NotifyShoko(report);

        if (report.ReportError is not null)
            logger.LogWarning("Shoko Corruption Locator: the report could not be written: {Error}", report.ReportError);
        logger.LogInformation("Shoko Corruption Locator: {Failed} of {Tested} files failed{Cancelled}.{Report}",
            report.Failed.Count, report.Tested, report.Cancelled ? " (cancelled)" : "",
            report.ReportPath is null ? "" : $" Report: {report.ReportPath}");
        return report;
    }

    private ProbeResult Probe(CorruptionLocatorConfig settings, IVideoFile file, ScanItem item)
    {
        if (settings.Mode == CheckMode.Stored)
        {
            var stored = file.Video?.MediaInfo;
            return ScanEngine.Classify(stored is not null, stored?.VideoStream is not null, stored?.Duration, settings.Strict, FailureReason.NoStoredMediaInfo);
        }

        var media = videoService.ReadMediaInfoFromPath(item.FullPath);
        return ScanEngine.Classify(media is not null, media?.VideoStream is not null, media?.Duration, settings.Strict, FailureReason.MediaInfoUnreadable);
    }

    // Shoko notices a move on its own only in watched folders, and only for the new place. Asking it to look at the
    // old path lets it drop the record now. MyList is left alone: the file is usually replaced soon.
    private void NotifyShoko(ScanReport report)
    {
        var folders = ManagedFolders();
        foreach (var file in report.Failed.Where(file => file.Outcome == OperationOutcome.Moved))
        {
            TryNotify(file.Item.FullPath);
            if (file.NewPath is { } newPath && folders.Any(folder => CorruptionLocatorConfig.IsInside(newPath, folder.Path)))
                TryNotify(newPath);
        }

        void TryNotify(string path)
        {
            try
            {
                videoService.NotifyVideoFileChangeDetected(path, false, false);
            }
            catch (Exception exception)
            {
                logger.LogWarning(exception, "Shoko Corruption Locator: could not tell Shoko about {Path}.", path);
            }
        }
    }

    private bool SafeIsVideo(string path)
    {
        try
        {
            return videoService.IsAllowedVideoExtension(Path.GetExtension(path));
        }
        catch (Exception)
        {
            return false;
        }
    }

    private List<IManagedFolder> SelectedFolders(CorruptionLocatorConfig settings)
    {
        var all = ManagedFolders();
        return settings.FolderIds.Count == 0 ? all.ToList() : all.Where(folder => settings.FolderIds.Contains(folder.ID)).ToList();
    }

    private ScanSettings Describe(CorruptionLocatorConfig settings) => new()
    {
        Folders = settings.FolderIds.Count == 0 ? [] : SelectedFolders(settings).Select(folder => folder.Name).ToList(),
        PathFilter = string.IsNullOrWhiteSpace(settings.PathFilter) ? null : settings.PathFilter.Trim(),
        Mode = settings.Mode,
        Strict = settings.Strict,
        Operation = settings.Operation,
        Destination = settings.Operation == FileOperation.None ? null : settings.Destination?.Trim(),
    };

    private ScanReport? LoadLast()
    {
        try
        {
            var path = lastReportPath();
            return File.Exists(path) ? JsonSerializer.Deserialize<ScanReport>(File.ReadAllText(path), StoreJson) : null;
        }
        catch (Exception exception)
        {
            logger.LogWarning(exception, "Shoko Corruption Locator: the last scan's results could not be read; they are not shown.");
            return null;
        }
    }

    private void SaveLast(ScanReport report)
    {
        try
        {
            var path = lastReportPath();
            File.WriteAllText(path + ".tmp", JsonSerializer.Serialize(report, StoreJson));
            File.Move(path + ".tmp", path, overwrite: true);
        }
        catch (Exception exception)
        {
            logger.LogWarning(exception, "Shoko Corruption Locator: the scan's results could not be saved; they stay until Shoko restarts.");
        }
    }
}
