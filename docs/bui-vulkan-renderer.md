# A Vulkan renderer for BUI: scope and design

Research and design, 2026-11-13. Everything here was read in a checkout of
`github.com/velddev/BUI` at upstream `main` commit `d6be039` ("Merge pull request #31 from
concprog/pie-overlay", 2026-11-11). Paths are relative to that checkout. Nothing was built or
run; this is read-only research. Every claim is tagged:

- **[V]** verified by reading the cited lines;
- **[I]** inferred from the code or from general Vulkan / Wayland knowledge, not checked here.

The doc is written for someone implementing the renderer inside the BUI repository. The only
context from outside BUI is the "why" below.

**Why.** Lilypad (a screenshot and screen recording tool for niri on Wayland) wants to move its
UI onto BUI. Its overlay windows are fullscreen, transparent, one per monitor, often 4K. BUI's
Wayland host draws on the CPU and presents through `wl_shm`, which means a full-frame update of a
4K overlay is a 33 MB copy plus a compositor upload every time. BUI's README lists "Vulkan /
WebGPU drawing the same instance stream as Direct3D 11 and OpenGL" as planned
(`README.md:2094`) [V]. This doc scopes that Vulkan backend.

---

## 1. Summary and recommendation

**Feasible, and well bounded.** BUI already has a renderer contract that two backends implement
(`gpu/intern/gpu_d3d11.h`, 18 functions and one 128-byte instance struct), and both backends are
self-contained files of about 2,000 to 2,600 lines whose structure can be copied one section at
a time. A Vulkan backend is a third implementation of that same header, plus a GLSL 450 port of a
shader that already exists twice (HLSL and GLSL 330), plus the Wayland host learning to hand a
`wl_surface` to a GPU renderer, which it does not do today.

**Size.** About 4,500 new lines, of which about 3,200 are the backend itself. Two to three
weeks for one person who knows Vulkan; about one and a half weeks of wall clock with the parallel
split in section 7. The checked-in SPIR-V adds roughly 50 to 80 KB to the source tree and the
binary (the D3D11 bytecode header is 125 KB today) [I].

| Piece | New lines (est.) |
| --- | ---: |
| `gpu/intern/gpu_vk*.c/.h` (loader, device, target, swapchain, pipelines, atlases, Slug, big textures, present, readback) | 3,000 to 3,400 |
| `gpu/shaders/bui_ui_vk.*` GLSL 450 (port of the GLSL 330 strings in `gpu_gl.c`) and the build script | 500 |
| `gpu/intern/gpu_vk_shaders.h` (generated SPIR-V arrays) | generated |
| Backend dispatch (`gpu/intern/gpu_backend.h/.c`, prefix macros in the two existing backends) | 150 |
| `kit/intern/kit_window_wayland.c` GPU present path, `kit_window_linux.c` selection | 250 to 300 |
| `kit/intern/kit_window_x11.c`, `kit_window_win32.c` handle plumbing | 60 |
| CMake, `features.json`, Cargo features, notices, docs | 100 |

**Main risks**, in order:

1. **Wayland presentation semantics** [I]. Vulkan's Wayland WSI (in Mesa and in NVIDIA's driver)
   does its own `wl_surface.attach` and `commit` inside `vkQueuePresentKHR`, on a private event
   queue. The kit's frame pacing (`wl_surface.frame` callbacks requested by the host) and its
   `wl_surface.set_buffer_scale` must be sequenced around that commit. This is standard practice
   for EGL and Vulkan clients, but it is the part that needs a real compositor to prove.
2. **Composite alpha support per driver** [I]. Transparent layer-shell windows need a swapchain
   with `VK_COMPOSITE_ALPHA_PRE_MULTIPLIED_BIT_KHR` (or `INHERIT`). Mesa's Wayland WSI offers
   pre-multiplied; what NVIDIA's offers was not verified. The design falls back to `INHERIT`
   with an alpha format, which on Wayland means "premultiplied by convention".
3. **Two GPU backends on one platform.** Today each platform compiles exactly one backend and
   all three define the same unprefixed `bui_gpu_*` symbols (`gpu/CMakeLists.txt:8-12, 69-76`)
   [V]. Linux would have OpenGL and Vulkan, so a small dispatch layer is needed first. It is
   mechanical (prefix macros), but it touches both existing backends and must land before any
   parallel work.
4. **VRAM per window** [I]. A persistent target plus two or three swapchain images at 4K BGRA is
   100 to 130 MB per window. One overlay per monitor multiplies that. The host should release the
   device when a window is hidden (section 5.1, step 7).
5. **This machine has no Vulkan headers, validation layers or lavapipe installed** (section 8),
   so the headers must be vendored anyway, and validation runs need a package install.

**Recommendation.** Build it to the existing contract, Wayland first, with the dispatch layer
and the shader port landing before everything else. Keep OpenGL as the X11 default and Direct3D
11 as the Windows default until Vulkan passes parity on each; select Vulkan with
`BUI_GPU_BACKEND=vulkan` (new) and make it the default on the Wayland host, which has no other
GPU path. Section 6 gives the honest comparison with the cheaper option (EGL on the existing
OpenGL backend); the short version is that EGL is about a tenth of the work and gives Lilypad the
same frame rate, and that Vulkan's value is one backend for Wayland, X11, Windows and (through
MoltenVK) macOS, plus a shared device across windows.

---

## 2. The renderer contract

BUI has two different "GPU" seams; only one matters here [V]:

- `gpu/include/GPU_backend_sink.h` is the **host-facing sink** (`BuiGpuSink`: `triangles`,
  `lines`, `points`, `text` callbacks) fed by the null backend `gpu/intern/gpu_null.c`. It is for
  embedding BUI in Qt, SVG recorders and the like (`INTEGRATION.md:15-16`). The kit does not draw
  through it. Ignore it.
- `gpu/intern/gpu_d3d11.h` is the **renderer contract**. Despite the name it is the private
  interface between the software raster `gpu/intern/gpu_raster.c` and whichever GPU backend is
  compiled in. Both `gpu_d3d11.c` and `gpu_gl.c` implement every function in it.

### 2.1 How a raster uses a backend [V]

`BuiRaster` (`gpu_raster.c:31-38`) holds `BuiGpu *gpu`, `BuiGpu *gpu_pending`, `gpu_switched`,
`alpha` (0 or `0xFF000000`) and a `scratch` raster. In GPU mode every `BUI_raster_*` drawing call
performs the same clip test as the CPU path and then records one `BuiGpuInst` instead of
touching pixels (`ARCHITECTURE.md:144-148`; the `if (r->gpu)` branches at `gpu_raster.c:553,
644, 742, 807, 865, 964, 1098, 1570, 1893, 2384, 2885`).

Lifecycle (`gpu_raster.c:284-354`):

1. `BUI_raster_gpu_attach(r, window_handle, wait)` calls `bui_gpu_create(handle, r->alpha != 0)`
   and stores the result in `gpu_pending`. With `wait` it blocks on `bui_gpu_state(g, 1)` and
   polls at once.
2. `BUI_raster_gpu_poll(r)`: when `bui_gpu_state(g, 0)` turns 1, the pending device becomes
   `r->gpu`, the CPU frame is dropped (`raster_alloc`, `gpu_raster.c:142-157`: `pix` and `prev`
   become NULL), `bui_gpu_begin(g, w, h)` is called, and `gpu_switched` makes poll return 1 so the
   host redraws the whole window. State -1 frees the pending device and stays on the CPU.
3. Every frame: `BUI_raster_begin_frame` calls `bui_gpu_begin(g, w, h)` (`:227-236`); drawing
   records instances; `BUI_raster_end_frame` or `_end_frame_region` calls `bui_gpu_damage`
   (`:407-412`, `:1649-1652`); the host calls `BUI_raster_present_native(r, NULL, full)` which
   calls `bui_gpu_present(g, full)` and, if that returns 0, `gpu_drop` (`:346-354`, `:4477-4486`):
   the device is freed, a CPU frame is allocated, `gpu_switched` is set, and the host sees
   `BUI_raster_is_gpu` turn 0 and redraws everything on the CPU.
4. `BUI_raster_pixels` on a GPU raster calls `bui_gpu_read` into a lazily allocated buffer
   (`:464-476`): tests, screenshots and the Wayland host's shm copy use it.
5. `BUI_raster_gpu_release` frees pending and live devices and zeroes `w, h` so the next frame
   allocates a CPU frame (`:325-334`). Hosts call it before destroying the native window.

Alpha is decided before attach: `BUI_raster_set_alpha` must precede `BUI_raster_gpu_attach`
because `bui_gpu_create` takes `alpha` as a creation parameter (`GPU_raster.h:56-61`,
`gpu_d3d11.h:46-48`). Changing it later means release and re-attach (the Win32 and X11 hosts do
exactly that, `kit_window_win32.c:1191-1218`, `kit_window_x11.c:995-1003`).

### 2.2 The functions a backend implements [V]

All in `gpu/intern/gpu_d3d11.h:42-139`. `BuiGpu` is opaque to the raster.

