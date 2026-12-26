/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * For jpeg_test.sh: the JPEG library of nvjpegenc, as jpeglib.h declares it. It does not compress: jpeg_finish_compress writes
 * the JPEG file STUB_JPEG to the destination. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "jpeglib.h"

struct jpeg_error_mgr *jpeg_std_error(struct jpeg_error_mgr *e) { return memset(e, 0, sizeof(*e)); }
void jpeg_CreateCompress(j_compress_ptr c, int version, size_t size) {
  struct jpeg_error_mgr *e = c->err;
  if (version != JPEG_LIB_VERSION || size != sizeof(*c))
    abort();
  memset(c, 0, sizeof(*c));
  c->err = e;
  c->comp_info = calloc(MAX_COMPONENTS, sizeof(jpeg_component_info));
}
void jpeg_destroy_compress(j_compress_ptr c) { free(c->comp_info); c->comp_info = NULL; }
void jpeg_set_defaults(j_compress_ptr c) { (void)c; }
void jpeg_set_colorspace(j_compress_ptr c, J_COLOR_SPACE s) { (void)c; (void)s; }
void jpeg_suppress_tables(j_compress_ptr c, boolean b) { (void)c; (void)b; }
void jpeg_set_quality(j_compress_ptr c, int q, boolean b) { (void)c; (void)q; (void)b; }
void jpeg_start_compress(j_compress_ptr c, boolean b) { (void)b; c->dest->init_destination(c); }
JDIMENSION jpeg_write_raw_data(j_compress_ptr c, JSAMPIMAGE d, JDIMENSION n) { (void)c; (void)d; return n; }
void jpeg_finish_compress(j_compress_ptr c) {
  FILE *f = fopen(getenv("STUB_JPEG"), "rb");
  size_t n = f ? fread(c->dest->next_output_byte, 1, c->dest->free_in_buffer, f) : 0;
  if (!n)
    abort();
  fclose(f);
  c->dest->next_output_byte += n;
  c->dest->free_in_buffer -= n;
  c->dest->term_destination(c);
}

/* the test decodes nothing */
#define NOT_USED(type, f, args) \
  type f args { abort(); }
NOT_USED(void, jpeg_CreateDecompress, (j_decompress_ptr c, int version, size_t size))
NOT_USED(void, jpeg_abort_decompress, (j_decompress_ptr c))
NOT_USED(void, jpeg_destroy_decompress, (j_decompress_ptr c))
NOT_USED(JHUFF_TBL *, jpeg_alloc_huff_table, (j_common_ptr c))
NOT_USED(int, jpeg_read_header, (j_decompress_ptr c, boolean b))
NOT_USED(boolean, jpeg_start_decompress, (j_decompress_ptr c))
NOT_USED(JDIMENSION, jpeg_read_raw_data, (j_decompress_ptr c, JSAMPIMAGE d, JDIMENSION n))
NOT_USED(boolean, jpeg_finish_decompress, (j_decompress_ptr c))
NOT_USED(boolean, jpeg_resync_to_restart, (j_decompress_ptr c, int d))
