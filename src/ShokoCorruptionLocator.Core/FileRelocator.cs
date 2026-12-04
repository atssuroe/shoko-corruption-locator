using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace ShokoCorruptionLocator.Core;

/// <summary>Where and how failed files are copied or moved.</summary>
public sealed class RelocationOptions
{
    /// <summary>Copy, move or nothing.</summary>
    public FileOperation Operation { get; init; }

    /// <summary>The destination folder (absolute).</summary>
    public string Destination { get; init; } = "";

    /// <summary>
    ///   Recreate the managed folder's name and the file's folders under the destination
    ///   (<c>destination/Anime Movies/Show (1995)/file.mkv</c>), instead of putting every file directly in it.
    /// </summary>
    public bool KeepFolderStructure { get; init; } = true;

    /// <summary>Bring subtitles and other files that share the video's name (<c>file.en.ass</c>, <c>file.nfo</c>).</summary>
    public bool IncludeCompanions { get; init; } = true;

    /// <summary>What to do when the destination already has a file of that name.</summary>
    public ConflictMode Conflict { get; init; } = ConflictMode.Skip;
}

/// <summary>Copies or moves one failed file (and its companions) and records the outcome on it.</summary>
public static class FileRelocator
{
    /// <summary>Where the file goes, before any conflict is resolved.</summary>
    public static string TargetPath(ScanItem item, RelocationOptions options)
    {
        var destination = Path.GetFullPath(options.Destination);
        if (!options.KeepFolderStructure)
            return Path.Combine(destination, SafeName(item.FileName));

        var parts = new List<string> { SafeName(string.IsNullOrWhiteSpace(item.FolderName) ? $"Folder {item.FolderId}" : item.FolderName) };
        parts.AddRange(SplitRelative(item.RelativePath));
        if (parts.Count == 1)
            parts.Add(SafeName(item.FileName));
        return Path.Combine([destination, .. parts]);
    }

    /// <summary>
    ///   Copies or moves the file as the options say and fills in <see cref="FailedFile.Outcome"/>,
    ///   <see cref="FailedFile.NewPath"/> and <see cref="FailedFile.Companions"/>. Never throws for I/O problems: they
    ///   become <see cref="OperationOutcome.Failed"/> with the error in <see cref="FailedFile.OutcomeDetail"/>.
    /// </summary>
    /// <param name="file">The failed file.</param>
    /// <param name="options">Where and how.</param>
    /// <param name="isVideoFile">True for names of video files, which are never taken as another video's companion.</param>
    public static void Apply(FailedFile file, RelocationOptions options, Func<string, bool>? isVideoFile = null)
    {
        if (options.Operation == FileOperation.None)
            return;

        var source = file.CurrentPath;
        if (!File.Exists(source))
        {
            file.Outcome = OperationOutcome.NotAttempted;
            file.OutcomeDetail = "The file is not on disk.";
            return;
        }

        try
        {
            var wanted = TargetPath(file.Item, options);
            if (SamePath(wanted, source))
            {
                file.Outcome = OperationOutcome.SkippedExists;
                file.OutcomeDetail = "The file is already at the destination.";
                return;
            }

            var target = Resolve(wanted, options.Conflict);
            if (target is null)
            {
                file.Outcome = OperationOutcome.SkippedExists;
                file.NewPath = wanted;
                file.OutcomeDetail = "A file of that name is already at the destination.";
                return;
            }

            // Companions are found before the video moves, while they still sit next to it.
            var companions = options.IncludeCompanions ? FindCompanions(source, isVideoFile) : [];

            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            Transfer(source, target, options);
            file.Outcome = options.Operation == FileOperation.Move ? OperationOutcome.Moved : OperationOutcome.Copied;
            file.NewPath = target;
            file.OutcomeDetail = null;
            file.Companions.Clear();
            if (options.Operation == FileOperation.Move)
                file.MovedTo = target;

            var oldStem = Path.GetFileNameWithoutExtension(source);
            var newStem = Path.GetFileNameWithoutExtension(target);
            var problems = new List<string>();
            foreach (var companion in companions)
            {
                var name = Path.GetFileName(companion);
                var companionTarget = Path.Combine(Path.GetDirectoryName(target)!, newStem + name[oldStem.Length..]);
                if (File.Exists(companionTarget) && options.Conflict != ConflictMode.Overwrite)
                {
                    problems.Add($"{name}: already at the destination");
                    continue;
                }

                try
                {
                    Transfer(companion, companionTarget, options);
                    file.Companions.Add(companionTarget);
                }
                catch (Exception exception) when (exception is IOException or UnauthorizedAccessException)
                {
                    problems.Add($"{name}: {exception.Message}");
                }
            }

            if (problems.Count > 0)
                file.OutcomeDetail = "Companion files left behind: " + string.Join("; ", problems);
        }
        catch (Exception exception) when (exception is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException)
        {
            file.Outcome = OperationOutcome.Failed;
            file.OutcomeDetail = exception.Message;
        }
    }