| Function | What it must do |
| --- | --- |
| `BuiGpu *bui_gpu_create(void *handle, int alpha)` | Start creating a device on a worker thread; return NULL only when the API is unavailable. `handle` NULL means offscreen (tests, headless readback). `alpha` 1: frames keep premultiplied alpha, target starts transparent, the window shows per-pixel alpha. |
| `int bui_gpu_state(g, wait)` | 0 pending, 1 ready, -1 failed; never 0 when `wait`. |
| `void bui_gpu_free(g)` | Join the worker if still creating, free everything; may be called when the native window is already gone. |
| `void bui_gpu_begin(g, w, h)` | Frame size (may change: resize); sweep caches. |
| `BuiGpuInst *bui_gpu_inst(g, kind, x0, y0, x1, y1)` | Append an instance zeroed except kind and bounds; return a pointer the raster fills in. |
| `int bui_gpu_mask(g, key, gen, mask, w, h, *x, *y)` | Place an 8-bit coverage mask in the R8 atlas, cached by pointer key (NULL: not cached); `gen` invalidates. Return 0 when it cannot be placed. |
| `int bui_gpu_slug_on(g)` | 1 when Slug glyph outlines can be rendered (creates the curve/band textures on first call). |
| `int bui_gpu_slug_glyph(g, face, glyph, gen, bbox, band, loc)` | Upload a glyph's quadratic curves (from `bui_text_glyph_outline`, provided by the raster) and return its box, band transform and band location. |
| `int bui_gpu_image(g, key, argb, w, h, *x, *y)` | Place a premultiplied `0xAARRGGBB` image in the RGBA atlas, cached by key. |
| `int bui_gpu_image_tex(g, key, base, stream, format, px, stride, w, h)` | A texture of its own for images over `BUI_IMAGE_ATLAS_MAX` (2047) and for video frames (NV12 BT.601/709: R8 luma + RG8 chroma). `stream` reuses one texture per stream, updated in place. Return a handle > 0. |
| `int bui_gpu_max_texture(g)` | Largest texture side; the raster tiles bigger images (`gpu_raster.c:1342-1398`). `BUI_GPU_MAX_TEXTURE` lowers it for tests. |
| `BuiGpuInst *bui_gpu_inst_image(g, tex, x0, y0, x1, y1)` | An image instance sampling texture `tex` (0: the atlas), batched by texture. |
| `void bui_gpu_triangles(g, co, col, count, clip)` | Per-vertex-colored triangles with a pixel clip rect (polygons, the sink seam). |
| `void bui_gpu_mesh(g, vtx, n_vtx, idx, idx32, n_idx, ox, oy, tex, nearest, clip)` | Dear ImGui style indexed textured meshes; `tex` is a registry id from `bui_texture_view` / `bui_texture_changes` (shared with the CPU raster, `gpu_d3d11.h:117-131`). Straight-alpha vertex color times texture, premultiplied in the shader. |
| `void bui_gpu_clear(g, x, y, w, h)` | Set a rect of the frame to transparent (alpha frames). |
| `void bui_gpu_damage(g, x, y, w, h)` | Record damage for present; `w <= 0` means everything. |
| `int bui_gpu_present(g, full)` | Draw everything recorded into the persistent target and present. Return 0 on device loss. |
| `int bui_gpu_read(g, dst, w, h)` | Read the frame back as `0x00RRGGBB` rows (or `0xAARRGGBB` premultiplied when `alpha`). 0 when there is no frame yet. |

Supporting functions the backend *calls* (implemented in `gpu_raster.c`): `bui_text_glyph_outline`,
`bui_texture_view`, `bui_texture_changes`, `bui_texture_free_gen`, `bui_image_forgotten`
(`gpu_d3d11.h:73, 117-131`).

### 2.3 The instance stream [V]

```c
/* gpu_d3d11.h:13-40 */
enum { BG_RECT = 0, BG_WIDGET, BG_ELLIPSE, BG_LINE, BG_MASK, BG_IMAGE, BG_SHADOW,
       BG_GRADIENT, BG_HSV, BG_SPHERE, BG_SLUG = 10 };
typedef struct BuiGpuInst {
  float rect[4];
  float bounds[4]; /* x0, y0, x1, y1: pixel box, already clipped */
  float c0[4], c1[4], c2[4], c3[4];
  float p[4]; /* p[0] = kind */
  float uv[4];
} BuiGpuInst; /* 128 bytes */
```

`bounds` is the quad the GPU rasterizes; it is already clipped by the raster, so **no scissor is
needed for instances**. Each kind's parameters live in `rect`, `c0..c3`, `p`, `uv`; the
authoritative list is the pixel shader `gpu/shaders/bui_ui.hlsl:222-394` (and its GLSL twin
`gpu/intern/gpu_gl.c:610-773`). Summary (HLSL lines):

- `K_RECT` (228-233): exact pixel-box coverage of `rect` (x, y, w, h), color `c0`.
- `K_WIDGET` (234-278): Blender's widget base: `p.y` radius, `p.z` inner radius, `p.w` outline
  width, `uv.x` corner mask, `uv.y` flags (`BG_W_SHADE_H`, `BG_W_CHECKER`, `BG_W_LEGACY`,
  `BG_W_INNER`), `uv.z` legacy outline width; `c0/c1` fill gradient, `c2` outline, `c3` emboss.
- `K_ELLIPSE` (279-294): `rect` = cx, cy, rx, ry; `p.y` line width (0: filled).
- `K_LINE` (295-301): `rect` = x0, y0, x1, y1; `p.y` half width.
- `K_MASK` (302-306): glyph run or polygon coverage from the R8 atlas at `uv.xy`.
- `K_SLUG` (307-314): `rect` = pen x, baseline y, pixels per font unit, shear; `c1` band
  transform, `uv` = band base, horizontal band count, vertical band count.
- `K_IMAGE` (315-357): `uv` = source rect in texels, `p.y` opacity, `p.z` nearest, `p.w` NV12
  format (0 RGBA, 1 BT.601, 2 BT.709); samples the atlas or the batch's own texture; manual
  4-tap bilinear with clamping to the source rect.
- `K_SHADOW` (358-370), `K_GRADIENT` (371-375), `K_HSV` (376-382), `K_SPHERE` (383-392).

Every kind returns **premultiplied** color and the one blend state is `ONE, ONE_MINUS_SRC_ALPHA`
for color and alpha (`gpu_d3d11.c:380-391`, `gpu_gl.c:1423-1425`). Pixel coordinates have the
origin top-left; the shader uses the pixel center `SV_Position.xy` / `gl_FragCoord.xy`.

Three pipelines are enough (`gpu_d3d11.c:338-371`, `gpu_gl.c:1352-1354`):

| Pipeline | Vertex input | Draw |
| --- | --- | --- |
| quad | one per-instance binding: 8 x `R32G32B32A32_SFLOAT`, stride 128, instance rate; corners from the vertex index (`vid & 1`, `vid >> 1`) | triangle strip, 4 vertices, `count` instances starting at `first` |
| tri | per vertex: pos float2, color float4 (straight), clip float4 flat; `TriV` is 40 bytes (`gpu_gl.c:912-916`) | triangle list; fragment discards outside clip |
| mesh | `BuiMeshVertex` (`GPU_raster.h:236-240`): pos float2, uv float2, color RGBA8 unorm; 20 bytes, Dear ImGui's layout | indexed, uint32, hardware scissor per batch, sampler linear or nearest |

The only uniform is `to_ndc = 2 / size` (`bui_ui.hlsl:32-36`). Textures the quad shader reads
(`bui_ui.hlsl:38-42`): `mask_tex` R8 (t0), `rgba_tex` BGRA8 atlas or a big image's own texture
(t1), `curve_tex` RGBA32F (t2), `band_tex` RG32UI (t3), `uv_tex` RG8 NV12 chroma (t5); the mesh
shader samples `mesh_tex` (t4) through a sampler. The quad shader uses integer texel loads only,
no sampler.

### 2.4 Batching and the frame loop inside a backend [V]

Both backends keep CPU arrays of instances, triangle vertices, mesh vertices and indices, and a
flat array of `Batch { tri kind (0 quads, 1 triangles, 2 mesh), first, count, img, tex, nearest,
clip[4] }` in submission order (`gpu_gl.c:880-887`, `gpu_d3d11.c:95-102`). A new batch starts
when the kind changes, when an image instance's texture differs from the batch's `img`, or when a
mesh's texture, sampler or clip differs. `flush` uploads the arrays whole, binds the persistent
target and walks the batches. Cache resets (atlas full, `gen` changed) and registry texture
updates **flush mid-frame** so earlier instances keep their atlas placements
(`gpu_gl.c:1945-1951, 2215-2221, 1706`; `gpu_d3d11.c:881-887, 634`).

The render target is persistent across frames (`GL_RGBA8` texture + FBO, `gpu_gl.c:2423-2456`;
`B8G8R8A8_UNORM` render target, `gpu_d3d11.c:1386-1414`), recreated on size change and cleared
to `(0,0,0, alpha ? 0 : 1)`. The kit's damage tracking redraws only dirty regions into it.

Present differs:

- D3D11: `CopyResource(backbuffer, target)` of the whole frame, then `Present1(0, 0, &pp)` with
  the damage list as dirty rects unless `full`, `dmg_full` or the swap chain is fresh
  (`gpu_d3d11.c:1618-1652`). Sync interval 0: no vsync; pacing is the host's. Device loss is
  `DXGI_ERROR_DEVICE_REMOVED/RESET`.
- GL: full-frame `glBlitFramebuffer` (flipped, anchored at the top) plus `glXSwapBuffers`; damage
  rects are collected but **never used**; `full` is ignored; swap interval forced to 0; "device
  loss" is `glGetError() != GL_CONTEXT_LOST` without a robustness context, so effectively never
  (`gpu_gl.c:2404-2416, 2575-2602, 1136-1154`).

Readback: a staging copy of the whole target, converted to `0x00RRGGBB` unless `alpha`
(`gpu_d3d11.c:1654-1689`, `gpu_gl.c:2604-2622`).

### 2.5 Threads and multi-window [V]

The device is created on a worker thread (`gpu_d3d11.c:438-456`, `gpu_gl.c:1478-1498`, with a
process-wide `g_create_lock` in GL) so the first frames draw on the CPU. All recording, flushing
and presenting happen on the thread that calls the raster, in practice the host's event-loop
thread. One `BuiGpu` per window, no sharing: each window has its own context, atlases, Slug
textures and pipelines (`gpu_gl.c:1120, 1192`).

### 2.6 Build-time and run-time selection [V]

