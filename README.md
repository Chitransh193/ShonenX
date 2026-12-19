# ShonenX Custom Builds

This project builds [ShonenX](https://github.com/roshancodespace/ShonenX) with built-in content sources. It uses the official application's code rather than maintaining a separate copy of it. The build workflow adds the source configuration and publishes the resulting packages here.

## Download

Get a build from [Releases](https://github.com/Chitransh193/ShonenX/releases). Choose the package for your device:

- Android: APK for your device's CPU architecture.
- Windows: installer or portable ZIP.
- Linux: AppImage, Flatpak or portable ZIP.
- macOS: ZIP containing the app.
- iOS: unsigned IPA; signing is required before installation.

Available packages vary by release. Alpha versions are development builds and may be less reliable than stable ones.

## Make your own build

You can use this repository as a starting point for your own custom ShonenX releases.

1. Fork this repository and configure your [built-in source provider](lib/source_engine/providers/inbuilt_sources_provider.dart). Point the source clone and `RELEASE_REPO` settings in the workflow to your own sources and release repository.
2. Configure the Actions secrets used by [the build workflow](.github/workflows/build.yaml), including access to the source repository, signing credentials and API keys as needed. Telegram notifications use the existing bot token and chat ID secrets.
3. Run **Build ShonenX** from the Actions tab. Select the official source ref, Flutter version and platforms.

By default, the workflow retains the current version, using the upstream `pubspec.yaml` and existing custom release tags (custom tags take precedence for the same base version). Enable `bump_version` to advance it; select `alpha_release` to create or increment an alpha. Turning off alpha while bumping an alpha promotes it to stable. The optional `release_tag` overrides the starting version.

Application development and bug fixes belong in the [official ShonenX repository](https://github.com/roshancodespace/ShonenX). This repository only maintains the custom source configuration and build automation.