    /// <summary>
    ///   Files in the video's folder whose name is the video's name plus more (<c>Show - 01.en.ass</c> for
    ///   <c>Show - 01.mkv</c>), other than video files.
    /// </summary>
    public static IReadOnlyList<string> FindCompanions(string videoPath, Func<string, bool>? isVideoFile = null)
    {
        var folder = Path.GetDirectoryName(videoPath);
        if (folder is null || !Directory.Exists(folder))
            return [];
        var stem = Path.GetFileNameWithoutExtension(videoPath) + ".";
        return Directory.EnumerateFiles(folder)
            .Where(path => !SamePath(path, videoPath))
            .Where(path => Path.GetFileName(path).StartsWith(stem, StringComparison.OrdinalIgnoreCase))
            .Where(path => isVideoFile is null || !isVideoFile(path))
            .OrderBy(path => path, StringComparer.Ordinal)
            .ToList();
    }

    /// <summary>The path to write to, or <c>null</c> to skip because the name is taken.</summary>
    internal static string? Resolve(string wanted, ConflictMode conflict)
    {
        if (!File.Exists(wanted) || conflict == ConflictMode.Overwrite)
            return wanted;
        if (conflict == ConflictMode.Skip)
            return null;

        var folder = Path.GetDirectoryName(wanted)!;
        var stem = Path.GetFileNameWithoutExtension(wanted);
        var extension = Path.GetExtension(wanted);
        for (var number = 1; number < 10_000; number++)
        {
            var candidate = Path.Combine(folder, $"{stem} ({number}){extension}");
            if (!File.Exists(candidate))
                return candidate;
        }

        return null;
    }

    private static void Transfer(string source, string target, RelocationOptions options)
    {
        var overwrite = options.Conflict == ConflictMode.Overwrite;
        if (options.Operation == FileOperation.Move)
            File.Move(source, target, overwrite); // Across drives .NET copies, then deletes the original.
        else
            File.Copy(source, target, overwrite);
    }

    // Shoko stores relative paths with either separator. ".." and empty parts are dropped, so nothing lands outside
    // the destination.
    private static IEnumerable<string> SplitRelative(string relativePath)
        => relativePath.Split(['/', '\\'], StringSplitOptions.RemoveEmptyEntries)
            .Where(part => part != "." && part != "..")
            .Select(SafeName);

    internal static string SafeName(string name)
    {
        var invalid = Path.GetInvalidFileNameChars();
        var cleaned = new string(name.Select(character => invalid.Contains(character) || character is '/' or '\\' ? '_' : character).ToArray()).Trim();
        return cleaned.Length == 0 ? "_" : cleaned;
    }

    private static bool SamePath(string left, string right)
        => string.Equals(Path.GetFullPath(left), Path.GetFullPath(right), OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal);
}
