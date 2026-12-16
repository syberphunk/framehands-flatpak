# Security

This repository packages [FrameHands](https://github.com/AlistairBishop06/frametop-hands-only)
as a Flatpak for SteamOS. It is not an official FrameHands release.

## Reporting

Private vulnerability reporting is enabled. Use **Security → Report a vulnerability**
on this repository for anything in the Flatpak, the FrameHands Setup app or the
published repository. Reports are not publicly visible.

A problem in FrameHands itself belongs with
[FrameHands](https://github.com/AlistairBishop06/frametop-hands-only/issues), where a fix
reaches everyone. It arrives here with the next packaged release.

## What GitHub checks

- Code scanning runs CodeQL over the C, C++, Python and workflow code.
- Dependabot alerts are enabled for the GitHub Actions the workflow uses.
- Secret scanning and push protection are enabled.

## What the build checks

- Every action in `.github/workflows/flatpak.yml` is pinned to a commit, and each job
  has only the permissions it needs.
- The OpenVR library is downloaded from a pinned commit and checked against its SHA-256.
- Releases are built in GitHub Actions from a tagged commit and signed. Flatpak checks
  the signature on install and on every update.
- Each release's `FrameHands.flatpak` carries a build provenance attestation, which ties
  it to the workflow and the commit that built it:

  ```
  gh attestation verify FrameHands.flatpak --repo syberphunk/framehands-flatpak
  ```
