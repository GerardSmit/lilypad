# Evaluating velddev/BUI as Lilypad's rendering layer

Research report, 2026-11-13. Read-only: nothing in Lilypad, BUI or Dither was built or run.
Everything below was verified by reading code unless marked as inferred or unverified.

## Verdict

**Use BUI, but only after a short list of additions to its Wayland host, and only from
upstream `main`, not the revision Dither pins.** BUI already gives Lilypad the hard parts an
overlay app needs on Wayland: layer-shell surfaces, per-pixel transparency, frameless topmost
windows, a canvas painter, image decoding including PPM, CSS blur and shadows, and a resident
process that idles at zero. What it lacks for Lilypad specifically is click-through input
regions, choosing which monitor a layer surface goes on, the compositor blur protocol, and
fractional scaling. Each is a small, well-bounded addition to one C file, except fractional
scaling, which is medium. The smallest proving milestone is the toast alone on niri.

The main thing given up is Qt's finished Wayland integration. Quickshell gets fractional scale,
text-input, layer-shell, GPU rendering and file watching for free; on BUI, Lilypad owns those,
and its Wayland host draws on the CPU only. The app also becomes GPL-3, because BUI is.

## Where things are

- **BUI** is `github.com/velddev/BUI`, Mike's public fork of `ppmpreetham/BUI` ("Blender's
  GPU accelerated UI, decoupled", GPL-3.0-or-later, 2.5k stars, created 2026-08-26). It was
  cloned read-only to `/tmp/bui-research/BUI` (upstream `main` at `d6be039`, 2026-11-11), and
  Dither's pinned revision was checked out as a second worktree at
  `/tmp/bui-research/BUI-dither`.
- **Dither Code** is the Rust workspace at `~/Projects/miki-ai/code` (12 crates; the `app`
  crate is about 49,700 lines). `~/Projects/miki-ai/dither` is an unrelated Python package.
  The installed binary is `~/.local/lib/dither-code/dither-code-3e4b9c1d14`.
- Dither pins every `blenderui` crate to the fork at commit `7abfe16` on branch `emoji` via
  `[patch.crates-io]` in `code/Cargo.toml:47-53`. That branch is Mike's 18 commits on top of
  BUI v0.5.0 and is 126 commits behind upstream `main`. Mike's fork `main` is identical to
  upstream `main`.
