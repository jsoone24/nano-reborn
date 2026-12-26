/* SPDX-License-Identifier: MIT
 * jnr-argus-guard: LD_AUDIT library of the R32.7.6 Argus island. Set by jnr-argus-run for every island
 * process (nvargus-daemon, the island gst-launch / nvgstcapture-1.0 / argus_camera) and inherited by their children.
 *
 * One driver generation per process: the island may map NVIDIA objects only from the island library directory, the
 * R32 graphics bundle, or the stock R32 EGL library path (TEGRA_EGL). Rules, on the path the
 * loader is about to try or has opened:
 *   - any object under /opt/ must be under ISLAND or R32 (both prefixes below);
 *   - an NVIDIA-named object (libnv*, libcuda*, libnvidia-*, *_nvidia*) must be under ISLAND, R32, or be TEGRA_EGL;
 *   - one exact exception under /opt/: EGLX_XLIB, the kit's jnr-egl-x11 Xlib EGL external platform (our own code,
 *     needs only libc/libX11/libxcb, calls the driver only through the EGLExtDriver table it is given), which
 *     jnr-argus-run offers to argus_camera under Xwayland.
 * A search candidate that breaks a rule is skipped (la_objsearch returns NULL: the loader tries the next
 * directory); an object opened by explicit path that breaks it (an absolute dlopen) ends the process with status 97 and the line
 * "JNR_ARGUS_GUARD=forbidden <path>" on stderr.
 */
#define _GNU_SOURCE
#include <link.h>
#include <string.h>
#include <unistd.h>

#ifndef ISLAND
#define ISLAND "/opt/nano-reborn/sdk-kit/argus-r32/"
#endif
#ifndef R32
#define R32 "/opt/nvidia-gfx-r32/"
#endif
#ifndef OPT_ROOT
#define OPT_ROOT "/opt/"
#endif
#ifndef EGLX_XLIB
#define EGLX_XLIB "/opt/nano-reborn/sdk-kit/egl-x11/lib/libjnr-egl-xlib.so.1"
#endif
#ifndef TEGRA_EGL
#define TEGRA_EGL "/usr/lib/aarch64-linux-gnu/tegra-egl/libEGL_nvidia.so.0"
#endif

static int pre(const char *s, const char *p) { return strncmp(s, p, strlen(p)) == 0; }

static int nvidia_named(const char *path) {
  const char *b = strrchr(path, '/');
  b = b ? b + 1 : path;
  return pre(b, "libnv") || pre(b, "libcuda") || pre(b, "libnvidia-") || strstr(b, "_nvidia") != NULL;
}

static int allowed(const char *path) {
  if (!path || !*path || path[0] != '/')
    return 1; /* bare names: the search decides, each candidate is checked */
  if (pre(path, ISLAND) || pre(path, R32) || strcmp(path, EGLX_XLIB) == 0)
    return 1;
  if (pre(path, OPT_ROOT))
    return 0;
  if (nvidia_named(path))
    return strcmp(path, TEGRA_EGL) == 0;
  return 1;
}

static void say(int fd, const char *a, const char *b) {
  if (write(fd, a, strlen(a)) < 0 || write(fd, b, strlen(b)) < 0 || write(fd, "\n", 1) < 0) {
  }
}

unsigned int la_version(unsigned int v) { return v < LAV_CURRENT ? v : LAV_CURRENT; }

char *la_objsearch(const char *name, uintptr_t *cookie, unsigned int flag) {
  (void)cookie;
  if (flag == LA_SER_ORIG && strchr(name, '/'))
    return (char *)name; /* an explicit path: la_objopen refuses it loudly (status 97) */
  return allowed(name) ? (char *)name : NULL;
}

unsigned int la_objopen(struct link_map *map, Lmid_t lmid, uintptr_t *cookie) {
  (void)lmid;
  (void)cookie;
  const char *n = map->l_name;
  if (!allowed(n)) {
    say(2, "JNR_ARGUS_GUARD=forbidden ", n);
    _exit(97);
  }
  return 0;
}
