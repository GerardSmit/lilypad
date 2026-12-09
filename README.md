<img src="assets/logo-light.svg#gh-light-mode-only" width="240" alt="Lilypad">
<img src="assets/logo-dark.svg#gh-dark-mode-only" width="240" alt="Lilypad">

Screenshots and screen recordings for niri on Wayland. Pick a region on a frozen screen by clicking a
detected UI element or dragging your own.

    lilypad screen            whole focused monitor
    lilypad region            pick a region on a frozen screen
    lilypad window            click a window
    lilypad record            start a region recording, or stop the running one

The top of `bin/lilypad` lists every command.

## Install

    curl -fsSL https://lilypad.to | sh

## Local Windows port

This checkout adds a Windows backend and runs the original Qt Quick shell, selector,
annotation toolbar, editor, live overlay, and corner preview on your Windows desktop.
From this checkout, run `windows\install.ps1` in PowerShell with a 64-bit Python
3.10+ installation. LLVM Clang and the Windows SDK are needed to build the region
detector during installation.
Recording needs FFmpeg with gdigrab and libx264. The backend can use the copy
included with ShareX. The installer uses a private Python environment.

Open **Lilypad** from Start to select a region. Use the tray icon for other capture
modes. The shortcuts apply while Lilypad is running. Ctrl+Shift+4 picks a region,
Ctrl+Shift+3 captures a screen, Ctrl+Shift+Alt+4 picks a window, and Ctrl+Shift+5
starts or stops a recording. Screenshots are saved in Pictures/Screenshots and
recordings in Videos/Screen Recordings unless a different path is configured below.

## Configure

Create `~/.config/lilypad/config.json`. Every key is optional.

| Key | Type | Default | What it does |
|---|---|---|---|
| `accent` | hex colour | `#B0FF4F` | The default drawing colour, and the first swatch in the toolbar. Applies right away |
| `screenshots` | path | `~/Pictures/Screenshots` | Where screenshots are saved |
| `recordings` | path | `~/Videos/Screen Recordings` | Where recordings are saved |
| `fps` | number | `60` | The frame rate of recordings |

    {
      "accent": "#89B4FA",
      "screenshots": "~/Screenshots",
      "recordings": "~/Recordings",
      "fps": 30
    }