- `features.json:15`: `{"name": "gpu", "option": "BUI_GPU", ...}`. `features.cmake` turns every
  row into a CMake option and defines it for targets through `bui_features()`.
  `bindings/rust/blenderui-sys/build.rs:44-53` maps cargo features to those options **and asserts
  that every features.json row is listed in `Cargo.toml` `[features]`**, so a new feature row
  needs matching entries in `bindings/rust/blenderui-sys/Cargo.toml:26` and
  `bindings/rust/blenderui/Cargo.toml:36`. `bindings/node/features.js` reads the same table.
- `gpu/CMakeLists.txt:8-12`: `gpu_null.c`, `gpu_raster.c` and `gpu_d3d11.c` are always compiled.
  `gpu_d3d11.c:18` is `#if defined(_WIN32) && defined(BUI_GPU)`; `:1693` `#elif
  !defined(BUI_GPU_GL)` compiles stubs (create returns NULL) when no backend exists;
  `gpu/CMakeLists.txt:69-76` adds `gpu_gl.c` with `BUI_GPU_GL=1` on non-Apple, non-Windows.
  `gpu_gl.c:23` guards itself with `BUI_GPU_GL && !_WIN32`.
- Run time: `BUI_gpu_default()` (`gpu_raster.c:249-256`) reads `BUI_GPU` or the value set by
  `BUI_gpu_set_default` (Rust `Application::gpu(true)`, `window.rs:261-262, 301-302`); hosts call
  `gpu_attach` at window creation when it is on (`kit_window_x11.c:815-816`,
  `kit_window_win32.c:971-972`) or on `BK_window_set_gpu` (`BK_WINDOW_FUNCS`,
  `kit_window_linux.h:39`). Other knobs: `BUI_GPU_DEBUG`, `BUI_GPU_WARP`, `BUI_GPU_MAX_TEXTURE`,
  `BUI_GPU_EGL`, `BUI_SLUG` (`README.md:1890-1895`).
- The CPU raster is a **peer and the reference**: it draws the same pixels, it is what the window
  shows until the device is ready and after device loss, and the parity test compares against it.

### 2.7 Tests a backend must pass [V]

- `gpu/tests/test_gpu_parity.c` (built as `bui_gpu_parity`, `gpu/tests/CMakeLists.txt:4-9`).
  Headless: `BUI_raster_gpu_attach(gpu, NULL, 1)` (NULL window, wait). Draws one 480x440 scene of
  every primitive (`scene()`, `:87-169`: rects, frames, round rects, circles, ellipses, lines,
  triangles, a polygon, widgets, widget bases with shade/checker, shadow, gradient, HSV circle,
  sphere, images bilinear/nearest/1:1, clipped primitives, two text runs, and the mesh band at
  y >= 360) on the CPU and on the GPU twice (atlas text, then Slug via `BUI_gpu_set_slug`), reads
  both back with `BUI_raster_pixels`, and compares per channel (`compare()`, `:191-230`): pass
  when at most 0.2 % of pixels differ by more than 3/255 (atlas mode), at most 1 % differ by more
  than 3 and 0.05 % by more than 64 (Slug), and at most 0.5 % of the mesh band differs by more
  than 3. Then `big_image(0)` (a 2600x300 image: own texture), `video_frames()` (two NV12 frames
  of one stream, BT.709 and BT.601, the second must replace the first), and `big_image(512)`
  (`BUI_GPU_MAX_TEXTURE=512` forces tiling). It **skips with exit 0 when no device can be
  created**, so a backend that returns NULL passes vacuously. `BUI_PARITY_PPM=dir` writes the
  frames and the diff.
- `gpu/tests/test_raster_alpha.c` (`bui_raster_alpha`): a 16x16 alpha raster on CPU and GPU, a
  transparent clear, translucent and opaque fills, then a second frame that clears a rect over
  painted pixels (`bui_gpu_clear`); every channel within 2.
- `tests/gpu_start_test.c` (`bui_gpu_start_test`, `CMakeLists.txt:89-93`): offscreen device start
  on the worker thread and the poll switch (headless), then an idle window switching to the GPU
  and a window closed from its frame callback (needs a display; `BK_window_*`). Fails on the text
  "failed to create drawable" in the output.
- `tests/window_smoke.c`: opens a window, renders, exits 77 without a display.
- README claims these pass on Linux on Mesa's software OpenGL and on NVIDIA (`README.md:1869`).

---

## 3. The existing GPU backends, read as the spec

Both backends were read in full. Key facts beyond section 2:

**Loading [V].** GL vendors all GL/GLX/EGL/Xlib typedefs and enums (`gpu_gl.c:36-240`) and
`dlopen`s `libX11.so.6`, `libGL.so.1` / `libGLX.so.0`, `libEGL.so.1`, resolving 57 GL entry points
through an `GL_FUNCS(F)` X-macro into a per-device `GLFuncs` table (`:115-178, 242-418`). Nothing
GL is linked; `gpu/CMakeLists.txt:70-75` links only `${CMAKE_DL_LIBS}`. D3D11 `LoadLibrary`s
`d3d11.dll` (`gpu_d3d11.c:291-295`). This is the pattern to copy.

**Shaders [V].** One HLSL source, `gpu/shaders/bui_ui.hlsl` (457 lines, shader model 4.0, six
entry points), compiled by `gpu/shaders/build.sh` with `fxc.exe` into the checked-in
`gpu/intern/gpu_d3d11_shaders.h` (six `const BYTE g_*[]` DXBC arrays, 3,584 lines). The script is
not wired into CMake or CI; builds need no shader compiler. The GL backend embeds a hand-ported
GLSL 330 copy as C strings (`gpu_gl.c:420-841`): the fragment shader is line-for-line the HLSL
with `texelFetch`, `usampler2D` for the band texture and `flat` varyings. The GL vertex shader
does **not** flip y (`gl_Position.y = xy.y * to_ndc.y - 1.0`, `:445`): the FBO is stored top row
first so `gl_FragCoord` equals `SV_Position`, and the present blit flips (`:423-426,
2584-2593`). That is exactly Vulkan's convention (framebuffer origin top-left, NDC y down), so
the GL vertex shader ports to Vulkan unchanged and Vulkan needs no flip at present.

**Alpha [V].** GL asks for an 8-bit alpha `GLXFBConfig` when `alpha` (`:1083-1084`) and clears
the FBO to alpha 0; present blits into the window's 32-bit visual. D3D11 does not use
DirectComposition for alpha: it creates a legacy `DXGI_SWAP_EFFECT_DISCARD` chain with
`DXGI_SCALING_STRETCH` ("as SDL's transparent D3D11 windows") and the Win32 host turns on DWM
blur-behind over the client area so DWM honours the surface alpha (`gpu_d3d11.c:1579-1592`,
`kit_window_win32.c:37-40, 1169-1180`). Opaque windows use `FLIP_SEQUENTIAL` with
`DXGI_ALPHA_MODE_IGNORE`. Target format is `GL_RGBA8` / `B8G8R8A8_UNORM` regardless of alpha.

**Atlases [V].** Mask atlas: 2048x2048 R8, created eagerly; shelf packer (128 shelves, 1 px
gutter, heights rounded to 4, best fit within +25 % + 2); 16,384-slot open-addressed map keyed
by pointer and size; **eviction is a whole-atlas reset** (flush, clear shelves and map) when the
map holds 12,000 entries, when placement fails, or when `gen` changes (`gpu_gl.c:1556-1615,
1937-2003`; `gpu_d3d11.c:199-267, 873-937`). Image atlas: 2048x2048 RGBA8 uploaded as BGRA
(`0xAARRGGBB` words), created lazily on first image, 1,024-slot map, fill limit 700, same reset
policy; `TODO: images larger than the atlas` in both (`gpu_gl.c:2229`, `gpu_d3d11.c:1179`), which
the raster routes around by using `bui_gpu_image_tex` above 2047 px. Big textures: 32 slots,
256 MiB budget, freed after 120 idle frames or when `bui_image_forgotten` names their base; NV12
is an R8 plane plus an RG8 half-size plane; streams update in place (`gpu_gl.c:2263-2402`,
`gpu_d3d11.c:1213-1365`). Registry (mesh) textures are mirrored per device and updated by the
logged rectangles, flushing first (`gpu_gl.c:1665-1770`, `gpu_d3d11.c:603-705`).

**Slug [V].** Two 4096x64 textures, RGBA32F curves (two texels per quadratic curve) and RG32UI
bands, addressed linearly `(i & 4095, i >> 12)`; bump-allocated, reset wholesale when full or
when `gen` changes; a glyph map of 8,192 entries keyed `(face + 1) << 16 | glyph`; `slug_build`
picks 1 to 16 bands and sorts entries by max x or y descending (`gpu_gl.c:2005-2213`,
`gpu_d3d11.c:939-1161`). Requires a 4096-wide texture. The shader is Lengyel's reference (MIT,
`THIRD_PARTY_NOTICES.md:676`).

**Buffers [V].** Instance, triangle, mesh vertex and index buffers are re-uploaded whole each
flush: GL with `glBufferData(GL_STREAM_DRAW)` (orphaning), D3D11 with `Map(WRITE_DISCARD)`,
grown by doubling. GL 3.3 has no base instance, so it re-points the eight attribute pointers per
batch (`gpu_gl.c:2543-2548`); D3D uses `DrawInstanced(4, n, 0, first)`.

**Where the two differ or look unfinished [V].**

- GL ignores damage and `full` at present and never detects device loss (section 2.4).
- GL is X11-only for windows (`BuiGpuX11Window`), with EGL used only offscreen
  (`EGL_MESA_platform_surfaceless`, else `eglGetDisplay(NULL)`, else a GLX pbuffer;
  `gpu_gl.c:1158-1245, 1483-1492`). No Wayland code at all (grep for `wayland` and `wl_` is
  empty).
