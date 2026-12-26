// Nano Reborn SDK kit: headless CUDA <-> OpenGL ES interop correctness probe.
//
// EGL device platform (no window system), GLES 3 context on a pbuffer, then four directions, each checked
// bit-exactly against the expected pattern:
//   buf_cuda_to_gl   cudaGraphicsGLRegisterBuffer(WriteDiscard): a CUDA kernel fills a GL buffer, GL reads it back
//   buf_gl_to_cuda   glBufferSubData fills a GL buffer, CUDA maps it read-only and copies it out
//   tex_gl_to_cuda   glTexImage2D fills an RGBA8 texture, CUDA maps it as an array and copies it out
//   tex_cuda_to_gl   a CUDA kernel writes the texture through a surface object, GL reads it via an FBO
// Output: one line JSDK_GL_INTEROP={json}; exit 0 only when every direction matches.
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl3.h>
#include <cuda_runtime.h>
#include <cuda_gl_interop.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define W 64
#define H 48
#define N (64 * 1024)

static __global__ void fill_u32(unsigned *p, unsigned n, unsigned seed) {
    unsigned i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n) p[i] = i * 2654435761u + seed;
}

static __global__ void fill_surface(cudaSurfaceObject_t s, unsigned w, unsigned h) {
    unsigned x = blockIdx.x * blockDim.x + threadIdx.x, y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x < w && y < h) surf2Dwrite(make_uchar4(x * 3, y * 5, (x ^ y) & 255, 200), s, x * 4, y);
}

static int fails;
static char out[4096];
static size_t off;

static void rec(const char *k, int ok, const char *detail) {
    off += snprintf(out + off, sizeof(out) - off, "%s\"%s\":{\"pass\":%s,\"detail\":\"%s\"}", off > 1 ? "," : "", k,
                    ok ? "true" : "false", detail);
    if (!ok) fails++;
}

#define CK(call, what)                                                                    \
    do {                                                                                  \
        cudaError_t e_ = (call);                                                          \
        if (e_ != cudaSuccess) {                                                          \
            snprintf(d, dn, "%s: %s", what, cudaGetErrorString(e_));                      \
            return 0;                                                                     \
        }                                                                                 \
    } while (0)

static unsigned host[N], want[N];

static int buf_cuda_to_gl(char *d, size_t dn) {
    GLuint b;
    cudaGraphicsResource_t r = NULL;
    unsigned *dp;
    size_t sz;
    glGenBuffers(1, &b);
    glBindBuffer(GL_ARRAY_BUFFER, b);
    glBufferData(GL_ARRAY_BUFFER, sizeof host, NULL, GL_DYNAMIC_COPY);
    CK(cudaGraphicsGLRegisterBuffer(&r, b, cudaGraphicsRegisterFlagsWriteDiscard), "register");
    CK(cudaGraphicsMapResources(1, &r, 0), "map");
    CK(cudaGraphicsResourceGetMappedPointer((void **)&dp, &sz, r), "pointer");
    fill_u32<<<N / 256, 256>>>(dp, N, 0x1234u);
    CK(cudaGetLastError(), "kernel");
    CK(cudaGraphicsUnmapResources(1, &r, 0), "unmap");
    void *gp = glMapBufferRange(GL_ARRAY_BUFFER, 0, sizeof host, GL_MAP_READ_BIT);
    int ok = gp != NULL;
    if (ok) {
        for (unsigned i = 0; i < N; i++) want[i] = i * 2654435761u + 0x1234u;
        ok = memcmp(gp, want, sizeof want) == 0;
        glUnmapBuffer(GL_ARRAY_BUFFER);
    }
    snprintf(d, dn, "%zu bytes mapped, glMapBufferRange %s, gl error 0x%x", sz, gp ? "ok" : "NULL", glGetError());
    cudaGraphicsUnregisterResource(r);
    glDeleteBuffers(1, &b);
    return ok;
}

