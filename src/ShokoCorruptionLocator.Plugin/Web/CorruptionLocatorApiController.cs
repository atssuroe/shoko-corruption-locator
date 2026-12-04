using System;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Shoko.Abstractions.Config;
using Shoko.Abstractions.Core.Services;
using ShokoCorruptionLocator.Core;

namespace ShokoCorruptionLocator.Plugin.Web;

/// <summary>
///   The API behind the plugin's page: settings, starting and stopping a scan, its progress, and the last results.
///   Administrators only. Answers are serialised with System.Text.Json (camelCase, enums as names).
/// </summary>
[ApiController]
[Authorize("admin")]
[Route("api/plugin/shoko-corruption-locator")]
[TypeFilter(typeof(ApiExceptionFilter))]
public class CorruptionLocatorApiController(
    ConfigurationProvider<CorruptionLocatorConfig> configurationProvider,
    ScanService scans,
    ISystemService systemService) : ControllerBase
{
    internal static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web)
    {
        Converters = { new JsonStringEnumConverter() },
        WriteIndented = false,
    };

    /// <summary>The saved settings, the managed folders to choose from, and the MediaInfo version Shoko uses.</summary>
    [HttpGet("settings")]
    public IActionResult GetSettings()
        => JsonContent(new
        {
            Settings = configurationProvider.Load(copy: true),
            ManagedFolders = scans.ManagedFolders().Select(folder => new { folder.ID, folder.Name, folder.Path, folder.DropFolderType }),
            MediaInfoVersion = SafeMediaInfoVersion(),
        });

    /// <summary>Validates and saves the settings as the defaults (and for the scheduled action).</summary>
    [HttpPut("settings")]
    public async Task<IActionResult> SaveSettings(CancellationToken token)
    {
        if (await ReadSettings(token) is not { } settings)
            return BadBody();
        var errors = Problems(settings);
        if (errors is not null)
            return JsonContent(new { Errors = errors }, 400);
        var changed = configurationProvider.Save(settings);
        return JsonContent(new { Saved = true, Changed = changed, Warnings = settings.Warnings(scans.ManagedFolders()) });
    }

    /// <summary>Checks settings without saving or running them: the problems that would stop a scan, and warnings.</summary>
    [HttpPost("check")]
    public async Task<IActionResult> Check(CancellationToken token)
    {
        if (await ReadSettings(token) is not { } settings)
            return BadBody();
        return JsonContent(new { Errors = Problems(settings), Warnings = settings.Warnings(scans.ManagedFolders()) });
    }

    /// <summary>Starts a scan with the settings sent (they are not saved).</summary>
    [HttpPost("scan")]
    public async Task<IActionResult> StartScan(CancellationToken token)
    {
        if (await ReadSettings(token) is not { } settings)
            return BadBody();
        if (Problems(settings) is { } errors)
            return JsonContent(new { Errors = errors }, 400);
        return scans.TryStart(settings) is { } refusal
            ? JsonContent(new { Errors = new { Scan = new[] { refusal } } }, 409)
            : JsonContent(new { Started = true, Warnings = settings.Warnings(scans.ManagedFolders()) });
    }

    /// <summary>
    ///   Copies or moves files chosen from the last results, with the options sent (destination, folder structure,
    ///   companions, conflicts, telling Shoko), and writes a new report when one is asked for.
    /// </summary>
    [HttpPost("results/relocate")]
    public async Task<IActionResult> Relocate(CancellationToken token)
    {
        RelocateRequest? request;
        try
        {
            request = await JsonSerializer.DeserializeAsync<RelocateRequest>(Request.Body, Json, token);
        }
        catch (JsonException)
        {
            request = null;
        }

        if (request is null)
            return BadBody();
        request.FolderIds = [];
        if (request.Operation != FileOperation.None && Problems(request) is { } errors)
            return JsonContent(new { Errors = errors }, 400);
        return scans.TryRelocate(request) is { } refusal
            ? JsonContent(new { Errors = new { Relocate = new[] { refusal } } }, 409)
            : JsonContent(new { Started = true, Warnings = request.Warnings(scans.ManagedFolders()) });
    }

    /// <summary>Stops the running scan. Files already copied or moved stay where they are.</summary>
    [HttpDelete("scan")]
    public IActionResult CancelScan()
        => JsonContent(new { Cancelling = scans.Cancel() });

    /// <summary>The running scan's progress, and a summary of the last finished one.</summary>
    [HttpGet("status")]
    public IActionResult Status()
    {
        var running = scans.Current;
        var last = scans.Last;
        return JsonContent(new
        {
            Running = running is null
                ? null
                : new
                {
                    running.StartedAt,
                    running.StartedBy,
                    running.Settings,
                    running.Progress.Phase,
                    running.Progress.Total,
                    running.Progress.Tested,
                    running.Progress.Failed,
                    running.Progress.Relocated,
                    running.Progress.RelocateTotal,
                    Percent = Math.Round(running.Progress.Fraction * 100, 1),
                },
            Last = last is null
                ? null
                : new { last.StartedAt, last.FinishedAt, UpdatedAt = last.UpdatedAt == default ? last.FinishedAt : last.UpdatedAt, last.Settings, last.Tested, last.Total, last.Cancelled, Failed = last.Failed.Count, last.ReportPath, last.ReportError },
        });
    }

    /// <summary>The last scan's full results.</summary>
    [HttpGet("results")]
    public IActionResult Results()
        => scans.Last is { } last
            ? JsonContent(last)
            : JsonContent(new { Errors = new { Results = new[] { "No scan has finished yet." } } }, 404);

    /// <summary>The last scan's report as a download: <c>md</c>, <c>csv</c> or <c>txt</c>.</summary>
    [HttpGet("results/download/{format}")]
    public IActionResult Download(string format)
    {
        if (scans.Last is not { } last)
            return JsonContent(new { Errors = new { Results = new[] { "No scan has finished yet." } } }, 404);
        var chosen = format.ToLowerInvariant() switch
        {
            "md" or "markdown" => ReportFormat.Markdown,
            "csv" => ReportFormat.Csv,
            "txt" or "text" => ReportFormat.Text,
            _ => ReportFormat.None,
        };
        if (chosen == ReportFormat.None)
            return JsonContent(new { Errors = new { Format = new[] { $"Unknown format '{format}'. Use md, csv or txt." } } }, 400);

        var text = ReportWriter.Render(last, chosen);
        var bytes = new UTF8Encoding(chosen == ReportFormat.Csv).GetPreamble().Concat(Encoding.UTF8.GetBytes(text)).ToArray();
        var type = chosen switch { ReportFormat.Csv => "text/csv", ReportFormat.Markdown => "text/markdown", _ => "text/plain" };
        Response.Headers.XContentTypeOptions = "nosniff";
        return File(bytes, type + "; charset=utf-8", ReportWriter.FileName(chosen, last.StartedAt));
    }

    private string? SafeMediaInfoVersion()
    {
        try
        {
            return systemService.MediaInfoVersion?.ToString();
        }
        catch (Exception)
        {
            return null;
        }
    }

    private async Task<CorruptionLocatorConfig?> ReadSettings(CancellationToken token)
    {
        try
        {
            return await JsonSerializer.DeserializeAsync<CorruptionLocatorConfig>(Request.Body, Json, token);
        }
        catch (JsonException)
        {
            return null;
        }
    }

    private System.Collections.Generic.IReadOnlyDictionary<string, System.Collections.Generic.IReadOnlyList<string>>? Problems(CorruptionLocatorConfig settings)
    {
        var problems = settings.Problems(scans.ManagedFolders())
            .ToDictionary(entry => JsonNamingPolicy.CamelCase.ConvertName(entry.Key), entry => (System.Collections.Generic.IReadOnlyList<string>)entry.Value);
        foreach (var (key, messages) in configurationProvider.Validate(settings))
            if (!problems.ContainsKey(JsonNamingPolicy.CamelCase.ConvertName(key)))
                problems[JsonNamingPolicy.CamelCase.ConvertName(key)] = messages;
        return problems.Count == 0 ? null : problems;
    }

    private ContentResult BadBody()
        => JsonContent(new { Errors = new { Body = new[] { "The settings sent could not be read." } } }, 400);

    private ContentResult JsonContent(object? value, int status = 200)
        => new() { Content = JsonSerializer.Serialize(value, Json), ContentType = "application/json; charset=utf-8", StatusCode = status };
}

/// <summary>Serves the plugin's page. The page holds no data; everything it shows comes from the admin API above.</summary>
[AllowAnonymous]
[Route("plugin/shoko-corruption-locator")]
public class CorruptionLocatorPageController : ControllerBase
{
    private static readonly Lazy<string> Page = new(() =>
    {
        using var stream = typeof(CorruptionLocatorPageController).Assembly.GetManifestResourceStream("ShokoCorruptionLocator.Plugin.Web.index.html")
            ?? throw new InvalidOperationException("The page is missing from the plugin assembly.");
        using var reader = new StreamReader(stream);
        return reader.ReadToEnd();
    });

    /// <summary>The page.</summary>
    [HttpGet("")]
    public ContentResult Index() => new() { Content = Page.Value, ContentType = "text/html; charset=utf-8" };
}
