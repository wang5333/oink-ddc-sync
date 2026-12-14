# Changelog

All notable changes to **oink-ddc-sync** are documented in this file.

## [0.2.1] - 2026-12-13

### Changed
- Separated third-party Oink/`m1ddc` affiliation notice into `NOTICE` so `LICENSE` contains canonical MIT text recognized by GitHub and SPDX tooling.
- Added cross-platform GitHub Actions CI (`ubuntu-latest`, `macos-latest`, `windows-latest` × Python 3.10–3.12, plus `bash -n` and PowerShell AST syntax checks).
- Added `CONTRIBUTING.md`, `SECURITY.md`, `AGENTS.md`, and `CHANGELOG.md`.

## [0.2.0] - 2026-12-09

### Fixed
- Removed background `m1ddc get input` polling on macOS to prevent transient DDC read timeouts from causing layout ping-pong and display blackouts; daemon is now strictly event-driven on Oink layout profile updates while keeping `--probe-once` for manual diagnostics.

## [0.1.0] - 2026-12-09

### Added
- Initial release of `oink-ddc-sync` for macOS (`python3` + `m1ddc`) and Windows (PowerShell + `dxva2.dll` / `user32.dll`).
