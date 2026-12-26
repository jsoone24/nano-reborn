/* F2 build shim (CUDA translation units only, never shipped).
 *
 * Noble's glibc 2.39 aarch64 <bits/math-vector.h> declares SVE vector-math entry points with
 * the ACLE builtin types __SVFloat32_t/__SVFloat64_t/__SVBool_t whenever GCC >= 10. The EDG
 * front end of nvcc 11.8 (cudafe++) does not know these builtins and stops with
 * 'identifier "__SVFloat64_t" is undefined'. For CUDA translation units keep glibc's default
 * empty SIMD declarations instead; scalar <math.h> is unchanged. Host-only translation units
 * (no __CUDACC__) get the real header through #include_next.
 */
#if defined(__CUDACC__)
#include <bits/libm-simd-decl-stubs.h>
#else
#include_next <bits/math-vector.h>
#endif
