using System.Collections.Generic;
using System.IO;
using Moq;
using Shoko.Abstractions.Video;
using ShokoCorruptionLocator.Core;
using Xunit;

namespace ShokoCorruptionLocator.Plugin.Tests;

public class ConfigTests
{
    private static readonly string Root = Path.GetFullPath(Path.Combine(Path.GetTempPath(), "share"));

    internal static IManagedFolder Folder(int id, string name, string path)
        => Mock.Of<IManagedFolder>(folder => folder.ID == id && folder.Name == name && folder.Path == path);

    private static readonly IReadOnlyList<IManagedFolder> Folders = [Folder(1, "Anime Movies", Path.Combine(Root, "Anime Movies"))];

    [Fact]
    public void The_defaults_are_valid_once_a_report_folder_is_given()
    {
        var settings = new CorruptionLocatorConfig();
        Assert.Contains(nameof(CorruptionLocatorConfig.ReportFolder), settings.Problems(Folders).Keys);

        settings.ReportFolder = Path.Combine(Root, "reports");
        Assert.Empty(settings.Problems(Folders));
    }

    [Fact]
    public void Copy_or_move_needs_an_absolute_destination()
    {
        var settings = new CorruptionLocatorConfig { Operation = FileOperation.Move, Report = ReportFormat.None };
        Assert.Contains(nameof(CorruptionLocatorConfig.Destination), settings.Problems(Folders).Keys);
        settings.Destination = "relative/path";
        Assert.Contains(nameof(CorruptionLocatorConfig.Destination), settings.Problems(Folders).Keys);
        settings.Destination = Path.Combine(Root, "quarantine");
        Assert.Empty(settings.Problems(Folders));
    }

    [Fact]
    public void The_report_goes_to_the_destination_when_no_report_folder_is_set()
    {
        var settings = new CorruptionLocatorConfig { Operation = FileOperation.Copy, Destination = Path.Combine(Root, "q"), Report = ReportFormat.Csv };
        Assert.Empty(settings.Problems(Folders));
        Assert.Equal(Path.Combine(Root, "q"), settings.EffectiveReportFolder());
    }

    [Fact]
    public void Report_only_and_scan_only_are_both_allowed()
    {
        Assert.Empty(new CorruptionLocatorConfig { Report = ReportFormat.Markdown, ReportFolder = Path.Combine(Root, "r") }.Problems(Folders));
        Assert.Empty(new CorruptionLocatorConfig { Report = ReportFormat.None }.Problems(Folders));
    }

    [Fact]
    public void Unknown_folders_are_refused()
        => Assert.Contains(nameof(CorruptionLocatorConfig.FolderIds), new CorruptionLocatorConfig { FolderIds = [99], Report = ReportFormat.None }.Problems(Folders).Keys);

    [Fact]
    public void A_destination_inside_an_unwatched_managed_folder_is_allowed_with_a_warning()
    {
        var unwatched = new[] { Mock.Of<IManagedFolder>(folder => folder.ID == 1 && folder.Name == "Quarantine" && folder.Path == Path.Combine(Root, "Quarantine") && folder.WatchForNewFiles == false) };
        var settings = new CorruptionLocatorConfig { Operation = FileOperation.Move, Destination = Path.Combine(Root, "Quarantine"), Report = ReportFormat.Markdown };

        Assert.Empty(settings.Problems(unwatched));
        Assert.Contains(settings.Warnings(unwatched), warning => warning.Contains("does not watch") && warning.Contains("allowed"));
    }

    [Fact]
    public void A_destination_inside_a_managed_folder_is_a_warning()
    {
        var settings = new CorruptionLocatorConfig { Operation = FileOperation.Move, Destination = Path.Combine(Root, "Anime Movies", "_bad"), Report = ReportFormat.None };
        Assert.Empty(settings.Problems(Folders));
        Assert.Contains(settings.Warnings(Folders), warning => warning.Contains("Anime Movies"));
        settings.Destination = Path.Combine(Root, "Anime Movies 2");
        Assert.Empty(settings.Warnings(Folders));
    }
}
