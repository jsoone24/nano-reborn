/* Portable CPU transport smoke. Never a CUDA/Nano hardware qualification. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    const size_t n = 4096;
    uint32_t *a = calloc(n, sizeof(*a));
    if (a == NULL) {
        fputs("allocation failed\n", stderr);
        return 2;
    }
    uint64_t sum = 0;
    for (size_t i = 0; i < n; ++i) {
        a[i] = (uint32_t)i;
        sum += a[i];
    }
    const uint64_t expected = (uint64_t)n * (n - 1) / 2;
    for (size_t i = 0; i < n; ++i) {
        if (a[i] != i) {
            free(a);
            return 3;
        }
    }
    free(a);
    if (sum != expected) return 4;
    printf("CPU_C_SMOKE_PASS elements=%zu sum=%llu\n", n, (unsigned long long)sum);
    return 0;
}
