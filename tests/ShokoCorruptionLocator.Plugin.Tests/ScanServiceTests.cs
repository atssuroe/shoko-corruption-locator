using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Extensions.Logging.Abstractions;
using Moq;
using Shoko.Abstractions.Video;
using Shoko.Abstractions.Video.Media;
using Shoko.Abstractions.Video.Services;
using ShokoCorruptionLocator.Core;
using Xunit;

namespace ShokoCorruptionLocator.Plugin.Tests;

/// <summary>A whole scan against a stand-in Shoko and real files in a scratch folder.</summary>
public sealed class ScanServiceTests : IDisposable
{
    private readonly string root = Path.Combine(Path.GetTempPath(), "scl-svc-" + Guid.NewGuid().ToString("N"));
    private readonly Mock<IVideoService> videoService = new();
    private readonly List<IManagedFolder> folders = [];
    private readonly Dictionary<IManagedFolder, List<IVideoFile>> files = [];
    private readonly HashSet<string> unreadable = [];
    private int nextId = 1;

    public ScanServiceTests()
    {
        videoService.Setup(service => service.GetAllManagedFolders()).Returns(() => folders);
        videoService.Setup(service => service.GetVideoFilesInManagedFolder(It.IsAny<IManagedFolder>(), null)).Returns((IManagedFolder folder, string? _) => files[folder]);
        videoService.Setup(service => service.ReadMediaInfoFromPath(It.IsAny<string>()))
            .Returns((string path) => unreadable.Contains(path) ? null : Mock.Of<IMediaInfo>(info => info.Duration == TimeSpan.FromMinutes(24) && info.VideoStream == Mock.Of<IVideoStream>()));
        videoService.Setup(service => service.IsAllowedVideoExtension(It.IsAny<string>())).Returns((string extension) => extension == ".mkv");
    }

    public void Dispose()
    {
        try { Directory.Delete(root, true); } catch (IOException) { }
    }

    private IManagedFolder AddFolder(string name)
    {
        var folder = ConfigTests.Folder(folders.Count + 1, name, Path.Combine(root, name));
        Directory.CreateDirectory(folder.Path);
        folders.Add(folder);
        files[folder] = [];
        return folder;
    }