- D3D11 has no offscreen mode; tests use WARP (`BUI_GPU_WARP`).
- Neither backend has MSAA, sRGB, depth or stencil. No vsync in either.
- Stale comment: `bui_ui.hlsl:4` says 144-byte instances; the struct is 128 bytes.

---

## 4. Design of the Vulkan backend

### 4.1 File layout

```
gpu/extern/vulkan/                 vendored Khronos headers (vulkan_core.h, vk_platform.h,
                                   vulkan_wayland.h, vulkan_xlib.h, vulkan_win32.h)
gpu/shaders/bui_ui_vk.glsl         GLSL 450 source: quad/tri/mesh stages selected by -DSTAGE_*
gpu/shaders/build_vk.sh            glslangValidator -> gpu/intern/gpu_vk_shaders.h (checked in)
gpu/intern/gpu_vk_shaders.h        generated: six const uint32_t g_vk_*[] SPIR-V arrays
gpu/intern/gpu_backend.h/.c        the dispatch layer (section 4.2): BuiGpuOps, handle kinds,
                                   BUI_GPU_BACKEND, fallback order
gpu/intern/gpu_vk.h                private: struct BuiGpu for Vulkan, function table X-macro,
                                   helpers shared by the three .c files below
gpu/intern/gpu_vk.c                loader, instance/device, worker thread, persistent target,
                                   command buffers and sync, clear, present, readback, resize
gpu/intern/gpu_vk_wsi.c            VkSurfaceKHR per host kind, swapchain create/recreate,
                                   composite alpha, present modes, incremental present
gpu/intern/gpu_vk_draw.c           pipelines, descriptor layouts, buffers, recording, batches,
                                   flush
gpu/intern/gpu_vk_tex.c            staging uploads, mask/image atlases, big and NV12 textures,
                                   registry textures, Slug textures
```

Splitting the backend over four files (where GL and D3D11 are one file each) is so that several
people can work at once; the shared `struct BuiGpu` in `gpu_vk.h` is the contract between them
and is written first (section 7).

### 4.2 Backend dispatch (new, must land first)

Today the raster calls unprefixed `bui_gpu_*` and the one compiled backend defines them [V].
With OpenGL and Vulkan both on Linux:

- `gpu_backend.h` declares `typedef struct BuiGpuOps { BuiGpu *(*create)(const BuiGpuWindow *,
  int alpha); int (*state)(BuiGpu *, int); ... } BuiGpuOps;` with one entry per contract
  function, and `struct BuiGpu { const BuiGpuOps *ops; }` as the common prefix every backend's
  private struct starts with.
- `gpu_backend.c` implements the `bui_gpu_*` names the raster calls as one-line dispatches
  (`return g->ops->present(g, full);`). `bui_gpu_create` picks the backend: `BUI_GPU_BACKEND`
  env (`vulkan`, `gl`, `d3d11`), else by handle kind (Wayland: Vulkan only; X11: GL then Vulkan;
  Win32: D3D11 then Vulkan; NULL/offscreen: the platform default then the other), trying the next
  when `create` returns NULL. Failure *after* create (state -1) does not fall through; keep it
  simple, the raster already handles -1.
- The two existing backends get a prefix header: at the top of `gpu_gl.c`, `#define
  bui_gpu_create bui_gl_create` and so on for the 18 names (a `BUI_GPU_PREFIX(gl)` X-macro in
  `gpu_backend.h`), plus a `const BuiGpuOps bui_gl_ops = {...}` table at the bottom. No logic
  changes, so the parity numbers for GL and D3D11 stay identical.
  The 18 names, in the header's order (`gpu_d3d11.h:48-139`; the stub block at
  `gpu_d3d11.c:1693-1867` defines the same 18): `create`, `free`, `state`, `begin`, `inst`,
  `mask`, `slug_on`, `slug_glyph`, `image`, `image_tex`, `max_texture`, `inst_image`,
  `triangles`, `mesh`, `clear`, `damage`, `present`, `read`. The five other declarations in that
  header (`bui_text_glyph_outline`, `bui_texture_view`, `bui_texture_changes`,
  `bui_texture_free_gen`, `bui_image_forgotten`) are implemented by `gpu_raster.c` and *called*
  by backends; they are not part of the ops table and are not prefixed.
- The handle: today `bui_gpu_create(void *handle, ...)` takes an HWND or a `BuiGpuX11Window`
  with no tag (`GPU_raster.h:317-322`) [V]. Add a tagged struct to `GPU_raster.h`:

  ```c
  enum { BUI_GPU_WINDOW_NONE = 0, BUI_GPU_WINDOW_X11, BUI_GPU_WINDOW_WAYLAND, BUI_GPU_WINDOW_WIN32,
         BUI_GPU_WINDOW_COCOA /* the Metal design: an NSView * or CAMetalLayer * */ };
  typedef struct BuiGpuWindow {
    int kind;
    union {
      BuiGpuX11Window x11;                        /* display, window, visual */
      struct { void *display; void *surface; int w, h; } wayland; /* wl_display *, wl_surface *,
                                                                     buffer size in pixels */
      void *hwnd;
    };
  } BuiGpuWindow;
  ```

  and have `BUI_raster_gpu_attach` accept it. The Wayland variant carries the buffer size because
  a Wayland surface has no surface-defined extent (`currentExtent` is `0xFFFFFFFF`) [I] and the
  worker thread creates the swapchain before the first `bui_gpu_begin` arrives; the GL plan
  (`docs/bui-gl-wayland.md`, section 3.1) needs it for `wl_egl_window_create` for the same
  reason. The Metal design uses the same struct and the same
  prefix macro (`bui_metal_*`), adding only the `BUI_GPU_WINDOW_COCOA` kind, so the two backends
  share one dispatch layer. Keeping the old untagged pointer working for the
  X11 host and HWND callers is possible by treating a NULL-kind-less pointer per platform as
  before, but it is cleaner to change the three host call sites (`kit_window_x11.c:425-427`,
  `kit_window_win32.c:408`, and the new Wayland one). This is an open question (section 9).

### 4.3 Loader and headers

- **Load `libvulkan.so.1` at run time** with `dlopen` (`vulkan-1.dll` on Windows,
  `libvulkan.1.dylib` or `libMoltenVK.dylib` on macOS, out of scope here), resolve only
  `vkGetInstanceProcAddr` with `dlsym`, and get every other entry point through
  `vkGetInstanceProcAddr` (global and instance level) and `vkGetDeviceProcAddr` (device level)
  into a per-device function table built by an X-macro, like `GL_FUNCS` in `gpu_gl.c:115-178`
  [V for the pattern]. About 80 functions. No link dependency, which keeps BUI's "nothing GL is
  needed to build or import" property (`gpu/CMakeLists.txt:70-72`, `build.rs:107-110`) [V].
  `volk` (MIT) does the same in about 2,000 lines but pulls in the full prototype set; an
  80-entry X-macro is the house style and smaller. Recommendation: own table.
- **Vendor the Khronos headers** under `gpu/extern/vulkan/` (Apache-2.0 OR MIT; compatible with
  GPL-3.0-or-later; add a row to `THIRD_PARTY_NOTICES.md` through `tools/gen_notices.py`) [I for
  the licence, well known]. Unlike GL, the Vulkan API is far too large to hand-vendor typedefs.
  Define `VK_NO_PROTOTYPES`. `vulkan_wayland.h` needs only `struct wl_display; struct wl_surface;`
  forward declarations; `vulkan_xlib.h` includes `<X11/Xlib.h>`, which BUI already requires at
  build time for the X11 host (`kit/CMakeLists.txt:147-154`) [V]; `vulkan_win32.h` needs
  `<windows.h>`. On this machine `vulkan-headers` is **not** installed (section 8), which is one
  more reason to vendor.
