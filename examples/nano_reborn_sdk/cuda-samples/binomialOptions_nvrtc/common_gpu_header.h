/* SPDX-License-Identifier: MIT */
/* Copyright (c) 2026 Nano Reborn contributors */
/*
 * Sizes of the binomialOptions_nvrtc kernel. It works through NUM_STEPS time steps in blocks of TIME_STEPS, and keeps
 * CACHE_SIZE option values in shared memory. A block needs CACHE_DELTA values on top of the CACHE_STEP it finishes.
 */
#ifndef JNR_COMMON_GPU_HEADER_H
#define JNR_COMMON_GPU_HEADER_H

#define TIME_STEPS 16
#define CACHE_SIZE 256
#define CACHE_DELTA (TIME_STEPS * 2)
#define CACHE_STEP (CACHE_SIZE - CACHE_DELTA)

#if (NUM_STEPS % CACHE_DELTA) != 0
#error NUM_STEPS must be a multiple of CACHE_DELTA
#endif

#endif
