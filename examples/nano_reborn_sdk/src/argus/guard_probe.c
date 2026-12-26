/* SPDX-License-Identifier: MIT
 * PC test (argus_host_test.sh): guard_probe NAME|PATH -> dlopen it; prints the path it came from. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <link.h>
#include <stdio.h>
int main(int argc, char **argv) {
  void *h = dlopen(argv[1], RTLD_NOW);
  if (!h) { printf("DLOPEN_FAIL %s\n", dlerror()); return 2; }
  struct link_map *m; dlinfo(h, RTLD_DI_LINKMAP, &m);
  printf("LOADED %s\n", m->l_name);
  return 0;
}
