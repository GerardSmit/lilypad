# BUI's OpenGL renderer on Wayland surfaces through EGL: implementation plan

Written 2026-11-13 against a checkout of `github.com/velddev/BUI` at upstream `main` commit
`d6be039`. Paths are relative to that checkout. Read-only research; nothing was built or run.
Tags: **[V]** verified by reading the cited lines; **[I]** inferred from the code or from EGL and
Wayland knowledge, not checked here.

This is the "cheap path" of `docs/bui-vulkan-renderer.md` section 6, expanded into a plan of its
own. The Vulkan doc's handle struct and dispatch layer are reused where they help, and nothing
here conflicts with doing Vulkan later.

---

## 1. Summary

**What changes.** BUI's OpenGL 3.3 backend (`gpu/intern/gpu_gl.c`) learns to draw into a
Wayland `wl_surface` through `libwayland-egl` and EGL's Wayland platform, presenting with
`eglSwapBuffersWithDamage`. The Wayland window host (`kit/intern/kit_window_wayland.c`) learns
to attach a GPU renderer to its surface, present through it, and release it around surface
destruction, exactly as the X11 host does with GLX today. The Linux host selector
(`kit/intern/kit_window_linux.c`) stops sending GPU sessions to X11 through XWayland. The
offscreen EGL path, the GLX path, the shaders, atlases and the parity tests are untouched.

**Size.** About 550 lines: 250 to 300 in `gpu_gl.c`, 250 to 300 in the Wayland host, 10 in the
selector, 20 in `GPU_raster.h` for the window handle, a few comment and README lines. Three to
five days for one person; the host and backend halves can be done by two people in parallel
after a half-day shared piece (section 5).

**Risks.**

1. **Sequencing the host's frame callback and buffer scale around EGL's commit** [I]. Mesa's and
   NVIDIA's EGL Wayland platforms attach and commit the surface inside `eglSwapBuffers`. The host
   must request `wl_surface.frame` and set `wl_surface.set_buffer_scale` before calling present,
   so they ride that commit. Standard practice for EGL clients, but it is the part that needs a
   compositor to prove.
2. **EGL work on the device worker thread** [I]. `gpu_gl.c` creates the context on a worker
   thread while the host's event loop owns the `wl_display`. EGL's Wayland platform uses its own
   event queue, which libwayland supports across threads, and the X11 path already does the same
   with Xlib. Low risk, but if it misbehaves the fallback is to create the window surface on the
   event thread at first present (section 3.9).
3. **Transparent surfaces need an alpha EGL config** [I]. With Mesa an 8-bit alpha config yields
   `ARGB8888` buffers that the compositor reads as premultiplied, which is what BUI's frame is.
   NVIDIA's `egl-wayland` is installed here (1.1.24) and should behave the same; unverified.
4. **The GL backend has no real device-loss detection** [V] (`gpu_gl.c:2601`), so a mid-session
   failure shows as a stuck window rather than a CPU takeover unless present learns to return 0
   on `eglSwapBuffers` failure (section 3.8).
5. **Hidden overlay windows keep their EGL buffers** unless the host releases the device when a
   window is hidden (section 4, step 6). At 4K that is two or three 33 MB buffers per window [I].

---

## 2. What exists

### 2.1 How `gpu_gl.c` makes its context today [V]

The backend implements the 18-function contract of `gpu/intern/gpu_d3d11.h` (see the Vulkan doc,
section 2). Its context code:

- **Loading**: `open_lib` (`gpu_gl.c:261-270`) `dlopen`s with `RTLD_NOW | RTLD_LOCAL`;
  `x11_load` (`:323-337`, `libX11.so.6`), `glx_load` (`:339-356`, `libGL.so.1`, `libGL.so`,
  `libGLX.so.0`), `egl_load` (`:358-376`, `libEGL.so.1`, `libEGL.so`, then `libOpenGL.so.0` /
  `libGL.so.1` as `g_libgl` for GL entry points). The symbol lists are X-macros: `GLX_FUNCS`
  (`:282-294`), `EGL_FUNCS` (`:296-308`: `eglGetProcAddress, eglGetDisplay, eglInitialize,
  eglBindAPI, eglChooseConfig, eglCreateContext, eglDestroyContext, eglMakeCurrent,
  eglGetCurrentContext, eglCreatePbufferSurface, eglDestroySurface, eglQueryString`). GL entry
  points are resolved per device into `g->f` by `get_proc` (`:1012-1025`: `glXGetProcAddressARB`
  or `eglGetProcAddress`, then `dlsym(g_libgl)`).
