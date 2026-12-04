using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.Routing;
using Microsoft.AspNetCore.Routing;
using Microsoft.AspNetCore.Routing.Patterns;
using Microsoft.Extensions.DependencyInjection;
using ShokoCorruptionLocator.Plugin.Web;
using Xunit;

namespace ShokoCorruptionLocator.Plugin.Tests;

/// <summary>
///   Shoko builds one route table for the server and every plugin, so a single bad template in a plugin breaks every
///   attribute-routed request on the server, not only the plugin's.
/// </summary>
public class RouteTests
{
    private static readonly string[] Reserved = ["action", "controller", "area", "page", "handler"];

    private static IEnumerable<(MethodInfo Action, string Template)> Templates()
    {
        foreach (var controller in typeof(CorruptionLocatorApiController).Assembly.GetTypes().Where(type => typeof(ControllerBase).IsAssignableFrom(type) && !type.IsAbstract))
        {
            var prefixes = controller.GetCustomAttributes<RouteAttribute>().Select(route => route.Template).DefaultIfEmpty("").ToList();
            foreach (var action in controller.GetMethods(BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly))
                foreach (var route in action.GetCustomAttributes().OfType<IRouteTemplateProvider>())
                    foreach (var prefix in prefixes)
                        yield return (action, string.IsNullOrEmpty(route.Template) ? prefix : $"{prefix}/{route.Template}");
        }
    }

    [Fact]
    public void No_route_parameter_uses_a_reserved_name()
    {
        var templates = Templates().ToList();
        Assert.NotEmpty(templates);
        foreach (var (action, template) in templates)
            foreach (var parameter in RoutePatternFactory.Parse(template).Parameters)
                Assert.False(Reserved.Contains(parameter.Name, StringComparer.OrdinalIgnoreCase), $"{action.Name}: '{template}' uses the reserved route parameter '{{{parameter.Name}}}'.");
    }

    [Fact]
    public void Asp_net_builds_every_plugin_route()
    {
        var builder = WebApplication.CreateSlimBuilder();
        builder.Services.AddControllers().AddApplicationPart(typeof(CorruptionLocatorApiController).Assembly);
        using var app = builder.Build();
        app.MapControllers();

        var routes = ((IEndpointRouteBuilder)app).DataSources.SelectMany(source => source.Endpoints).OfType<RouteEndpoint>()
            .Select(endpoint => endpoint.RoutePattern.RawText).ToList();
        Assert.Contains("api/plugin/shoko-corruption-locator/scan", routes);
        Assert.Contains("api/plugin/shoko-corruption-locator/results/download/{format}", routes);
        Assert.Contains("plugin/shoko-corruption-locator", routes);
    }

    [Fact]
    public void The_page_is_embedded()
        => Assert.Contains("Shoko Corruption Locator", new CorruptionLocatorPageController().Index().Content);
}
