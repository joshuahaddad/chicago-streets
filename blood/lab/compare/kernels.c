// The naive kernels in C, built with the clang that Blood uses, to separate the language from LLVM's rules.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

__attribute__((noinline)) static double dot(const double *a, const double *b, size_t n) {
    double acc = 0;
    for (size_t i = 0; i < n; i++) acc += a[i] * b[i];
    return acc;
}

__attribute__((noinline)) static uint64_t sum(const uint64_t *a, size_t n) {
    uint64_t acc = 0;
    for (size_t i = 0; i < n; i++) acc += a[i];
    return acc;
}

__attribute__((noinline)) static void matmul(const double *a, const double *b, double *restrict c, size_t n) {
    for (size_t i = 0; i < n; i++) {
        for (size_t j = 0; j < n; j++) c[i * n + j] = 0;
        for (size_t p = 0; p < n; p++)
            for (size_t j = 0; j < n; j++) c[i * n + j] += a[i * n + p] * b[p * n + j];
    }
}

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e9 + t.tv_nsec;
}

#define BEST(name, n, runs, reps, call)                              \
    do {                                                             \
        double best = 1e300;                                         \
        for (int r = 0; r < (runs); r++) {                           \
            double from = now();                                     \
            for (int k = 0; k < (reps); k++) {                       \
                call;                                                \
                __asm__ volatile("" : : : "memory");                 \
            }                                                        \
            double took = (now() - from) / (reps);                   \
            if (took < best) best = took;                            \
        }                                                            \
        printf("%s\t%zu\t%.1f\n", name, (size_t)(n), best);          \
    } while (0)

int main(void) {
    size_t n = 1000000;
    double *a = malloc(n * 8), *b = malloc(n * 8), *c = malloc(n * 8);
    uint64_t *w = malloc(n * 8);
    for (size_t i = 0; i < n; i++) a[i] = rand() / 1e9 - 1, b[i] = rand() / 1e9 - 1, w[i] = i;
    __asm__ volatile("" : : "r"(a), "r"(b), "r"(w) : "memory");  // or the calls are hoisted out of the timing loop
    volatile double keep;
    volatile uint64_t keep_sum;
    BEST("c_dot", 1024, 21, 2000, keep = dot(a, b, 1024));
    BEST("c_sum", 1024, 21, 2000, keep_sum = sum(w, 1024));
    BEST("c_dot", n, 21, 3, keep = dot(a, b, n));
    BEST("c_sum", n, 21, 3, keep_sum = sum(w, n));
    BEST("c_matmul_ikj", 64, 5, 50, matmul(a, b, c, 64));
    BEST("c_matmul_ikj", 256, 5, 3, matmul(a, b, c, 256));
    BEST("c_matmul_ikj", 512, 5, 1, matmul(a, b, c, 512));
    (void)keep;
    (void)keep_sum;
}
