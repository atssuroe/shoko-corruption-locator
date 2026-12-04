using System.IO;
using Xunit;

namespace ShokoCorruptionLocator.Core.Tests;

public class FileRelocatorTests
{
    private static ScanItem Item(TempFolder library, string relative)
        => new(1, 7, "Movies", Path.Combine(library.Path, "lib"), relative, Path.Combine(library.Path, "lib", relative), 1);

    private static FailedFile Failed(ScanItem item) => new() { Item = item, Reason = FailureReason.MediaInfoUnreadable };

    [Fact]
    public void Copy_keeps_the_folder_structure_and_the_original()
    {
        using var temp = new TempFolder();
        var source = temp.File("lib/Example Movie (1995)/Example Movie (1995) (BDRip)(Dual Audio)[Group].mkv", "video");
        var file = Failed(Item(temp, "Example Movie (1995)/Example Movie (1995) (BDRip)(Dual Audio)[Group].mkv"));

        FileRelocator.Apply(file, new RelocationOptions { Operation = FileOperation.Copy, Destination = Path.Combine(temp.Path, "out") });

        Assert.Equal(OperationOutcome.Copied, file.Outcome);
        Assert.Equal(Path.Combine(temp.Path, "out", "Movies", "Example Movie (1995)", "Example Movie (1995) (BDRip)(Dual Audio)[Group].mkv"), file.NewPath);
        Assert.True(File.Exists(source));
        Assert.Equal("video", File.ReadAllText(file.NewPath!));
    }

    [Fact]
    public void Move_flat_takes_companions_but_not_other_videos()
    {
        using var temp = new TempFolder();
        var source = temp.File("lib/Show/Show - 01.mkv");
        temp.File("lib/Show/Show - 01.en.ass", "subs");
        temp.File("lib/Show/Show - 01.nfo", "nfo");
        temp.File("lib/Show/Show - 01.v2.mkv", "other video");
        temp.File("lib/Show/Show - 02.mkv");
        var file = Failed(Item(temp, "Show/Show - 01.mkv"));
        var destination = Path.Combine(temp.Path, "out");

        FileRelocator.Apply(file, new RelocationOptions { Operation = FileOperation.Move, Destination = destination, KeepFolderStructure = false },
            path => Path.GetExtension(path) == ".mkv");

        Assert.Equal(OperationOutcome.Moved, file.Outcome);
        Assert.False(File.Exists(source));
        Assert.True(File.Exists(Path.Combine(destination, "Show - 01.mkv")));
        Assert.Equal("subs", File.ReadAllText(Path.Combine(destination, "Show - 01.en.ass")));
        Assert.True(File.Exists(Path.Combine(destination, "Show - 01.nfo")));
        Assert.Equal(2, file.Companions.Count);
        Assert.True(File.Exists(Path.Combine(temp.Path, "lib", "Show", "Show - 01.v2.mkv")));
        Assert.True(File.Exists(Path.Combine(temp.Path, "lib", "Show", "Show - 02.mkv")));
    }

    [Fact]
    public void Companions_can_be_left_behind()
    {
        using var temp = new TempFolder();
        temp.File("lib/Show/Show - 01.mkv");
        var subtitle = temp.File("lib/Show/Show - 01.en.ass");
        var file = Failed(Item(temp, "Show/Show - 01.mkv"));

        FileRelocator.Apply(file, new RelocationOptions { Operation = FileOperation.Move, Destination = Path.Combine(temp.Path, "out"), IncludeCompanions = false });

        Assert.True(File.Exists(subtitle));
        Assert.Empty(file.Companions);
    }

    [Fact]
    public void Skip_leaves_an_existing_file_alone()
    {
        using var temp = new TempFolder();
        var source = temp.File("lib/a.mkv", "new");
        var existing = temp.File("out/a.mkv", "old");
        var file = Failed(Item(temp, "a.mkv"));

        FileRelocator.Apply(file, new RelocationOptions { Operation = FileOperation.Move, Destination = Path.Combine(temp.Path, "out"), KeepFolderStructure = false });

        Assert.Equal(OperationOutcome.SkippedExists, file.Outcome);
        Assert.True(File.Exists(source));
        Assert.Equal("old", File.ReadAllText(existing));
    }

