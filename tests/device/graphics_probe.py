"""Offscreen NVIDIA EGL/GLES render/readback; does not change monitor mode."""
import ctypes as C
import os
from common import Blocked, entry


def probe():
    os.environ.setdefault('DISPLAY', ':0')
    try:
        egl, gl = C.CDLL('libEGL.so.1'), C.CDLL('libGLESv2.so.2')
    except OSError as exc:
        raise Blocked('EGL/GLES libraries unavailable') from exc
    P, I, U = C.c_void_p, C.c_int, C.c_uint
    specs = {'eglGetDisplay': (P, [P]), 'eglInitialize': (U, [P, C.POINTER(I), C.POINTER(I)]),
             'eglBindAPI': (U, [U]), 'eglChooseConfig': (U, [P, C.POINTER(I), C.POINTER(P), I, C.POINTER(I)]),
             'eglCreatePbufferSurface': (P, [P, P, C.POINTER(I)]), 'eglCreateContext': (P, [P, P, P, C.POINTER(I)]),
             'eglMakeCurrent': (U, [P, P, P, P]), 'eglDestroyContext': (U, [P, P]),
             'eglDestroySurface': (U, [P, P]), 'eglTerminate': (U, [P]), 'eglGetError': (U, [])}
    for name, (ret, args) in specs.items():
        fn = getattr(egl, name); fn.restype = ret; fn.argtypes = args
    def checked(name, *args):
        value = getattr(egl, name)(*args)
        if not value:
            raise RuntimeError(name + ' EGL error ' + hex(egl.eglGetError()))
        return value
    display = checked('eglGetDisplay', None)
    surface = context = None
    initialized = False
    try:
        major, minor = I(), I()
        checked('eglInitialize', display, C.byref(major), C.byref(minor)); initialized = True
        checked('eglBindAPI', 0x30A0)
        attrs = (I*13)(0x3033, 1, 0x3040, 4, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8, 0x3038)
        config, count = P(), I()
        checked('eglChooseConfig', display, attrs, C.byref(config), 1, C.byref(count))
        if count.value < 1:
            raise RuntimeError('No RGBA8 GLES2 pbuffer configuration')
        surface = checked('eglCreatePbufferSurface', display, config, (I*5)(0x3057, 16, 0x3056, 16, 0x3038))
        context = checked('eglCreateContext', display, config, None, (I*3)(0x3098, 2, 0x3038))
        checked('eglMakeCurrent', display, surface, surface, context)
        gl.glGetString.argtypes = [U]; gl.glGetString.restype = C.c_char_p
        vendor, renderer, version = [gl.glGetString(key).decode() for key in (0x1F00, 0x1F01, 0x1F02)]
        if 'NVIDIA' not in vendor or 'Tegra' not in renderer:
            raise RuntimeError('Expected NVIDIA Tegra hardware renderer, got ' + vendor + '/' + renderer)
        gl.glClearColor.argtypes = [C.c_float]*4; gl.glClearColor.restype = None
        gl.glClear.argtypes = [U]; gl.glClear.restype = None
        gl.glFinish.argtypes = []; gl.glFinish.restype = None
        gl.glReadPixels.argtypes = [I, I, I, I, U, U, P]; gl.glReadPixels.restype = None
        gl.glGetError.argtypes = []; gl.glGetError.restype = U
        gl.glClearColor(.25, .5, .75, 1); gl.glClear(0x4000); gl.glFinish()
        pixels = (C.c_ubyte*(16*16*4))()
        gl.glReadPixels(0, 0, 16, 16, 0x1908, 0x1401, pixels)
        error = gl.glGetError()
        if error or any(abs(value-[64, 128, 191, 255][index % 4]) > 1 for index, value in enumerate(pixels)):
            raise RuntimeError('GLES render/readback mismatch or GL error ' + hex(error))
        return dict(vendor=vendor, renderer=renderer, gl_version=version, egl=[major.value, minor.value],
                    checked_pixels=256, rgba=list(pixels[:4]), scope='Offscreen pbuffer, not visual scanout validation')
    finally:
        if initialized:
            egl.eglMakeCurrent(display, None, None, None)
            if context: egl.eglDestroyContext(display, context)
            if surface: egl.eglDestroySurface(display, surface)
            egl.eglTerminate(display)


if __name__ == '__main__':
    raise SystemExit(entry('graphics', probe))