- **Per-device state** (`struct BuiGpu`, `:920-984`): `host_dpy`, `host_win`, `host_visual`,
  `alpha`; `api` (`API_GLX = 1`, `API_EGL = 2`, `:918`), `xdpy`, `own_xdpy`, `draw`, `pbuf`,
  `onscreen`, `glx`, `edpy`, `egl`, `esurf`, `f`; then the GL objects, atlases, Slug, CPU arrays,
  batches and `dmg[16][4]`, `n_dmg`, `dmg_full`.
- **GLX window path** `glx_create(g, dpy, window)` (`:1039-1155`): needs GLX 1.3 and
  `GLX_ARB_create_context_profile`; chooses an FBConfig with `GLX_ALPHA_SIZE = alpha ? 8 : 0`
  and `GLX_DOUBLEBUFFER` for windows (`:1069-1087`), picking the config whose visual id equals
  the window's (`:1096-1111`); creates a 3.3 core context, makes it current on the window
  (`:1112-1133`), sets `api = API_GLX`, `onscreen = window != 0` (`:1134-1135`), and forces swap
  interval 0 with `glXSwapIntervalEXT` or `glXSwapIntervalMESA` (`:1136-1153`).
- **EGL offscreen path** `egl_create(g)` (`:1222-1245`) and `egl_try(g, dpy)` (`:1158-1220`):
  `BUI_GPU_EGL=default|surfaceless` chooses; by default it tries
  `eglGetPlatformDisplayEXT(EGL_PLATFORM_SURFACELESS_MESA, NULL, NULL)` when the client
  extensions list `EGL_MESA_platform_surfaceless` and `EGL_EXT_platform_base`, else
  `eglGetDisplay(NULL)`. `egl_try` needs EGL 1.4, binds `EGL_OPENGL_API`, chooses a config with
  `EGL_SURFACE_TYPE` 0 (surfaceless) or `EGL_PBUFFER_BIT`, RGB 8/8/8 and **no alpha**, creates a
  3.3 core context, a 1x1 pbuffer when not surfaceless, makes it current, and never terminates
  the display (`:1211-1213`). There is **no EGL window path** and no Wayland code at all (grep
  for `wayland`, `wl_`, `EGL_WINDOW_BIT` is empty).
- **Thread and dispatch**: `bui_gpu_create` (`:1500-1522`) reads the handle as a
  `BuiGpuX11Window` and refuses a handle whose `window` is 0; `device_thread` (`:1478-1498`)
  takes `g_create_lock`, calls `glx_create` when `host_win` is set, else `egl_create` then a GLX
  pbuffer as fallback, then `device_init` (`:1326-1431`: programs, VAOs, state, the eager R8
  atlas), then `context_release` (`:1433-1441`) so the drawing thread can bind it;
  `make_current` (`:989-1004`) binds on first use from any thread. `context_free` (`:1443-1474`)
  destroys surface and context without making anything current ("the window may already be
  gone").
- **Present** (`:2575-2602`): `flush`, then if `onscreen`: `glXQueryDrawable(GLX_HEIGHT)`,
  `glBlitFramebuffer` of the whole persistent FBO flipped and anchored to the top edge,
  `glXSwapBuffers`; else `glFlush`. The damage list (`bui_gpu_damage`, `:2404-2416`) is only
  reset here, never used. Returns `glGetError() != GL_CONTEXT_LOST`.
- **Target** (`ensure_target`, `:2423-2457`): one `GL_RGBA8` texture plus FBO at the frame size,
  recreated on resize, cleared to alpha 0 when `alpha`.

### 2.2 How the X11 host uses it [V]

`kit/intern/kit_window_x11.c`: `gpu_attach` (`:422-428`) builds `BuiGpuX11Window {g_dpy, xid,
visualid}` and calls `BUI_raster_gpu_attach(raster, &target, 0)`; it is called from
`BK_window_new` when `BUI_gpu_default()` (`:815-816`) and from `BK_window_set_gpu` (`:919-925`).
`present` (`:431-466`): when `BUI_raster_is_gpu`, `BUI_raster_present_native(raster, NULL,
all)`, and if that dropped the device, `full = 1`, `render_pending = 1`; else `XPutImage` of the
damage rects. `do_render` (`:468-480`) polls `BUI_raster_gpu_poll` before `BK_render` and sets
`full` on a switch. The loop caps its sleep to one refresh while a device is pending
(`:1147-1149`) and polls idle windows (`:1204-1208`). `BUI_raster_gpu_release` runs before
`XDestroyWindow` (`:568, 777`), and a transparency change recreates the X window and re-attaches
(`:995-1003`). `XInitThreads` is called at open (`:233`).

### 2.3 Why GPU sessions go to X11 today [V]

`kit/intern/kit_window_linux.c:28-39`:

```c
static bool wants_wayland(void)
{
  const char *force = getenv("BUI_WINDOW_BACKEND");
  if (force && strcmp(force, "wayland") == 0) return true;
  if (force && strcmp(force, "x11") == 0) return false;
  const char *display = getenv("WAYLAND_DISPLAY");
  return display && display[0] && !BUI_gpu_default();
}
```

The file header (`:1-9`) says why: "that is where the GPU renderer works today (OpenGL through
GLX; the Wayland host draws on the CPU)". `backend()` (`:44-50`) decides once, on the first
call that needs a host. The Wayland host itself has `bk_wl_window_set_gpu` and
`bk_wl_window_gpu` as no-ops (`kit_window_wayland.c:1500-1510`), and its header comment
(`:13-15`) and `kit/CMakeLists.txt:163-165` and `README.md:1235` document the limitation.
`tests/gpu_start_test.c:147-150` sets `BUI_WINDOW_BACKEND=x11` for the same reason.
`BUI_gpu_default()` is `gpu_raster.c:249-256` (`BUI_GPU` env, else `BUI_gpu_set_default`).

