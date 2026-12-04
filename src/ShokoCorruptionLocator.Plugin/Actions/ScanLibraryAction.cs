using System;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Extensions.Logging;
using Shoko.Abstractions.Actions;
using Shoko.Abstractions.Config;
using Shoko.Abstractions.ScheduledActions;

namespace ShokoCorruptionLocator.Plugin.Actions;

/// <summary>
///   Runs a scan with the saved settings on Shoko's queue, where its progress shows and an administrator can schedule
///   it. Manual only by default.
/// </summary>
public class ScanLibraryAction(ScanService scans, ConfigurationProvider<CorruptionLocatorConfig> configuration, ILogger<ScanLibraryAction> logger) : IScheduledAction
{
    /// <inheritdoc />
    public string Name => "Shoko Corruption Locator: Scan With Saved Settings";

    /// <inheritdoc />
    public string? Description => "Tests the files in the saved folders for MediaInfo failures, then copies or moves them and writes the report, as the plugin's saved settings say.";

    /// <inheritdoc />
    public ActionCategory Category => ActionCategory.PluginInferred;

    /// <inheritdoc />
    public Task<ActionValidationResult?> Validate(CancellationToken token)
    {
        if (scans.Current is not null)
            return Task.FromResult<ActionValidationResult?>(new ActionValidationResult("A scan is already running."));
        var refusal = scans.Refusal(configuration.Load());
        return Task.FromResult(refusal is null ? null : new ActionValidationResult(refusal));
    }

    /// <inheritdoc />
    public async Task Execute(IProgress<decimal> progress, CancellationToken token)
    {
        var refusal = await scans.RunAsync(configuration.Load(), progress, token);
        if (refusal is not null)
            logger.LogWarning("Shoko Corruption Locator: the scheduled scan did not run: {Reason}", refusal);
    }
}
