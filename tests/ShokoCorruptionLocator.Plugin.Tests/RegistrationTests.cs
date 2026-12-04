using System;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Abstractions;
using Moq;
using Shoko.Abstractions.Config;
using Shoko.Abstractions.Config.Services;
using Shoko.Abstractions.Core.Services;
using Shoko.Abstractions.Plugin;
using Shoko.Abstractions.ScheduledActions.Services;
using Shoko.Abstractions.Video.Services;
using ShokoCorruptionLocator.Plugin.Actions;
using ShokoCorruptionLocator.Plugin.Web;
using Xunit;

namespace ShokoCorruptionLocator.Plugin.Tests;

/// <summary>Builds the plugin's services the way Shoko does, so a missing registration fails here, not on a server.</summary>
public class RegistrationTests
{
    [Fact]
    public void Every_plugin_service_resolves()
    {
        var services = new ServiceCollection();
        services.AddSingleton(typeof(ILogger<>), typeof(NullLogger<>));
        foreach (var shoko in new[] { typeof(ISystemService), typeof(IVideoService), typeof(IScheduledActionService), typeof(IConfigurationService), typeof(IApplicationPaths), typeof(IPluginManager) })
            services.AddSingleton(shoko, ((Mock)Activator.CreateInstance(typeof(Mock<>).MakeGenericType(shoko))!).Object);
        services.AddSingleton(typeof(ConfigurationProvider<>));
        services.AddSingleton(typeof(PluginPaths<>));

        CorruptionLocatorPlugin.RegisterServices(services, Mock.Of<IApplicationPaths>());
        services.AddTransient<ScanLibraryAction>();
        services.AddTransient<CorruptionLocatorApiController>();

        using var provider = services.BuildServiceProvider(new ServiceProviderOptions { ValidateOnBuild = true, ValidateScopes = true });
        Assert.NotNull(provider.GetRequiredService<TimeProvider>());
    }

    [Fact]
    public void The_plugin_class_has_no_constructor_parameters()
        => Assert.NotNull(Activator.CreateInstance(typeof(CorruptionLocatorPlugin)));
}