---

## 3. Design

### 3.1 The window handle

`bui_gpu_create(void *handle, int alpha)` cannot tell a `BuiGpuX11Window` from anything else:
the struct has no tag (`GPU_raster.h:317-321`) [V]. The smallest correct change is the tagged
struct the Vulkan and Metal designs already agreed on, added to `gpu/include/GPU_raster.h`:

```c
enum { BUI_GPU_WINDOW_NONE = 0, BUI_GPU_WINDOW_X11, BUI_GPU_WINDOW_WAYLAND,
       BUI_GPU_WINDOW_WIN32, BUI_GPU_WINDOW_COCOA }; /* the last two: reserved */
typedef struct BuiGpuWindow {
  int kind;
  union {
    BuiGpuX11Window x11;                                /* display, window, visual */
    struct { void *display; void *surface; int w, h; } wayland; /* wl_display *, wl_surface *,
                                                           buffer size in pixels */
  };
} BuiGpuWindow;
```

`BUI_raster_gpu_attach(r, window_handle, wait)` keeps its `void *` signature and the doc
comment says it points at a `BuiGpuWindow`. `bui_gpu_create` in `gpu_gl.c` switches on `kind`:
X11 as today, Wayland sets new fields `host_wl_dpy`, `host_wl_surf`, `w`, `h`, NONE is
offscreen. The X11 host's one call site (`kit_window_x11.c:425-427`) wraps its struct. The
Win32 host keeps passing an HWND to the D3D11 backend, which never sees this struct, so nothing
changes there; when Vulkan or Metal arrive they add their kinds. If the tagged struct is not
wanted yet, the only smaller alternative is a second `BUI_raster_gpu_attach_wayland(r, display,
surface, w, h, wait)` entry point that stores the kind inside the raster before calling
`bui_gpu_create`; that is more API, not less, so the tagged struct is recommended.

The initial size is passed because `wl_egl_window_create` needs one and the first
`bui_gpu_begin` arrives only when the raster's first frame begins, after the device thread has
already created the surface (section 3.9). The host knows `w, h` at attach time
(`kit_window_wayland.c:138`) [V].

### 3.2 Loading `libwayland-egl` and the EGL Wayland platform

Follow the house pattern (`gpu_gl.c:261-376`, and the kit's `wayland_dynload`,
`kit/extern/wayland_dynload/wayland_dynload_client.c:30-45`) [V]: a `WL_EGL_FUNCS(F)` X-macro
with the three functions of `libwayland-egl.so.1`:

```c
F(struct wl_egl_window *, wl_egl_window_create, (struct wl_surface *, int, int))
F(void, wl_egl_window_resize, (struct wl_egl_window *, int, int, int, int))
F(void, wl_egl_window_destroy, (struct wl_egl_window *))
```

loaded by a once-only `wl_egl_load()` returning 0 when the library is missing (then
`bui_gpu_create` fails and the raster stays on the CPU). Vendor the two opaque struct names;
no header is needed (`wayland-egl-core.h` declares only these three functions [I], and BUI
vendors GL/EGL declarations the same way, `:36-240`) [V]. `libwayland-egl` links
`libwayland-client` itself; the kit's `dlopen` of the same soname shares the one copy [I].

Add to `EGL_FUNCS`: `eglCreateWindowSurface`, `eglSwapBuffers`, `eglSwapInterval`,
`eglQuerySurface`, `eglGetError`. Resolve by `eglGetProcAddress`: `eglGetPlatformDisplayEXT`
(already used, `:1233`), `eglCreatePlatformWindowSurfaceEXT`, `eglSwapBuffersWithDamageKHR` or
`eglSwapBuffersWithDamageEXT`. Constants to vendor: `EGL_PLATFORM_WAYLAND_KHR` (`0x31D8`),
`EGL_WINDOW_BIT` (`0x0004`), `EGL_HEIGHT` (`0x3056`), `EGL_CONTEXT_LOST` (`0x300E`),
`EGL_BAD_SURFACE` (`0x300D`), `EGL_BAD_NATIVE_WINDOW` (`0x300B`).