- Porting notes that cover the kit: `~/Projects/miki-ai/docs/PORTING.md` (section "The UI
  kit", line 216 on).

## What BUI is

**Language and layering.** A C11 runtime (`kit/`, about 40,600 lines in `kit/intern`) that
re-ports Blender's widget drawing and interaction, drawing through `gpu/` into a software
raster, with a Rust binding (`bindings/rust/blenderui`, about 22,000 lines) that offers
gpui-style builders, every HTML element, CSS via taffy layout, `rsx!`, hooks and a `canvas()`
element. There are also Python, JS/React, Lua and Dear ImGui bindings. Build is CMake;
`blenderui-sys/build.rs` runs CMake and links the kit statically. Optional parts are one table,
`features.json`, mapped to cargo features (`ARCHITECTURE.md`).

**Rendering.** Default is a CPU raster: anti-aliased SDF primitives into one frame buffer,
damage tracked in 64x32 tiles, parallel bands (`gpu/intern/gpu_raster.c`). Text is vendored
FreeType with embedded Inter, rendered like Blender's BLF. Images are premultiplied ARGB
pixmaps, bilinear or nearest (`BUI_IMAGE_NEAREST`, `gpu/include/GPU_raster.h:155`), decoded at
the drawn size on a worker pool with a memory budget; formats include PNG, JPEG, WebP,
PNM/PPM, SVG via nanosvg, and video through GStreamer. GPU renderers exist for Direct3D 11 and
OpenGL 3.3 on X11 only. **The Wayland host is CPU raster into `wl_shm` buffers, no GPU**
(`kit/intern/kit_window_linux.c:5-7`, `kit/intern/kit_window_wayland.c:12-14`). macOS has no
GPU renderer either.

**Windowing.** BUI creates its own windows: Win32, X11, Wayland, Cocoa hosts, one
`BK_window_*` API (`kit/include/BUI_kit.h:704-774` on `main`). The Wayland host is modelled on
Blender's GHOST: xdg-shell, xkbcommon keys, clipboard, cursors, frame callbacks, libwayland
loaded at run time. It is labelled "experimental" in the README, but PORTING.md line 222 says it
is what Mike uses daily for Dither.

**UI model.** Retained node tree with damage-driven rendering. The Rust layer is gpui-shaped:
`Application::run`, `App::open_window`, `Render` trait, `Entity<T>`, `cx.notify()`, listeners
(`bindings/rust/blenderui/src/window.rs`). Input: pointer, wheel, keys with keysym names and
text; `on_key_down` on elements (`element.rs:353`); custom nodes get a `BKCustomEvent` with text
and keysym (`BUI_kit.h:516-537`). Animation: CSS transitions and keyframes (`anim.rs`, 1,564
lines), frame-paced, only while something moves. HiDPI: integer `wl_output` scale or
`preferred_buffer_scale` only, and the UI scale is one process-global float, `bk_scale_fac` in
`kit/intern/kit_draw.c:27`. Multi-monitor: outputs are listed but never named, and layer
surfaces are created with output `NULL` (`kit_window_wayland.c`, `role_create` on `main`).
IME: Windows only. No accessibility. Blur: CSS `filter` / `backdrop-filter` as a three-pass box
blur on the CPU (`effects.rs:13,376`; `paint.rs:873` paints backdrops), plus `box-shadow`.

**Maturity.** Tests: C tests under `tests/`, `core/tests`, `gpu/tests` (a GPU/CPU parity test),
19 Rust test files including headless rendering with a virtual clock. Examples: 11 C/Python, 21
Rust. Benchmarks in `bench/`, but README section 30 says every number is from one Windows laptop
and Linux is unmeasured. Reported figures:

| Measure (Windows, CPU raster)              | Value         |
| ------------------------------------------ | ------------- |
| Rust app start to first frame              | 38 ms         |
| Idle memory                                | 13 MB         |
| Idle CPU                                   | 0             |
| Full frame, 520x900 component demo         | 0.7 ms        |
| Standalone JS executable size              | 6.3 to 6.9 MB |
| Dither Code binary on this machine         | 38.8 MB       |

**What landed upstream on Nov 8 to 11 that Dither's pin lacks** (author "nusaturn", merged in
PR #31; whether that is Mike could not be determined): `d880a93` layer-shell windows on
Wayland, `096288e` transparent windows on Linux, `9fd8a6a` frameless and topmost on Linux,
`a64f598` / `feb61c8` / `f660180` transparent windows on macOS and Windows, `7af1a95` Rust
`WindowKind::LayerShell` with layer, keyboard interactivity, anchor and exclusive zone
(`bindings/rust/blenderui/src/window_kind.rs:11-22, 95-116`), and `on_focus` callbacks
(`de0ce2e`). On `main`, `BK_window_wm` takes the keys `layer`, `anchor`, `override`,
`transparent` and `topmost` (`BUI_kit.h:746-758`).

## How Dither embeds it

One window, one root `Render` view in `crates/app/src/app.rs`, with each piece of UI in
`crates/app/src/ui/*.rs`. Engine state is locked only to copy a snapshot per frame, and a
thread-safe `UiSender` posts work to the UI thread. Platform-specific code is isolated as
"twins": `windows.rs` and `macos.rs` reimplement what `wl-copy`, `zenity`, `xdg-open` and
`notify-send` do on Linux (`attach/linux.rs` runs those programs in order). `cfg(target_os)`
appears in only eight files. Kit gaps were handled by keeping a fork branch pinned by revision
plus `kit-patches/`; PORTING.md records what was fixed in the fork (Retina minimum size, Cmd
versus Ctrl) and what is still missing (Cocoa IME, image clipboard in the kit, focus reporting
on macOS). `[profile.dev.package."*"]` sets opt-level 2 because blenderui is slow unoptimized.

## Lilypad's needs against BUI

Lilypad today: one `Toast`, `Selector` and `Overlay` layer-shell window per screen
(`shell/shell.qml:8-15`), a singleton `State` with an `IpcHandler`
(`shell/capture/State.qml:218-256`), and the CLI calling `qs ipc call capture ...` and polling
a reply file (`bin/lilypad:65-99, 184-214`).

1. **Fullscreen transparent overlay per monitor, above everything.** Has it on `main` for
   Wayland: `WindowKind::LayerShell` with layer 3, keyboard none / on-demand / exclusive,
   anchor all four edges. Exclusive zone 0 ignores nothing, but a layer surface in the overlay
   layer is already above exclusive zones. Missing: choosing the output; `get_layer_surface`
   passes `NULL`, so the compositor picks one. Modest: bind `wl_output` at version 4 to get
   names and add an `output` key, about 80 lines in `kit_window_wayland.c` plus a Rust field.
   macOS and Windows: transparent, frameless, topmost windows exist on `main`; per-monitor
   placement keys were not verified.
2. **Click-through with holes.** Missing entirely; no `wl_surface_set_input_region` anywhere.
   Modest: about 60 lines (create a `wl_region` from rects, set it, commit) plus a Rust
   `set_input_region(&[Bounds])`. On macOS it would be `ignoresMouseEvents` plus hit testing;
   on Windows `WS_EX_TRANSPARENT` toggling or a window region.
3. **Blur.** Blurring our own content: has it, CSS `backdrop-filter: blur()` on the CPU,
   region-sized so cheap. Compositor blur behind: missing. niri implements
   `ext-background-effect-v1` (`~/Projects/niri/src/handlers/background_effect.rs`), so BUI
   needs a client for it: bind the global, get the effect object, set a blur region. About 100
   lines.
4. **Full-resolution frozen frame, instantly, at fractional scale.** PPM decode has it
   (`kit/intern/image/format_pnm.c`), and the raster draws images 1:1 exactly. Integer scales
   work. **Fractional scales don't fit today**: no `wp_fractional_scale_v1` or `wp_viewport`,
   so on a 1.5x monitor niri would hand out buffer scale 2 and resample. Medium work: the two
   protocols, about 300 lines, plus making the kit's UI scale per window instead of the global
   `bk_scale_fac`, which also matters for mixed-scale monitors. First present of a 4K frame is
   a full 33 MB `memcpy` into shm plus the compositor's upload; likely fine, unmeasured.
5. **Vector drawing.** Has most of it: `Painter` gives `fill`, `quad`, `oval`, `line`
   (polyline with width), `polygon`, `arc`, `text`, `image`, clips (`paint.rs:328-443`), drop
   shadows via CSS filter. Ops stay plain data, so undo/redo and fade-out are app code, as in
   `Editor.qml:101-117, 64-83`. Pixelate: no built-in; downsample the crop into an
   `Image::from_rgba` and draw it with nearest sampling, modest. Text typed in place: a kit text
   box or `on_key_down` into a canvas. Unverified: whether `line` has round caps and joins.
6. **Rendering the annotated monitor to a file.** Has it: headless `App::draw` returns device
   pixels (`window.rs:646`), or render the ops into an offscreen `BuiRaster` at native size.
   PNG encoding is not in BUI; Lilypad's own C cropper already writes PNG
   (`src/lilypad-regions.c`).
7. **Chrome.** Has it: SVG icons via nanosvg, hover and pressed states, CSS transitions,
   `box-shadow`, `<img>` thumbnails, `<video>` through GStreamer. Only Inter is embedded;
   "Segoe UI Variable" from `shell/PanelStyle.qml` would be loaded with `BUI_FONT_DIR` or
   `add_font`.
8. **Staying resident cheaply.** This is BUI's strength: zero idle CPU, 13 MB idle, 38 ms
   start, a static binary.
9. **IPC and config reload.** Nothing built in, but `BK_window_wake` and `UiSender` are
   thread-safe (`window.rs:380-386`), so a Unix socket thread posts to the UI, and a file
   watcher does the same for `config.json`.

## The CLI and the shell: one binary?

With a Rust binary the Python CLI should fold in: one `lilypad` executable with subcommands,
where `lilypad daemon` is the resident shell and every other subcommand talks to it over a Unix
socket, replacing `qs ipc call` plus the reply-file poll. `src/lilypad-regions.c` compiles in
unchanged via the `cc` crate. Keep `grim`, `gpu-screen-recorder`, `wl-copy`, `ffmpeg` and
`satty` as external programs behind a trait, the way Dither keeps `wl-copy` and `zenity` behind
`attach/linux.rs`.

## Recommendation

### BUI additions, in order, with rough size

1. Rebase Mike's `emoji` branch onto upstream `main`, or merge `main` in. Mike's diff touches
   `window.rs` (527 lines) which upstream also reworked. Half a day to a day.
2. Output choice for layer surfaces: about 80 lines C, one Rust option.
3. Input regions: about 60 lines C, one Rust method.
4. Keyboard interactivity change at runtime without recreating the surface: the `layer` key on
   `main` destroys and recreates the `wl_surface`; add a `keyboard` key that just calls
   `set_keyboard_interactivity` and commits. About 20 lines.
5. `ext-background-effect-v1` blur region: about 100 lines.
6. Fractional scale and per-window UI scale: about 300 lines plus a kit change. Needed before
   the selector on fractional monitors.
7. Optional, later: a GPU path on Wayland (EGL on the `wl_surface`; `gpu_gl.c` already does
   EGL offscreen). Large, not needed for a first version.

### Proposed structure

Crates:

- `lilypad-core`: ops, undo, selection, config, no UI.
- `lilypad-ui` on blenderui: toast, selector, editor, toolbar, overlay, shared on every OS.
- `lilypad-platform`: one trait for outputs (name, logical rect, scale), overlay windows,
  input and blur regions, frozen frame, region and window capture, recorder start/stop,
  clipboard (image and file URI), reveal/open/trash, notify. Implementations: `niri`
  (`niri msg`, `grim`, `gpu-screen-recorder`, `wl-copy`), `kde` (portal screencast and KWin),
  `macos`, `windows`.
- `lilypad` binary: the daemon, socket IPC and subcommands; `lilypad-regions.c` compiled in.

### Smallest proving milestone

The toast only, on niri. A transparent overlay-layer surface anchored bottom-right on the
capturing output, PNG thumbnail, slide-in with overshoot, hover, click to open, Ctrl+click to
reveal, swipe to dismiss, driven by `present` over the socket from today's Python CLI. It
proves upstream layer-shell on niri, transparency, per-output placement, images, animation,
idle cost and the daemon model, and needs only additions 1 and 2 above. The live toolbar comes
second and proves additions 3 to 5; the selector last and proves addition 6.

### What is given up versus the Quickshell version

- Qt's finished Wayland integration: fractional scale, text-input (IME), layer-shell,
  per-screen `Variants`, `FileView` watchers. Lilypad would own these on BUI.
- GPU rendering on Wayland and macOS; BUI draws on the CPU there.
- QML's hot-reload development loop and `Shapes.CurveRenderer` quality; BUI's SDF
  anti-aliasing is probably comparable but unverified for strokes.
- Licence: a program that includes BUI is GPL-3.

## Risks and unknowns not resolvable by reading

- No Linux performance numbers exist for BUI; the shm path for a full 4K window per monitor
  is unmeasured.
- The upstream layer-shell and transparent-window code is three days old and has no test on
  niri that could be found; Mike's daily use covers toplevels only.
- Mixed-scale monitors hit the global scale factor until the kit change in addition 6.
- No IME on Linux or macOS, so CJK text labels regress versus Qt.
- Round caps and joins on `Painter::line`, Cocoa topmost and per-monitor placement, and
  Windows placement keys are unverified.
- The Wayland host has fixed limits: `MAX_OUTPUTS 8` and `MAX_RECTS 32`.
- Who "nusaturn" is, and therefore whether the layer-shell work will be maintained by someone
  Mike can reach.
