# Third-party notices

## `.github/workflows/release.yml`

Adapted from the release workflow of
[revam/dotnet-shoko-plugin-release-exporter](https://github.com/revam/dotnet-shoko-plugin-release-exporter),
used under the MIT License:

```
MIT License

Copyright (c) 2026 revam

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Build and runtime dependencies

The plugin is built against `Shoko.Abstractions` (MIT, © Shoko), which Shoko Server provides at runtime and which
is not included in the release archive. `Shoko.BuildTools` writes the notices of any NuGet package that is included
into `third-party-notices.json.br` inside the archive.

The design also drew on reading [natyusha/ShokoRelay](https://github.com/natyusha/ShokoRelay) (GPL-3.0) and
[ShokoAnime/Shokofin](https://github.com/ShokoAnime/Shokofin) for which Shoko events and numbering rules matter;
no code was copied from either.
