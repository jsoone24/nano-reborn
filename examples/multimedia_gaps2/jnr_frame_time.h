/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * Statistics of the time between frames, for the property "profile" of nveglglessink. All times are microseconds.
 *
 *   mean     sum(interval) / n
 *   jitter   the standard deviation: sqrt(sum((interval - mean)^2) / n)
 *   highest  the largest |interval - mean|. The mean is that of all intervals, so only the shortest and the longest interval
 *            can be the farthest: these two are kept, and the difference is taken at the end.
 *
 * The sums are of (interval - first interval). This does not change the deviation, and it keeps the numbers small.
 *
 * One thread draws and calls add. restart may come from another thread at the same time, because the element calls it when
 * its state changes; so it only leaves a mark, and add does the work. */
#ifndef JNR_FRAME_TIME_H
#define JNR_FRAME_TIME_H

#include <math.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>

struct jnr_frame_time {
  atomic_bool gap;  /* restart was called after the last frame */
  bool running;     /* previous is valid */
  int64_t previous; /* time of the last frame */
  uint64_t n;       /* number of intervals */
  int64_t first, shortest, longest;
  double sum, sum_of_squares; /* of (interval - first) */
};

static inline void jnr_frame_time_init(struct jnr_frame_time *t) {
  *t = (struct jnr_frame_time){.running = false};
}

/* The next frame starts a new interval. The intervals so far still count. */
static inline void jnr_frame_time_restart(struct jnr_frame_time *t) {
  atomic_store(&t->gap, true);
}

/* A frame was drawn at the time now. */
static inline void jnr_frame_time_add(struct jnr_frame_time *t, int64_t now) {
  int64_t interval = now - t->previous;
  bool complete = !atomic_exchange(&t->gap, false) && t->running;
  t->previous = now;
  t->running = true;
  if (!complete)
    return;
  if (t->n++ == 0)
    t->first = t->shortest = t->longest = interval;
  if (interval < t->shortest)
    t->shortest = interval;
  if (interval > t->longest)
    t->longest = interval;
  double shifted = (double)(interval - t->first);
  t->sum += shifted;
  t->sum_of_squares += shifted * shifted;
}

/* Returns the number of intervals. With no interval all results are 0. */
static inline uint64_t jnr_frame_time_get(const struct jnr_frame_time *t, double *jitter, double *mean, double *highest) {
  *jitter = *mean = *highest = 0;
  if (t->n == 0)
    return 0;
  double n = (double)t->n, shifted_mean = t->sum / n;
  double variance = t->sum_of_squares / n - shifted_mean * shifted_mean;
  *mean = (double)t->first + shifted_mean;
  *jitter = variance > 0 ? sqrt(variance) : 0; /* rounding can give a small negative number */
  *highest = fmax((double)t->longest - *mean, *mean - (double)t->shortest);
  return t->n;
}

#endif
