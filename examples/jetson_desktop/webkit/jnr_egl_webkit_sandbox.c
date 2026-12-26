/* SPDX-License-Identifier: MIT
 * Nano Reborn: glvnd EGL vendor shim that offers Mesa's software EGL only inside WebKitGTK's bubblewrap
 * sandbox.  For tests only: the kit never registers it in egl_vendor.d; jd-batch.sh names it explicitly in
 * __EGL_VENDOR_LIBRARY_FILENAMES for one test process.  Registering it would activate Mesa (llvmpipe) in WebKit web
 * processes.
 *
 * Why: the web process must create an EGL display; inside the sandbox the NVIDIA vendor cannot work (its libraries
 * live under /opt and its device nodes /dev/nvmap, /dev/nvhost-* are not bound by WebKit 2.52's bwrap launcher),
 * so with Mesa's vendor JSON diverted there is no vendor at all and WebKit aborts.
 *
 * Outside the sandbox __egl_Main returns false before anything else is loaded, so glvnd drops this vendor and no
 * Mesa object is mapped in normal desktop processes.  Inside, it detects WebKit's sandbox by the /.flatpak-info
 * that WebKit writes ("instance-id=webkit-..."), asks Mesa for software rendering and forwards to Mesa's
 * __egl_Main, which fills glvnd's import table itself. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef JNR_INFO_PATH
#define JNR_INFO_PATH "/.flatpak-info"
#endif
#ifndef JNR_MESA_LIB
#define JNR_MESA_LIB "libEGL_mesa.so.0"
#endif

typedef unsigned int jnr_EGLBoolean;
typedef jnr_EGLBoolean (*jnr_egl_main)(uint32_t, const void *, void *, void *);

static int in_webkit_sandbox(void)
{
	char buf[4096];
	FILE *f = fopen(JNR_INFO_PATH, "re");
	size_t n;

	if (!f)
		return 0;
	n = fread(buf, 1, sizeof(buf) - 1, f);
	fclose(f);
	buf[n] = '\0';
	return strstr(buf, "\ninstance-id=webkit-") != NULL;
}

__attribute__((visibility("default")))
jnr_EGLBoolean __egl_Main(uint32_t version, const void *exports, void *vendor, void *imports)
{
	void *h;
	jnr_egl_main mesa_main;

	if (!in_webkit_sandbox())
		return 0;
	setenv("LIBGL_ALWAYS_SOFTWARE", "1", 0);
	h = dlopen(JNR_MESA_LIB, RTLD_NOW | RTLD_LOCAL);
	if (!h)
		return 0;
	mesa_main = (jnr_egl_main)dlsym(h, "__egl_Main");
	if (!mesa_main) {
		dlclose(h);
		return 0;
	}
	return mesa_main(version, exports, vendor, imports);
}
