"""Command stream layouts of the host1x generations that the patches public-7.2/0030 and 0130 accept on Tegra210, and the syncpoint wait
parser of the nvhost shim, built on the host from the patches. The syncpoint events of /dev/nvhost-ctrl (bsp-7.2/0197) are built the same way.

Set NANO_LINUX to an unpacked linux-7.2.8 tree to repeat the comparison of the layouts with drivers/gpu/host1x/hw."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kernel_series

LINUX = Path(os.environ.get('NANO_LINUX', '/nonexistent'))
HW = LINUX / 'drivers/gpu/host1x/hw'
SHIM = 'drivers/gpu/drm/tegra/nvhost_translate.'
# host1x generation: (first bit of the condition field of INCR_SYNCPT, mask of the syncpoint number)
INCR = {'04': (8, 0xff), '05': (8, 0xff), '06': (10, 0x3ff), '07': (10, 0x3ff), '08': (10, 0x3ff)}
TEGRA210 = '05'
LOAD_PAYLOAD_32, WAIT_32 = 0x4e, 0x50


def patch(number):
    return next(p for p in kernel_series.patches('linux') if p.name.startswith(number + '-') and p.parent.name == 'public-7.2').read_text()


EVENTS = r'''
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
typedef uint32_t u32; typedef unsigned int __poll_t; typedef int spinlock_t, wait_queue_head_t, poll_table;
#define __user
#define __init
#define THIS_MODULE 0
#define GFP_KERNEL 0
#define EPOLLIN 1
#define EPOLLPRI 2
#define READ_ONCE(x) (x)
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
/* what the driver holds: records, notifiers, fences and power references */
static int objects, power, wakeups;
static void *kzalloc(size_t n, int f) { objects++; return calloc(1, n); }
static void kfree(void *p) { objects--; free(p); }
struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(n) struct list_head n = { &n, &n }
static void list_add(struct list_head *n, struct list_head *h) { n->next = h->next; n->prev = h; h->next->prev = n; h->next = n; }
static void list_del(struct list_head *n) { n->prev->next = n->next; n->next->prev = n->prev; }
#define list_for_each_entry(p, h, m) \
	for (p = container_of((h)->next, __typeof__(*p), m); &p->m != (h); p = container_of(p->m.next, __typeof__(*p), m))
struct kref { int n; };
#define kref_init(k) ((k)->n = 1)
#define kref_get(k) ((k)->n++)
static void kref_put(struct kref *k, void (*f)(struct kref *)) { if (!--k->n) f(k); }
typedef struct { int n; } atomic_t;
#define atomic_inc_return(a) (++(a)->n)
#define atomic_dec(a) ((a)->n--)
struct mutex { int held; };
#define DEFINE_MUTEX(n) struct mutex n
static void mutex_lock(struct mutex *m) { if (m->held) abort(); m->held = 1; }
static void mutex_unlock(struct mutex *m) { if (!m->held) abort(); m->held = 0; }
#define spin_lock(l) ((void)(l))
#define spin_unlock(l) ((void)(l))
#define poll_wait(f, w, t) ((void)(f))
#define wake_up_interruptible(w) ((void)(w), wakeups++)
struct work_struct { void (*f)(struct work_struct *); struct work_struct *next; };
static struct work_struct *works;
static int nvc_wq;
#define INIT_WORK(w, fn) ((w)->f = (fn))
static void queue_work(int q, struct work_struct *w) { w->next = works; works = w; }
static void run_works(void) { while (works) { struct work_struct *w = works; works = w->next; w->f(w); } }
struct dma_fence_cb { void (*f)(struct dma_fence_cb *); };
struct host1x_syncpt { u32 value; };
struct dma_fence { int refs; bool done; struct host1x_syncpt *sp; u32 thresh; struct dma_fence_cb *cb; void (*fn)(struct dma_fence *, struct dma_fence_cb *); };
#define IS_ERR(p) ((intptr_t)(p) < 0 && (intptr_t)(p) > -4096)
#define PTR_ERR(p) ((int)(intptr_t)(p))
static struct dma_fence *host1x_fence_create(struct host1x_syncpt *sp, u32 thresh, bool timeout)
{
	struct dma_fence *f = kzalloc(sizeof(*f), 0);
	f->refs = 1; f->sp = sp; f->thresh = thresh;
	return f;
}
static void dma_fence_put(struct dma_fence *f) { if (!--f->refs) kfree(f); }
static bool dma_fence_is_signaled(struct dma_fence *f) { return f->done; }
static int dma_fence_add_callback(struct dma_fence *f, struct dma_fence_cb *cb, void (*fn)(struct dma_fence *, struct dma_fence_cb *))
{
	if ((int)(f->sp->value - f->thresh) >= 0) { f->done = true; return -ENOENT; }
	f->cb = cb; f->fn = fn;
	return 0;
}
static void signal(struct dma_fence *f) { if (f->done) abort(); f->done = true; f->fn(f, f->cb); }
#define host1x_fence_cancel signal
struct platform_device { int dev; };
#define pm_runtime_resume_and_get(d) ((void)(d), power++, 0)
#define pm_runtime_put(d) ((void)(d), power--)
struct inode; struct file; struct module;
struct file_operations { int owner; __poll_t (*poll)(struct file *, poll_table *); int (*release)(struct inode *, struct file *); };
struct file { const struct file_operations *f_op; void *private_data; };
static struct file *files[2];
#define fget(fd) ((fd) < 2 ? files[fd] : NULL)
#define fput(f) ((void)(f))
struct nvc_ctrl_pt { struct host1x_syncpt *sp; };
enum { NVC_CTRL_EVENT };
static bool nvc_ctrl_r32_points;
static struct host1x_syncpt point;
static int nvc_ctrl_pt_get(struct platform_device *d, int op, u32 id, bool r32, struct nvc_ctrl_pt *pt)
{
	if (id >= 192)
		return -EINVAL;
	pt->sp = &point;
	return 0;
}
#define nvc_ctrl_pt_put(pt) ((void)(pt))
struct nvhost_ctrl_poll_fd_trigger_event_args { int fd; u32 id, thresh, padding; };
static DEFINE_MUTEX(nvc_lock);
static LIST_HEAD(nvc_notifiers);
'''
EVENTS_MAIN = r'''
static struct platform_device host1x;
static int trigger(int fd, u32 id, u32 thresh)
{
	struct nvhost_ctrl_poll_fd_trigger_event_args a = { fd, id, thresh };
	return nvc_ctrl_event_trigger(&host1x, &a);
}
static void open_event(int fd)
{
	struct nvc_event *ev = kzalloc(sizeof(*ev), 0);
	kref_init(&ev->ref);
	files[fd] = calloc(1, sizeof(struct file));
	files[fd]->f_op = &nvc_event_fops; files[fd]->private_data = ev;
}
static void advance(u32 value)
{
	struct nvc_notifier *n;
	point.value = value;
	list_for_each_entry(n, &nvc_notifiers, node)
		if (!n->fence->done && (int)(value - n->fence->thresh) >= 0)
			signal(n->fence);
	run_works();
}
int main(void)
{
	int ok = 0, r;

	open_event(0); open_event(1);
	printf("bad %d %d\n", trigger(5, 1, 1), trigger(0, 192, 1));
	r = trigger(0, 1, 0); run_works();			/* already reached */
	printf("reached %d", r); printf(" %u", nvc_event_poll(files[0], NULL)); printf(" %u\n", nvc_event_poll(files[0], NULL));
	while (!(r = trigger(0, 1, 1)) && ok < 1000)
		ok++;
	printf("limit %d %d\n", ok, r);
	r = trigger(1, 1, 2);					/* the other file has its own count */
	printf("other %d power %d\n", r, power);
	advance(1);
	printf("done %u", nvc_event_poll(files[0], NULL)); printf(" %u power %d\n", nvc_event_poll(files[1], NULL), power);
	r = trigger(0, 1, 100); r |= trigger(0, 1, 101);
	nvc_event_release(NULL, files[0]); run_works();		/* never reached: cancelled by the close */
	printf("close %d power %d objects %d\n", r, power, objects);
	nvc_event_release(NULL, files[1]); run_works();
	printf("end power %d objects %d\n", power, objects);
	return 0;
}
'''


def uclass(gen):
    """{function name without prefix: returned expression} of one generation's class header."""
    t = (HW / ('hw_host1x%s_uclass.h' % gen)).read_text()
    return dict(re.findall(r'static inline u32 host1x_uclass_(\w+)\([^)]*\)\s*\{\s*return ([^;]+);', t))