static int buf_gl_to_cuda(char *d, size_t dn) {
    GLuint b;
    cudaGraphicsResource_t r = NULL;
    unsigned *dp;
    size_t sz;
    for (unsigned i = 0; i < N; i++) want[i] = i ^ 0xa5a5a5a5u;
    glGenBuffers(1, &b);
    glBindBuffer(GL_ARRAY_BUFFER, b);
    glBufferData(GL_ARRAY_BUFFER, sizeof want, want, GL_STATIC_DRAW);
    glFinish();
    CK(cudaGraphicsGLRegisterBuffer(&r, b, cudaGraphicsRegisterFlagsReadOnly), "register");
    CK(cudaGraphicsMapResources(1, &r, 0), "map");
    CK(cudaGraphicsResourceGetMappedPointer((void **)&dp, &sz, r), "pointer");
    CK(cudaMemcpy(host, dp, sizeof host, cudaMemcpyDeviceToHost), "memcpy");
    CK(cudaGraphicsUnmapResources(1, &r, 0), "unmap");
    snprintf(d, dn, "%zu bytes", sz);
    cudaGraphicsUnregisterResource(r);
    glDeleteBuffers(1, &b);
    return memcmp(host, want, sizeof want) == 0;
}

static int tex_gl_to_cuda(char *d, size_t dn) {
    static unsigned char px[W * H * 4], got[W * H * 4];
    GLuint t;
    cudaGraphicsResource_t r = NULL;
    cudaArray_t a;
    for (int i = 0; i < W * H * 4; i++) px[i] = (unsigned char)(i * 7 + 3);
    glGenTextures(1, &t);
    glBindTexture(GL_TEXTURE_2D, t);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, W, H, 0, GL_RGBA, GL_UNSIGNED_BYTE, px);
    glFinish();
    CK(cudaGraphicsGLRegisterImage(&r, t, GL_TEXTURE_2D, cudaGraphicsRegisterFlagsReadOnly), "register image");
    CK(cudaGraphicsMapResources(1, &r, 0), "map");
    CK(cudaGraphicsSubResourceGetMappedArray(&a, r, 0, 0), "array");
    CK(cudaMemcpy2DFromArray(got, W * 4, a, 0, 0, W * 4, H, cudaMemcpyDeviceToHost), "copy");
    CK(cudaGraphicsUnmapResources(1, &r, 0), "unmap");
    snprintf(d, dn, "RGBA8 %dx%d", W, H);
    cudaGraphicsUnregisterResource(r);
    glDeleteTextures(1, &t);
    return memcmp(px, got, sizeof px) == 0;
}

static int tex_cuda_to_gl(char *d, size_t dn) {
    static unsigned char got[W * H * 4], expect[W * H * 4];
    GLuint t, fb;
    cudaGraphicsResource_t r = NULL;
    cudaArray_t a;
    cudaSurfaceObject_t so = 0;
    cudaResourceDesc rd;
    glGenTextures(1, &t);
    glBindTexture(GL_TEXTURE_2D, t);
    glTexStorage2D(GL_TEXTURE_2D, 1, GL_RGBA8, W, H);
    glFinish();
    CK(cudaGraphicsGLRegisterImage(&r, t, GL_TEXTURE_2D, cudaGraphicsRegisterFlagsSurfaceLoadStore), "register image");
    CK(cudaGraphicsMapResources(1, &r, 0), "map");
    CK(cudaGraphicsSubResourceGetMappedArray(&a, r, 0, 0), "array");
    memset(&rd, 0, sizeof rd);
    rd.resType = cudaResourceTypeArray;
    rd.res.array.array = a;
    CK(cudaCreateSurfaceObject(&so, &rd), "surface");
    fill_surface<<<dim3(W / 16, H / 16), dim3(16, 16)>>>(so, W, H);
    CK(cudaGetLastError(), "kernel");
    CK(cudaDeviceSynchronize(), "sync");
    cudaDestroySurfaceObject(so);
    CK(cudaGraphicsUnmapResources(1, &r, 0), "unmap");
    glGenFramebuffers(1, &fb);
    glBindFramebuffer(GL_FRAMEBUFFER, fb);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, t, 0);
    glReadPixels(0, 0, W, H, GL_RGBA, GL_UNSIGNED_BYTE, got);
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            unsigned char *e = expect + (y * W + x) * 4;
            e[0] = (unsigned char)(x * 3);
            e[1] = (unsigned char)(y * 5);
            e[2] = (unsigned char)((x ^ y) & 255);
            e[3] = 200;
        }
    snprintf(d, dn, "fbo status 0x%x, gl error 0x%x", glCheckFramebufferStatus(GL_FRAMEBUFFER), glGetError());
    glBindFramebuffer(GL_FRAMEBUFFER, 0);
    glDeleteFramebuffers(1, &fb);
    cudaGraphicsUnregisterResource(r);
    glDeleteTextures(1, &t);
    return memcmp(expect, got, sizeof got) == 0;
}

