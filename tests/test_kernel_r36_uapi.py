"""The kernel patches answer every driver request whose number, size or layout differs between the public headers of
L4T R32.7.6 and R36.4.4.

DECISIONS holds one row for each such request.  The rule behind it:
  * R32 hardware support can do it: the request is translated to the R32 handler or served by new code;
  * it needs hardware or a driver part that Tegra210 or this R32-derived driver does not have: the error (or the empty result) that
    the R36.4.4 driver source gives in the same state (HAL operation absent, characteristics flag off, no scheduler, device
    instance id 0).  R36.4.4 itself may have that part on every chip, as for GET_GR_CONTEXT, the scheduler and TSG sharing;
  * the request belongs to a device node that this kernel does not create: no answer is needed.
Answers checks that the table and the patches name the same requests.  Returned builds the dispatch code that the patches add on the
host, with stubs for the kernel, and compares what it returns with the table; the R32 handlers behind "translated" are not run.
Set NANO_R36_SOURCES to public_sources.tbz2 of R36.4.4 (or the folder unpacked from it) and NANO_R32_KERNEL to the unpacked R32.7.6
kernel source to repeat the comparison of the headers."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import kernel_series
import r36_uapi_compare as compare

R36 = os.environ.get('NANO_R36_SOURCES')
R32 = os.environ.get('NANO_R32_KERNEL', kernel_series.ROOT / 'third_party/sources/nvidia-kernel-r32.7.6/kernel')
GPU = 'NVGPU_GPU_IOCTL_R36_'
LAUNCH = 'drivers/gpu/nvgpu/os/linux/ioctl_r36_launch.h'

# (driver, type, number): (state, R36 request number, answer, text that a patch of the series must add)
DECISIONS = {
    # same command, larger argument: translated to the R32 handler (nvgpu 0042)
    ('nvgpu', 'A', 3): ('changed', 0xc0204103, 'translated', 'case NVGPU_AS_IOCTL_R36_FREE_SPACE:'),
    ('nvgpu', 'A', 6): ('changed', 0xc0204106, 'translated', 'case NVGPU_AS_IOCTL_R36_ALLOC_SPACE:'),
    ('nvgpu', 'G', 3): ('changed', 0x40304703, 'translated', 'case ' + GPU + 'ZBC_SET_TABLE:'),
    ('nvgpu', 'G', 4): ('changed', 0xc0384704, 'translated', 'case ' + GPU + 'ZBC_QUERY_TABLE:'),
    ('nvgpu', 'G', 8): ('changed', 0xc0404708, 'translated', 'case ' + GPU + 'ALLOC_AS:'),
    ('nvgpu', 'G', 9): ('changed', 0xc0184709, 'translated', 'case ' + GPU + 'OPEN_TSG:'),
    ('nvgpu', 'H', 128): ('changed', 0xc0684880, 'translated', 'if (cmd == NVGPU_IOCTL_CHANNEL_R36_SETUP_BIND)'),
    ('nvgpu', 'T', 11): ('moved', 0xc018540b, 'translated', 'r36x_bind_channel_ex'),
    # only in R36
    ('nvgpu', 'A', 13): ('r36-only', 0xc020410d, '-ENOTTY', 'MAPPING_MODIFY (13) and REMAP (14) exist only in R36'),
    ('nvgpu', 'A', 14): ('r36-only', 0xc010410e, '-ENOTTY', 'MAPPING_MODIFY (13) and REMAP (14) exist only in R36'),
    ('nvgpu', 'D', 27): ('r36-only', 0x8008441b, '-EINVAL', 'case 27:	/* GET_GR_CONTEXT_SIZE */'),
    ('nvgpu', 'D', 28): ('r36-only', 0x4010441c, '-EINVAL', 'case 28:	/* GET_GR_CONTEXT */'),
    ('nvgpu', 'D', 29): ('r36-only', 0x4008441d, 'served', '#define NVGPU_DBG_GPU_IOCTL_R36_TSG_SET_TIMESLICE'),
    ('nvgpu', 'D', 30): ('r36-only', 0x8008441e, 'served', '#define NVGPU_DBG_GPU_IOCTL_R36_TSG_GET_TIMESLICE'),
    ('nvgpu', 'D', 31): ('r36-only', 0xc020441f, 'served', '#define NVGPU_DBG_GPU_IOCTL_R36_GET_MAPPINGS'),
    ('nvgpu', 'D', 32): ('r36-only', 0xc0104420, 'served', '#define NVGPU_DBG_GPU_IOCTL_R36_ACCESS_GPU_VA'),
    ('nvgpu', 'D', 33): ('r36-only', 0x40044421, '-ENOSYS', 'case 33:	/* SET_SCHED_EXIT_WAIT_FOR_ERRBAR */'),
    ('nvgpu', 'G', 41): ('r36-only', 0xc0184729, '-EINVAL', 'case ' + GPU + 'REGISTER_BUFFER:'),
    ('nvgpu', 'G', 42): ('r36-only', 0xc018472a, '-EINVAL', 'case ' + GPU + 'GET_BUFFER_INFO:'),
    ('nvgpu', 'G', 43): ('r36-only', 0xc010472b, 'served', 'case ' + GPU + 'GET_GPC_LOCAL_TO_PHYSICAL_MAP:'),
    ('nvgpu', 'G', 44): ('r36-only', 0xc010472c, 'served', 'case ' + GPU + 'GET_GPC_LOCAL_TO_LOGICAL_MAP:'),
    ('nvgpu', 'T', 13): ('r36-only', 0x4008540d, '-ENOSYS', 'case 13:	/* SET_L2_MAX_WAYS_EVICT_LAST */'),
    ('nvgpu', 'T', 14): ('r36-only', 0x8008540e, '-ENOSYS', 'case 14:	/* GET_L2_MAX_WAYS_EVICT_LAST */'),
    ('nvgpu', 'T', 15): ('r36-only', 0x4008540f, 'ignored', 'case 15:	/* SET_L2_SECTOR_PROMOTION'),
    ('nvgpu', 'T', 16): ('r36-only', 0x40205410, '-ENOSYS', 'case 16:	/* BIND_SCHEDULING_DOMAIN'),
    ('nvgpu', 'T', 17): ('r36-only', 0xc0185411, '-ENOTTY', 'case 17:	/* READ_ALL_SM_ERROR_STATES */'),
    ('nvgpu', 'T', 18): ('r36-only', 0xc0105412, 'served', 'cmd == NVGPU_TSG_IOCTL_R36_CREATE_SUBCONTEXT'),
    ('nvgpu', 'T', 19): ('r36-only', 0x40085413, 'served', 'cmd == NVGPU_TSG_IOCTL_R36_DELETE_SUBCONTEXT'),
    ('nvgpu', 'T', 20): ('r36-only', 0xc0185414, '-EINVAL', '/* 20, 21: GET/REVOKE_SHARE_TOKEN */'),
    ('nvgpu', 'T', 21): ('r36-only', 0x40185415, '-EINVAL', '/* 20, 21: GET/REVOKE_SHARE_TOKEN */'),
    # nvhost: syncpoint allocation and channel requests of the R36 host1x driver; -ENOTTY from both nodes
    ('nvhost', 'H', 18): ('changed', 0xc0104812, '-ENOTTY', 'nvhost-ctrl: unsupported ioctl'),
    ('nvhost', 'H', 19): ('moved', 0xc0104813, '-ENOTTY', 'nvhost-ctrl: unsupported ioctl'),
    ('nvhost', 'H', 20): ('changed', 0xc0184814, '-ENOTTY', 'nvhost-ctrl: unsupported ioctl'),
    ('nvhost', 'H', 31): ('r36-only', 0xc008481f, '-ENOTTY', 'nvhost: unsupported ioctl'),
    ('nvhost', 'H', 32): ('r36-only', 0xc0104820, '-ENOTTY', 'nvhost: unsupported ioctl'),
    ('nvmap', 'N', 3): ('changed', 0x40144e03, 'translated', 'if (cmd == NVMAP_IOC_R36_ALLOC)'),
    ('nvmap', 'N', 21): ('changed', 0x80044e15, 'served', 'if (cmd == NVMAP_IOC_R36_GET_IVM_HEAPS)'),
    ('nvmap', 'N', 27): ('changed', 0x80484e1b, 'served', 'if (cmd == NVMAP_IOC_R36_PARAMETERS)'),
    ('nvmap', 'N', 105): ('changed', 0x80304e69, 'translated', 'cmd == NVMAP_IOC_R36_QUERY_HEAP_PARAMS'),
    ('nvmap', 'N', 103): ('r36-only', 0x80204e67, '-EPERM', 'cmd == NVMAP_IOC_R36_GET_SCIIPCID'),
    ('nvmap', 'N', 104): ('r36-only', 0x80204e68, '-EPERM', 'cmd == NVMAP_IOC_R36_HANDLE_FROM_SCIIPCID'),
    ('nvmap', 'N', 106): ('r36-only', 0xc00c4e6a, 'served', 'if (cmd == NVMAP_IOC_R36_DUP_HANDLE)'),
    # several handles in one dma-buf: R32 has no such exporter
    ('nvmap', 'N', 107): ('r36-only', 0x80284e6b, '-ENOTTY', 'cmd != NVMAP_IOC_R36_DUP_HANDLE'),
}
# device nodes of the R36 domain scheduler and profiler, which this kernel does not create
for t, nrs in (('F', range(1, 5)), ('N', range(1, 4)), ('P', range(1, 14))):
    DECISIONS.update({('nvgpu', t, n): ('r36-only', None, 'no node', None) for n in nrs})
# requests that only the older headers have keep their R32 handler
R32_ONLY = {('nvgpu', 'H', 100), ('nvgpu', 'H', 121), ('nvgpu', 'H', 125),
            ('nvmap', 'N', 5), ('nvmap', 'N', 10), ('nvmap', 'N', 11), ('nvmap', 'N', 14), ('nvmap', 'N', 18), ('nvmap', 'N', 100)}
# characteristics flags: the bits that only R32 defines are cleared, these R36-only bits are set
R32_ONLY_FLAGS = {1, 7, 23}
R36_CLASS_FLAGS = {40: '2D', 41: '3D', 42: 'COMPUTE', 43: 'I2M', 44: 'ZBC'}


def added():
    """Every line that a patch of the kernel series adds and that no later patch takes away."""
    lines = {}
    for what in ('linux', 'nvgpu', 'nvmap'):
        for p in kernel_series.patches(what):
            for _, _, hunks in kernel_series.sections(p.read_text()):
                for _, body in hunks:
                    for l in body:
                        if l[0] in '+-':
                            lines[l[1:]] = lines.get(l[1:], 0) + (1 if l[0] == '+' else -1)
    return '\n'.join(l for l, n in lines.items() if n > 0)


class Answers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.added = added()

    def test_every_request_has_its_answer_in_the_patches(self):
        for k, (_, _, answer, text) in DECISIONS.items():
            if text:
                self.assertIn(text, self.added, (k, answer))

    def test_mapping_keeps_its_start_in_the_buffer(self):
        self.assertIn('mapped_buffer->buffer_offset = phys_offset;', self.added)

    def test_flags(self):
        self.assertIn('NVGPU_GPU_FLAGS_R32_ONLY_MASK	(%s)' % ' | '.join('BIT_ULL(%d)' % b for b in sorted(R32_ONLY_FLAGS)), self.added)
        for b, n in R36_CLASS_FLAGS.items():
            self.assertRegex(self.added, r'NVGPU_GPU_FLAGS_R36_SUPPORT_%s\s+BIT_ULL\(%d\)' % (n, b))

    def test_request_numbers_of_the_translation(self):
        """The argument structures in the header of nvgpu 0042 give the request numbers of the R36 header."""
        head = kernel_series.created(LAUNCH, 'nvgpu')
        asserts = dict(re.findall(r'static_assert\((NVGPU\w+_R36_\w+) == (0x[0-9a-f]+)\);', head))
        want = {v[1] for k, v in DECISIONS.items() if k[0] == 'nvgpu' and v[0] == 'changed'}
        self.assertEqual({int(v, 16) for v in asserts.values()}, want)


def after(what, patch, name, needle, whole=False):
    """The lines of a file after the hunk with `needle`, up to the last line that the patch adds (or the whole hunk)."""
    p = next(p for p in kernel_series.patches(what) if p.name.startswith(patch))
    for _, new, hunks in kernel_series.sections(p.read_text()):
        for _, body in hunks:
            if new.endswith(name) and any(l[0] == '+' and needle in l for l in body):
                last = len(body) if whole else max(i for i, l in enumerate(body) if l[0] == '+') + 1
                return '\n'.join(l[1:] for l in body[:last] if l[0] != '-') + '\n'
    raise ValueError('%s: no hunk of %s adds %r' % (p.name, name, needle))


def cut(text, first, last):
    """The part of a source text from the line that starts with `first` to the end of the function `last`."""
    a = text.index('\n' + first) + 1
    return text[a:text.index('\n}\n', re.search(r'^\w[^;]*?\b%s\([^;{]*\)\n\{' % last, text, re.M).start()) + 3]


# The kernel functions that the code of the patches calls.  "User" pointers are pointers of the program.
STUBS = r'''
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <linux/ioctl.h>
#include <linux/types.h>
#include HEADER
typedef uint8_t u8; typedef int32_t s32; typedef uint32_t u32; typedef uint64_t u64; typedef unsigned int fmode_t;
#define static_assert _Static_assert
#define BUILD_BUG_ON(x) _Static_assert(!(x), #x)
#define BIT(n) (1UL << (n))
#define BIT32(n) (1U << (n))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define READ_ONCE(x) (x)
#define min(a, b) ((a) < (b) ? (a) : (b))
#define max(a, b) ((a) > (b) ? (a) : (b))
#define min_t(t, a, b) min((t)(a), (t)(b))
static int copy_from_user(void *to, const void *from, size_t n) { memcpy(to, from, n); return 0; }
static int copy_to_user(void *to, const void *from, size_t n) { memcpy(to, from, n); return 0; }
#define put_user(v, p) (*(p) = (v), 0)
static void *memchr_inv(const void *p, int c, size_t n)
{
	for (const u8 *b = p; n; b++, n--)
		if (*b != (u8)c)
			return (void *)b;
	return NULL;
}
'''

NVGPU = r'''
struct file { fmode_t f_mode; };
struct dma_buf { struct file *file; u64 size; u8 *data; int refs, begun, ended, dir; };
struct iosys_map { u8 *p; };
struct nvgpu_mapped_buf { u64 addr, size, buffer_offset; struct { struct dma_buf *dmabuf; } os_priv; };
struct nvgpu_rbtree_node { struct nvgpu_mapped_buf m; };
struct vm_gk20a { int update_gmmu_lock, num_user_mapped_buffers; struct nvgpu_rbtree_node *mapped_buffers; };
struct nvgpu_sched_ctrl { int control_lock; bool control_locked; };
struct gk20a;
struct tsg_gk20a { u32 timeslice_us, timeslice_timeout, timeslice_scale, runlist_id; };
struct channel_gk20a { struct vm_gk20a *vm; struct tsg_gk20a *tsg; };
struct gk20a {
	struct nvgpu_sched_ctrl sched_ctrl; u32 min_timeslice_us; struct { u32 gpc_count; } gr;
	struct { struct { int (*update_runlist)(struct gk20a *, u32, u32, bool, bool); } fifo; } ops;
};
struct dbg_session_gk20a { struct gk20a *g; int ioctl_lock; struct channel_gk20a *ch; };
enum dma_data_direction { DMA_BIDIRECTIONAL, DMA_TO_DEVICE, DMA_FROM_DEVICE };
#define FMODE_READ 1
#define FMODE_WRITE 2
#define FMODE_PREAD 8
#define FMODE_PWRITE 16
#define SZ_64K 65536
#define GFP_KERNEL 0
#define GFP_KERNEL_ACCOUNT 0
#define current 0
#define fatal_signal_pending(x) 0
#define mapped_buffer_from_rbtree_node(n) (&(n)->m)
#define tsg_gk20a_from_ch(c) ((c)->tsg)
#define gk20a_tsg_get_timeslice(t) ((t)->timeslice_us)
#define gk20a_channel_get_timescale_from_timeslice(g, us, t, s) ((void)0)
#define gk20a_idle(g) ((void)0)
#define nvgpu_dbg_gpu_get_session_channel(s) ((s)->ch)
#define kvfree free
#define kvmalloc(n, f) malloc(n)
#define get_dma_buf(d) ((d)->refs++)
#define dma_buf_put(d) ((d)->refs--)
#define iosys_map_clear(m) ((m)->p = NULL)
#define iosys_map_is_null(m) (!(m)->p)
#define iosys_map_memcpy_to(m, o, b, n) memcpy((m)->p + (o), b, n)
#define iosys_map_memcpy_from(b, m, o, n) memcpy(b, (m)->p + (o), n)
static int locked, asleep = 1;	/* no register is read and no power is taken unless gk20a_busy() ran */
static void nvgpu_mutex_acquire(int *l) { if (*l) abort(); *l = 1; locked++; }
static void nvgpu_mutex_release(int *l) { if (!*l) abort(); *l = 0; locked--; }
static int gk20a_busy(struct gk20a *g) { asleep = 0; return 0; }
static size_t asked;
static void *kvcalloc(size_t n, size_t s, int f) { asked = n; return calloc(n, s); }
static int nr_maps;
static void nvgpu_rbtree_enum_start(u64 k, struct nvgpu_rbtree_node **n, struct nvgpu_rbtree_node *root) { *n = nr_maps ? root : NULL; }
static struct nvgpu_rbtree_node *root_of_maps;
static void nvgpu_rbtree_enum_next(struct nvgpu_rbtree_node **n, struct nvgpu_rbtree_node *at)
{
	*n = at + 1 < root_of_maps + nr_maps ? at + 1 : NULL;
}
static struct nvgpu_mapped_buf *__nvgpu_vm_find_mapped_buf_range(struct vm_gk20a *vm, u64 a)
{
	for (int i = 0; i < nr_maps; i++)
		if (a >= root_of_maps[i].m.addr && a < root_of_maps[i].m.addr + root_of_maps[i].m.size)
			return &root_of_maps[i].m;
	return NULL;
}
static int dma_buf_vmap_unlocked(struct dma_buf *d, struct iosys_map *m) { m->p = d->data; return 0; }
static void dma_buf_vunmap_unlocked(struct dma_buf *d, struct iosys_map *m) { }
static int dma_buf_begin_cpu_access(struct dma_buf *d, int dir) { d->begun++; d->dir = dir; return 0; }
static int dma_buf_end_cpu_access(struct dma_buf *d, int dir) { d->ended++; return dir == d->dir ? 0 : -EIO; }
static int runlist(struct gk20a *g, u32 a, u32 b, bool c, bool d) { return 0; }
'''

NVGPU_MAIN = r'''
int main(int argc, char **argv)
{
	static union { u8 b[256]; u32 w[64]; u64 q[32]; } a;
	struct gk20a g = { .min_timeslice_us = 1000, .gr.gpc_count = 1, .ops.fifo.update_runlist = runlist };
	struct file rw = { FMODE_READ | FMODE_WRITE }, ro = { FMODE_READ };
	static u8 data[3][8192];
	struct dma_buf d[3] = { { &rw, 8192, data[0] }, { &ro, 8192, data[1] }, { &rw, 8192, data[2] } };
	/* two that follow each other, a read-only one, one whose dma-buf is not set yet */
	struct nvgpu_rbtree_node m[4] = { { { 0x10000, 4096, 4096, { &d[0] } } }, { { 0x11000, 4096, 0, { &d[2] } } },
					  { { 0x12000, 4096, 0, { &d[1] } } }, { { 0x20000, 4096, 0, { NULL } } } };
	struct vm_gk20a vm = { 0, 4, m };
	struct tsg_gk20a tsg = { 2000 };
	struct channel_gk20a ch = { &vm, &tsg };
	struct dbg_session_gk20a s = { &g, 0, &ch };
	unsigned long arg = (unsigned long)&a;
	long r;

	root_of_maps = m; nr_maps = 4;
	for (int i = 1; i + 1 < argc; i += 2) {
		unsigned int cmd = strtoul(argv[i + 1], NULL, 0);

		memset(&a, 0, sizeof(a));
		printf("%s %u %ld\n", argv[i], _IOC_NR(cmd), call(argv[i][0], &g, &s, cmd, arg));
	}
	if (!asleep || locked)
		return 1;	/* a refused request needs neither power nor a lock */

	/* GET_GPC_LOCAL_TO_PHYSICAL_MAP and _LOGICAL_MAP: {buffer size, reserved, address} */
	for (u32 cmd = 0xc010472b; cmd <= 0xc010472c; cmd++) {
		u32 map[4] = { 9, 9, 9, 9 };

		g.gr.gpc_count = 3;
		struct nvgpu_gpu_r36_gpc_map_args *p = (void *)&a;
		memset(&a, 0, sizeof(a));
		p->map_buf_size = 12; p->gpc_buf_addr = (uintptr_t)map;
		r = call('G', &g, &s, cmd, arg);
		printf("gpc %u %ld %u,%u,%u,%u\n", _IOC_NR(cmd), r, map[0], map[1], map[2], map[3]);
		p->map_buf_size = 16;
		printf("gpc_size %u %ld\n", _IOC_NR(cmd), call('G', &g, &s, cmd, arg));
	}
	printf("power %d\n", !asleep);

	/* CREATE_SUBCONTEXT writes veid 0 */
	a.w[2] = 7;
	r = call('T', &g, &s, 0xc0105412, arg);
	printf("subcontext %ld %u\n", r, a.w[2]);
	/* BIND_SCHEDULING_DOMAIN with a reserved word set */
	memset(&a, 0, sizeof(a)); a.w[3] = 1;
	printf("domain_reserved %ld\n", call('T', &g, &s, 0x40205410, arg));

	/* time slice of the debugger */
	memset(&a, 0, sizeof(a));
	r = call('D', &g, &s, 0x8008441e, arg);
	printf("slice_get %ld %u\n", r, a.w[0]);
	a.w[0] = 3999999;
	r = call('D', &g, &s, 0x4008441d, arg);
	printf("slice_set %ld %u\n", r, tsg.timeslice_us);
	a.w[0] = 4000001;
	printf("slice_long %ld\n", call('D', &g, &s, 0x4008441d, arg));

	/* GET_MAPPINGS: the number of entries; all of them for a huge count; one of them */
	struct nvgpu_r36_dbg_get_mappings_entry e[8] = {};
	struct nvgpu_r36_dbg_get_mappings_args *q = (void *)&a;
	u32 counts[3] = { 0, 0xffffffff, 1 };
	for (int i = 0; i < 3; i++) {
		*q = (struct nvgpu_r36_dbg_get_mappings_args){ .va_hi = ~0ULL, .ops_buffer = (uintptr_t)e, .count = counts[i] };
		asked = 0;
		r = call('D', &g, &s, 0xc020441f, arg);
		printf("mappings %ld n=%u more=%u asked=%zu\n", r, q->count, q->has_more, asked);
	}
	printf("entries %#llx+%#llx %#llx+%#llx\n", e[0].gpu_va, e[0].size, e[1].gpu_va, e[1].size);

	/* ACCESS_GPU_VA: a write over the end of the first mapping, which starts 4096 bytes into its buffer */
	u32 word[2] = { 0x11111111, 0x22222222 }, back[2] = {};
	struct nvgpu_r36_dbg_va_access_entry op = { .gpu_va = 0x10ffc, .data = (uintptr_t)word, .size = 8 };
	struct nvgpu_r36_dbg_va_access_args *v = (void *)&a;
	*v = (struct nvgpu_r36_dbg_va_access_args){ .ops_buf = (uintptr_t)&op, .count = 1, .cmd = 2 };
	r = call('D', &g, &s, 0xc0104420, arg);
	printf("write %ld valid=%u %#x %#x dir=%d\n", r, op.valid, *(u32 *)(data[0] + 8188), *(u32 *)data[2], d[0].dir);
	op.data = (uintptr_t)back; v->cmd = 1;
	r = call('D', &g, &s, 0xc0104420, arg);
	printf("read %ld %#x %#x dir=%d\n", r, back[0], back[1], d[0].dir);
	op.gpu_va = 0x12000; v->cmd = 2;
	printf("write_read_only %ld\n", call('D', &g, &s, 0xc0104420, arg));
	op.gpu_va = 0x20000; v->cmd = 1;
	printf("no_dmabuf %ld\n", call('D', &g, &s, 0xc0104420, arg));
	op.gpu_va = 0x30000;
	printf("unmapped %ld\n", call('D', &g, &s, 0xc0104420, arg));
	printf("balance %d %d %d\n", d[0].begun - d[0].ended, d[2].begun - d[2].ended, d[0].refs + d[1].refs + d[2].refs + locked);

	/* OPEN_TSG translation */
	struct r36_open_tsg_args t[4] = { {}, { .flags = 1 }, { .source_device_instance_id = 1 }, { .share_token = 1 } };
	struct r32_open_tsg_args o;
	printf("open_tsg %d %d %d %d\n", r36x_open_tsg(&t[0], &o), r36x_open_tsg(&t[1], &o), r36x_open_tsg(&t[2], &o), r36x_open_tsg(&t[3], &o));
	return 0;
}
'''

NVMAP = r'''
#define NVMAP_HEAP_CARVEOUT_IVM (1UL << 1)
struct nvmap_carveout_node { unsigned long heap_bit; int carveout; };
static struct { int nr_carveouts; struct nvmap_carveout_node heaps[3]; } dev, *nvmap_dev = &dev;
static int nvmap_query_heap_peer(int c) { return c; }
'''

NVMAP_MAIN = r'''
int main(int argc, char **argv)
{
	u32 mask = 9;

	for (int i = 1; i + 1 < argc; i += 2) {
		unsigned int cmd = strtoul(argv[i + 1], NULL, 0);
		printf("%s %u %ld\n", argv[i], _IOC_NR(cmd), call(cmd, (void *)&mask));
	}
	long r = nvmap_ioctl_ivm_heaps_r36(&mask);
	printf("ivm_none %ld %u\n", r, mask);
	dev.nr_carveouts = 3;
	dev.heaps[0] = (struct nvmap_carveout_node){ 1UL << 31, 0 };
	dev.heaps[1] = (struct nvmap_carveout_node){ NVMAP_HEAP_CARVEOUT_IVM, 1 };
	dev.heaps[2] = (struct nvmap_carveout_node){ NVMAP_HEAP_CARVEOUT_IVM, 3 };
	r = nvmap_ioctl_ivm_heaps_r36(&mask);
	printf("ivm_two %ld %u\n", r, mask);
	dev.heaps[2].carveout = -1;
	printf("ivm_bad %ld\n", nvmap_ioctl_ivm_heaps_r36(&mask));
	return 0;
}
'''


def run(source, header, rows):
    """Build a program and give it the requests; its output as a list of lines."""
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(compare.CC + ['-Wno-error', '-DHEADER="%s"' % Path(R32, header).resolve(), '-o', d + '/t', '-x', 'c', '-'],
                       input=source, text=True, check=True)
        args = [x for t, num in rows for x in (t, hex(num))]
        r = subprocess.run([d + '/t'] + args, capture_output=True, text=True)
    if r.returncode:
        raise AssertionError('the program ended with %d after\n%s' % (r.returncode, r.stdout))
    return r.stdout.splitlines()


@unittest.skipUnless(shutil.which('cc') and Path(R32, compare.R32[0]).is_file(), 'no C compiler or no R32 kernel source')
class Returned(unittest.TestCase):
    """What the code of the patches returns, against the answer column."""
    NUMBER = {'-EINVAL': -22, '-ENOTTY': -25, '-ENOSYS': -38, '-EPERM': -1, 'ignored': 0}

    def rows(self, driver):
        return [(k, v[1], self.NUMBER[v[2]]) for k, v in DECISIONS.items() if k[0] == driver and v[2] in self.NUMBER]

    def fixed(self, driver, lines):
        rows = self.rows(driver)
        want = ['%s %d %d' % (k[1], k[2], n) for k, _, n in rows]
        self.assertEqual(lines[:len(rows)], want)
        return dict(l.split(' ', 1) if not l.startswith(('gpc', 'mappings')) else (l, '') for l in lines[len(rows):])

    def test_nvgpu(self):
        os_linux = 'os/linux/'
        dbg = after('nvgpu', '0067-', os_linux + 'ioctl_dbg.c', 'nvgpu_r36_dbg_ioctl(struct')
        tsg = after('nvgpu', '0067-', os_linux + 'ioctl_tsg.c', 'nvgpu_r36_tsg_absent(unsigned')
        sub = after('nvgpu', '0046-', os_linux + 'ioctl_tsg.c', 'nvgpu_r36_tsg_subcontext(struct')
        gpc = after('nvgpu', '0041-', os_linux + 'ioctl_ctrl.c', 'nvgpu_gpu_r36_gpc_map(struct')
        plain = lambda t: re.sub(r'^#include.*\n', '', t, flags=re.M)
        parts = [
            STUBS, NVGPU, plain(kernel_series.created(LAUNCH, 'nvgpu')),
            plain(kernel_series.created('drivers/gpu/nvgpu/os/linux/ioctl_ctrl_r36.h', 'nvgpu')),
            cut(dbg, 'struct nvgpu_r36_dbg_get_mappings_entry', 'nvgpu_r36_dbg_ioctl'),
            cut(sub, 'struct nvgpu_r36_tsg_create_subcontext_args', 'nvgpu_r36_tsg_subcontext'),
            cut(tsg, 'static long nvgpu_r36_tsg_absent', 'nvgpu_r36_tsg_absent'),
            cut(gpc, 'static int nvgpu_gpu_r36_gpc_map', 'nvgpu_gpu_r36_gpc_map')]
        entry = {
            'A': after('nvgpu', '0067-', os_linux + 'ioctl_as.c', '_IOC_NR(cmd) == 13'),
            'D': after('nvgpu', '0067-', os_linux + 'ioctl_dbg.c', 'return nvgpu_r36_dbg_ioctl(dbg_s'),
            'T': after('nvgpu', '0067-', os_linux + 'ioctl_tsg.c', 'return nvgpu_r36_tsg_absent(cmd')}
        cases = after('nvgpu', '0041-', os_linux + 'ioctl_ctrl.c', 'case ' + GPU + 'REGISTER_BUFFER:')
        parts.append('#define nvgpu_log(...) ((void)0)\n#define nvgpu_log_fn(...) ((void)0)\n'
                     'static long call(char type, struct gk20a *g, struct dbg_session_gk20a *dbg_s, unsigned int cmd, unsigned long arg)\n'
                     '{\n\tvoid *buf = (void *)arg;\n\tlong err = -1000;\n')
        for t, text in entry.items():
            parts.append("\tif (type == '%s') {\n%s\treturn -1000;\n\t}\n" % (t, text[re.search(r'^\t(?:/\*|if)', text, re.M).start():]))
        parts.append('\tswitch (cmd) {\n%s\t}\n\treturn err;\n}\n' % cases[cases.index('\tcase ' + GPU + 'REGISTER_BUFFER'):])
        parts.append(NVGPU_MAIN)
        got = self.fixed('nvgpu', run(''.join(parts), compare.R32[0], [(k[1], num) for k, num, _ in self.rows('nvgpu')]))
        for nr in (43, 44):
            self.assertIn('gpc %d 0 0,1,2,9' % nr, got)
            self.assertIn('gpc_size %d -22' % nr, got)
        # the count alone; everything, with memory for no more than the four mapped buffers; one entry
        for l in ('mappings 0 n=2 more=0 asked=0', 'mappings 0 n=2 more=0 asked=4', 'mappings 0 n=1 more=1 asked=1'):
            self.assertIn(l, got)
        want = {'power': '0', 'subcontext': '0 0', 'domain_reserved': '-22', 'slice_get': '0 2000', 'slice_set': '0 3999999',
                'slice_long': '-22', 'entries': '0x10000+0x2000 0x12000+0x1000',
                'write': '0 valid=1 0x11111111 0x22222222 dir=0', 'read': '0 0x11111111 0x22222222 dir=2',
                'write_read_only': '-22', 'no_dmabuf': '-22', 'unmapped': '-22', 'balance': '0 0 0', 'open_tsg': '0 -22 -22 -22'}
        self.assertEqual({k: got.get(k) for k in want}, want)

    def test_nvmap(self):
        name = 'nvmap/nvmap_dev.c'
        heaps = after('linux', '0023-r36-ivm', name, 'nvmap_ioctl_ivm_heaps_r36(void')
        entry = after('linux', '0023-r36-ivm', name, 'cmd == NVMAP_IOC_R36_GET_SCIIPCID', whole=True)
        self.assertTrue(entry.rstrip().endswith('return -ENOTTY;'))
        dup = next(l for l in added().split('\n') if l.startswith('#define NVMAP_IOC_R36_DUP_HANDLE'))
        source = ''.join([STUBS, NVMAP, 'struct nvmap_r36_duplicate_handle { __u32 handle, access_flags, dup_handle; };\n', dup, '\n',
                          cut(heaps, '#define NVMAP_IOC_R36_GET_IVM_HEAPS', 'nvmap_ioctl_ivm_heaps_r36'),
                          'static long call(unsigned int cmd, void *uarg)\n{\n', entry[entry.index('\tif (_IOC_TYPE'):],
                          '\treturn -1000;\n}\n', NVMAP_MAIN])
        got = self.fixed('nvmap', run(source, compare.R32[2], [(k[1], num) for k, num, _ in self.rows('nvmap')]))
        self.assertEqual(got, {'ivm_none': '0 0', 'ivm_two': '0 10', 'ivm_bad': '-22'})

    def test_nvhost(self):
        """The case labels and the default answer of the two nvhost dispatchers; the bodies of the cases are not run."""
        shim = kernel_series.created('drivers/gpu/drm/tegra/nvhost_translate.h')
        for path, functions, nrs in (
                ('drivers/gpu/host1x/nvhost-compat.c', ['nvc_ctrl_dispatch'], (18, 19, 20)),
                ('drivers/gpu/drm/tegra/nvhost_channel.c', ['nvhost_chan_dispatch_camera', 'nvhost_chan_dispatch'], (31, 32))):
            text = kernel_series.created(path)
            types = [m[0] for m in re.finditer(r'^struct nvhost\w* \{\n.*?^\}[^;]*;\n|^#define NVHOST(?:[^\n]*\\\n)*[^\n]*\n',
                                               (shim if 'drm' in path else '') + text[:text.index('\nstatic ')], re.M | re.S)]
            source = [STUBS.replace('#include HEADER\n', '')] + types
            for f in functions:
                body = cut(text, re.search(r'^static long %s\(' % f, text, re.M)[0], f)
                other = re.search(r'^\tdefault:\n(?:\t\t.*\n)*?\t\treturn (-E\w+);\n\t\}\n\}', body, re.M)
                self.assertTrue(other, f)
                source.append('static long %s(unsigned int cmd)\n{\n\tswitch (cmd) {\n' % f)
                source += ['\tcase %s:\n' % l for l in re.findall(r'^\tcase (\w+):', body, re.M)]
                source.append('\t\treturn 1;\n\tdefault:\n\t\treturn %s;\n\t}\n}\n' % other[1])
            source.append('int main(int argc, char **argv)\n{\n\tfor (int i = 1; i + 1 < argc; i += 2) {\n'
                          '\t\tunsigned int cmd = strtoul(argv[i + 1], NULL, 0);\n\t\tlong r = -ENOTTY;\n')
            source += ['\t\tif (r == -ENOTTY)\n\t\t\tr = %s(cmd);\n' % f for f in functions]
            source.append('\t\tprintf("%s %u %ld\\n", argv[i], _IOC_NR(cmd), r);\n\t}\n\treturn 0;\n}\n')
            rows = [(k, num, n) for k, num, n in self.rows('nvhost') if k[2] in nrs]
            self.assertEqual(len(rows), len(nrs))
            self.assertEqual(run(''.join(source), compare.R32[1], [(k[1], num) for k, num, _ in rows]),
                             ['%s %d %d' % (k[1], k[2], n) for k, _, n in rows])


@unittest.skipUnless(R36 and Path(R32, compare.R32[0]).is_file(), 'NANO_R36_SOURCES is not set or the R32 kernel source is absent')
class Headers(unittest.TestCase):
    """The decision table is complete: the comparison of the two sets of headers gives the same rows."""
    def test_comparison(self):
        table, _, _ = compare.derive(R32, R36)
        got = {(r['driver'], r['type'], r['nr']): (r['state'], int(r['r36'], 16)) for r in table
               if r['state'] in ('changed', 'moved', 'r36-only')}
        self.assertEqual(set(got), set(DECISIONS))
        for k, (state, num, _, _) in DECISIONS.items():
            self.assertEqual(got[k][0], state, k)
            if num is not None:
                self.assertEqual(got[k][1], num, k)
        self.assertEqual({(r['driver'], r['type'], r['nr']) for r in table if r['state'] == 'r32-only'}, R32_ONLY)

    def test_flags(self):
        def bits(root, names):
            return {int(v).bit_length() - 1 if int(v) > 0 else 63: k for k, v in compare.constants(root, names).items()
                    if k.startswith('NVGPU_GPU_FLAGS_')}
        with tempfile.TemporaryDirectory() as d:
            old, new = bits(R32, compare.R32), bits(compare.unpack_r36(R36, Path(d)), compare.R36)
        self.assertEqual({b for b in old if b not in new}, R32_ONLY_FLAGS)
        self.assertEqual({b for b in old if b in new and old[b] != new[b]}, set())
        for b, n in R36_CLASS_FLAGS.items():
            self.assertNotIn(b, old)
            self.assertEqual(new[b], 'NVGPU_GPU_FLAGS_SUPPORT_' + n)


if __name__ == '__main__':
    unittest.main()