Display: `eglGetPlatformDisplayEXT(EGL_PLATFORM_WAYLAND_KHR, wl_display, NULL)` when the client
extensions include `EGL_EXT_platform_wayland` or `EGL_KHR_platform_wayland`; otherwise fail
(the legacy `eglGetDisplay((EGLNativeDisplayType)wl_display)` works on Mesa but guesses the
platform; not worth supporting). The display is per process and is never terminated, as today
(`:1211-1213`) [V]. Both installed EGL vendors here support the Wayland platform: Mesa through
`libEGL_mesa.so.0` and NVIDIA through `libEGL_nvidia.so.0` plus `libnvidia-egl-wayland.so.1`
(`egl-wayland 1.1.24`), selected by libglvnd's `egl_vendor.d` [V for what is installed].

### 3.3 Config, alpha and premultiplied output

A new `egl_window_create(g)` (next to `egl_try`) chooses:

```c
EGL_SURFACE_TYPE, EGL_WINDOW_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_BIT,
EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, g->alpha ? 8 : 0, EGL_NONE
```

and, because `eglChooseConfig` treats `EGL_ALPHA_SIZE 0` as a minimum, picks the first returned
config whose actual `EGL_ALPHA_SIZE` is 0 when opaque (so the buffers are `XRGB8888`, cheaper to
composite) and 8 when transparent (`ARGB8888`) [I]. Context attributes as `egl_try` (3.3 core,
`:1184-1192`) [V]. Then `wl_egl_window_create(surface, w, h)` and
`eglCreatePlatformWindowSurfaceEXT(dpy, cfg, egl_window, NULL)` (or `eglCreateWindowSurface`),
`eglMakeCurrent`, set `api = API_EGL`, `onscreen = 1`, `esurf`, plus new fields `wl_egl_win`,
`host_wl_surf`.

Premultiplication needs no work: every shader kind outputs premultiplied color and the blend is
`ONE, ONE_MINUS_SRC_ALPHA` (`:1423-1425`) [V]; the persistent target is cleared to alpha 0 for
alpha windows (`:2452`) [V]; the present blit copies that into the window buffer unchanged; and
Wayland `ARGB8888` buffers are premultiplied by protocol convention, the same convention the
host's shm path relies on (`kit_window_wayland.c:263-266`) [V]. Nothing in the backend is
configured for straight alpha.

### 3.4 Swap interval and pacing

`eglSwapInterval(dpy, 0)` right after making the window surface current, mirroring the GLX path
(`:1136-1153`) [V]. With interval 1, Mesa's Wayland EGL blocks inside `eglSwapBuffers` until the
compositor's frame callback for the previous swap [I]; that would stall the host's event loop,
which already paces renders by its own `wl_surface.frame` callbacks and never renders a window
with one outstanding (`kit_window_wayland.c:1739-1745`) [V]. So the host keeps pacing and EGL
never blocks on vblank. With interval 0 Mesa can still block briefly when all its buffers are
held by the compositor [I]; with the host's one-frame-in-flight rule that does not happen in
steady state. Idle cost stays zero: no frame callback, no render, no swap.

### 3.5 Damage

Keep the full-frame blit from the persistent FBO into the window surface's back buffer (as
today, `:2584-2593`) [V], so the buffer always holds the complete current frame; then present
with `eglSwapBuffersWithDamageKHR(dpy, surf, rects, n)` when either damage extension is
available, else `eglSwapBuffers`. The rects come from the list `bui_gpu_damage` already
collects (`:2404-2416`) [V]; pass none (full) when `full`, `dmg_full`, or the surface was just
created or resized. The extension's rects are `x, y, w, h` in buffer pixels with the **origin at
the bottom-left** [I; EGL convention], so convert `y' = th - (y + h)` from the raster's top-left
rects. Because the whole buffer equals the current frame and the undamaged parts equal the
previous frame, the damage is a valid subset hint to the compositor [I]. `EGL_EXT_buffer_age`
would allow blitting only the damage; not needed for a first version.

Present no longer needs `glXQueryDrawable(GLX_HEIGHT)`: the backend resized the `wl_egl_window`
itself, so `top = g->th`. Keep the GLX branch as is and add an `else if (g->wl_egl_win)` branch.

### 3.6 Buffer scale and resize

