# A Metal renderer for BUI: scope and design

Research and design, 2026-11-13, written to be read in a BUI checkout. Every path below is
relative to the BUI repository root, and every line number refers to upstream `main` at commit
`d6be039` (2026-11-11, "Merge pull request #31 from concprog/pie-overlay"); check them against
`git blame` if the files have moved on. Nothing was built or run: everything is from reading that
commit, and it is verified by reading unless marked **(inferred)** or **(knowledge)**. Where
Dither Code is cited (`velddev/miki-ai`, private: `docs/PORTING.md`, `docs/IOS-APP.md`,
`.github/workflows/*.yml`, `code/crates/app/src/main.rs`), the paths are relative to that
repository and are context only; nothing here depends on it. The Vulkan backend is scoped
separately in `docs/bui-vulkan-renderer.md`, which is not in BUI either: it is the parallel
design in the Lilypad repository (`velddev/lilypad`, branch
`dither/261112-0902/task-4-scope-a-vulkan-renderer-for-bui`, merged to its integration branch).
Section and line references to it are to that file. The shared contract is described here only
as far as Metal needs it.

**Why.** Two of Mike's apps run on BUI and want macOS: Dither Code, which already ships a
macOS build and asks for the GPU renderer there today (it is silently ignored), and Lilypad, a
screenshot and recording tool being moved onto BUI, whose overlays are large, transparent,
frameless, topmost windows that get redrawn while the user drags, on Retina and 5K displays.
BUI draws those on the CPU on macOS because it has no Metal renderer, while Windows has
Direct3D 11 and Linux X11 has OpenGL 3.3. The ask is a Metal renderer built to the same contract
those two follow, so the kit, the tests and the bindings see no difference.

## 1. Summary and recommendation

**Feasible, and the shape is already decided for us.** BUI's GPU renderer is one design with two
implementations: a `BuiRaster` in GPU mode records every primitive as a 128-byte instance of a
single uber-shader, and a backend file (`gpu_d3d11.c` on Windows, `gpu_gl.c` on Linux) owns the
device, a persistent render target, three pipelines, two atlases, Slug text textures and present.
The backend contract is the 18 `bui_gpu_*` functions in `gpu/intern/gpu_d3d11.h`; the raster,
the kit and the tests never see anything else. A Metal backend is a third implementation of those
18 functions in Objective-C, plus about 200 lines in the Cocoa host so a window hands the backend
a `CAMetalLayer` and switches over when the device is ready, exactly as X11 and Win32 do.

Roughly 60 percent of `gpu_d3d11.c` is backend-independent (atlas packer, hash maps, batching,
Slug band building, big-texture budget, damage list) and can be copied; `gpu_gl.c` already did
that. The Metal-specific 40 percent is smaller than the D3D11 equivalent because Metal has no
COM, no feature levels and no swap-chain modes.

| Piece | Size | Notes |
| --- | --- | --- |
| `gpu/intern/gpu_metal.m` (+ `gpu_metal_tex.m`) | 1,500 to 1,900 lines | D3D11 is 1,690 live lines; GL 2,626 with vendored GL declarations |
| `gpu/shaders/bui_ui.metal` | about 500 lines | hand port of the 457-line HLSL, as GLSL was |
| Cocoa host changes (`kit_window_cocoa.m`) | 150 to 250 lines | layer, attach, present, fallback, resize |
| Build (`gpu/CMakeLists.txt`, `build.rs`, `features.json`, stub guard) | about 40 lines | |
| Tests and CI | 50 to 100 lines | existing tests do the work; one CI step, one doc section |
| **Total** | **about 2,500 lines** | **8 to 12 working days for one person with a Mac loop; 4 to 6 calendar days with four workers in parallel (section 6)** |

**Main risks.**

1. **Parity.** The parity test compares GPU pixels with the CPU raster at a tolerance of 3/255
   on at most 0.2 percent of pixels (section 3.4). Metal compiles shaders with fast math by
   default; the port must turn it off and keep the HLSL's single-precision, `Load`-based
   (no-sampler) arithmetic. Expect one or two rounds of pixel chasing that need a Mac.
2. **Texture upload ordering.** D3D11's `UpdateSubresource` and `Map(WRITE_DISCARD)` are ordered
   in the command stream; Metal's `replaceRegion` is not. Atlas resets and video stream updates
   must go through blit encoders from staging buffers, or the frame stalls (section 4.6).
3. **Verification from Linux.** Nothing Metal compiles or runs here. The loop is Mike's MacBook
   over `ssh macbook` for the headless parity test, GitHub's macOS runners for CI, and a person
   at the Mac for anything on screen (section 7).

**Recommendation.** Build it, as four parallel tasks after one small shared scaffolding commit
(section 6), developed against the MacBook over ssh with the headless parity test as the
inner loop. Compile the Metal Shading Language source at run time (no Xcode dependency for
cargo users), share one `MTLDevice` and queue across windows, present through a `CAMetalLayer`
sublayer of the existing view so the CPU path keeps working until the device is ready, and keep
the D3D11 file's structure and names so the three backends stay diffable.

## 2. The parts of the contract that matter

### 2.1 The interface a backend implements

`gpu/intern/gpu_d3d11.h:13-140` declares everything, despite its name: the instance kinds
`BG_RECT` to `BG_SLUG` (lines 14-26), the widget flags (27-32), `BuiGpuInst` (34-40: eight
`float[4]`: `rect`, `bounds`, `c0` to `c3`, `p`, `uv`, 128 bytes, matching the eight-element
input layout at offsets 0 to 112 and the `sizeof(BuiGpuInst)` stride in `gpu_d3d11.c:347-352,
1517`; the "144-byte instances" in `gpu/shaders/bui_ui.hlsl:4` is a stale comment; `p[0]` is the
kind, `bounds` the already-clipped pixel box), and the 18
functions:

| Function (gpu_d3d11.h) | What the raster expects |
| --- | --- |
| `bui_gpu_create(handle, alpha)` (48) | start the device on a worker thread, return at once; NULL when the API is missing |
| `bui_gpu_state(g, wait)` (52) | 0 pending, 1 ready, -1 failed; `wait` joins the worker |
| `bui_gpu_free` (49) | joins a still-starting worker, frees everything |
| `bui_gpu_begin(g, w, h)` (54) | frame size; recreate the persistent target lazily when it changes |
| `bui_gpu_inst`, `bui_gpu_inst_image` (56, 93) | append an instance; image instances batch by texture (0 = atlas) |
| `bui_gpu_mask` (59) | place an 8-bit glyph or shape mask in the R8 atlas, cached by key and generation |
| `bui_gpu_slug_on`, `bui_gpu_slug_glyph` (64, 69) | Slug text: curve and band textures, glyph cache |
| `bui_gpu_image`, `bui_gpu_image_tex`, `bui_gpu_max_texture` (77, 87, 90) | RGBA atlas for images up to 2047 px; own textures above that, video streams updated in place, NV12 as two planes |
| `bui_gpu_triangles`, `bui_gpu_mesh` (94, 105) | the two non-instanced paths (per-vertex colour triangles; Dear ImGui style textured meshes with a hardware scissor) |
| `bui_gpu_clear`, `bui_gpu_damage` (134, 136) | clear a rect to transparent (alpha frames); record damage for present |
| `bui_gpu_present(g, full)` (138) | draw everything recorded, present; 0 means device lost |
| `bui_gpu_read(g, dst, w, h)` (140) | synchronous readback as `0x00RRGGBB` rows (alpha kept in alpha frames) |

The texture registry functions at lines 117-131 (`bui_texture_view`, `bui_texture_changes`,
`bui_texture_free_gen`, `bui_image_forgotten`) are provided by `gpu_raster.c` and consumed by the
backend; they are the same for every backend.

### 2.2 What the kit hands a backend per frame

