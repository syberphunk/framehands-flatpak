# FrameHands for SteamOS (Flatpak)

[FrameHands](https://github.com/AlistairBishop06/frametop-hands-only) adds camera-based hand tracking to SteamVR on the Steam Frame. It is by Alistair Bishop and DeeJanuz. This repository packages it as a Flatpak; the Flatpak and its FrameHands Setup app are by syberphunk.

This is an unofficial package: please report packaging problems in this repository's [issues](https://github.com/syberphunk/framehands-flatpak/issues) rather than to FrameHands.

Install page: https://syberphunk.github.io/framehands-flatpak/

## Install

In Konsole on the Frame, run:

```
flatpak install --user https://syberphunk.github.io/framehands-flatpak/io.github.syberphunk.FrameHands.flatpakref
```

Then:

1. Open FrameHands Setup from + → Launch Application. It sets FrameHands up by itself, with no sudo.
2. Restart SteamVR.
3. Open FrameHands from + → Launch Application. Its tour turns hand tracking on. Keep a controller nearby.

All FrameHands settings are in FrameHands itself, in SteamVR.

To install from a file instead, download `FrameHands.flatpak` from the [latest release](https://github.com/syberphunk/framehands-flatpak/releases/latest) and run `flatpak install --user FrameHands.flatpak` in Konsole, then follow the same steps. It updates from the same signed repository.

## Update

Update with Discover or `flatpak update`.

## Problems

Open FrameHands Setup and choose Troubleshooting to check for problems and read the logs.

## Remove

Open FrameHands Setup and choose Remove from SteamVR, then uninstall the Flatpak.

## Licences

FrameHands is MIT licensed. The UmeTrack hand models are CC BY-NC 4.0, for non-commercial use only.
