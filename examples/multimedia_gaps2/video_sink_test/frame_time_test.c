/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * jnr_frame_time.h with known times. */
#undef NDEBUG
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

#include "jnr_frame_time.h"

static int near_to(double a, double b) { return fabs(a - b) < 1e-6 * (1 + fabs(b)); }

int main(void) {
  struct jnr_frame_time t;
  double jitter, mean, highest;
  jnr_frame_time_init(&t);
  assert(jnr_frame_time_get(&t, &jitter, &mean, &highest) == 0 && jitter == 0 && mean == 0 && highest == 0);
  jnr_frame_time_add(&t, 1000);
  assert(jnr_frame_time_get(&t, &jitter, &mean, &highest) == 0);
  /* intervals 10, 20, 30, 40: mean 25, deviation sqrt(125), farthest 15 */
  jnr_frame_time_add(&t, 1010);
  jnr_frame_time_add(&t, 1030);
  jnr_frame_time_add(&t, 1060);
  jnr_frame_time_restart(&t); /* a pause of 9000 does not count */
  jnr_frame_time_add(&t, 10060);
  jnr_frame_time_add(&t, 10100);
  assert(jnr_frame_time_get(&t, &jitter, &mean, &highest) == 4);
  assert(near_to(mean, 25) && near_to(jitter, sqrt(125)) && near_to(highest, 15));
  /* a million intervals against the sums of the definition */
  jnr_frame_time_init(&t);
  int64_t now = 1;
  double sum = 0, squares = 0, most = 0, least = 1e9;
  srand(1);
  jnr_frame_time_add(&t, now);
  for (int i = 0; i < 1000000; i++) {
    int d = 16000 + rand() % 1500;
    now += d;
    sum += d;
    squares += (double)d * d;
    most = d > most ? d : most;
    least = d < least ? d : least;
    jnr_frame_time_add(&t, now);
  }
  assert(jnr_frame_time_get(&t, &jitter, &mean, &highest) == 1000000);
  double m = sum / 1e6;
  assert(near_to(mean, m) && fabs(jitter - sqrt(squares / 1e6 - m * m)) < 1e-3 && near_to(highest, fmax(most - m, m - least)));
  puts("ok");
  return 0;
}
