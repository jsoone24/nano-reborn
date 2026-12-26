/* SPDX-License-Identifier: MIT
 * PC test only (argus_host_test.sh): LD_PRELOAD for the gst_run client that drives two helper_stop branches the plain
 * mock cannot reach. Never built into a kit or image.
 *   JNR_WD_HIDE_STATUS=1      fopen("/proc/<pid>/status") of another process fails (ENOENT): the bridge's SigCgt read
 *                             is unreadable (-1), so helper_stop must send one SIGINT
 *   JNR_WD_HOLD_FIRST_READ=1  the bridge's read_frame poll (2 FIFOs, a timeout above 0) waits on the wake pipe only, so
 *                             the frame pipe fills unread and got_bytes stays FALSE until the stop: helper_stop's
 *                             0-timeout probe must find the waiting bytes and take the streaming rung
 * The constructor reads both switches and removes LD_PRELOAD and the switches from the environment, so the helper
 * (spawned with environ) does not inherit the preload. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int hide_status, hold_read;

__attribute__((constructor)) static void wd_init(void) {
  hide_status = getenv("JNR_WD_HIDE_STATUS") != NULL;
  hold_read = getenv("JNR_WD_HOLD_FIRST_READ") != NULL;
  unsetenv("LD_PRELOAD");
  unsetenv("JNR_WD_HIDE_STATUS");
  unsetenv("JNR_WD_HOLD_FIRST_READ");
}

FILE *fopen(const char *path, const char *mode) {
  static FILE *(*real)(const char *, const char *);
  if (!real)
    real = (FILE * (*)(const char *, const char *)) dlsym(RTLD_NEXT, "fopen");
  int pid;
  char tail[16];
  if (hide_status && sscanf(path, "/proc/%d/%15s", &pid, tail) == 2 && !strcmp(tail, "status") && pid != getpid()) {
    errno = ENOENT;
    return NULL;
  }
  return real(path, mode);
}

static int is_fifo(int fd) {
  struct stat st;
  return fd >= 0 && fstat(fd, &st) == 0 && S_ISFIFO(st.st_mode);
}

int poll(struct pollfd *fds, nfds_t n, int timeout) {
  static int (*real)(struct pollfd *, nfds_t, int);
  if (!real)
    real = (int (*)(struct pollfd *, nfds_t, int))dlsym(RTLD_NEXT, "poll");
  if (hold_read && n == 2 && timeout > 0 && is_fifo(fds[0].fd) && is_fifo(fds[1].fd)) {
    /* read_frame: {frame fd, wake fd}; report only the wake pipe (flushing) */
    int r = real(&fds[1], 1, -1);
    fds[0].revents = 0;
    return r;
  }
  return real(fds, n, timeout);
}