The `wl_egl_window` size is in buffer pixels. The host already computes the raster size as
logical size times integer buffer scale (`kit_window_wayland.c:416-428, 1197-1206`) [V] and
sets `wl_surface.set_buffer_scale` before each present (`:364`) [V]; it must keep doing that
before calling the backend (section 4, step 3), so the scale rides EGL's commit. In
`bui_gpu_begin(g, w, h)` (`:1625-1631`) [V], when the size changed and `wl_egl_win` exists, call
`wl_egl_window_resize(win, w, h, 0, 0)`; Mesa applies it at the next buffer allocation [I]. The
persistent target is recreated by `ensure_target` as today. Fractional scaling is a host
feature the Wayland host lacks (no `wp_fractional_scale_v1` or `wp_viewporter`, globals at
`:912-951`) [V]; nothing in this plan blocks adding it later, since the backend only sees pixel
sizes.

### 3.7 Context per window

One EGL context per `BuiGpu`, no sharing, exactly like GLX (`glXCreateContextAttribsARB(...,
NULL share, ...)`, `:1120`; `eglCreateContext(..., NULL, ...)`, `:1192`) [V]. The backend's
atlases, Slug textures, programs and registry-texture mirrors are per device and assume nothing
is shared (`DevTex` mirrors per context, `:1684-1736`) [V]. All windows share one `EGLDisplay`
for the one `wl_display`; `eglGetPlatformDisplayEXT` returns the same display for the same
native display and `eglInitialize` on an initialized display is a no-op [I]. Sharing contexts to
share atlases is a later optimization and not part of this plan.

### 3.8 Fallback to the CPU and shm path

- **EGL missing or refused** (no `libEGL`, no `libwayland-egl`, no Wayland platform, no
  config, context creation fails): `device_thread` stores `state = -1`
  (`:1478-1498`) [V]; the raster frees the pending device in `BUI_raster_gpu_poll`
  (`gpu_raster.c:315-318`) [V]; the host, which only skips its shm path while
  `BUI_raster_is_gpu`, keeps presenting from shm. Nothing to add beyond `BUI_GPU_DEBUG=1`
  messages through `fail()` (`:249-259`) [V].
- **Mid-session**: today present returns 0 only on `GL_CONTEXT_LOST` (`:2601`) [V]. Add: when
  `eglSwapBuffers` (or the damage variant) returns `EGL_FALSE`, read `eglGetError()`; on
  `EGL_CONTEXT_LOST`, `EGL_BAD_SURFACE`, `EGL_BAD_NATIVE_WINDOW` or `EGL_BAD_ALLOC` return 0.
  The raster then runs `gpu_drop` (`gpu_raster.c:346-354, 4477-4486`) [V], the host sees
  `BUI_raster_is_gpu` turn 0 after `BUI_raster_present_native`, and sets `full` and
  `render_pending` (section 4, step 3); `buf_acquire` recreates the shm buffers on the next
  render (`kit_window_wayland.c:280-298`) [V]. The GPU is not retried automatically; a host that
  wants that can call `set_gpu` again later (the Win32 host does, `kit_window_win32.c:886-894`)
  [V].
- **Surface gone**: the host must release the device before destroying the `wl_surface`
  (section 4, step 5); `context_free` destroys the EGL surface, then the `wl_egl_window`, then
  the context, in that order (the `wl_egl_window` must outlive the EGL surface [I]).

### 3.9 Threading

`device_thread` creates the display, config, context, `wl_egl_window` and EGL window surface,
runs `device_init` (shader compilation, the slow part), then `context_release`s so the event
thread binds it at first use via `make_current` (`:988-1004, 1478-1498`) [V]. This mirrors
`glx_create` using the host's X window from the worker [V]. What it means for Wayland [I]:

- Mesa's EGL Wayland platform creates a private `wl_event_queue` (through
  `wl_proxy_create_wrapper` of the display) and does its own `wl_display_roundtrip_queue` during
  initialization (to bind `wl_drm` / `zwp_linux_dmabuf_v1`) and inside `eglSwapBuffers` (buffer
  release events). libwayland's `prepare_read` protocol is designed for several threads reading
  one display; the host's loop uses it correctly (`kit_window_wayland.c:1717-1731`) [V]. A worker
  blocked in a roundtrip reads the fd itself, and a main thread blocked in `poll()` is woken by
  the same data; neither dispatches the other's queue.
- The `wl_surface` proxy belongs to the host's default queue; `wl_egl_window_create` only stores
  the pointer, and EGL's attach/commit requests on it are marshalled on the calling thread
  (`eglSwapBuffers` runs on the event thread). Requests are safe from any thread in libwayland.