- **Minimum version**: instance and device API 1.1 (universal on Mesa, NVIDIA, AMD, Intel, and
  on MoltenVK). Use only 1.0 core features plus extensions:

  | Extension | Required? | Use |
  | --- | --- | --- |
  | `VK_KHR_surface`, `VK_KHR_swapchain` | yes, for windows | presentation |
  | `VK_KHR_wayland_surface` | Wayland host | `vkCreateWaylandSurfaceKHR(display, surface)` |
  | `VK_KHR_xlib_surface` | X11 host | `vkCreateXlibSurfaceKHR(Display *, Window)`; the host is Xlib, not xcb (`kit_window_x11.c`) [V] |
  | `VK_KHR_win32_surface` | Win32 host | HWND |
  | `VK_KHR_incremental_present` | optional | damage rects to the compositor (Mesa's Wayland WSI maps it to `wl_surface.damage_buffer`) [I] |
  | `VK_EXT_swapchain_maintenance1` | optional, later | swapchain recreation without stalling, present fences |
  | `VK_KHR_dynamic_rendering` | no | not needed; a one-attachment `VkRenderPass` with `loadOp = LOAD` is simpler and works on 1.0 drivers |

  Device features required: none beyond core (no `shaderInt64`, no geometry). The quad pipeline
  uses `firstInstance` in `vkCmdDraw`, which is core for direct draws (only indirect first-instance
  is a feature bit) [I].

### 4.4 Device creation and threads

Copy the GL flow [V for GL]: `bui_vk_create` fills the struct, spawns a worker thread that (under
a process-wide create lock) loads the library once, creates the instance (application info,
required surface extensions for the handle kind, validation layer only when `BUI_GPU_DEBUG=1`
**and** the layer is present), picks a physical device (first discrete GPU that supports the
surface's queue family, else the first that does; `BUI_GPU_DEVICE=n` or a name substring to
override; note `VkLayer_MESA_device_select` is installed here and honours
`MESA_VK_DEVICE_SELECT`), creates one graphics+present queue, a command pool, two fences, the
pipeline layouts and the three pipelines from the embedded SPIR-V, the samplers, and the eager
R8 mask atlas; then stores `state = 1` atomically. Pipeline compilation is the slow part even
from SPIR-V (tens of milliseconds on Mesa, more on a software driver); the raster draws on the
CPU meanwhile, which is the whole point of the worker thread.

Everything else runs on the calling thread. Vulkan has no "current context", so there is no
`make_current` dance; the only rule is one thread at a time per `BuiGpu`, which the raster
already guarantees. One `VkInstance` and one `VkDevice` per `BuiGpu` keeps the contract's
one-device-per-window shape and needs no sharing logic. Sharing one device across windows is a
later optimization (section 6).

### 4.5 Persistent target and render pass

- Target: `VkImage` `B8G8R8A8_UNORM` (matches `0xAARRGGBB` words in memory on little-endian, so
  readback and the image atlas need no swizzle), usage `COLOR_ATTACHMENT | TRANSFER_SRC |
  TRANSFER_DST`, device-local. Recreated when `bui_gpu_begin` reports a new size; cleared to
  `(0,0,0, alpha ? 0 : 1)` with `vkCmdClearColorImage`, `dmg_full = 1`.
- Render pass: one color attachment, `loadOp = LOAD`, `storeOp = STORE`, layout
  `COLOR_ATTACHMENT_OPTIMAL` throughout; one framebuffer. Each `flush` is one command buffer:
  barriers for uploads, `vkCmdBeginRenderPass`, the batches, `vkCmdEndRenderPass`, then
  (present) the copy to the swapchain image.
- `bui_gpu_clear(x, y, w, h)`: inside a render pass use `vkCmdClearAttachments` with the rect;
  outside, `vkCmdClearColorImage` after a barrier to `TRANSFER_DST`. Since the GL and D3D
  backends flush before clearing, do the same: flush, then clear, so order is preserved.
- Sync: two fences and a round-robin of two command buffers (one in flight while the next
  records); `vkQueueSubmit` once per flush. Because the host never renders a window while its
  frame callback is outstanding (`kit_window_wayland.c:1739-1745`) [V], at most one frame is in
  flight per window in practice.

### 4.6 Pipelines, descriptors, buffers

- **Quad pipeline**: vertex input binding 0 with stride 128 and `VK_VERTEX_INPUT_RATE_INSTANCE`,
  eight `R32G32B32A32_SFLOAT` attributes at offsets 0, 16, ..., 112; topology triangle strip;
  no culling; viewport and scissor dynamic (scissor set to the full target); blend
  `ONE, ONE_MINUS_SRC_ALPHA` for color and alpha, write mask all; no depth. Push constant: `vec2
  to_ndc` (8 bytes) in the vertex stage, replacing the D3D constant buffer. Descriptor set 0:
  five `SAMPLED_IMAGE` bindings (mask, rgba, curve, band, uv), read with `texelFetch` in the
  shader so no sampler is needed. `vkCmdDraw(4, count, 0, first)`.
- **Tri pipeline**: binding stride 40, attributes pos `R32G32_SFLOAT`, color
  `R32G32B32A32_SFLOAT`, clip `R32G32B32A32_SFLOAT` (flat); triangle list; same blend; the
  fragment shader discards outside the clip, as today.
- **Mesh pipeline**: binding stride 20 (`BuiMeshVertex`), attributes pos, uv `R32G32_SFLOAT`,
  color `R8G8B8A8_UNORM`; indexed `UINT32`; dynamic scissor from the batch clip; descriptor set
  with one `COMBINED_IMAGE_SAMPLER`; two immutable-sampler variants (linear, nearest) as two
  descriptor set layouts, or one layout with the sampler chosen per set. Simplest: two sets per
  mesh texture, allocated when the texture is first used.
- **Descriptor churn**: the quad set changes only when the batch's `img` changes (a big image or
  video frame). Allocate one set per (atlas state, big texture) pair from a pool that is reset
  when the big-texture table is swept, and cache them in the `BigTex` slot. Pool size: 32 big
  slots + 1 atlas-only set + 2 x 64 mesh sets is plenty. No `VK_EXT_descriptor_indexing`.
- **Buffers**: instance, triangle, mesh vertex and index arrays uploaded whole per flush, as the
  other backends do, into **host-visible, host-coherent** buffers (persistently mapped) that are
  doubled on growth. On discrete GPUs reading vertex data from host memory over PCIe is fine for
  a few hundred KB per frame; a device-local copy through staging is an optimization that can
  come later. Two sets of buffers alternate with the two in-flight command buffers.

### 4.7 Atlases and textures

Same sizes, same packer, same reset policy as GL and D3D11, so the parity test's assumptions
hold [V for those]:

- Mask atlas `R8_UNORM` 2048x2048, image atlas `B8G8R8A8_UNORM` 2048x2048, both `SAMPLED |
  TRANSFER_DST`, device-local, layout `SHADER_READ_ONLY_OPTIMAL` between uploads.
- Uploads go through one host-visible **staging ring buffer** (start at 16 MiB, grow) with
  `vkCmdCopyBufferToImage` recorded into the current command buffer before the render pass, with
  the layout barriers. Mid-frame uploads (atlas resets, registry texture updates) need a flush of
  the pending draws first, as today, which means: end the current render pass, submit, start a
  new command buffer. Keep that exact semantics; it is what makes placements stable.