`gpu/intern/gpu_raster.c` drives it:

- **Attach and switch**: `BUI_raster_gpu_attach` (284-299) calls `bui_gpu_create(window_handle,
  r->alpha != 0)`; `BUI_raster_gpu_poll` (301-323) swaps the raster to GPU mode when
  `bui_gpu_state` turns 1, frees the CPU frame, calls `bui_gpu_begin`, and reports the switch so
  the host redraws everything. `BUI_raster_gpu_release` (325-334) frees it before a window dies.
- **Alpha**: `BUI_raster_set_alpha` must be set before attach (`GPU_raster.h:56-60`); the
  backend's target then starts transparent and `bui_gpu_clear` works.
- **Damage**: `BUI_raster_end_frame` (406-413) calls `bui_gpu_damage(g, 0, 0, 0, 0)`, that is
  "whole frame", and `BUI_raster_end_frame_region` (1640-1653) passes the redrawn region. In
  practice the D3D11 backend presents dirty rects only on region frames.
- **Present**: `BUI_raster_present_native` (4479-4490 on non-Windows) calls
  `bui_gpu_present(g, full)` and drops to the CPU raster on 0 (`gpu_drop`, 342-354).
- **Readback**: `BUI_raster_pixels` (464-476) calls `bui_gpu_read` for tests and screenshots.
- **Text**: `BUI_gpu_slug()` (268-281) decides Slug versus glyph atlas; both must work.
- **Offscreen**: a NULL handle means no window; the parity test and `tests/gpu_start_test.c:31`
  attach with NULL (`GPU_raster.h:308-314`).

### 2.3 How a backend is chosen

- **Build**: `features.json:15` defines `gpu` (`BUI_GPU`, default on). `gpu/CMakeLists.txt:8-12`
  always compiles `gpu_d3d11.c`, which is the real backend under `_WIN32 && BUI_GPU`
  (`gpu_d3d11.c:18`) and otherwise the stub that keeps every raster on the CPU
  (`gpu_d3d11.c:1693-1869`, guarded by `#elif !defined(BUI_GPU_GL)`). Lines 69-76 add
  `gpu_gl.c` with `BUI_GPU_GL=1` on `NOT APPLE AND BUI_GPU`. **On macOS today the stub is what
  links**, so `bui_gpu_create` returns NULL and `BK_window_set_gpu` is a no-op
  (`kit_window_cocoa.m:1523-1532`).
- **Cargo**: `blenderui-sys/build.rs:40-53` maps every `features.json` row to its CMake option;
  `gpu` is in the default feature list of both crates (`blenderui-sys/Cargo.toml:26`,
  `blenderui/Cargo.toml:36`). macOS frameworks are linked by name in `build.rs:102-117`
  (Cocoa, CoreGraphics, the AVFoundation trio with `video`, and `objc`).
- **Run time**: `BUI_gpu_set_default` and `BUI_GPU=1/0` (`gpu_raster.c:244-262`),
  `BK_window_set_gpu` per window (`BUI_kit.h:731-737`), Rust `Application::gpu(true)` and
  `WindowOptions.gpu` (`blenderui/src/window.rs:226-230, 255-262`), `window.is_gpu()` (1070).
  Dither already asks for the GPU on macOS (`code/crates/app/src/main.rs:282-298`): **once a
  Metal backend lands and Dither bumps its pin, its macOS build goes GPU with no app change.**

## 3. The existing GPU renderers as the spec

### 3.1 Direct3D 11 (`gpu/intern/gpu_d3d11.c`)

Function map: types 58-197; atlas packer 199-267; `device_init` 289-436; worker thread, create,
state, free 438-551; `bui_gpu_begin` and batching 562-599; registry mesh textures 603-705;
mesh path 707-789; instances and triangles 794-871; mask atlas 873-937; Slug 949-1161; RGBA
atlas 1165-1211; big textures 1215-1365; damage 1367-1378; target, buffers, upload 1386-1449;
`flush` (the only draw submission) 1451-1560; swap chain 1562-1605; clear, present, read
1607-1689.

What a Metal port mirrors:

- **Device on a worker thread** (`device_thread` 438-467, `bui_gpu_create` 446-467). State
  is an interlocked int (442). `BUI_GPU_DEBUG=1` prints why creation failed (282-287);
  `BUI_GPU_WARP=1` picks the software driver (301-303); `BUI_GPU_MAX_TEXTURE` lowers the
  texture limit so the tiling test can run (320-323). One device per `BuiGpu`, nothing static.
- **Persistent target**: one `B8G8R8A8_UNORM` texture recreated only on size change
  (1386-1414), cleared to opaque black or to transparent in alpha mode. Every present copies the
  whole target into the back buffer (1629-1630) because flip-model back buffers are stale, then
  `Present1` with sync interval 0 and dirty rects when the frame was not full (1632-1648).
  Device removed or reset returns 0 (1651). Resize is `ResizeBuffers` (1567-1574) and forces a
  full present. No occlusion handling. No vsync: the host paces frames.
- **Alpha mode** (143-145, 314-318, 1583-1593): transparent windows use a bitblt `DISCARD` swap
  chain so DWM sees per-pixel alpha; `bui_gpu_read` keeps the alpha byte.
- **One blend state** for all three pipelines: `ONE, INV_SRC_ALPHA` on colour and alpha
  (380-391), premultiplied. No depth, cull none, scissor only for meshes (392-402).
- **Instances reach the shader as a vertex buffer with per-instance step** (347-352: eight
  `float4` attributes); the vertex shader builds the quad from `SV_VertexID` 0..3 and draws
  `DrawInstanced(4, count)` as a triangle strip (1520, 1550). Triangles are a 40-byte vertex
  with a per-vertex clip rect that the pixel shader discards against (354-358; HLSL 396-423).
  Meshes are `BuiMeshVertex` (20 bytes, RGBA8 straight colour) with the hardware scissor and a
  sampler (359-363; HLSL 425-457).
- **Samplers** exist only for meshes (403-414). The quad shader uses `Load` everywhere: texel
  fetch, manual bilinear, no mips. This is what makes CPU parity possible.
- **Uploads**: dynamic buffers through `Map(WRITE_DISCARD)` (1440-1449), textures through
  `UpdateSubresource`. `flush` is called before any write that would change data an earlier
  draw reads (atlas resets at 876, 981, 1167; registry updates 634, 654, 702; clear, present,
  read), so several flushes per frame are normal.
- **Atlases**: shelf packer with 1-px gutters and shelf heights rounded to 4 (199-267); mask
  atlas 2048x2048 R8 at init (432), RGBA atlas 2048x2048 BGRA8 lazily (1175). No eviction: a
  full atlas or map is reset wholesale after a flush and the call retried (875-881,
  1165-1171). Maps are open-addressed with `mix64` (873), 16384 slots for masks, 1024 for images.
- **Big textures** (1215-1365): up to 32, 256 MiB budget, LRU among those unused this frame,
  freed after 120 idle frames or when `bui_image_forgotten` names them. NV12 is an R8 luma plus
  an RG8 chroma texture (1272-1277). Streams update in place (1259-1267, 1322-1325).
- **Slug** (949-1161): curve texture 4096x64 RGBA32F, band texture 4096x64 RG32UI, addressed
  linearly (`i & 4095, i >> 12`); glyph map 8192 slots; bands and sorting in `slug_build`
  (1024-1115).
- **Readback** (1654-1689): staging texture, `CopyResource`, `Map(READ)`, rows top first,
  alpha masked to 0 unless the frame has alpha. BGRA bytes are exactly the raster's
  little-endian `0xAARRGGBB`.