int main(void) {
    off = snprintf(out, sizeof out, "{");
    PFNEGLQUERYDEVICESEXTPROC qd = (PFNEGLQUERYDEVICESEXTPROC)eglGetProcAddress("eglQueryDevicesEXT");
    PFNEGLGETPLATFORMDISPLAYEXTPROC gpd = (PFNEGLGETPLATFORMDISPLAYEXTPROC)eglGetProcAddress("eglGetPlatformDisplayEXT");
    EGLDeviceEXT dev[4];
    EGLint nd = 0;
    if (!qd || !gpd || !qd(4, dev, &nd) || nd < 1) {
        printf("JSDK_GL_INTEROP={\"error\":\"no EGL device (eglQueryDevicesEXT)\"}\n");
        return 2;
    }
    EGLDisplay dpy = gpd(EGL_PLATFORM_DEVICE_EXT, dev[0], NULL);
    EGLint maj, min;
    if (!eglInitialize(dpy, &maj, &min)) {
        printf("JSDK_GL_INTEROP={\"error\":\"eglInitialize 0x%x\"}\n", eglGetError());
        return 2;
    }
    EGLint ca[] = {EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT, EGL_RED_SIZE, 8,
                   EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8, EGL_NONE};
    EGLConfig cfg;
    EGLint nc = 0;
    eglBindAPI(EGL_OPENGL_ES_API);
    if (!eglChooseConfig(dpy, ca, &cfg, 1, &nc) || nc < 1) {
        printf("JSDK_GL_INTEROP={\"error\":\"eglChooseConfig 0x%x\"}\n", eglGetError());
        return 2;
    }
    EGLint pa[] = {EGL_WIDTH, W, EGL_HEIGHT, H, EGL_NONE};
    EGLSurface surf = eglCreatePbufferSurface(dpy, cfg, pa);
    EGLint xa[] = {EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE};
    EGLContext ctx = eglCreateContext(dpy, cfg, EGL_NO_CONTEXT, xa);
    if (surf == EGL_NO_SURFACE || ctx == EGL_NO_CONTEXT || !eglMakeCurrent(dpy, surf, surf, ctx)) {
        printf("JSDK_GL_INTEROP={\"error\":\"context 0x%x\"}\n", eglGetError());
        return 2;
    }
    off += snprintf(out + off, sizeof out - off, "\"gl_vendor\":\"%s\",\"gl_renderer\":\"%s\",\"gl_version\":\"%s\",",
                    (const char *)glGetString(GL_VENDOR), (const char *)glGetString(GL_RENDERER),
                    (const char *)glGetString(GL_VERSION));
    {
        cudaDeviceProp p;
        int dv = 0;
        if (cudaGetDevice(&dv) == cudaSuccess && cudaGetDeviceProperties(&p, dv) == cudaSuccess)
            off += snprintf(out + off, sizeof out - off, "\"cuda_device\":\"%s\",\"sm\":\"%d.%d\",", p.name, p.major, p.minor);
        unsigned cnt = 0;
        int gd[4];
        cudaError_t e = cudaGLGetDevices(&cnt, gd, 4, cudaGLDeviceListAll);
        off += snprintf(out + off, sizeof out - off, "\"cudaGLGetDevices\":\"%s\",\"gl_cuda_devices\":%u,", cudaGetErrorString(e), cnt);
        off--;   /* rec() adds the separator */
    }

    {
        static const struct { const char *name; int (*fn)(char *, size_t); } T[] = {
            {"buf_cuda_to_gl", buf_cuda_to_gl}, {"buf_gl_to_cuda", buf_gl_to_cuda},
            {"tex_gl_to_cuda", tex_gl_to_cuda}, {"tex_cuda_to_gl", tex_cuda_to_gl}};
        for (unsigned i = 0; i < sizeof T / sizeof T[0]; i++) {
            char d[256] = "";
            int ok = T[i].fn(d, sizeof d);
            rec(T[i].name, ok, d);
        }
    }
    off += snprintf(out + off, sizeof out - off, ",\"failures\":%d}", fails);
    printf("JSDK_GL_INTEROP=%s\n", out);
    eglMakeCurrent(dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
    eglDestroyContext(dpy, ctx);
    eglDestroySurface(dpy, surf);
    eglTerminate(dpy);
    return fails ? 1 : 0;
}