    [Fact]
    public void Rename_keeps_both_and_renames_companions_with_the_video()
    {
        using var temp = new TempFolder();
        temp.File("lib/a.mkv", "new");
        temp.File("lib/a.srt", "subs");
        temp.File("out/a.mkv", "old");
        var file = Failed(Item(temp, "a.mkv"));

        FileRelocator.Apply(file, new RelocationOptions { Operation = FileOperation.Copy, Destination = Path.Combine(temp.Path, "out"), KeepFolderStructure = false, Conflict = ConflictMode.Rename });

        Assert.Equal(Path.Combine(temp.Path, "out", "a (1).mkv"), file.NewPath);
        Assert.Equal("new", File.ReadAllText(file.NewPath!));
        Assert.Equal("old", File.ReadAllText(Path.Combine(temp.Path, "out", "a.mkv")));
        Assert.Equal("subs", File.ReadAllText(Path.Combine(temp.Path, "out", "a (1).srt")));
    }

    [Fact]
    public void Overwrite_replaces_the_existing_file()
    {
        using var temp = new TempFolder();
        temp.File("lib/a.mkv", "new");
        temp.File("out/a.mkv", "old");
        var file = Failed(Item(temp, "a.mkv"));

        FileRelocator.Apply(file, new RelocationOptions { Operation = FileOperation.Move, Destination = Path.Combine(temp.Path, "out"), KeepFolderStructure = false, Conflict = ConflictMode.Overwrite });

        Assert.Equal(OperationOutcome.Moved, file.Outcome);
        Assert.Equal("new", File.ReadAllText(Path.Combine(temp.Path, "out", "a.mkv")));
    }

    [Fact]
    public void A_missing_file_is_not_attempted()
    {
        using var temp = new TempFolder();
        var file = Failed(Item(temp, "gone.mkv"));

        FileRelocator.Apply(file, new RelocationOptions { Operation = FileOperation.Move, Destination = Path.Combine(temp.Path, "out") });

        Assert.Equal(OperationOutcome.NotAttempted, file.Outcome);
    }

    [Fact]
    public void Parent_folder_segments_never_leave_the_destination()
    {
        using var temp = new TempFolder();
        var item = new ScanItem(1, 1, "../Evil", "/lib", "../../etc/a.mkv", "/lib/a.mkv", 1);

        var target = FileRelocator.TargetPath(item, new RelocationOptions { Destination = Path.Combine(temp.Path, "out") });

        Assert.StartsWith(Path.Combine(temp.Path, "out") + Path.DirectorySeparatorChar, Path.GetFullPath(target));
        Assert.Equal(Path.Combine(temp.Path, "out", ".._Evil", "etc", "a.mkv"), target);
    }

    [Fact]
    public void Leave_in_place_does_nothing()
    {
        using var temp = new TempFolder();
        var source = temp.File("lib/a.mkv");
        var file = Failed(Item(temp, "a.mkv"));

        FileRelocator.Apply(file, new RelocationOptions { Operation = FileOperation.None, Destination = Path.Combine(temp.Path, "out") });

        Assert.Equal(OperationOutcome.None, file.Outcome);
        Assert.True(File.Exists(source));
        Assert.False(Directory.Exists(Path.Combine(temp.Path, "out")));
    }

    [Fact]
    public void A_moved_file_is_taken_from_where_it_is_now()
    {
        using var temp = new TempFolder();
        temp.File("lib/Show/a.mkv", "video");
        temp.File("lib/Show/a.en.ass", "subs");
        var file = Failed(Item(temp, "Show/a.mkv"));

        FileRelocator.Apply(file, new RelocationOptions { Operation = FileOperation.Move, Destination = Path.Combine(temp.Path, "first") });
        FileRelocator.Apply(file, new RelocationOptions { Operation = FileOperation.Move, Destination = Path.Combine(temp.Path, "second"), KeepFolderStructure = false });

        Assert.Equal(OperationOutcome.Moved, file.Outcome);
        Assert.Equal(Path.Combine(temp.Path, "second", "a.mkv"), file.CurrentPath);
        Assert.True(File.Exists(Path.Combine(temp.Path, "second", "a.en.ass")));
        Assert.False(File.Exists(Path.Combine(temp.Path, "first", "Movies", "Show", "a.mkv")));
        Assert.Equal(Path.Combine(temp.Path, "lib", "Show", "a.mkv"), file.Item.FullPath);
    }
}
