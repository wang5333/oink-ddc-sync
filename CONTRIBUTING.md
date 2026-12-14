# Contributing to oink-ddc-sync

Thank you for helping improve **oink-ddc-sync**!

## Design Rules

- **Standard library only**: `macos/oink_ddc_sync.py` must run on macOS built-in `python3` with zero pip dependencies; `windows/oink-ddc-sync.ps1` must run on built-in Windows PowerShell 5.1+.
- **No background DDC polling**: keep monitor switching strictly event-driven on Oink layout file changes (`single_side_ddc: true` by default).
- **Privacy & hygiene**: never commit machine-specific home paths, monitor serials, or personal LaunchAgent labels (enforced by `TestRepositoryHygiene`).

## Local Verification

```bash
python3 -m py_compile macos/oink_ddc_sync.py tests/test_macos_sync.py
python3 -m unittest discover -s tests -v
bash -n macos/install.sh macos/uninstall.sh
```
