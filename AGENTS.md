# AGENTS.md — oink-ddc-sync Development Guide

## Purpose

`oink-ddc-sync` is an unofficial, zero-dependency companion tool for Oink that performs event-driven single-side DDC/CI monitor input switching and silent cursor centering between macOS and Windows.

## Verification Commands

Run these checks before completing any change:

- `python3 -m py_compile macos/oink_ddc_sync.py tests/test_macos_sync.py`
- `python3 -m unittest discover -s tests -v`
- `bash -n macos/install.sh macos/uninstall.sh`

## Boundaries

- Do not introduce external Python or PowerShell third-party dependencies.
- Do not re-introduce background `m1ddc get input` polling on macOS.
- Do not hardcode user home paths, personal display UUIDs, or secrets (enforced by `TestRepositoryHygiene`).
- Keep `LICENSE` canonical MIT and keep affiliation notices in `NOTICE`.
