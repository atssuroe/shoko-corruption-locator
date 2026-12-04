using System;
using System.Collections.Generic;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.DependencyInjection.Extensions;
using Shoko.Abstractions.Plugin;
using Shoko.Abstractions.Plugin.Models;

namespace ShokoCorruptionLocator.Plugin;

/// <summary>
///   The plugin. Its identity (ID, name, description) is generated from the project's <c>Plugin*</c> properties by
///   <c>Shoko.BuildTools.Targets</c>; this half only registers services. No constructor parameters, ever: Shoko builds
///   this class with <c>Activator.CreateInstance</c> during discovery.
/// </summary>
public partial class CorruptionLocatorPlugin : IPlugin<CorruptionLocatorConfig>, IPluginServiceRegistration
{
    /// <summary>The plugin's own page, listed in the Web UI under Settings, Plugins.</summary>
    public IReadOnlyList<PluginPage> GetPages() => [new() { Name = "Shoko Corruption Locator", Url = "/plugin/shoko-corruption-locator" }];

    /// <inheritdoc />
    public static void RegisterServices(IServiceCollection serviceCollection, IApplicationPaths applicationPaths)
    {
        serviceCollection.TryAddSingleton(TimeProvider.System);
        serviceCollection.AddSingleton<ScanService>();
    }
}
