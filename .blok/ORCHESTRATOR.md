# Verification

- Workers must never open windows, overlays, toasts, viewers or windowed GPU load generators on the user's live desktop, and never touch their clipboard. Don't run `bin/lilypad region/screen/window`, `qs`, `qs ipc`, `wl-copy` or `xdg-open` in briefs. Verify headless: grim to scratch files, the helper binaries, code reading. Ask the user to try anything interactive.
