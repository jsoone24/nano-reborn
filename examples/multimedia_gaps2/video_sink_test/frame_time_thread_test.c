/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * jnr_frame_time.h: one thread draws while another one restarts the measurement. Build it with -fsanitize=thread. */
#undef NDEBUG
#include <assert.h>
#include <pthread.h>
#include <stdio.h>

#include "jnr_frame_time.h"

static struct jnr_frame_time t;
static atomic_bool stop;

static void *restart(void *unused) {
  while (!atomic_load(&stop))
    jnr_frame_time_restart(&t);
  return unused;
}

int main(void) {
  pthread_t thread;
  double jitter, mean, highest;
  jnr_frame_time_init(&t);
  assert(!pthread_create(&thread, NULL, restart, NULL));
  for (int i = 0; i < 100000; i++)
    jnr_frame_time_add(&t, i * 10);
  atomic_store(&stop, true);
  pthread_join(thread, NULL);
  /* the intervals that were counted are all whole ones */
  if (jnr_frame_time_get(&t, &jitter, &mean, &highest))
    assert(mean == 10 && jitter == 0 && highest == 0);
  puts("ok");
  return 0;
}