class Patches(unittest.TestCase):
    def test_incr_syncpt_is_moved_from_the_newer_to_the_tegra210_position(self):
        t = patch('0030')
        new, old = INCR['06'][0], INCR[TEGRA210][0]
        self.assertIn('(value & ~0xff) == BIT(%d)' % new, t)
        self.assertIn('value ^= BIT(%d) | BIT(%d)' % (new, old), t)
        self.assertIn('context->client->version != TEGRA210_ENGINE_VERSION', t)

    @unittest.skipUnless(shutil.which('cc'), 'no C compiler')
    def test_shim(self):
        """Every case of examples/nvhost_translate_harness.c, against the rules of the R32 driver and of the class header."""
        with tempfile.TemporaryDirectory() as d:
            for x in 'hc':
                (Path(d) / ('nvhost_translate.' + x)).write_text(kernel_series.created(SHIM + x))
            subprocess.run(['cc', '-Wall', '-Werror', '-DHARNESS_CLASS_GATHERS', '-DHARNESS_HOST1X_WAITS', '-I', d, '-o', d + '/t',
                            str(kernel_series.ROOT / 'examples/nvhost_translate_harness.c'), d + '/nvhost_translate.c'], check=True)
            out = subprocess.run([d + '/t'], capture_output=True, text=True, check=True).stdout
        got = {tuple(l.split()[:2]): dict(x.split('=', 1) for x in l.split()[2:] if '=' in x) for l in out.splitlines()
               if l.split()[0] in ('CASE', 'MULTI', 'CLASS', 'WAITPLAN', 'PARSE')}
        accepted = {
            'CASE': 'ok timeout_fence_fd timeout_fd_wins explicit_engine_class aligned_reloc',
            'MULTI': 'one two ten', 'CLASS': 'engine_host1x_engine engine_only host1x_only',
            'WAITPLAN': 'vic vic_reloc_other_mem camera camera_reloc_in_wait camera_off',
            'PARSE': 'wait_a wait_b wait_c two_waits nop_padded nop_only empty pt0_thresh0 waits_64'}
        for (kind, name), r in got.items():
            self.assertEqual(int(r['ret']), 0 if name in accepted[kind].split() else -22, (kind, name))
        self.assertEqual({k for k, v in accepted.items() for n in v.split() if (k, n) not in got}, set())
        self.assertEqual(got['PARSE', 'two_waits']['waits'], '43:70,44:71')
        self.assertTrue(out.startswith('ABI size=128 fence=28 fences=120 cmdbuf=12 reloc=16 waitchk=16 incr=8\n'))

    @unittest.skipUnless(shutil.which('cc'), 'no C compiler')
    def test_events(self):
        """The events of a POLL_FD_CREATE file: at most 64 wait at a time, and closing the file ends those that are left."""
        t = kernel_series.created('drivers/gpu/host1x/nvhost-compat.c')
        parts = [EVENTS]
        for first, last in (('struct nvc_notifier {', 'int nvhost_intr_register_notifier('),
                            ('#define NVC_EVENT_MAX_PENDING', 'static bool nvc_fence_trace;')):
            a = t.index('\n' + first)
            parts.append(t[a:t.index('\n' + last, a)] + '\n')
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(['cc', '-std=gnu11', '-w', '-fsanitize=address', '-o', d + '/t', '-x', 'c', '-'], input=''.join(parts + [EVENTS_MAIN]),
                           text=True, check=True)
            env = dict(os.environ, ASAN_OPTIONS='detect_leaks=0')
            out = subprocess.run([d + '/t'], capture_output=True, text=True, check=True, env=env).stdout
        self.assertEqual(out.splitlines(), [
            'bad -22 -22', 'reached 0 3 0', 'limit 64 -16', 'other 0 power 65', 'done 3 0 power 1',
            'close 0 power 1 objects 3', 'end power 0 objects 0'])

    def test_wait_words(self):
        h = kernel_series.created(SHIM + 'h')
        self.assertRegex(h, r'NVHOST_H1X_LOAD_SYNCPT_PAYLOAD_32\s+0x%x\n' % LOAD_PAYLOAD_32)
        self.assertRegex(h, r'NVHOST_H1X_WAIT_SYNCPT_32\s+0x%x\n' % WAIT_32)


@unittest.skipUnless(HW.is_dir(), 'NANO_LINUX is not set')
class Headers(unittest.TestCase):
    def test_incr_syncpt(self):
        for gen, (cond, mask) in INCR.items():
            u = uclass(gen)
            self.assertEqual(u['incr_syncpt_cond_f'], '(v & 0xff) << %d' % cond, gen)
            self.assertEqual(u['incr_syncpt_indx_f'], '(v & %#x) << 0' % mask, gen)

    def test_wait(self):
        for gen in ('04', TEGRA210):
            u = uclass(gen)
            self.assertEqual((int(u['load_syncpt_payload_32_r'], 0), int(u['wait_syncpt_32_r'], 0)), (LOAD_PAYLOAD_32, WAIT_32))

    def test_sector_layout_bit(self):
        self.assertIn('BIT_ULL(39)', (LINUX / 'drivers/gpu/drm/tegra/submit.c').read_text())


if __name__ == '__main__':
    unittest.main()
