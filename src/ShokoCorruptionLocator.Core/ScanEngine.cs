using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace ShokoCorruptionLocator.Core;

/// <summary>Tests files in parallel with a probe the caller supplies (in the plugin: Shoko's MediaInfo read).</summary>
public static class ScanEngine
{
    /// <summary>The results of one pass, in no particular order.</summary>
    /// <param name="Results">Each tested file and its result.</param>
    /// <param name="Cancelled">True when the pass was stopped before every file was tested.</param>
    public sealed record Outcome(IReadOnlyList<(ScanItem Item, ProbeResult Result)> Results, bool Cancelled);

    /// <summary>
    ///   Tests every item. A probe that throws marks the file <see cref="FailureReason.ReadError"/>; cancelling stops
    ///   the pass and returns what was tested so far, with <see cref="Outcome.Cancelled"/> set.
    /// </summary>
    public static async Task<Outcome> RunAsync(
        IReadOnlyList<ScanItem> items,
        Func<ScanItem, CancellationToken, ProbeResult> probe,
        int parallelism,
        Action<ScanItem, ProbeResult>? onTested,
        CancellationToken token)
    {
        var results = new ConcurrentBag<(ScanItem, ProbeResult)>();
        var options = new ParallelOptions { MaxDegreeOfParallelism = Math.Clamp(parallelism, 1, 16), CancellationToken = token };
        var cancelled = false;
        try
        {
            await Parallel.ForEachAsync(items, options, (item, itemToken) =>
            {
                ProbeResult result;
                try
                {
                    result = probe(item, itemToken);
                }
                catch (OperationCanceledException) when (itemToken.IsCancellationRequested)
                {
                    return ValueTask.CompletedTask;
                }
                catch (Exception exception)
                {
                    result = new ProbeResult(FailureReason.ReadError, $"{exception.GetType().Name}: {exception.Message}");
                }

                results.Add((item, result));
                onTested?.Invoke(item, result);
                return ValueTask.CompletedTask;
            });
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested)
        {
            cancelled = true;
        }

        return new Outcome(results.ToList(), cancelled);
    }

    /// <summary>
    ///   The checks that need no MediaInfo library: a missing file, and (strict) a MediaInfo result with no video
    ///   stream or no duration. <paramref name="hasVideoStream"/> and <paramref name="duration"/> describe a
    ///   successful read; pass <c>null</c> for both when the read failed.
    /// </summary>
    public static ProbeResult Classify(bool readSucceeded, bool? hasVideoStream, TimeSpan? duration, bool strict, FailureReason failure)
    {
        if (!readSucceeded)
            return new ProbeResult(failure);
        if (strict && hasVideoStream == false)
            return new ProbeResult(FailureReason.NoVideoStream);
        if (strict && duration is { } length && length <= TimeSpan.Zero)
            return new ProbeResult(FailureReason.ZeroDuration);
        return ProbeResult.Passed;
    }

    /// <summary>True when the file is on disk (a file, not a folder).</summary>
    public static bool Exists(string path) => File.Exists(path);
}