- Big textures: `B8G8R8A8_UNORM` for ARGB; NV12 as an `R8_UNORM` plane plus an `R8G8_UNORM`
  half-size plane (two images, two descriptors: the shader's `rgba_tex.r` and `uv_tex`), updated
  in place for streams. 32 slots, 256 MiB budget, 120-frame idle sweep, `bui_image_forgotten`
  sweep in `bui_gpu_begin`. Row stride handled with `bufferRowLength` in the copy.
- Registry (mesh) textures: `R8G8B8A8_UNORM` (straight alpha, the shader premultiplies), partial
  updates from `bui_texture_changes` as copy regions.
- Slug: `R32G32B32A32_SFLOAT` 4096x64 and `R32G32_UINT` 4096x64; requires
  `maxImageDimension2D >= 4096` (every real device). Row-wise `vkCmdCopyBufferToImage` from the
  staging ring. Reset policy identical.
- `bui_gpu_max_texture`: `min(maxImageDimension2D, BUI_GPU_MAX_TEXTURE)`.
- Memory: a tiny allocator is enough (one `vkAllocateMemory` per image or buffer; well under the
  4,096-allocation limit for this workload). The Vulkan Memory Allocator is C++ and not needed.

### 4.8 Swapchain, alpha, present modes, damage

- Surface creation per handle kind in `gpu_vk_wsi.c` (section 4.3 table). Offscreen (NULL
  handle): no surface, no swapchain; present just submits and `bui_gpu_read` works.
- Format: `B8G8R8A8_UNORM` with `SRGB_NONLINEAR` colour space (BUI does no sRGB; the GL and D3D
  targets are UNORM) [V for the targets]. If a driver offers only `R8G8B8A8_UNORM`, use it and
  swizzle in the copy (a blit handles it).
- **Composite alpha**: when `alpha`, prefer `PRE_MULTIPLIED`, else `INHERIT`, else fail
  `create` (the raster then stays on the CPU, which still gives a correct transparent window via
  shm). When opaque, prefer `OPAQUE`, else `INHERIT`. On Wayland, Mesa's WSI picks the DRM format
  (`ARGB8888` versus `XRGB8888`) from the composite alpha, and Wayland buffers are premultiplied
  by protocol convention, so `INHERIT` with an alpha format also renders correctly [I]. On X11
  the window's 32-bit visual decides (`kit_window_x11.c:745-764`) [V for the host], and
  compositors treat ARGB visuals as premultiplied [I]. On Windows Vulkan swapchains expose only
  `OPAQUE` (no DirectComposition path), so transparent Win32 windows should stay on D3D11 [I];
  the dispatch order in section 4.2 does that.
- Extent: Wayland reports `currentExtent = 0xFFFFFFFF` (the client decides) [I]; use the size
  from `bui_gpu_begin`, which the host sets to logical size times buffer scale
  (`kit_window_wayland.c:416-428, 1197-1206`) [V]. Recreate the swapchain on size change, on
  `VK_ERROR_OUT_OF_DATE_KHR`, and treat `VK_SUBOPTIMAL_KHR` as success.
- **Present mode**: `MAILBOX` when available, else `FIFO` (always available). The host paces
  frames by `wl_surface.frame` callbacks and never renders with one outstanding, so at most one
  frame is in flight and `FIFO` would rarely block; but `FIFO` on Wayland can block inside
  `vkAcquireNextImageKHR` while a surface is unmapped or occluded [I], and `MAILBOX` never does.
  Image count: `minImageCount` (+1 for mailbox on Mesa, which wants 4 for mailbox) [I]. Keep
  swap interval semantics the same as the other backends: present does not wait for vblank.
- **Present**: `vkAcquireNextImageKHR` (with a semaphore and a fence), barrier the swapchain
  image to `TRANSFER_DST`, `vkCmdCopyImage` the **whole** persistent target (as D3D11 does with
  `CopyResource`; swapchain images have no content guarantee and Vulkan has no buffer age in
  core), barrier to `PRESENT_SRC`, submit with the render-finished semaphore, then
  `vkQueuePresentKHR` with `VkPresentRegionsKHR` listing the damage rects when
  `VK_KHR_incremental_present` is present and not `full`/`dmg_full`. The copy of a 4K BGRA
  image is a device-side 33 MB copy, well under a millisecond on any discrete GPU and a few
  milliseconds on an iGPU [I]; a damage-only copy is possible later with
  `VK_EXT_swapchain_maintenance1` tracking which image holds what, the way the Wayland host's
  two shm buffers do today (`kit_window_wayland.c:322-340`) [V].
- **Readback**: `vkCmdCopyImageToBuffer` into a host-visible buffer, `vkQueueWaitIdle` (it is
  tests and screenshots), then mask to `0x00RRGGBB` unless `alpha`.
- **Device loss**: `VK_ERROR_DEVICE_LOST` or `VK_ERROR_SURFACE_LOST_KHR` from submit, acquire
  or present returns 0 from `present`; the raster drops to the CPU and the host re-attaches
  later (`kit_window_win32.c:886-894` shows the loop) [V]. Treat
  `VK_ERROR_OUT_OF_DATE_KHR` as "recreate and return 1".

### 4.9 Shader plan

- Source: one GLSL 450 file `gpu/shaders/bui_ui_vk.glsl` with the six stages selected by macros
  (`-DSTAGE_VS_QUAD` and so on) so the shared helpers (`sd_box`, `over`, `premul`, Slug) exist
  once; or three `.vert`/`.frag` pairs. The body is the GLSL 330 strings from `gpu_gl.c:420-841`
  with: `#version 450`, `layout(location = n)` on every `in`/`out`, `layout(set = 0, binding =
  n)` on the samplers (`texture2D`/`utexture2D` for `SAMPLED_IMAGE` with `texelFetch`, or
  `sampler2D` with immutable samplers), `layout(push_constant) uniform { vec2 to_ndc; }`,
  `gl_VertexIndex` instead of `gl_VertexID`. The vertex transform stays `xy * to_ndc - 1` (no
  flip, section 3). Because the fragment code is the same text as the GL strings, parity against
  the CPU raster should land at the same numbers as GL (10 of 172,800 pixels per `README.md:1180`)
  [I].
- Compilation: `gpu/shaders/build_vk.sh` runs `glslangValidator -V --target-env vulkan1.1
  -DSTAGE_x -o tmp.spv`, optionally `spirv-opt -O`, then emits `const uint32_t g_vk_x[]` arrays
  into `gpu/intern/gpu_vk_shaders.h` with a short Python or `od` step. **Check the header in**,
  as `build.sh` does for DXBC, so builds and `cargo` users need no shader compiler
  (`gpu/shaders/build.sh:2-3`) [V]. Add a CI check that re-running the script yields no diff.
- One source for everything? Not today. HLSL can target SPIR-V with `dxc -spirv -fvk-invert-y`
  plus `[[vk::binding]]` decorations, which would make `bui_ui.hlsl` serve D3D11 and Vulkan, but
  the GL copy would remain hand-ported, `dxc` is not installed here and `fxc` only exists on
  Windows. The practical route is: Vulkan GLSL now (from the GL strings), and later make
  `gpu_gl.c` `#include` the same `.glsl` text with a `#version 330` prelude so GL and Vulkan share
  one source. The D3D11 copy stays separate.
- Licence: the SPIR-V is a build product of GPL-2.0-or-later source and ships as such; the Slug
  parts stay MIT as noted (`THIRD_PARTY_NOTICES.md:676`) [V].

### 4.10 Build integration

- `features.json`: add `{"name": "vulkan", "option": "BUI_GPU_VULKAN", "default": true,
  "group": "rendering", "requires": ["gpu"], "doc": "GPU renderer on Vulkan (Wayland, X11,
  Windows): libvulkan loaded at run time"}`. `features.cmake:27-40` already enforces `requires`
  [V]. Add `vulkan = []` to both Rust `Cargo.toml` feature lists (the build script asserts it,
  `build.rs:44-50`) [V] and include it in `default`. `bindings/node/features.js` and the
  "runtimes" table need the name too.
- `gpu/CMakeLists.txt`: when `BUI_GPU AND BUI_GPU_VULKAN` on Linux and Windows:
  `target_sources(bui_gpu PRIVATE intern/gpu_backend.c intern/gpu_vk.c intern/gpu_vk_wsi.c
  intern/gpu_vk_draw.c intern/gpu_vk_tex.c)`, `target_compile_definitions(bui_gpu PRIVATE
  BUI_GPU_VK=1)`, `target_include_directories(bui_gpu PRIVATE extern/vulkan)`, link
  `${CMAKE_DL_LIBS}` (already). `gpu_backend.c` is compiled whenever `BUI_GPU` is on, and
  `gpu_d3d11.c:1693`'s stub guard becomes `#elif !defined(BUI_GPU_GL) && !defined(BUI_GPU_VK)`.
  On macOS: off (the Metal design covers it; MoltenVK would be a later `VK_EXT_metal_surface`
  entry in `gpu_vk_wsi.c`).
- Wayland surface kind needs `BUI_WINDOW_WAYLAND` (set by `kit/CMakeLists.txt:159-207` when the
  Wayland headers, `wayland-scanner` and `wayland-protocols` exist) [V]; `gpu_vk_wsi.c` only needs
  the forward declarations, so it compiles the Wayland path unconditionally on Linux.
- Binary size: the `.text` of a backend this size is roughly 100 KB plus 50 to 80 KB of SPIR-V
  [I]; `-ffunction-sections` and gc (`CMakeLists.txt:49-58`) [V] drop it from programs that never
  attach a GPU only if the dispatch table is not referenced, which it is, so count it in.

---

## 5. Windowing changes per host

### 5.1 Wayland (`kit/intern/kit_window_wayland.c`, priority)

What exists [V]: a per-window `struct BKWindow` (`:114-144`) with a `wl_surface`, an xdg or
layer-shell role, two `wl_shm` buffers (`Buf`, `:106-112`; `buf_create` at `:246-277`, format
`ARGB8888` when the raster keeps alpha else `XRGB8888`), the raster at logical size times
`bscale` (`apply_scale`, `:416-428`; integer `preferred_buffer_scale` or `wl_output` scale,
`:1263-1296`; no `wp_fractional_scale`, no `wp_viewporter`; globals bound: `wl_compositor` up to
v6, `wl_shm` v1, `xdg_wm_base` v1, `zwlr_layer_shell_v1` up to v4, `wl_seat` up to v5, `wl_output`
up to v2, `:912-951`), `present()` (`:322-367`) which copies
the raster's damage into a free buffer, sends `wl_surface.damage_buffer` per rect, requests a
`wl_surface.frame` callback, sets the buffer scale, attaches and commits; `render_window()` /
`do_render()` (`:369-414`) which call `BK_render` and present; `turn()` (`:1714-1751`) which polls
the display fd and the wake pipe and renders windows that have `render_pending && !frame_cb`;
`role_create()` (`:1367-1391`) creating the layer surface with output `NULL`; `set_hidden()`
(`:1393-1410`) which detaches and destroys the role; the `"layer"` key which **destroys and
recreates the `wl_surface`** (`:1566-1577`); `"transparent"` which toggles alpha and drops the
buffers (`:1592-1598`); `bk_wl_window_set_gpu` / `_gpu` are no-ops (`:1500-1510`);
`bk_wl_window_handle` returns the `wl_surface` (`:1552-1555`). libwayland comes through Blender's
`wayland_dynload` (`kit/extern/wayland_dynload`, client and cursor only; the `WITH_OPENGL_BACKEND`
EGL part is not present) [V].

Changes, in order:

1. **`kit_window_linux.c:28-39`**: `wants_wayland()` returns false when `BUI_gpu_default()` is
   on, sending GPU sessions to X11 through XWayland. With a Vulkan backend compiled
   (`BUI_GPU_VK`), drop the `!BUI_gpu_default()` term; keep `BUI_WINDOW_BACKEND=x11` as the escape.
   Update the comments at `:1-9` and `kit/CMakeLists.txt:163-165`, and the README table row
   (`README.md:1235`).
2. **`bk_wl_window_set_gpu(win, on)`**: when `on`, `BUI_raster_gpu_attach(win->raster,
   &(BuiGpuWindow){.kind = BUI_GPU_WINDOW_WAYLAND, .wayland = {g.display, win->surface,
   BK_MAX(1, win->w), BK_MAX(1, win->h)}}, 0)`;
   when off, `BUI_raster_gpu_release` and `win->full = 1`. `bk_wl_window_gpu` returns
   `BUI_raster_is_gpu`. Call `set_gpu(win, 1)` from `bk_wl_window_new` when `BUI_gpu_default()`
   (as `kit_window_x11.c:815-816`), after `role_create` and the first configure (the surface
   must exist; the compositor does not need the role for `vkCreateWaylandSurfaceKHR`, but
   Mesa's WSI will not present until the role is configured) [I].
3. **`present()`**: at the top, `if (BUI_raster_is_gpu(win->raster))`: request the frame callback
   (`wl_surface_frame` + listener) and `wl_surface_set_buffer_scale` **before** calling
   `BUI_raster_present_native(win->raster, NULL, all)`, because the backend's
   `vkQueuePresentKHR` performs the attach and commit [I]. Requests on one `wl_display` are
   serialized in call order even across event queues, so the frame request precedes the WSI's
   commit and the callback fires for that frame [I]. Do not touch `bufs`. If present turned the
   raster back to the CPU (device lost), set `full` and `render_pending` as the X11 host does
   (`kit_window_x11.c:433-438`) [V]. Note the WSI's commit also carries any pending surface state
   (scale, input region, opaque region) set by the kit, which is what we want.
4. **`do_render()`**: before `BK_render`, `if (BUI_raster_gpu_poll(win->raster)) win->full = 1`
   (as `kit_window_x11.c:472-474`); only `buf_acquire` when not on the GPU. In `turn()`, poll
   pending devices once per refresh so an idle window switches over (as
   `kit_window_x11.c:1147-1149, 1204-1208`) [V for X11].
5. **Surface lifetime**: `BUI_raster_gpu_release` before `wl_surface_destroy` in the `"layer"`
   branch (`:1566-1577`) and in `close_window`, then re-attach after `surface_create` when the
   window was on the GPU (the `VkSurfaceKHR` holds the old `wl_surface`). Same in `set_hidden`:
   releasing the device when hidden also frees the swapchain's VRAM (risk 4), and `set_hidden(0)`
   re-attaches.
6. **`"transparent"`** (`:1592-1598`): if the raster is on the GPU or pending, release, set
   alpha, re-attach (composite alpha is fixed per swapchain), mirroring
   `kit_window_x11.c:995-1003`. Set alpha **before** the first attach for windows created
   transparent: the Rust side sets `transparent` through `wm` after `BK_window_new`
   (`window_kind.rs`, `BUI_kit.h:746-758`) [V], so the attach in step 2 must happen after the
   window's initial `wm` keys, or step 6 handles it by re-attaching. Re-attaching costs a device
   creation (tens of ms on the worker thread; the CPU draws meanwhile), acceptable.
7. **Scale**: `apply_scale` changes `w, h` and sets `full`; nothing else is needed, the backend
   recreates target and swapchain from `bui_gpu_begin`. When fractional scaling
   (`wp_fractional_scale_v1` + `wp_viewporter`) is added to the host later, the swapchain extent
   is still the pixel size the host computes and the viewport destination is the logical size;
   the backend does not change [I].
8. **Damage**: nothing for the host; the backend passes the raster's damage to the compositor
   through incremental present (section 4.8). `MAX_RECTS 32` (`:54`) does not apply to the GPU
   path; the backend keeps 16 and falls back to full, as D3D11 does.
9. **Pacing** stays the host's: `render_pending && !frame_cb` (`:1739-1745`). Idle cost stays
   zero: no frame callback means no render, no submit. Note `refresh_ms()` is a hard-coded 60 Hz
   (`:205-208`) [V]; it only sets `hold_until` and the frame budget, so a 144 Hz monitor is paced
   by the real callbacks but the animation budget reported to the kit is wrong. Worth fixing in
   T6 from the output's `wl_output.mode` refresh, which the host already receives
   (`output_mode`, `:887-895`).
10. **Threading**: the Wayland WSI dispatches its private event queue inside acquire/present on
    the calling thread; libwayland's `prepare_read` protocol in `turn()` (`:1717-1731`) is
    compatible with that as long as acquire/present are not called between `prepare_read` and
    `read_events`/`cancel_read`, which they are not (renders happen after
    `dispatch_pending`) [I].

Estimated 250 to 300 lines in `kit_window_wayland.c`, 10 in `kit_window_linux.c`.

### 5.2 X11 (`kit/intern/kit_window_x11.c`)

Already GPU-capable through GLX [V]: `gpu_attach` passes `{g_dpy, xid, visualid}`
(`:422-428`), polls pending devices once per refresh, redraws fully on switch, releases before
`XDestroyWindow` (`:568, 777`), and re-attaches when the visual changes for transparency
(`:995-1003`). For Vulkan: wrap the handle in the tagged `BuiGpuWindow` (kind X11) and nothing
else; `vkCreateXlibSurfaceKHR` takes the same `Display *` and `Window`. The 32-bit ARGB visual
gives per-pixel alpha with `INHERIT` composite alpha [I]. The host already calls
`XInitThreads` (`kit_window_x11.c:233`) [V], and the WSI's xcb use goes through the same
connection on the same thread, so no change [I]. Keep GL as the X11 default until Vulkan parity
passes.

### 5.3 Win32 (`kit/intern/kit_window_win32.c`)

`gpu_attach` passes the HWND (`:406-410`); transparent windows use `LAYER_GPU` with D3D11 plus
DWM blur-behind, or `UpdateLayeredWindow` on the CPU (`:37-40, 1191-1227`) [V]. For Vulkan: tag
the handle; dispatch prefers D3D11 on Windows, so Vulkan is reachable only with
`BUI_GPU_BACKEND=vulkan` and only for opaque windows (section 4.8). About 20 lines.

### 5.4 Cocoa

Out of scope (the parallel Metal design). The Vulkan backend's `gpu_vk_wsi.c` would gain a
`VK_EXT_metal_surface` kind for MoltenVK later; `kit_window_cocoa.m:1523-1531` is a no-op today
[V].

---

## 6. Honest comparison with the cheap alternative: EGL on the existing OpenGL backend

What `gpu_gl.c` has today [V]: EGL loading (`:296-308, 358-376`), an EGL context path used only
offscreen with `EGL_MESA_platform_surfaceless` or `eglGetDisplay(NULL)` and a 1x1 pbuffer or
surfaceless context (`:1158-1245`); GLX for windows; a full-frame blit at present; no damage
present, no Wayland code.

What wiring it to a `wl_surface` takes [I, sized from the existing code]:

| Change | Lines |
| --- | ---: |
| `gpu_gl.c`: `dlopen` `libwayland-egl.so.1` (`wl_egl_window_create/resize/destroy`, 3 symbols), `eglGetPlatformDisplayEXT(EGL_PLATFORM_WAYLAND_KHR, wl_display)`, a config with `EGL_ALPHA_SIZE 8` when `alpha`, `eglCreateWindowSurface` on the `wl_egl_window`, `eglSwapInterval(0)`, resize of the `wl_egl_window` in `bui_gpu_begin`, present through `eglSwapBuffersWithDamageKHR/EXT` with the damage rects (also fixes the "damage unused" gap), handle kind | 250 to 300 |
| `kit_window_wayland.c` and `kit_window_linux.c`: exactly the steps of section 5.1 (they are the same for any GPU renderer) | 250 to 300 |
| CMake, notices: none (no new headers if the EGL/Wayland-EGL typedefs are vendored like the rest) | 0 to 20 |

Total about 550 lines, three to five days, versus about 4,500 lines and two to three weeks for
Vulkan. The EGL route also leaves the GL backend's other gaps (no device-loss detection, per-batch
attribute re-pointing) as they are.

What each gives for Lilypad's use (fullscreen transparent overlays, several windows, low latency,
low idle cost) [I unless noted]:

| Need | EGL on `gpu_gl.c` | Vulkan |
| --- | --- | --- |
| Fullscreen 4K transparent overlay | ARGB EGL config, zero-copy dmabuf buffers; same result | same |
| Damage to the compositor | `EGL_KHR_swap_buffers_with_damage` (Mesa and NVIDIA support it) | `VK_KHR_incremental_present` |
| Several windows (one per monitor) | one GL context per window, `make_current` per window per frame (microseconds), atlases duplicated per window | one device per window today; a shared device and shared atlases are a natural later step, not possible in GL without share groups |
| Latency | present on the host's frame callback, no vsync wait in either; identical | identical |
| Idle cost | zero in both (no frame callback, no work) [V for the host's pacing] | zero |
| Memory per window | context + target + 2 to 3 driver buffers; similar | similar; VRAM accounting is explicit |
| Device loss | effectively undetected in GL [V] | detected and handled |
| NVIDIA on Wayland | works through NVIDIA's EGL Wayland library | works |
| Debugging | `MESA_DEBUG`, apitrace | validation layers, RenderDoc |
| Reach | Linux only | Wayland, X11, Windows, macOS via MoltenVK, Android: one backend to replace three |

The frame-rate and memory outcomes for Lilypad are the same either way; the CPU-to-GPU move is
what matters (a damage-limited shm present of a 4K overlay is a 33 MB `memcpy` plus a compositor
texture upload for full-frame changes, roughly 10 to 20 ms on this class of machine [I]; a GPU
present of the same is sub-millisecond). The case for Vulkan is platform unification and the
roadmap item, not Lilypad's numbers. A reasonable sequencing is: do the Wayland host changes of
section 5.1 first (they are shared), prove them with EGL in a week if a GPU path is needed
quickly, and let Vulkan replace GL afterwards; or go straight to Vulkan if the EGL interim is not
worth maintaining.

---

## 7. Implementation plan as parallel tasks

Shared contract pieces that must land first (task 0), then four parallel tracks that never edit
the same file. Sizes are new lines; days are for one person.

**T0: contract (1 to 2 days, 500 lines).** Blocks everything.
- `gpu/include/GPU_raster.h`: `BuiGpuWindow` tagged handle (section 4.2), docs for
  `BUI_GPU_BACKEND` and `BUI_GPU_DEVICE`.
- `gpu/intern/gpu_backend.h/.c`: `BuiGpuOps`, prefix X-macro, dispatch, fallback order.
- `gpu/intern/gpu_gl.c` and `gpu_d3d11.c`: prefix macro include and ops table; the stub guard at
  `gpu_d3d11.c:1693`. No logic changes.
- `gpu/intern/gpu_vk.h`: the `struct BuiGpu` for Vulkan (fields mirror `gpu_gl.c:920-984` plus
  Vulkan handles, the function table X-macro `VK_FUNCS(F)`, the staging ring, the frame ring),
  helper prototypes each track implements. This is the inter-track contract.
- `gpu/extern/vulkan/` headers; `features.json` row; both `Cargo.toml`s; `features.js`;
  `gpu/CMakeLists.txt` block; `gpu/intern/gpu_vk*.c` as empty stubs with `create` returning NULL
  so the tree builds and the parity test still skips.
- `gpu/shaders/build_vk.sh` skeleton and the descriptor/push-constant layout written down as
  comments in `bui_ui_vk.glsl` (binding numbers, locations), so T1 and T3 agree.
- Test: the whole existing test set builds and passes unchanged; `bui_gpu_parity` prints the
  same numbers with `BUI_GPU_BACKEND=gl`.

**T1: shaders (2 days, 500 lines).** Owns `gpu/shaders/bui_ui_vk.glsl`, `build_vk.sh`,
`gpu/intern/gpu_vk_shaders.h`. Depends on T0's layout comments only. Test: `glslangValidator`
and `spirv-val` pass for all six stages; the header regenerates with no diff; a unit check that
the arrays are non-empty and 4-byte aligned.

**T2: device, target, present, readback (4 to 5 days, 1,200 lines).** Owns `gpu_vk.c`.
Depends on T0. Loader, instance/device on the worker thread, state, free, persistent target,
render pass, command buffers, fences, staging ring (the allocation part; T4 uses it), clear,
offscreen present, readback, damage bookkeeping, device-loss returns. Test: `bui_gpu_start_test`
offscreen part passes; `bui_raster_alpha`'s clear path once T3's pipelines exist (until then a
temporary test that clears and reads back a colour).

**T3: pipelines and recording (4 to 5 days, 900 lines).** Owns `gpu_vk_draw.c`. Depends on T0,
T1 (SPIR-V), T2 (device, render pass, staging). Pipelines, layouts, descriptor pools, buffers,
`inst`, `inst_image`, `triangles`, `mesh`, batches, `flush`. Test: `bui_gpu_parity` atlas and
Slug passes (needs T4 for atlases; stub atlases that always reset are enough to start), mesh band
within tolerance.

**T4: textures (3 to 4 days, 800 lines).** Owns `gpu_vk_tex.c`. Depends on T0, T2. Shelf packer
(copy from GL), mask and image atlases, big and NV12 textures with streams and sweeps, registry
textures with partial updates, Slug textures and `slug_build` (copy from GL). Test:
`bui_gpu_parity` `big_image(0)`, `big_image(512)`, `video_frames`; `bui_raster_alpha`.

**T5: swapchain and surfaces (3 days, 600 lines).** Owns `gpu_vk_wsi.c`. Depends on T0, T2.
Surface per kind, capabilities, format and composite alpha choice, present modes, swapchain
create/recreate, acquire, copy, present with regions, out-of-date handling. Test: cannot be
headless; a `tests/gpu_window_vk.c` smoke that opens a window on X11 (XWayland) and on Wayland,
renders 60 frames, resizes, toggles transparency and closes without errors, exit 77 without a
display. Plus a person looking (section 8).

**T6: Wayland host and Linux selection (2 to 3 days, 300 lines).** Owns
`kit/intern/kit_window_wayland.c`, `kit_window_linux.c`, `kit/CMakeLists.txt` comments. Depends
on T0 (handle struct) only, can start day 1. Section 5.1 steps 1 to 10. Test: the existing
`bui_gpu_start_test` idle-window and close-in-frame checks under a Wayland session; today the
test forces `BUI_WINDOW_BACKEND=x11` because `set_gpu` is a no-op on Wayland
(`tests/gpu_start_test.c:147-150`) [V], so that `setenv` goes and the test runs once per host.
Plus the T5 smoke test on Wayland.

**T7: X11 and Win32 handles, docs, notices (1 day, 150 lines).** Owns `kit_window_x11.c`,
`kit_window_win32.c`, `README.md`, `ARCHITECTURE.md`, `THIRD_PARTY_NOTICES.md` via
`tools/gen_notices.py`, the Rust `Application` docs. Depends on T0.

Critical path: T0 (2) then T2 (5) then T3 (5) then parity tuning (2) = about 14 working days of
one person's time on that path; T1, T4, T5, T6 and T7 run alongside on others. One person doing
everything in sequence: 15 to 20 days.

---

## 8. Verification plan

### 8.1 What this machine has (read-only checks, 2026-11-13) [V]

Session: Wayland (`XDG_SESSION_TYPE=wayland`, `WAYLAND_DISPLAY=wayland-1`, `DISPLAY=:0` through
XWayland). GPUs: NVIDIA GeForce RTX 4070 Ti (AD104) and an AMD Radeon 610M (Raphael iGPU).

| Item | State |
| --- | --- |
| Vulkan loader | `vulkan-icd-loader 1.4.363.0-1`, `/usr/lib/libvulkan.so.1.4.363` |
| ICDs | `/usr/share/vulkan/icd.d/radeon_icd.json` (RADV, `vulkan-radeon 26.2.6`, Mesa 26.2.6) and `nvidia_icd.json` (`nvidia-utils 620.70.06`, API 1.4.357) |
| Implicit layers | `VkLayer_MESA_device_select`, `VkLayer_MESA_anti_lag`, MangoHud, `nvidia_layers.json` |
| Vulkan headers (`/usr/include/vulkan`) | **missing** (`vulkan-headers` not installed) |
| Validation layers | **missing** (`vulkan-validation-layers` not installed) |
| `vulkaninfo` | **missing** (`vulkan-tools` not installed) |
| lavapipe (software Vulkan) | **missing** (`vulkan-swrast` not installed) |
| `glslangValidator` / `glslang` | 16.6.0 (`glslang 1:1.4.363.0-1`), `/usr/lib/libglslang.so.16` |
| `glslc` | 2026.4 (`shaderc 2026.4-1`), `libshaderc_shared.so.1` |
| `spirv-opt`, `spirv-val` | SPIRV-Tools v2026.4 |
| `spirv-cross`, `volk`, `ninja` | missing (none needed) |
| `cmake` | 4.4.4 at `~/.local/bin/cmake` (not the distro package); Makefiles generator works |
| C compilers | gcc 16.2.1, clang 23.1.4 |
| Rust | rustc and cargo 1.99.1 |
| `wayland-protocols` | 1.50 (has `fractional-scale`, `viewporter`, `fifo`, `linux-dmabuf`) |
| `libwayland-egl.so.1`, `libEGL.so.1`, `libGL.so.1` | present (for the EGL alternative) |
| Cargo cache | no `ash`/`vulkano` crates (not needed; the backend is C) |

To install for a full local verification (not done): `vulkan-headers` (only if not vendoring),
`vulkan-validation-layers`, `vulkan-tools`, `vulkan-swrast` (lavapipe, for a deterministic
software run of the parity test as CI would do it).

### 8.2 Headless here, no window

With an ICD present, Vulkan needs no display for offscreen work (`vkCreateInstance` without
surface extensions, no `VK_KHR_surface`). So these run as-is, choosing RADV or NVIDIA with
`MESA_VK_DEVICE_SELECT` or the new `BUI_GPU_DEVICE`:

- `bui_gpu_parity` (all five parts), `bui_raster_alpha`, the offscreen check of
  `bui_gpu_start_test`, with `BUI_GPU_BACKEND=vulkan`; and the same with `gl` to confirm T0 did
  not change numbers.
- `BUI_PARITY_PPM=dir` to inspect diffs; compare the Vulkan diff image with GL's.
- Rust headless tests (`App::draw`) with `BUI_GPU=1 BUI_GPU_BACKEND=vulkan`.
- Validation: once `vulkan-validation-layers` is installed, `BUI_GPU_DEBUG=1` enables
  `VK_LAYER_KHRONOS_validation`; the tests must run clean.
- Without a real GPU (CI): `vulkan-swrast` (lavapipe) as `BUI_GPU_WARP` is for D3D11;
  `README.md:1869` already runs GL parity on Mesa's software OpenGL in CI.

### 8.3 Needs a compositor and a person

- Wayland: an opaque toplevel, a transparent toplevel, and a transparent layer-shell surface
  anchored on all edges on the overlay layer, each resized, hidden and shown, scale 1 and 2, on
  niri and on one other compositor (sway or KDE). Check: no protocol errors, per-pixel alpha
  correct, the frame callback pacing holds (idle CPU 0 with the window open), VRAM use per
  window, latency by eye.
- NVIDIA and RADV both, since the composite-alpha and incremental-present support may differ.
- X11 through XWayland: the same windows with `BUI_WINDOW_BACKEND=x11 BUI_GPU_BACKEND=vulkan`.
- Device loss: unplugging is not practical; simulate by returning `VK_ERROR_DEVICE_LOST` from a
  debug hook and check the CPU takeover redraws the window.
- `bui_gpu_start_test` window parts and `bui_window_smoke` on both hosts.

---

## 9. Open questions for Mike

1. **Handle struct.** Change `BUI_raster_gpu_attach` to a tagged `BuiGpuWindow` (clean, three
   host call sites to update, Python/other bindings unaffected since they never pass handles), or
   keep `void *` and add a side channel? Recommendation: the tagged struct.
2. **Dispatch layer.** Agree to prefixing the existing backends (`bui_gl_*`, `bui_d3d11_*`) and a
   `BuiGpuOps` table, with `BUI_GPU_BACKEND` selecting at run time? Alternative: build-time only
   (Vulkan replaces GL on Linux), which drops the mature GL path and the fallback.
3. **Shader source of truth.** Vulkan GLSL ported from the GL strings now, with a follow-up to
   make `gpu_gl.c` include the same file? Or `dxc -spirv` from the HLSL to pair Vulkan with
   D3D11? Recommendation: GLSL from the GL strings.
4. **Headers.** Vendor Khronos `vulkan_core.h` and the three platform headers (about 700 KB of
   source), or require `vulkan-headers` at build time (breaks the "builds anywhere" property and
   the Rust crate's vendored `csrc/`)? Recommendation: vendor.
5. **Defaults.** Make Vulkan the Wayland default immediately (it is the only GPU path there) and
   keep GL on X11 and D3D11 on Windows until parity is proven? Recommendation: yes.
6. **Present mode and VRAM.** Mailbox (never blocks, 3 to 4 images) versus FIFO (2 images, can
   block in acquire); and should hidden windows release the device to free VRAM (adds a device
   re-creation on show)? Recommendation: mailbox if available, release when hidden.
7. **One device for all windows** (shared atlases, one queue) is a contract change: `bui_gpu_*`
   is per raster today. Worth doing in the first version, or later?
8. **EGL interim.** Is a one-week EGL-on-Wayland step (section 6) wanted before Vulkan, given the
   Wayland host changes are shared, or go straight to Vulkan?
9. **Fractional scale** is a host feature, not a renderer one, and is missing on Wayland
   (section 5.1, step 7). Should the Wayland host track (`wp_fractional_scale_v1`,
   `wp_viewporter`) be scheduled with T6, since it edits the same file?