- **Threads**: only `device_init` runs off-thread; every other call is on the thread that draws
  (the kit's main thread on Cocoa).

### 3.2 The shaders

`gpu/shaders/bui_ui.hlsl` (457 lines) has six entry points: `vs_quad`/`ps_quad` (66-80,
222-394), `vs_tri`/`ps_tri` (408-423), `vs_mesh`/`ps_mesh` (444-457). `gpu/shaders/build.sh`
compiles them with **fxc, shader model 4.0**, into `gpu/intern/gpu_d3d11_shaders.h` (125 KB of
`const BYTE` arrays, checked in so Windows builds need no shader compiler; `#include`d at
`gpu_d3d11.c:35`). There is no run-time HLSL compile. The OpenGL backend embeds a **hand
translation to GLSL 330 as C string literals** (`gpu_gl.c:430-840`; `K_SLUG` and the same kind
numbers at 467, 692), so sharing a single shader source between backends was never attempted.

Per-kind semantics that parity depends on (HLSL lines): pixel centre `s = SV_Position.xy`
(224); exact box coverage for RECT (228-233); widget SDF with corner mask, emboss, checker and
outline (234-278); ellipse and capsule line SDFs with `saturate(0.5 - d)` (279-301); MASK and
IMAGE sample with `Load` and manual bilinear (302-357); the NV12 BT.601/709 constants (315-357);
SHADOW smoothstep (358-370); GRADIENT, HSV, SPHERE (371-392); Slug coverage with
**`pow(cov, 1/1.45)`** to match the CPU glyph gamma (312-313), bit tricks via `asuint` (129-137).

### 3.3 OpenGL (`gpu/intern/gpu_gl.c`) as the second reference

It is the same renderer with the handles swapped (header 1-20): a persistent FBO; a GLX context
on the kit's X11 window, or **EGL surfaceless / pbuffer for a NULL handle** (13-19, 1157-1245);
`libGL`, `libEGL`, `libX11` loaded with `dlopen`; the device and context created on a pthread
(1478, 1515-1516, under a process-wide creation lock); swap interval 0 "like the D3D
Present(0)" (1136-1153); present blits the FBO to the window, flipped, then `glXSwapBuffers`
(2575-2600); the damage list is recorded but unused since GLX has no dirty-rect present (2584);
readback with `glReadPixels` as BGRA (2606-2621). The backend-independent helpers
are duplicated verbatim, not shared: `atlas_place` (D3D 230, GL 1566), `batch_for` (574, 1636),
`mix64` (873, 1937), `slug_build` (1024, 2078), `big_sweep` (1286, 2317). A Metal port should
do the same copy rather than refactor the other two (section 6.2 discusses sharing with Vulkan).

### 3.4 The tests a new backend must pass

- **`gpu/tests/test_gpu_parity.c`** (registered as `gpu_parity`, `gpu/tests/CMakeLists.txt:4-9`,
  part of the default `ctest` run). It draws a 480x440 scene of every primitive (89-168: rects,
  frames, round rects, circles, ellipses, lines, triangles, polygon, widgets, widget bases,
  shadow, gradient, HSV, sphere, images bilinear and nearest and 1:1, clipping, text regular and
  bold) plus a textured-mesh band (16-86) on the CPU raster and on a GPU raster attached
  **offscreen with a NULL handle, waiting for the device** (409-410). It runs twice, glyph atlas
  then Slug (407-408). `compare` (191-228): a pixel is bad when any channel differs by more than
  3; pass needs bad at most 0.2 percent of pixels (atlas run), or under 1 percent with gross
  (over 64) under 0.05 percent (Slug run), and the mesh band under 0.5 percent. Then `big_image`
  (269-330) checks an image above the atlas limit, `video_frames` (336-395) checks NV12 streams
  for both matrices, and `big_image(512)` forces tiling through `BUI_GPU_MAX_TEXTURE`.
  **Without a device it prints "no GPU device, skipped" and passes** (410-413), which is what
  macOS CI shows today (`docs/macos-testing.md:245`). `BUI_PARITY_PPM=dir` writes the CPU, GPU
  and difference frames as PPM for inspection (3-4, 211-218): the right artefact to copy back to
  Linux.
- **`tests/gpu_start_test.c`** (`CMakeLists.txt:90-94`, skip code 77): offscreen start on a
  worker thread with pending and poll (29-55), an idle window switching to the GPU with
  `BK_window_set_gpu` (60-80), closing a window from its frame callback, and closing a window
  before its device is ready (125-141). It forces X11 on Linux (147-151); on macOS it would run
  against the Cocoa host and needs a GUI session for the window checks.
- **`tests/window_smoke.c`** prints `gpu 0/1` (`docs/macos-testing.md:94`); on a Mac with the
  backend it should report `gpu 1` when asked.
- **`gpu/tests/test_raster_alpha.c`** (`raster_alpha`): CPU checks of the alpha byte, plus a GPU half
  (`gpu_matches_cpu`, 40-68) that attaches a 16x16 alpha raster offscreen and compares a painted
  frame and a `BUI_raster_clear` of painted pixels with the CPU within 2 levels on all four bytes;
  skipped without a device. This is the test of `bui_gpu_clear` in alpha frames.
- **Rust**: no test turns the GPU on (grep of `bindings/rust/blenderui/tests` finds none);
  `cx.draw` headless tests use the CPU raster (`docs/rust.md:529-545`).

CI runs `ctest` on `macos-15` (Apple silicon) and `macos-15-intel`, `ubuntu-latest` under Xvfb
and `windows-latest` (`.github/workflows/ci.yml:26-60`), and `cargo test -p blenderui` on the
same four (89-106). The macOS job also runs the window smoke test verbosely, "in the runner's
GUI session (or skips, exit 77)" (56-59).

## 4. The Cocoa host today (`kit/intern/kit_window_cocoa.m`, 1,957 lines)

- **Language and memory**: Objective-C ported from Blender's GHOST, manual retain/release,
  compiled with `-fno-objc-arc` (header 1-29; `kit/CMakeLists.txt:138-145`, which links Cocoa,
  CoreGraphics and `objc`; `enable_language(OBJC)` in the top `CMakeLists.txt:18-23`).
  Main thread only (24-28). No deployment target is set in CMake; the docs promise macOS 11
  (`docs/macos-testing.md:30`). `@available` is deliberately avoided because it pulls
  `___isPlatformVersionAtLeast` from clang's runtime, which the Rust-linked npm runtime lacks
  (985-990; `CHANGELOG.md:117-118`): a Metal file must use `respondsToSelector:` checks too.
- **Classes**: `BUIKitNSWindow` (203), `BUIKitView : NSView` (218, flipped, opaque YES at
  286-293), `BUIKitWindowDelegate` (226; resize 592, full screen 599-611, backing change 616,
  focus 622-633, deminiaturize 635), `BUIKitAppDelegate` (233).
- **How CPU frames reach the screen**: `present` (1009-1032) invalidates the raster's damage
  rects, converted from pixels to points, with `setNeedsDisplayInRect:`, then `displayIfNeeded`;
  `drawRect:` (336-388) wraps `BUI_raster_pixels` in a `CGImage` (sRGB colour space, 32-bit
  little-endian, premultiplied-first when the raster has alpha, skip-first otherwise) and draws it
  with copy blending and no interpolation, flipped. AppKit clips to the invalidated rects. For a
  transparent window `invalidateShadow` follows (1030-1032). The view is not explicitly
  layer-backed; nothing sets `wantsLayer` or touches `layer.contents`, so the Metal layer does
  not collide with existing code. **(inferred)** On macOS 10.14 and later AppKit backs such
  views with a layer anyway.
- **Retina**: the kit sees pixels. `win->px` is `backingScaleFactor`, `win->scale` the UI scale
  (equal to `px` unless `BUI_UI_SCALE`), the raster is `w * scale` pixels and the view
  `w * scale / px` points (15-20, 179-190, 1342-1395). `update_size` (1257-1272) reads
  `convertRectToBacking` and renders synchronously during live resize. `on_backing_changed`
  (1274-1288) updates `px`, the UI scale and relayouts when the window lands on another screen.
- **Transparent, frameless, topmost** (`BK_window_wm` 1613-1634, landed upstream in the Nov
  2026 commits `a64f598` and friends, `CHANGELOG.md:34-36`): `topmost` is
  `NSFloatingWindowLevel`; `transparent` sets the raster alpha, `setOpaque:NO` and a clear
  background and forces a full redraw; `override` swaps the style mask to borderless.
- **Run loop and pacing**: a `nextEventMatchingMask` loop (`turn` 1823-1858) with timers
  (1726-1747), `render_due` (1749-1757) and a next-wait computed from timers and
  `next_frame`. Animation frames are paced by `refresh_ms()` (978-1005: ProMotion aware via
  `maximumFramesPerSecond`, else `CGDisplayModeGetRefreshRate`, default 60) in `render_window`
  (1047-1084): the next frame is scheduled one refresh after the current one began. **No
  CVDisplayLink, no CADisplayLink.** Cross-thread wake is a `CFRunLoopSource` plus a posted
  application-defined event (1782-1800).
- **Occlusion**: nothing observes `occlusionState`.
- **GPU hooks**: `BK_window_set_gpu` and `BK_window_gpu` are stubs (1523-1532); `present`
  never calls `BUI_raster_present_native`; `do_render` (1035-1045) never polls.
- **IME and focus**: no `NSTextInputClient` (`docs/macos-testing.md:231-232`; Dither's
  `PORTING.md:196-199`); focus callbacks exist since `de0ce2e` (delegate 622-633), which is newer
  than Dither's pin, so Dither still polls `lsappinfo` (`PORTING.md:165-168`).

### 4.1 The model to copy: how X11 and Win32 hook a backend into a window

- X11 (`kit_window_x11.c`): `gpu_attach` (419-428) builds a `BuiGpuX11Window` and calls
  `BUI_raster_gpu_attach(raster, &target, 0)`; `present` (430-441) calls
  `BUI_raster_present_native(raster, NULL, all)` when the raster is on the GPU and marks the
  window for a full CPU redraw if that lost the device; `do_render` (467-476) polls and forces a
  full frame on switch; the wait loop checks a pending device once per refresh (1147-1149) and an
  idle window switches too (1203-1208); `transparent` recreates the X window and re-attaches
  (994-1006); release before destroy (568, 777).
- Win32 (`kit_window_win32.c`): the same with a timer (`ID_GPU`, 405-410, 883-894), plus a
  `LAYER_GPU` mode for transparent windows that falls back to `UpdateLayeredWindow` when the
  device fails (38-40, 1185-1240).

## 5. The Metal design

### 5.1 File layout

```
gpu/intern/gpu_metal.m          device, queue, pipelines, persistent target, buffers, flush,
                                triangles, meshes, clear, damage, present, read, create/state/free
gpu/intern/gpu_metal_tex.m      mask and RGBA atlases, Slug textures and glyph cache, big and
                                stream textures, registry mesh textures, sweeps
gpu/intern/gpu_metal_intern.h   struct BuiGpu and the functions the two files share
gpu/shaders/bui_ui.metal        the MSL port of bui_ui.hlsl (the source of truth)
gpu/shaders/build_metal.sh      stringifies it into gpu/intern/gpu_metal_shaders.h (checked in)
kit/intern/kit_window_cocoa.m   the host changes (section 5.4)
```

Two Metal files instead of D3D11's one is only so two workers can build it at once (section 6);
the exported symbols are exactly the 18 of `gpu_d3d11.h`. `gpu_metal_intern.h` is private to
the two files. Objective-C with `-fno-objc-arc`, like the host, so one memory model holds across
the kit's Objective-C; ARC per file would also work (open question 1).

**Symbol names and the dispatch layer.** The Vulkan design (`docs/bui-vulkan-renderer.md`,
section 4.2) adds `gpu/intern/gpu_backend.h/.c`: a `BuiGpuOps` table with one entry per contract
function, `struct BuiGpu { const BuiGpuOps *ops; }` as the common prefix of every backend's
private struct, one-line `bui_gpu_*` dispatchers the raster calls, and an X-macro
`BUI_GPU_PREFIX(name)` that renames a backend's definitions to `bui_<name>_*`. Metal fits it
as `bui_metal_*` with a `const BuiGpuOps bui_metal_ops` table, and the Metal `struct BuiGpu` in
`gpu_metal_intern.h` starts with the `ops` pointer. macOS has only one backend, so the layer
adds nothing there functionally, but using it keeps one selection path (`BUI_GPU_BACKEND=metal`
or the default by handle kind: `COCOA` and `NONE` on macOS pick Metal) and one stub story
across the three platforms. If Metal lands **before** the dispatch layer, `gpu_metal.m` defines
the unprefixed `bui_gpu_*` names directly, as `gpu_gl.c` does today, and the Vulkan T0 later
prefixes it with the same one-line include it applies to GL and D3D11 (no logic change). Either
way the files are written against the 18 contract names; only the top-of-file macro differs.

### 5.2 Mapping the contract to Metal

| Contract | D3D11 | Metal |
| --- | --- | --- |
| Device, queue | one `ID3D11Device` per window, created on a worker thread | **one `MTLDevice` and `MTLCommandQueue` per process**, reference-counted in a static, created on the first `bui_gpu_create`'s worker thread; `MTLCreateSystemDefaultDevice` returns the same object anyway, and sharing compiles the library and pipelines once. Per-window state (target, atlases, buffers, layer) stays per `BuiGpu`, as on D3D11. Metal's device, queue and library are thread-safe; command buffers are made on the drawing thread |
| Handle | `HWND`; X11 `BuiGpuX11Window` (untagged `void *`) | the tagged `BuiGpuWindow` the Vulkan design adds to `GPU_raster.h` (section 6.1), with one more kind, `BUI_GPU_WINDOW_COCOA`, whose payload is `struct { void *layer; } cocoa` carrying the host's `CAMetalLayer *`; **NULL handle = offscreen**, render to the persistent target only, present is a no-op that returns 1 (the GL EGL path, `gpu_gl.c:13-14`). If Metal lands before the dispatch layer, the same struct is added by Metal's T0 with only the `NONE` and `COCOA` kinds |
| Shaders | fxc bytecode in a header | MSL source string in a header, compiled on the worker thread with `newLibraryWithSource:options:error:`, `fastMathEnabled = NO` (section 5.3) |
| Pipelines | three shader pairs, three input layouts, one blend state | three `MTLRenderPipelineState`s (quad, tri, mesh), colour attachment `BGRA8Unorm`, blending `.one / .oneMinusSourceAlpha` on RGB and alpha, no depth. Instances: a `MTLVertexDescriptor` with eight `float4` attributes at `stepFunction = perInstance` (or, simpler, bind the instance buffer and index with `instance_id`); the quad from `vertex_id` 0..3 as a triangle strip with `drawPrimitives:vertexStart:vertexCount:4 instanceCount:` |
| Samplers | linear and point clamp, meshes only | two `MTLSamplerState`s, meshes only; the quad shader uses `texture.read` (texel fetch), never `sample` |
| Persistent target | `B8G8R8A8_UNORM` render target, `CopyResource` into the back buffer each present | `MTLTexture` BGRA8Unorm, `storageModePrivate`, usage render target and shader read; present = `nextDrawable`, blit the whole target into `drawable.texture` (layer `framebufferOnly = NO`), `presentDrawable`, commit. Loading with `MTLLoadActionLoad` keeps the previous content, so damage-region redraws work unchanged |
| Clear rect (`bui_gpu_clear`) | `ClearView` on a rect | a tiny render pass with `MTLLoadActionLoad`, a scissor rect, and one RECT instance drawn with a "replace" pipeline (blend off, colour 0); or the same quad pipeline with blending disabled. Needed only in alpha frames |
| Dynamic buffers | `Map(WRITE_DISCARD)` renames implicitly | a ring of three slots per buffer kind (instances, tri vertices, mesh vertices, mesh indices), `MTLResourceStorageModeShared`, grown on demand; the command buffer retains what it references, so a slot is reused only after its command buffer completed (a `dispatch_semaphore` of 3, signalled in `addCompletedHandler`) |
| Texture uploads | `UpdateSubresource`, ordered | **blit encoder copies from a shared staging buffer** (`copyFromBuffer:toTexture:`), so uploads are ordered with the draws recorded before them. Immutable big images may use `replaceRegion` once at creation. Textures are `storageModePrivate`, which also sidesteps `MTLStorageModeManaged` synchronisation on Intel |
| `flush` | upload, set state, walk batches, draw | end the open render encoder (uploads need a blit encoder between draws); one `MTLCommandBuffer` per present or read. Each batch: set pipeline, bind textures (mask atlas, RGBA atlas or big texture, curves, bands, chroma, mesh texture), set scissor for meshes, draw |
| Present | `Present1(0, 0, dirty rects)` | `presentDrawable`; dirty rects have no equivalent (the compositor reads the whole drawable). `displaySyncEnabled` and `presentsWithTransaction`: section 5.5 |
| Device loss | `DXGI_ERROR_DEVICE_REMOVED` returns 0 | Metal devices are not lost on macOS; `nextDrawable` returning nil (occluded, timed out, resized to zero) is **not** a loss: skip the present, keep the damage, return 1. Command buffer `error` set (GPU hang, `MTLCommandBufferErrorTimeout`) returns 0 and the raster falls back to the CPU |
| Resize | `ResizeBuffers` when `w, h` change in `bui_gpu_begin` | set `layer.drawableSize = (w, h)` in pixels and recreate the target; the host sets the layer's `frame` in points and `contentsScale = px` (section 5.4) |
| Readback (`bui_gpu_read`) | staging texture, `Map(READ)` | blit the target into a shared `MTLBuffer` (`bytesPerRow = w * 4`), commit, `waitUntilCompleted`, copy rows, mask alpha unless the frame has alpha. BGRA8 bytes are the raster's `0xAARRGGBB` words unchanged |
| Max texture | 16384 at feature level 11, else 8192 | 16384 on every Metal Mac **(knowledge)**; keep the `BUI_GPU_MAX_TEXTURE` override for the tiling test |
| Debug | `BUI_GPU_DEBUG`, `BUI_GPU_WARP` | `BUI_GPU_DEBUG=1` prints the device name and failure reasons; there is no WARP: CI relies on the runner's device (section 7) |

Formats: mask atlas `MTLPixelFormatR8Unorm`; RGBA atlas and big ARGB `BGRA8Unorm`
(premultiplied `0xAARRGGBB` in memory is B, G, R, A); NV12 luma `R8Unorm`, chroma `RG8Unorm`;
registry mesh textures `RGBA8Unorm` (bytes R, G, B, A, straight alpha, `GPU_raster.h:222-235`);
Slug curves `RGBA32Float`, bands `RG32Uint`. Coordinates: the HLSL vertex shader already maps
y-down pixels to NDC with a flip (`bui_ui.hlsl:66-80`); Metal's NDC and texture origin match
D3D's, so the vertex math and all `Load` addressing transfer unchanged, no y-flip anywhere
(unlike GL, which blits flipped at present).

Colour: the CPU path tags its `CGImage` as sRGB (`kit_window_cocoa.m:265-272, 367`). Set
`layer.colorspace` to sRGB too, or on a P3 display the GPU and CPU frames would be composited
differently **(inferred)**. No EDR.

Multi-window: one layer, target and atlas set per window, one device and queue per process.
Each window's `present` encodes its own command buffer; nothing is shared besides the device,
queue, library and pipelines.

Apple silicon and Intel: the API is identical. Intel Macs with two GPUs may switch between them;
`MTLCreateSystemDefaultDevice` returns the active one and the WindowServer copies across GPUs
if needed **(knowledge)**. Private textures plus shared staging buffers avoid the `Managed`
storage mode, which only exists on Intel. No `MTLGPUFamily` checks are needed: everything here
is Metal 1 feature level.

Minimum macOS: 11, as today. `CAMetalLayer.allowsNextDrawableTimeout`,
`maximumDrawableCount`, `displaySyncEnabled`, `presentsWithTransaction`, `colorspace` are all
10.13 or older APIs. `MTLCompileOptions.fastMathEnabled` is deprecated in macOS 15 for
`mathMode` but still works; use it without `@available` (section 4, first bullet).

### 5.3 Shader plan

**Hand-port the HLSL to MSL** (`gpu/shaders/bui_ui.metal`, about 500 lines), as the GL backend
hand-ported it to GLSL. The kinds, instance layout, constant buffer (`float2 to_ndc`) and texture
slots map one to one; the differences are mechanical: `[[position]]` instead of `SV_Position`,
`vertex_id` / `instance_id`, `texture2d<float, access::read>` plus `.read()` for `Load`,
`texture2d<uint>` for the band texture, `as_type<uint>` for `asuint`, `[[flat]]` for
`nointerpolation`, `discard_fragment()`, `saturate` and `smoothstep` as is. Keep `float`
everywhere (no `half`), and keep the `pow(cov, 1/1.45)` and NV12 constants verbatim.

**Compile at run time**, on the device worker thread, with `newLibraryWithSource:options:error:`
and `fastMathEnabled = NO`. Reasons: a precompiled `.metallib` needs the Metal compiler
(`xcrun metal`), which is not in the Command Line Tools and would break `cargo build` for every
BUI user on a Mac without the full Xcode toolchain, including the crates.io package built from
vendored sources (`ci.yml:111-115`) and Dither's own macOS CI; the OS caches compiled Metal
libraries per application, so the cost is paid once per machine and build **(knowledge)**.
Measure the first-run compile on the MacBook; if it is above about 200 ms it only delays the
CPU-to-GPU switch, which the kit already tolerates (first frames are on the CPU by design).
A later, optional step can check in a `.metallib` built on a Mac the way
`gpu_d3d11_shaders.h` is checked in, with the source compile as the fallback.

The source lives in `gpu/shaders/bui_ui.metal` so it is editable and diffable against the HLSL,
and `build_metal.sh` turns it into a string header (`gpu_metal_shaders.h`) that `gpu_metal.m`
includes; the header is checked in like the D3D11 one. Sharing one source between HLSL and MSL
through a preprocessor layer was rejected: the three dialects differ in texture syntax, entry
point attributes and integer bit casts, and the GL backend already set the precedent of a
per-backend copy.

### 5.4 Cocoa host changes (`kit_window_cocoa.m`)

1. **Make the view layer-backed, then add a `CAMetalLayer` sublayer.** Set
   `[view setWantsLayer:YES]` explicitly in `BK_window_new` (nothing does today, section 4;
   that AppKit backs the view with a layer anyway is only inferred). The sublayer is created in
   a new `gpu_attach(win)` and passed to `BUI_raster_gpu_attach` in a `BuiGpuWindow` of kind
   `BUI_GPU_WINDOW_COCOA`. The view keeps drawing CPU frames through `drawRect:` into its own
   backing layer, so the first frames, failure and device fallback need no view swap. This
   is the one assumption the CPU-fallback story rests on and it needs a Mac to confirm
   (section 7.4): a layer-backed `BUIKitView` must still receive `drawRect:` and show the CPU
   frame, both before the sublayer exists and after it is removed. The host owns the layer: `frame` = view bounds
   in points, `contentsScale = win->px`, `opaque = !BUI_raster_alpha`, `pixelFormat` BGRA8,
   `autoresizingMask` width and height; it is added when the device switches over
   (`BUI_raster_gpu_poll` returned 1) and removed when the raster leaves GPU mode. The backend
   sets `device`, `drawableSize`, `framebufferOnly = NO`, `maximumDrawableCount = 2`. The
   view's `isOpaque` is hard-coded YES today (291-294), even for transparent windows; make it and
   the layer's `opaque` follow the raster's alpha. About 60 lines.
2. **`drawRect:` in GPU mode must not touch `BUI_raster_pixels`** (it would trigger a
   synchronous readback, `gpu_raster.c:464-476`): when `BUI_raster_is_gpu`, clear the dirty rect
   (alpha) or fill the background colour and return. One `setNeedsDisplay:YES` on switch-over
   clears the stale CPU frame beneath the Metal layer, which matters for transparent windows.
   About 15 lines.
3. **`present`**: when the raster is on the GPU call `BUI_raster_present_native(raster, NULL,
   all)`, as X11 does (`kit_window_x11.c:432-439`); if that dropped the device, remove the layer,
   set `full` and `render_pending`. `invalidateShadow` stays. About 20 lines.
4. **`do_render`**: `BUI_raster_gpu_poll` before `BK_render`, forcing a full frame on switch
   (X11 467-471). **Idle switch**: in `next_wait`, cap the wait at `refresh_ms()` while a device
   is pending, and in `render_due` poll pending windows (X11 1147-1149, 1203-1208). About 25 lines.
5. **`BK_window_set_gpu` / `BK_window_gpu`** (1523-1532): attach or release, report
   `BUI_raster_is_gpu`. Honour `BUI_gpu_set_default` / `BUI_GPU` at `BK_window_new`, the way the
   Linux host documents it (`kit_window_linux.c:5-9`). About 20 lines.
6. **Transparent**: `wm "transparent"` (1619-1628) changes the raster alpha, which the backend
   took at attach, so re-attach as X11 does on a visual change (994-1006): release, set alpha,
   `gpu_attach` again, update `layer.opaque`. About 15 lines.
7. **Resize and backing change**: `update_size` and `on_backing_changed` update the layer's
   `contentsScale`; `drawableSize` follows from `bui_gpu_begin`. During live resize the host
   already renders synchronously (1268-1271): set `presentsWithTransaction = YES` while
   `inLiveResize` so the drawable lands in the same transaction as the new window frame
   (section 5.5). About 20 lines.
8. **Close**: `BUI_raster_gpu_release` before `close_window` tears the view down (X11 568, 777),
   and the layer removed. About 10 lines.
9. **Occlusion** (optional): observe `windowDidChangeOcclusionState` and skip presents while
   not visible; `nextDrawable` returning nil is handled in the backend anyway.

Nothing in the input, clipboard, cursor or timer code changes.

### 5.5 Frame pacing choices

The D3D11 backend presents with sync interval 0 and the Cocoa host paces animation itself at
one refresh per frame (`render_window` 1067-1083). For Metal:

- `displaySyncEnabled = YES` (default): presents line up with vsync; with the host's own pacing
  this adds no stutter but up to one refresh of latency, and `nextDrawable` can block when both
  drawables are in flight. `displaySyncEnabled = NO` mimics D3D11's interval 0: lowest latency,
  no tearing under the compositor **(knowledge)**. Recommendation: start with YES and
  `maximumDrawableCount = 2`; switch to NO only if scrub-drag latency is visibly worse than the
  CPU path. Mark it an env toggle (`BUI_GPU_VSYNC=0`) for the person testing on the Mac.
- `presentsWithTransaction = YES` only during live resize: the present is committed with the
  Core Animation transaction, so the content and the frame change together (no stretched or
  black frames, which the macOS checklist asks testers to watch for,
  `docs/macos-testing.md:164-166`). It costs a CPU wait for the GPU on every such frame, which is
  acceptable while dragging an edge. Keep it NO otherwise.

### 5.6 Build integration

- `gpu/CMakeLists.txt`: a new branch before line 69,
  `elseif(APPLE AND BUI_GPU AND BUI_GPU_METAL)`: `target_sources(bui_gpu PRIVATE
  intern/gpu_metal.m intern/gpu_metal_tex.m)`, `-fno-objc-arc` on both, `BUI_GPU_METAL=1`,
  `target_link_libraries(bui_gpu PUBLIC "-framework Metal" "-framework QuartzCore"
  "-framework Foundation")`. With the dispatch layer, `intern/gpu_backend.c` is compiled
  whenever `BUI_GPU` is on (the Vulkan T0 adds that line; it is platform-independent). The
  top-level `enable_language(OBJC)` already exists (18-23).
- `gpu/intern/gpu_d3d11.c:1693`: the stub guard gains `&& !defined(BUI_GPU_METAL)` (the Vulkan
  T0 adds `&& !defined(BUI_GPU_VK)` to the same line). `gpu_gl.c` is untouched (it is not
  compiled on Apple).
- `kit/CMakeLists.txt:145`: add QuartzCore to the kit's frameworks, and `BUI_GPU_METAL` to the
  kit's compile definitions, when `BUI_GPU AND BUI_GPU_METAL`. The host's Metal code in
  `kit_window_cocoa.m` (the `CAMetalLayer` import, `gpu_attach`, the GPU branches of `present`
  and `drawRect:`) sits under `#ifdef BUI_GPU_METAL`; with `metal` off the host compiles as
  today, links no QuartzCore, and `BK_window_set_gpu` stays a no-op. (The X11 and Win32 hosts
  need no such guard: they call `BUI_raster_gpu_attach` unconditionally and rely on the stub
  backend returning NULL; the Cocoa host needs one only because the layer code imports
  QuartzCore.)
- `blenderui-sys/build.rs:102-117`: when `CARGO_FEATURE_METAL` is set on macOS, emit
  `cargo:rustc-link-lib=framework=Metal` and `framework=QuartzCore` (QuartzCore covers both the
  backend's and the host's `CAMetalLayer` use). These frameworks ship with every macOS 11, like
  the AVFoundation trio. The `metal` cargo feature is in `default`, so Dither and other users
  get it unless they opt out.
- `features.json`: mirror the Vulkan row: `{"name": "metal", "option": "BUI_GPU_METAL",
  "default": true, "group": "rendering", "requires": ["gpu"], "doc": "GPU renderer on
  Metal (macOS)"}`, plus `metal = []` in both Rust `Cargo.toml` feature lists and their
  `default` (`build.rs:44-50` asserts every row is listed; `blenderui/tests/features.rs` checks
  the forwarding), and the name in `bindings/node/features.js`. Update the `gpu` doc string at
  line 15 to name Metal. Off, the macOS build keeps the stub, as today (open question 6).
- `bindings/rust/scripts/vendor_c.py:25-28` copies the whole `gpu/` directory except `gpu/tests`
  and Python files into `csrc/` for the crates.io package, and its source check already accepts
  `.m` files (41-60), so the new files and `gpu/shaders/bui_ui.metal` are vendored with no change.
- Docs: `README.md:1157-1200, 2034-2035, 2093`, `docs/macos-testing.md:21-24, 222-224, 245`,
  `ARCHITECTURE.md:90-110`, `website/.../rendering.mdx:137-139` all say there is no Metal.

Binary size: the D3D11 renderer costs 42 KB in a fat-LTO Windows build
(`website/src/content/docs/reference/binary-size.mdx:61`), of which the DXBC blobs are 21,376
bytes (counted in `gpu_d3d11_shaders.h`). A Metal backend with a 16 to 20 KB MSL source string
should land in the same range, under 100 KB; Metal and QuartzCore are system frameworks, so
nothing else is embedded. The deployment target is not set in CMake; BUI's wheels and npm builds
set `MACOSX_DEPLOYMENT_TARGET=11.0` in the environment (`pyproject.toml:82`,
`.github/workflows/release.yml:130`) and Dither's release does the same
(`release.yml:141, 280`); a cargo build from a developer shell gets the SDK default. Non-macOS
builds change by one preprocessor condition and one doc string.

## 6. Implementation plan as parallel tasks

### 6.1 T0, shared scaffolding (lands first; half a day on top of the Vulkan T0)

The Vulkan design's T0 (`docs/bui-vulkan-renderer.md`, sections 4.2 and 7) is the shared
contract commit for both backends: the tagged `BuiGpuWindow` handle in `GPU_raster.h`,
`gpu/intern/gpu_backend.h/.c` (ops table, prefix X-macro, run-time selection by
`BUI_GPU_BACKEND` or handle kind), the prefix include and ops table in `gpu_gl.c` and
`gpu_d3d11.c`, the stub guard, `features.json`, both `Cargo.toml`s, `features.js` and
`gpu/CMakeLists.txt`. **Metal's T0 is the macOS half of that same commit**, about 60 lines:

- `GPU_raster.h`: the `BUI_GPU_WINDOW_COCOA` kind and its `cocoa.layer` payload in
  `BuiGpuWindow`.
- `gpu_backend.c`: the macOS selection (`COCOA` and `NONE` kinds, and `BUI_GPU_BACKEND=metal`,
  pick `bui_metal_ops`; anything else on macOS returns NULL, so the raster stays on the CPU).
- `gpu_d3d11.c:1693`: `&& !defined(BUI_GPU_METAL)` on the stub guard.
- `gpu/CMakeLists.txt`: the `APPLE AND BUI_GPU AND BUI_GPU_METAL` branch (section 5.6).
- `features.json`: the `metal` row; `metal = []` in both `Cargo.toml`s; `features.js`.
- `blenderui-sys/build.rs`: the Metal and QuartzCore frameworks under `CARGO_FEATURE_METAL`.
- `kit/CMakeLists.txt`: QuartzCore and `BUI_GPU_METAL` for the host when the feature is on.
- Empty `gpu/intern/gpu_metal.m`, `gpu_metal_tex.m`, `gpu_metal_intern.h` (the `struct BuiGpu`
  starting with `const BuiGpuOps *ops`, prefixed with `BUI_GPU_PREFIX(metal)`),
  `gpu/shaders/bui_ui.metal`, `build_metal.sh`, with stubs whose `create` returns NULL.

Proves: the macOS CI job still builds and every test still passes or skips as today;
`gpu_parity` on Linux and Windows prints the same numbers after the prefixing.

**Order.** Preferred: one combined T0 (Vulkan's plus the list above), because the two halves
edit the same lines of `gpu/CMakeLists.txt`, `gpu_d3d11.c:1693`, `GPU_raster.h`,
`features.json`, both `Cargo.toml`s and `build.rs`. If the Vulkan T0 lands first, Metal's T0 is
exactly the list above. If Metal must land first, its T0 instead adds `BuiGpuWindow` with only
the `NONE` and `COCOA` kinds, keeps the unprefixed `bui_gpu_*` names in `gpu_metal.m` (as GL
does today), and leaves `gpu_backend.*` to Vulkan's T0, which then prefixes Metal along with GL
and D3D11 and adds the other kinds; nothing in the Metal files changes but the top-of-file
macro. The X11 and Win32 hosts are not touched by Metal in either order.

### 6.2 T1 to T4, in parallel after T0

| Task | Owns | Depends on | Proven by | Size |
| --- | --- | --- | --- | --- |
| **T1 shaders** | `gpu/shaders/bui_ui.metal`, `build_metal.sh`, `gpu/intern/gpu_metal_shaders.h` | T0 | `xcrun metal -c` on a Mac with Xcode, else the run-time compile in T2's offscreen start; then `gpu_parity` once T2 and T3 link | 500 lines, 1 to 2 days |
| **T2 device and frame** | `gpu_metal.m`, `gpu_metal_intern.h` (struct `BuiGpu`, batch, buffer ring): create/state/free, library and pipelines, target, buffer ring, flush, triangles, meshes, clear, damage, present (layer and offscreen), read | T0; T1 for the entry point names; T3 for the texture binds (stub them first) | `gpu_start_test` offscreen start; `gpu_parity` sections that need no atlas (rects, widgets, lines, triangles, meshes with the white texture) | 900 lines, 3 to 4 days |
| **T3 textures** | `gpu_metal_tex.m`: atlases and maps, `bui_gpu_mask`, `bui_gpu_image`, Slug textures and `slug_build`, big and stream textures with the LRU budget, registry mesh textures and sweeps, staging-buffer uploads | T0; agrees with T2 on `gpu_metal_intern.h` (T2 writes it first, in its first hour, from the D3D11 struct) | `gpu_parity` text, images, video and tiling sections; `BUI_PARITY_PPM` diffs | 700 lines, 3 days |
| **T4 Cocoa host** | `kit/intern/kit_window_cocoa.m` only (section 5.4) | T0 (the handle type); can be written and compiled before T2 works, since a NULL device just keeps the CPU path | `gpu_start_test` window checks and `window_smoke` printing `gpu 1` on a Mac with a GUI session; the macOS checklist by hand | 200 lines, 2 days |

Copying the backend-independent 60 percent of `gpu_d3d11.c` into T2 and T3 is deliberate; a
shared `gpu_backend_common.c` for Metal and Vulkan would be cleaner but would also mean touching
the D3D11 and GL files, which is a separate refactor and a bigger collision surface. Decide
before T2 and T3 start (open question 7).

### 6.3 T5, verification and docs (after T2 to T4 land, 1 day)

Owns: `.github/workflows/ci.yml` (a macOS step that runs `ctest -R "gpu_parity|gpu_start"` with
`BUI_GPU_DEBUG=1` and uploads `BUI_PARITY_PPM` artefacts on failure), `docs/macos-testing.md`
(a GPU section in the checklist: `BUI_GPU=1`, `window_smoke` shows `gpu 1`, resize, Retina
switch, transparent window, scrub latency with `BUI_GPU_VSYNC=0`), the README and website lines
listed in section 5.6, a Rust test that opens a window with `gpu: Some(true)` and asserts
`is_gpu()` after a few frames on macOS (skipped without a display). A headless Rust parity test
would first need `BUI_raster_gpu_attach` bound in `blenderui-sys/src/lib.rs`, which binds only the
defaults and the per-window switch today (406-412); the C parity test covers that ground.

### 6.4 What would collide with a Vulkan backend being added at the same time

- **T0** (section 6.1): the same lines in `gpu/CMakeLists.txt`, `gpu_d3d11.c:1693`,
  `GPU_raster.h` (`BuiGpuWindow`), `gpu_backend.c` (selection), `features.json`, both
  `Cargo.toml`s, `features.js`, `build.rs`. Resolved by one combined T0 or by the order rule
  above.
- **`gpu_d3d11.h`**: neither design changes the 18-function contract. The Vulkan open question
  7 (one device for all windows as a contract change) does not arise for Metal: sharing one
  `MTLDevice` and queue per process is internal to the backend, atlases and targets stay per
  `BuiGpu`, and the raster sees the same per-raster API.
- **Hosts**: `kit/intern/kit_window_wayland.c`, `kit_window_linux.*`, `kit_window_x11.c`,
  `kit_window_win32.c` (Vulkan) versus `kit_window_cocoa.m` (Metal): disjoint.
- **Tests**: both would edit `tests/gpu_start_test.c:147-151` (the Vulkan T6 removes the X11
  forcing; Metal needs the test to run against the Cocoa host, which that removal gives it).
  `gpu/tests/test_gpu_parity.c` needs no change for either.
- **Shader sources**: disjoint files (`bui_ui_vk.glsl` versus `bui_ui.metal`), both hand
  ports; if the Vulkan open question 3 later makes `gpu_gl.c` include a shared GLSL file, Metal
  is unaffected.
- **Docs**: `README.md`, `ARCHITECTURE.md`, the website pages: merge by hand, trivial.

## 7. Verification plan

### 7.1 What exists

- **BUI CI** builds and runs `ctest` and `cargo test` on `macos-15` (Apple silicon) and
  `macos-15-intel` on every push and pull request (`ci.yml:26-60, 89-106`), in a GUI session
  good enough for the window smoke test to open a real window (56-59; `docs/macos-testing.md:84`
  says exit 77 means no GUI session, as over plain ssh).
- **Dither CI** (`velddev/miki-ai`) builds and runs `cargo test --workspace` on `macos-latest`
  (`.github/workflows/desktop.yml:31-46, 86-89`), but only on `code-v*` tag
  pushes and manual dispatch, to save Actions minutes (12-16; `PORTING.md:32`). The release
  workflow builds a universal, ad-hoc-signed `Dither Code.app` on `macos-latest` with
  `MACOSX_DEPLOYMENT_TARGET=11.0` (`release.yml:130-176`). Window tests there run on the kit's
  headless host.
- **Dither's own Mac testing** (`PORTING.md:27-28`): `cargo build` and `--demo --screenshot`
  over `ssh macbook` with CMake from a pip venv; and, for task 169, a **scripted on-screen smoke
  test**: the release build run in the Mac's logged-in session with a throwaway HOME, driven by
  System Events and CoreGraphics clicks and checked by screenshots. That recipe is the model for
  checking Metal presentation without a person at the keyboard.
- **Mike's MacBook** is reachable from his Linux PC as `ssh macbook` (macOS 26.5.1, arm64, Command
  Line Tools only, no full Xcode or Homebrew as of 2026-10-21; `docs/IOS-APP.md:165-169`; CMake
  from a pip venv per `PORTING.md:27`). The Command Line Tools are enough for the
  run-time-compiled shader plan. Over plain ssh there is no window-server session, so
  `BK_window_supported` is 0 (`kit_window_cocoa.m:796-809`) and window tests skip; the task-169
  recipe above runs inside the logged-in session instead.
- The parity test is **headless by construction** (NULL handle, section 3.4), so it exercises the
  whole backend except the layer and present without a window.

### 7.2 Metal on GitHub-hosted runners **(knowledge, unverified for this code)**

Apple silicon runners (`macos-14`, `macos-15`) are virtual machines whose Metal device reports as
"Apple Paravirtual device"; `MTLCreateSystemDefaultDevice` returns it and offscreen rendering and
shader compilation work, slowly. Intel runners (`macos-15-intel`, formerly `macos-13`) are
virtual machines without GPU passthrough; whether `MTLCreateSystemDefaultDevice` returns a device
there is not something I could confirm. The first CI run with `BUI_GPU_DEBUG=1` answers it: the
Metal backend prints the device name or "no device", and `gpu_parity` passes or skips. Presenting
through a `CAMetalLayer` in the runner's GUI session probably works, since the window smoke test
already opens windows there, but nothing checks the pixels on screen.

### 7.3 The cheapest reliable loop from a Linux machine

1. **Write here, compile and test there.** `rsync` the BUI worktree to the MacBook, then over
   `ssh macbook`: `cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build
   --parallel && BUI_GPU_DEBUG=1 BUI_PARITY_PPM=/tmp/parity ctest --test-dir build -R
   "gpu_parity|gpu_start" --output-on-failure`. Copy `/tmp/parity/*.ppm` back and view the
   difference images here. A full kit build on the Mac takes a few minutes the first time and
   seconds after. Over ssh the window checks of `gpu_start_test` skip (no GUI session); the
   offscreen ones run.
2. **Rust**: `cargo test -p blenderui` on the Mac confirms nothing regressed for Dither's
   binding; `cargo build` of Dither on the Mac with the bumped pin confirms linking.
3. **CI**: push a branch; `ci.yml` runs the macOS jobs on `macos-15` and `macos-15-intel`.
4. **Scripted on-screen checks in the Mac's logged-in session**, the task-169 way: launch the
   example or Dither with `BUI_GPU=1 BUI_GPU_DEBUG=1`, drive it with System Events and
   CoreGraphics clicks, and compare `screencapture` output against the CPU run of the same
   script. This covers: the window shows the GPU frame at all, Retina sharpness, a transparent
   frameless topmost window compositing over the desktop, resize end states, and that the
   process quits cleanly. Pixel-exact comparison of CPU and GPU screenshots is the on-screen
   parity test.
5. **A person at the Mac** for what a screenshot cannot show, with `docs/macos-testing.md`
   section 5 plus the new GPU items: the window appears and `window_smoke` prints `gpu 1`; resizing by an edge
   shows no black or stretched frames; moving between a Retina and a non-Retina display re-renders
   sharp; a transparent frameless topmost window (the overlay shape Lilypad needs) composites with correct
   alpha and shadow; scrubbing a slider feels as immediate as the CPU path (try
   `BUI_GPU_VSYNC=0`); text looks the same in Slug and atlas modes; a video plays; CPU use at
   idle is zero; nothing leaks across a few hundred resizes and backing changes (Activity
   Monitor).

### 7.4 What cannot be verified without a Mac

Compiling the Objective-C and MSL at all; the parity numbers; anything about `CAMetalLayer`
presentation; that `drawRect:` CPU frames still show once the view is layer-backed, both
without the Metal sublayer and under it after it is removed (section 5.4, step 1); multi-GPU
Intel behaviour; the first-run shader compile time; the Intel runner question in 7.2. Without a person: scrub latency, smoothness during live resize, and the feel of
vsync choices, which screenshots do not capture. A Linux machine can only review the code
against the D3D11 and GL files.

## 8. Open questions for Mike

1. **ARC or manual retain/release** in the new Metal files? The host uses manual, after GHOST.
   Recommendation: manual, for one memory model across the kit's Objective-C.
2. **Run-time MSL compile** (no Xcode dependency; recommended) versus a checked-in `.metallib`
   built on your Mac? The latter can come later as an optimisation.
3. **Vsync**: accept up to one refresh of latency with `displaySyncEnabled = YES`, or match
   D3D11's interval 0? Recommendation: YES to start, an env toggle for testing.
4. **Dither on the GPU by default on macOS**: `gpu_for` already asks for it, so bumping Dither's
   BUI pin after this lands turns it on for every Mac user. Is that wanted on the first release,
   or should Dither opt out until the checklist in 7.3 has been done on a few Macs?
5. **Intel Macs**: worth testing on the `macos-15-intel` runner and on piaoboo's kind of
   hardware, or Apple silicon only for now? The code is the same; the testing is not.
6. **Feature table**: a `metal` row mirroring the Vulkan design's `vulkan` row (recommended, so
   the three backends are listed the same way and each can be turned off alone), or keep Metal
   under the existing `gpu` feature only? The row touches both Rust `Cargo.toml`s and
   `features.js`, which the Vulkan T0 edits too.
7. **Shared backend code**: copy the backend-independent helpers into the Metal files as the GL
   port did, or first factor them out of D3D11 and GL into a common file that Metal and Vulkan
   both use? The refactor is a few hundred lines across two working files and should be its own
   task if chosen.
8. **The dev loop**: is `ssh macbook` available to a worker for the duration, with CMake
   installed there (Homebrew or the cmake.org binary)? Without it, everything waits for CI.
9. **Upstream**: develop on your fork and send it upstream to `ppmpreetham/BUI`, where the
   roadmap lists "The GPU renderer on Metal" (`README.md:2093`)? Doing so would avoid carrying
   it as a fork patch like the `emoji` branch.