- If the worker-thread surface creation proves troublesome on some driver, the fallback is: the
  worker creates display and context and makes them current on a 1x1 pbuffer or surfaceless
  (as `egl_try` does today), and the event thread creates the `wl_egl_window` and window surface
  lazily on the first `make_current`, then `eglMakeCurrent` with the window surface. Design the
  new code so `esurf` can be replaced that way without touching `device_init`.

---

## 4. Host changes, step by step

### 4.1 `kit/intern/kit_window_linux.c`

1. `wants_wayland()` (`:28-39`): drop the `&& !BUI_gpu_default()` term. Keep
   `BUI_WINDOW_BACKEND=x11` as the escape hatch for a session that wants GLX through XWayland.
   Rewrite the header comment (`:1-9`): GPU sessions now stay on Wayland; `BUI_WINDOW_BACKEND`
   still forces either host. Same comment fix in `kit/CMakeLists.txt:163-165` and
   `kit_window_wayland.c:13-15`, and the README host table (`README.md:1235`).

### 4.2 `kit/intern/kit_window_wayland.c`

2. **Attach** (`bk_wl_window_set_gpu`, `:1500-1504`): when `on` and the window is open,

   ```c
   BuiGpuWindow h = {.kind = BUI_GPU_WINDOW_WAYLAND,
                     .wayland = {g.display, win->surface, BK_MAX(1, win->w), BK_MAX(1, win->h)}};
   BUI_raster_gpu_attach(win->raster, &h, 0);
   win->gpu_wanted = 1; /* new field: re-attach after the surface is recreated */
   ```

   when off: `BUI_raster_gpu_release`, `gpu_wanted = 0`, `full = 1`, `render_pending = 1`.
   `bk_wl_window_gpu` returns `BUI_raster_is_gpu(win->raster)`. In `bk_wl_window_new`
   (`:1314-1353`), after `wait_configure` returns (the surface has its role and size), `if
   (BUI_gpu_default()) bk_wl_window_set_gpu(win, 1)`, as `kit_window_x11.c:815-816` does. The
   raster's alpha must already be set then; windows that become transparent through the
   `"transparent"` key later are handled by step 6.
3. **Present** (`present`, `:322-367`): new first branch:

   ```c
   if (BUI_raster_is_gpu(win->raster)) {
     win->frame_cb = wl_surface_frame(win->surface);
     wl_callback_add_listener(win->frame_cb, &frame_listener, win);
     wl_surface_set_buffer_scale(win->surface, win->bscale);
     BUI_raster_present_native(win->raster, NULL, all); /* eglSwapBuffers attaches and commits */
     if (!BUI_raster_is_gpu(win->raster)) { win->full = 1; win->render_pending = 1; } /* lost */
     win->last_full = true; win->last_n = 0; /* shm buffers are stale when the CPU returns */
     return;
   }
   ```

   The shm path below it is unchanged. The frame request and the buffer scale precede the
   backend's commit because they are requests on the same `wl_display`, serialized in call
   order [I].
4. **Render** (`do_render`, `:369-384`): poll first, as X11 does: `if
   (BUI_raster_gpu_poll(win->raster)) win->full = 1;` then only when not on the GPU acquire an
   shm buffer; on the GPU call `BK_render` and `present(win, NULL, full)` (make `b` nullable or
   split `present` into `present_gpu` and `present_shm`). In `turn()` (`:1714-1751`) and
   `next_wait()` (`:1673-1700`): while `BUI_raster_gpu_pending`, cap the wait to one refresh and
   poll idle windows so they switch over, as `kit_window_x11.c:1147-1149, 1204-1208` [V].
5. **Surface lifetime**: call `BUI_raster_gpu_release(win->raster)` before `wl_surface_destroy`
   in `close_window` (`:1163-1183`, before line 1177) and in the `"layer"` branch of
   `bk_wl_window_wm` (`:1566-1577`, before `wl_surface_destroy`); after `surface_create` and
   the new role is configured, `if (win->gpu_wanted) bk_wl_window_set_gpu(win, 1)`. The
   release joins a still-starting device, so it is safe at any moment (`gpu_raster.c:325-334`,
   `gpu_gl.c:1533-1552`) [V].