    private string AddFile(IManagedFolder folder, string relative, bool bad = false, IMediaInfo? stored = null)
    {
        var path = Path.Combine(folder.Path, relative);
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, "video");
        var id = nextId++;
        var video = Mock.Of<IVideo>(v => v.MediaInfo == stored);
        files[folder].Add(Mock.Of<IVideoFile>(file => file.ID == id && file.Path == path && file.RelativePath == relative && file.Size == 5 && file.Video == video));
        if (bad)
            unreadable.Add(path);
        return path;
    }

    private ScanService Service() => new(videoService.Object, NullLogger<ScanService>.Instance, TimeProvider.System, () => Path.Combine(root, "last-scan.json"));

    [Fact]
    public async Task Scans_one_folder_copies_failures_and_writes_markdown()
    {
        var movies = AddFolder("Movies");
        var dubbed = AddFolder("TV Shows");
        var bad = AddFile(movies, "Example Movie (1984)/Example Movie (1984) [Group].mkv", bad: true);
        AddFile(movies, "Fine (2000)/Fine.mkv");
        AddFile(dubbed, "Example Show/Example Show - 01.mkv", bad: true);
        var service = Service();
        var settings = new CorruptionLocatorConfig
        {
            FolderIds = [movies.ID],
            Operation = FileOperation.Copy,
            Destination = Path.Combine(root, "quarantine"),
            Report = ReportFormat.Markdown,
        };

        Assert.Null(await service.RunAsync(settings, null, CancellationToken.None));

        var report = service.Last!;
        Assert.Equal(2, report.Tested);
        var failed = Assert.Single(report.Failed);
        Assert.Equal(bad, failed.Item.FullPath);
        Assert.Equal(OperationOutcome.Copied, failed.Outcome);
        Assert.True(File.Exists(bad));
        Assert.True(File.Exists(Path.Combine(root, "quarantine", "Movies", "Example Movie (1984)", "Example Movie (1984) [Group].mkv")));
        Assert.Equal(Path.Combine(root, "quarantine"), Path.GetDirectoryName(report.ReportPath));
        Assert.Equal(["Movies"], report.Settings.Folders);
        Assert.Null(service.Current);
        videoService.Verify(s => s.NotifyVideoFileChangeDetected(It.IsAny<string>(), It.IsAny<bool>(), It.IsAny<bool>()), Times.Never);
    }

    [Fact]
    public async Task Moving_tells_Shoko_about_the_old_path_and_the_results_survive_a_restart()
    {
        var folder = AddFolder("Anime");
        var bad = AddFile(folder, "Show/bad.mkv", bad: true);
        var settings = new CorruptionLocatorConfig { Operation = FileOperation.Move, Destination = Path.Combine(root, "q"), Report = ReportFormat.None };

        await Service().RunAsync(settings, null, CancellationToken.None);

        Assert.False(File.Exists(bad));
        videoService.Verify(s => s.NotifyVideoFileChangeDetected(bad, false, false), Times.Once);
        var reloaded = Service().Last!;
        Assert.Equal(OperationOutcome.Moved, Assert.Single(reloaded.Failed).Outcome);
        Assert.Equal(FileOperation.Move, reloaded.Settings.Operation);
    }

    [Fact]
    public async Task Quick_check_uses_stored_media_info_and_reads_nothing()
    {
        var folder = AddFolder("Anime");
        AddFile(folder, "a.mkv", stored: null);
        AddFile(folder, "b.mkv", stored: Mock.Of<IMediaInfo>(info => info.Duration == TimeSpan.FromMinutes(1) && info.VideoStream == Mock.Of<IVideoStream>()));
        var service = Service();

        await service.RunAsync(new CorruptionLocatorConfig { Mode = CheckMode.Stored, Report = ReportFormat.None }, null, CancellationToken.None);

        var failed = Assert.Single(service.Last!.Failed);
        Assert.Equal(FailureReason.NoStoredMediaInfo, failed.Reason);
        Assert.Equal("a.mkv", failed.Item.RelativePath);
        videoService.Verify(s => s.ReadMediaInfoFromPath(It.IsAny<string>()), Times.Never);
    }

    [Fact]
    public async Task The_path_filter_narrows_the_scan()
    {
        var folder = AddFolder("Anime");
        AddFile(folder, "Example Show/a.mkv", bad: true);
        AddFile(folder, "Other/b.mkv", bad: true);
        var service = Service();

        await service.RunAsync(new CorruptionLocatorConfig { PathFilter = "example show", Report = ReportFormat.None }, null, CancellationToken.None);

        Assert.Equal(1, service.Last!.Tested);
        Assert.Equal("Example Show/a.mkv", Assert.Single(service.Last.Failed).Item.RelativePath);
    }

    [Fact]
    public async Task Invalid_settings_are_refused_before_anything_runs()
    {
        AddFolder("Anime");
        var refusal = await Service().RunAsync(new CorruptionLocatorConfig { Operation = FileOperation.Move, Report = ReportFormat.None }, null, CancellationToken.None);
        Assert.NotNull(refusal);
        videoService.Verify(s => s.ReadMediaInfoFromPath(It.IsAny<string>()), Times.Never);
    }

    [Fact]
    public async Task Only_one_scan_runs_at_a_time()
    {
        var folder = AddFolder("Anime");
        AddFile(folder, "a.mkv");
        using var release = new ManualResetEventSlim();
        videoService.Setup(s => s.ReadMediaInfoFromPath(It.IsAny<string>())).Returns(() => { release.Wait(TimeSpan.FromSeconds(10)); return null; });
        var service = Service();
        var settings = new CorruptionLocatorConfig { Report = ReportFormat.None };

        Assert.Null(service.TryStart(settings));
        Assert.NotNull(service.TryStart(settings));
        Assert.NotNull(service.Current);
        release.Set();
        for (var i = 0; i < 100 && service.Current is not null; i++)
            await Task.Delay(50);
        Assert.Null(service.Current);
        Assert.Single(service.Last!.Failed);
    }

    private async Task WaitIdle(ScanService service)
    {
        for (var i = 0; i < 200 && service.Current is not null; i++)
            await Task.Delay(25);
        Assert.Null(service.Current);
    }

    [Fact]
    public async Task A_second_scan_runs_after_the_first()
    {
        var folder = AddFolder("Anime");
        AddFile(folder, "a.mkv", bad: true);
        var service = Service();
        var settings = new CorruptionLocatorConfig { Report = ReportFormat.None };

        Assert.Null(service.TryStart(settings));
        await WaitIdle(service);
        AddFile(folder, "b.mkv", bad: true);
        Assert.Null(service.TryStart(settings));
        await WaitIdle(service);

        Assert.Equal(2, service.Last!.Failed.Count);
    }

    [Fact]
    public async Task Files_chosen_from_the_results_are_moved_later_and_reported()
    {
        var folder = AddFolder("Anime");
        var a = AddFile(folder, "Show/a.mkv", bad: true);
        var b = AddFile(folder, "Show/b.mkv", bad: true);
        var service = Service();
        await service.RunAsync(new CorruptionLocatorConfig { Report = ReportFormat.None }, null, CancellationToken.None);
        var aId = service.Last!.Failed.Single(file => file.Item.FullPath == a).Item.FileId;
        var quarantine = AddFolder("Quarantine").Path;

        var refusal = service.TryRelocate(new RelocateRequest
        {
            FileIds = [aId],
            Operation = FileOperation.Move,
            Destination = quarantine,
            KeepFolderStructure = false,
            Report = ReportFormat.Csv,
        });
        Assert.Null(refusal);
        await WaitIdle(service);

        var report = service.Last!;
        Assert.False(File.Exists(a));
        Assert.True(File.Exists(b));
        Assert.True(File.Exists(Path.Combine(quarantine, "a.mkv")));
        Assert.Equal(OperationOutcome.Moved, report.Failed.Single(file => file.Item.FileId == aId).Outcome);
        Assert.Equal(OperationOutcome.None, report.Failed.Single(file => file.Item.FullPath == b).Outcome);
        Assert.Equal(FileOperation.Move, report.Settings.Operation);
        Assert.Equal(quarantine, Path.GetDirectoryName(report.ReportPath));
        Assert.True(report.UpdatedAt >= report.FinishedAt);
        videoService.Verify(s => s.NotifyVideoFileChangeDetected(a, false, false), Times.Once);
        // The new place is never announced: an unwatched managed folder must stay out of the library.
        videoService.Verify(s => s.NotifyVideoFileChangeDetected(Path.Combine(quarantine, "a.mkv"), It.IsAny<bool>(), It.IsAny<bool>()), Times.Never);

        // And it survives a restart, still knowing where the file is now.
        Assert.Equal(Path.Combine(quarantine, "a.mkv"), Service().Last!.Failed.Single(file => file.Item.FileId == aId).CurrentPath);
    }

    [Fact]
    public void Relocating_needs_a_finished_scan_and_a_selection()
    {
        AddFolder("Anime");
        var service = Service();
        Assert.NotNull(service.TryRelocate(new RelocateRequest { FileIds = [1], Operation = FileOperation.Copy, Destination = root, Report = ReportFormat.None }));
    }
}
