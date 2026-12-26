# Sources of the hardware cursor on the login screen

The login screen's part of this folder's work is in `examples/graphics_desktop/gnome/edition/jnr-gdm-shell` and in
`tests/test_gbm_cursor.py`. Every name and behaviour that it relies on comes from the public sources below. No NVIDIA
binary was examined for it.

Archives: the Ubuntu 24.04 source packages with their Ubuntu patches, from
`https://launchpad.net/ubuntu/+source/<name>/<version>`.

- [GDM] gdm3 46.2-1ubuntu1~24.04.9
- [SESSION] gnome-session 46.0-1ubuntu4
- [SHELL] gnome-shell 46.0-0ubuntu6~24.04.15
- [MUTTER] mutter 46.2-1ubuntu0.24.04.18
- [MESA] mesa 25.2.8-0ubuntu0.24.04.4

## How the login screen starts GNOME Shell

| What | Source |
|---|---|
| The login screen runs `gnome-session --autostart .../gdm/greeter/autostart --session gnome-login` with `GNOME_SHELL_SESSION_MODE=gdm`; `/usr/share/gdm/greeter` is first in `XDG_DATA_DIRS`; few variables of the GDM service are passed on, and `GBM_BACKEND` is not one of them | [GDM] `daemon/gdm-launch-environment.c`: `create_gnome_session_environment()`, `build_launch_environment()` |
| It gets its own D-Bus bus (`dbus-run-session`), so that it cannot use systemd | [GDM] `daemon/gdm-session.c`, comment and code before `gdm_dbus_worker_call_start_program()` |
| Without `org.freedesktop.systemd1` on the bus gnome-session starts the components itself, from their desktop entries. The unit `org.gnome.Shell@wayland.service` and its `50-jnr-cursor.conf` are then not used | [SESSION] `gnome-session/main.c`, `gsm-session-fill.c`; [SHELL] `data/org.gnome.Shell@wayland.service.in` |
| The component is `org.gnome.Shell`; its desktop entry is searched in `XDG_DATA_DIRS` order, so the entry in `/usr/share/gdm/greeter/applications` wins | [GDM] `data/meson.build`, `data/gnome-login.session.in`; [SESSION] `gsm-util.c`: `gsm_util_find_desktop_file_for_app_name()` |
| Setting `GBM_BACKEND` in environment.d for the `gdm` account would reach every program of the login screen; not used for that reason | [GDM] `daemon/gdm-wayland-session.c`: `import_environment()`, `spawn_session()` |
| GNOME Shell does not hand `GBM_BACKEND` on to the session; programs that it starts itself (`ibus-daemon`) inherit it, as in the user session | [MUTTER] `src/wayland/meta-wayland.c`: `set_gnome_env()`; [SHELL] `js/misc/ibusManager.js` |

## What happens when the backend cannot be used

| What | Source |
|---|---|
| `GBM_BACKEND` is tried first. When it gives no device, libgbm goes on with the backend named after the DRM driver, as without the variable | [MESA] `src/gbm/main/backend.c`: `_gbm_create_device()`, `load_backend_by_name()` |
| A file that `dlopen()` refuses gives one warning and no device | [MESA] `src/loader/loader.c`: `loader_open_driver_lib()` |
| Mutter asks for a cursor buffer with `GBM_BO_USE_CURSOR` and `GBM_BO_USE_WRITE`. When it gets none it warns and draws the pointer with OpenGL | [MUTTER] `src/backends/native/meta-cursor-renderer-native.c`: `create_cursor_drm_buffer_gbm()`, `load_cursor_sprite_gbm_buffer_for_crtc()`, `disable_hw_cursor_for_gpu()` |
| A library that is cut short ends the program with SIGBUS, so libgbm does not get to the next backend | mmap(2), "SIGBUS"; shown by `test_library_that_is_cut_short` |
| `LD_PRELOAD` loads the library into `/usr/bin/true`; a file that the loader refuses is passed over with a message | ld.so(8), "LD_PRELOAD" |
| Machine number 0xf3 (RISC-V) at offset 18 in the test | elf(5), `<elf.h>`: `e_machine`, `EM_RISCV` |