6. **Hidden and transparent**: in `set_hidden` (`:1393-1410`), release when hiding (frees the
   EGL buffers) and re-attach when showing if `gpu_wanted`. In the `"transparent"` branch
   (`:1592-1598`), when the raster is on the GPU or pending: release, `BUI_raster_set_alpha`,
   re-attach (the EGL config's alpha is fixed per surface), mirroring
   `kit_window_x11.c:995-1003` [V]. Each re-attach costs a device creation on the worker thread
   while the CPU draws, as on X11.
7. **Scale and configure**: nothing. `apply_scale` (`:416-428`) and `configure_size`
   (`:1197-1206`) change `w, h` and request a render; the next `BK_render` calls
   `BUI_raster_begin_frame` which calls `bui_gpu_begin` with the new size, and the backend
   resizes its `wl_egl_window` and target.
8. **The 60 Hz constant** (`refresh_ms`, `:205-208`) [V] is unrelated to this change but worth
   fixing while in the file: the host receives `wl_output.mode` refresh (`output_mode`,
   `:887-895`) [V] and could use the entered output's rate for `hold_until` and the frame budget.
   Optional.
9. **`BK_window_handle`** keeps returning the `wl_surface` (`:1552-1555`) [V]; no change.

### 4.3 `gpu/include/GPU_raster.h` and `kit/intern/kit_window_x11.c`

10. Add `BuiGpuWindow` (section 3.1) and update the `BUI_raster_gpu_attach` comment
    (`:308-322`). Wrap the X11 call site (`kit_window_x11.c:425-427`) in the tagged struct.

### 4.4 `tests/gpu_start_test.c`

11. Remove the `setenv("BUI_WINDOW_BACKEND", "x11", 1)` at `:147-150` or make it conditional on
    the Wayland host lacking GPU support, so the idle-switch and close-in-frame checks run on
    whichever host the session gives.

---

## 5. Implementation tasks

Small enough for one person in three to five days, but it splits cleanly into one shared piece
and two independent halves that never edit the same file:

**T0: handle (half a day, 30 lines).** Owns `gpu/include/GPU_raster.h` and the X11 call site
`kit/intern/kit_window_x11.c:425-427`. The `BuiGpuWindow` struct and enum, the attach comment,
and in `gpu_gl.c` only the `bui_gpu_create` switch on `kind` with the Wayland kind returning
NULL for now (so the tree builds and the Wayland host's new attach fails cleanly into the shm
path). Test: existing `bui_gpu_parity`, `bui_raster_alpha`, `bui_gpu_start_test` pass unchanged
on X11 and offscreen.

**T1: backend (two to three days, 250 to 300 lines).** Owns `gpu/intern/gpu_gl.c`. Depends on
T0. `wl_egl_load`, the extra `EGL_FUNCS`, constants, `egl_window_create`, the Wayland branch in
`device_thread`, `wl_egl_window_resize` in `bui_gpu_begin`, the EGL branch of present with
damage and interval 0, the error-to-zero return, `context_free` ordering, `BUI_GPU_DEBUG`
messages. Tests: offscreen parity and alpha still pass (the NULL path is untouched); the window
path is proven by T2's host under a headless compositor (section 6.2) and by a person (6.3).

**T2: host (one to two days, 250 to 300 lines).** Owns `kit/intern/kit_window_wayland.c`,
`kit/intern/kit_window_linux.c`, `kit/CMakeLists.txt` comments, `tests/gpu_start_test.c`,
`README.md:1235`. Depends on T0 only, so it runs alongside T1. Steps 1 to 11 of section 4.
Until T1 lands, attach fails and the host must keep working on shm (that is a test in itself:
`BUI_GPU=1` on Wayland must not regress the CPU path). Tests: `bui_gpu_start_test` and
`bui_window_smoke` on the Wayland host (section 6.2), plus the checklist in 6.3 once T1 is in.

Critical path: T0 then T1, with T2 in parallel; two people finish in about three days, one
person in four to five.

---

## 6. Verification

### 6.1 Headless, no window, on this machine

What is installed (read-only checks, 2026-11-13) [V]: `cmake 4.4.4` (`~/.local/bin`), `make`,
gcc 16.2.1, clang 23.1.4, the headers and tools the Wayland host needs (`wayland-client` 1.26,
`wayland-cursor`, `xkbcommon` 1.13.2, `wayland-protocols` 1.50, `wayland-scanner`, `libx11`
1.8.14 headers), `libEGL.so.1` with Mesa 26.2.6 and NVIDIA 620.70.06 vendors,
`libwayland-egl.so.1` 1.26, `libnvidia-egl-wayland.so.1` 1.1.24, `libGL.so.1`; two GPUs (RTX
4070 Ti, Radeon 610M). Not installed: `weston`, `cage`, `wayland-info`. The session is niri
26.04 on `wayland-1` with XWayland on `:0`.

The offscreen tests exercise the untouched EGL surfaceless path and the unchanged shaders, so
they are the regression net for T0 and T1 (run only these, not the whole suite):

```sh
cmake -S /path/to/BUI -B /tmp/bui-build -DBUI_BUILD_TESTS=ON -DBUI_BUILD_PYTHON_BINDINGS=OFF
cmake --build /tmp/bui-build --target bui_gpu_parity bui_raster_alpha bui_gpu_start_test -j
cd /tmp/bui-build && ctest -R 'gpu_parity|raster_alpha' --output-on-failure
BUI_GPU_DEBUG=1 BUI_PARITY_PPM=/tmp/parity ./gpu/tests/bui_gpu_parity   # frames and diffs to inspect
```

`bui_gpu_parity` prints the pixel-difference counts per pass (`gpu/tests/test_gpu_parity.c:219-229`)
[V]; the numbers before and after T1 must match. `bui_gpu_start_test`'s offscreen check runs
without a display; its window checks need section 6.2 (and exit 77 when skipped,
`tests/gpu_start_test.c:26, 42-50`) [V]. Rust: `cargo test -p blenderui` headless tests with
`BUI_GPU=1` cover the same offscreen path.

### 6.2 With a compositor but without touching the live desktop

- **sway headless** [I for the mechanism; sway 1.12 is installed, verified]: `WLR_BACKENDS=headless
  WLR_RENDERER=gles2 WLR_LIBINPUT_NO_DEVICES=1 sway -c /tmp/minimal.conf` starts a compositor with
  no output window, using the GPU (the GLES renderer is what makes `zwp_linux_dmabuf_v1` and
  `wl_drm` available to EGL clients; the pixman renderer would not). It prints its
  `WAYLAND_DISPLAY` name; export it and run `BUI_WINDOW_BACKEND=wayland BUI_GPU=1 BUI_GPU_DEBUG=1
  ./bui_gpu_start_test` and `./bui_window_smoke`. sway implements `wlr-layer-shell` and
  `wlr-screencopy`, and `grim` is installed (`/usr/bin/grim`) [V], so a layer-shell overlay from
  a small C example can be captured to PNG and inspected without anyone looking at a screen.
  Nothing of this was launched for this doc; it is the implementer's step. This is also the
  closest thing to CI for the window path.
- **niri nested**: `niri` run from inside a Wayland session opens its own window (its `--help`
  lists no headless option) [V]; that is a real window on the desktop, so it belongs to 6.3.

### 6.3 Needs a person looking at niri

Checklist, with `BUI_GPU=1 BUI_GPU_DEBUG=1` and a small C or Rust program:

1. An opaque xdg toplevel: draws, resizes smoothly (no stale band at the bottom), closes
   without protocol errors or "failed to create drawable" style messages.
2. A transparent toplevel: desktop shows through, anti-aliased edges look right (no dark
   fringe, which would mean straight alpha somewhere), toggling `transparent` at runtime
   re-attaches and keeps working.
3. A transparent layer-shell surface on the overlay layer anchored on all four edges of a 4K
   output: shows at once, a hovered button redraws without a visible full-frame flash,
   `top`/`htop` show zero CPU while idle with the window open, and dragging a widget animates
   at the monitor's refresh rate.
4. Scale: the same on a scale-2 output and after moving the window between outputs of
   different scale.
5. Hide and show, and change `layer` at run time (the `wl_surface` is recreated): the GPU
   re-attaches and the frame is complete.
6. `BUI_GPU=0` on the same build: the shm path still works, and `BUI_WINDOW_BACKEND=x11
   BUI_GPU=1` still gives GLX through XWayland.
7. Both GPUs: force each with `MESA_VK_DEVICE_SELECT` is for Vulkan only; for EGL use
   `__EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/50_mesa.json` to pin Mesa and
   `10_nvidia.json` to pin NVIDIA, and check `BUI_GPU_DEBUG` reports the expected vendor.
8. VRAM per window (`nvidia-smi` or `radeontop`) before and after hiding an overlay.

---

## 7. Open questions that block starting

1. **Handle struct now?** The tagged `BuiGpuWindow` in `GPU_raster.h` (section 3.1) touches a
   public header and the X11 host. Yes or the separate `BUI_raster_gpu_attach_wayland` entry
   point; T0 cannot start without the answer. Recommendation: the tagged struct, since the
   Vulkan and Metal designs already use it.
2. **Default on Wayland.** With this change, `BUI_GPU=1` (and Rust `Application::gpu(true)`)
   on a Wayland session gets Wayland windows on the GPU instead of X11 through XWayland. Is
   that the intended behaviour change for existing users such as Dither, or should the first
   release keep X11 unless `BUI_WINDOW_BACKEND=wayland`? Recommendation: switch, since the
   XWayland route was only there for lack of this path (`kit_window_linux.c:5-8`) [V].
3. **Worker-thread surface creation** (section 3.9) or event-thread lazy creation? Either
   works for the design; picking one up front avoids rewriting T1. Recommendation: worker, as
   GLX does, with the lazy variant kept as the fallback.
