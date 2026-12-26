// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Nano Reborn contributors
//
// PC test of nvmpi_decoder_close() (nvmpi-close-order.patch).
//
// libnvmpi's decoder sources and the element classes of the Jetson Multimedia
// API are compiled unchanged into a shared library. This program loads it and
// supplies what is below it: v4l2_open/ioctl/close and the NvBufSurface calls.
// The mock device follows the public V4L2 stateful-decoder document only
// (queues, STREAMOFF, REQBUFS 0, source-change event, LAST flag). It says
// nothing about how the real driver behaves. A device call can be made to hang.
//
// The mock checks, for every decoder:
//   - the close stops OUTPUT, then CAPTURE, then releases buffers, then closes;
//   - no CAPTURE buffer is queued and no queue started after the close began;
//   - no device call is running when the device is closed, none comes after it;
//   - a DMA buffer is not destroyed while the device still owns it;
//   - queued OUTPUT memory is still readable when STREAMOFF ends (ASan).
// After every case: no surface, device or thread is left.
//
// Usage: nvmpi_close_test LIBRARY CASE   (see main for the cases)
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <thread>
#include <vector>
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
#include <linux/videodev2.h>
#include "v4l2_nv_extensions.h"
#include "nvmpi.h"
#include "nvbufsurface.h"
#include "nvbufsurftransform.h"

typedef std::chrono::steady_clock Clock;
static std::atomic<int> failures{0};
#define CHECK(c, ...) do { if (!(c)) { failures++; fprintf(stderr, "FAIL %s:%d %s: ", __FILE__, __LINE__, #c); \
	fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

// ---------------------------------------------------------------- mock device
enum Hang { H_NONE, H_OFF_OUT, H_OFF_CAP, H_REQBUFS_OUT, H_REQBUFS_CAP, H_CLOSE, H_DQBUF };
// Never destroyed: a hung call still uses them while the process exits.
static std::mutex &dev_mu = *new std::mutex;   // one lock for all mock state
static std::condition_variable &dev_cv = *new std::condition_variable;
static Hang hang_at = H_NONE;             // applies while set; clearing it lets the call go on
static int hung_calls = 0;
static bool cfg_blocking = false;         // CAPTURE DQBUF blocks (no O_NONBLOCK) instead of EAGAIN
static bool cfg_no_event = false;         // stream never gives a source-change event
static bool cfg_check_order = true;
static int surfaces_alive = 0;

struct Dev
{
	bool on[2] = {false, false};      // [0] OUTPUT, [1] CAPTURE
	unsigned bufs[2] = {0, 0};
	std::deque<v4l2_buffer> out_done;
	std::vector<std::pair<const unsigned char*, size_t>> out_q;   // memory the device may read
	std::deque<int> cap_q;            // queued CAPTURE indexes
	std::map<int, int> cap_fd;        // index -> dmabuf the device owns
	int frames = 0;                   // decoded, not yet written to a CAPTURE buffer
	bool event = false, event_sent = false, eos = false;
	int in_call = 0;
	bool closing = false;             // first STREAMOFF of OUTPUT seen
	std::string order;
};
static std::map<int, std::shared_ptr<Dev>> &devs = *new std::map<int, std::shared_ptr<Dev>>;
static int next_fd = 5000;
static std::string &last_order = *new std::string;            // of the last closed device

static void maybe_hang(std::unique_lock<std::mutex> &l, Hang h)
{
	if (hang_at != h)
		return;
	hung_calls++;
	dev_cv.notify_all();
	dev_cv.wait(l, [h] { return hang_at != h; });
	hung_calls--;
	dev_cv.notify_all();
}

static void set_hang(Hang h)
{
	std::lock_guard<std::mutex> l(dev_mu);
	hang_at = h;
	dev_cv.notify_all();
}

extern "C" int v4l2_open(const char *, int, ...)
{
	std::lock_guard<std::mutex> l(dev_mu);
	devs[next_fd] = std::make_shared<Dev>();
	return next_fd++;
}

extern "C" int v4l2_close(int fd)
{
	std::unique_lock<std::mutex> l(dev_mu);
	CHECK(devs.count(fd), "close of unknown fd %d", fd);
	std::shared_ptr<Dev> d = devs[fd];
	CHECK(d->in_call == 0, "%d device call(s) running at close", d->in_call);
	CHECK(!d->on[0] && !d->on[1], "queue still streaming at close");
	CHECK(!d->bufs[0] && !d->bufs[1], "buffers still allocated at close");
	d->order += "close ";
	maybe_hang(l, H_CLOSE);
	last_order = d->order;
	devs.erase(fd);
	return 0;
}

static int fail(int e) { errno = e; return -1; }

static int do_ioctl(std::unique_lock<std::mutex> &l, Dev &d, unsigned long req, void *arg)
{
	switch (req)
	{
	case VIDIOC_QUERYCAP:
		((v4l2_capability*)arg)->capabilities = V4L2_CAP_VIDEO_M2M_MPLANE;
		return 0;
	case VIDIOC_G_CTRL:
		((v4l2_control*)arg)->value = 4;              // minimum CAPTURE buffers
		return 0;
	case VIDIOC_S_FMT:
	case VIDIOC_G_FMT:
	{
		v4l2_format *f = (v4l2_format*)arg;
		if (f->type == V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE)
		{
			f->fmt.pix_mp.num_planes = 1;
			return 0;
		}
		f->fmt.pix_mp.width = 64;
		f->fmt.pix_mp.height = 48;
		f->fmt.pix_mp.pixelformat = V4L2_PIX_FMT_NV12M;
		f->fmt.pix_mp.num_planes = 2;
		f->fmt.pix_mp.colorspace = V4L2_COLORSPACE_SMPTE170M;
		f->fmt.pix_mp.quantization = V4L2_QUANTIZATION_DEFAULT;
		for (int i = 0; i < 2; i++)
		{
			f->fmt.pix_mp.plane_fmt[i].bytesperline = 64;
			f->fmt.pix_mp.plane_fmt[i].sizeimage = 64 * 48 / (i + 1);
		}
		return 0;
	}
	case VIDIOC_G_CROP:
		((v4l2_crop*)arg)->c.width = 64;
		((v4l2_crop*)arg)->c.height = 48;
		return 0;
	case VIDIOC_STREAMON:
	case VIDIOC_STREAMOFF:
	{
		const int q = *(unsigned*)arg == V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE;
		if (req == VIDIOC_STREAMON)
		{
			CHECK(!d.closing || !cfg_check_order, "STREAMON(%d) after the close began", q);
			d.on[q] = true;
			return 0;
		}
		d.order += q ? "off-cap " : "off-out ";
		if (!q)
			d.closing = true;
		maybe_hang(l, q ? H_OFF_CAP : H_OFF_OUT);
		if (q)
		{
			d.cap_q.clear();
			d.cap_fd.clear();
		}
		else
		{
			unsigned sum = 0;                     // the device may read until here
			for (auto &m : d.out_q)
				for (size_t i = 0; i < m.second; i += 512)
					sum += m.first[i];
			if (sum == 0xffffffffu)
				fputc(' ', stderr);
			d.out_q.clear();
			d.out_done.clear();
			d.frames = 0;
		}
		d.on[q] = false;
		dev_cv.notify_all();
		return 0;
	}
	case VIDIOC_REQBUFS:
	{
		v4l2_requestbuffers *r = (v4l2_requestbuffers*)arg;
		const int q = r->type == V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE;
		if (r->count == 0)
		{
			if (d.bufs[q])
				d.order += q ? "free-cap " : "free-out ";
			CHECK(!d.on[q], "REQBUFS 0 on a streaming queue %d", q);
			maybe_hang(l, q ? H_REQBUFS_CAP : H_REQBUFS_OUT);
		}
		d.bufs[q] = r->count;
		return 0;
	}
	case VIDIOC_QBUF:
	{
		v4l2_buffer *b = (v4l2_buffer*)arg;
		if (b->type == V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE)
		{
			CHECK(!d.closing || !cfg_check_order, "CAPTURE QBUF after the close began");
			d.cap_q.push_back(b->index);
			d.cap_fd[b->index] = b->m.planes[0].m.fd;
		}
		else
		{
			const size_t n = b->m.planes[0].bytesused;
			if (n)
			{
				d.out_q.emplace_back((const unsigned char*)b->m.planes[0].m.userptr, n);
				if (d.out_q.size() > 3)
					d.out_q.erase(d.out_q.begin());
				d.frames++;
				if (!d.event_sent && !cfg_no_event)
					d.event = d.event_sent = true;
			}
			else
				d.eos = true;
			v4l2_buffer c = *b;
			c.m.planes = NULL;
			d.out_done.push_back(c);
		}
		dev_cv.notify_all();
		return 0;
	}
	case VIDIOC_DQBUF:
	{
		v4l2_buffer *b = (v4l2_buffer*)arg;
		if (b->type != V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE)
		{
			dev_cv.wait(l, [&d] { return !d.on[0] || !d.out_done.empty(); });
			if (!d.on[0])
				return fail(EINVAL);
			b->index = d.out_done.front().index;
			d.out_done.pop_front();
			return 0;
		}
		maybe_hang(l, H_DQBUF);
		for (;;)
		{
			if (!d.on[1])
				return fail(EINVAL);
			if (d.on[0] && d.frames && !d.cap_q.empty())
				break;
			if (d.eos && !d.frames)
			{
				b->flags |= V4L2_BUF_FLAG_LAST;
				return fail(EAGAIN);
			}
			if (!cfg_blocking)
				return fail(EAGAIN);
			dev_cv.wait(l);
		}
		d.frames--;
		b->index = d.cap_q.front();
		d.cap_q.pop_front();
		d.cap_fd.erase(b->index);
		b->m.planes[0].bytesused = 64 * 48;
		return 0;
	}
	case VIDIOC_DQEVENT:
		if (!d.event)
			return fail(EAGAIN);
		d.event = false;
		((v4l2_event*)arg)->type = V4L2_EVENT_RESOLUTION_CHANGE;
		return 0;
	default:                                              // controls, subscriptions
		return 0;
	}
}

extern "C" int v4l2_ioctl(int fd, unsigned long req, ...)
{
	va_list ap;
	va_start(ap, req);
	void *arg = va_arg(ap, void*);
	va_end(ap);
	std::unique_lock<std::mutex> l(dev_mu);
	auto it = devs.find(fd);
	CHECK(it != devs.end(), "ioctl %lx on closed fd %d", req, fd);
	if (it == devs.end())
		return fail(EBADF);
	std::shared_ptr<Dev> d = it->second;
	d->in_call++;
	const int r = do_ioctl(l, *d, req, arg);
	const int e = errno;
	d->in_call--;
	errno = e;
	return r;
}

// the library is linked with --wrap=access,--wrap=open: the device node "exists"
extern "C" int __wrap_access(const char *p, int m) { return strstr(p, "nvdec") ? 0 : access(p, m); }
extern "C" int __wrap_open(const char *p, int f, ...) { return open(strstr(p, "nvdec") ? "/dev/null" : p, f); }

// ---------------------------------------------------------------- mock surfaces
struct Surf { NvBufSurface s; NvBufSurfaceParams p; };
static std::map<int, Surf*> &surfs = *new std::map<int, Surf*>;

extern "C" int NvBufSurfaceAllocate(NvBufSurface **out, uint32_t, NvBufSurfaceAllocateParams *)
{
	std::lock_guard<std::mutex> l(dev_mu);
	Surf *s = (Surf*)calloc(1, sizeof(*s));
	s->s.surfaceList = &s->p;
	s->p.bufferDesc = next_fd;
	s->p.planeParams.num_planes = 2;
	for (int i = 0; i < 2; i++)
	{
		s->p.planeParams.pitch[i] = 64;
		s->p.planeParams.width[i] = 64 >> i;
		s->p.planeParams.height[i] = 48 >> i;
		s->p.planeParams.bytesPerPix[i] = 1 + i;
	}
	surfs[next_fd++] = s;
	surfaces_alive++;
	*out = &s->s;
	return 0;
}
extern "C" int NvBufSurfaceFromFd(int fd, void **out)
{
	std::lock_guard<std::mutex> l(dev_mu);
	auto it = surfs.find(fd);
	CHECK(it != surfs.end(), "surface %d is gone", fd);
	if (it == surfs.end())
		return -1;
	*out = &it->second->s;
	return 0;
}
extern "C" int NvBufSurfaceDestroy(NvBufSurface *p)
{
	std::lock_guard<std::mutex> l(dev_mu);
	const int fd = (int)p->surfaceList[0].bufferDesc;
	for (auto &d : devs)
		for (auto &c : d.second->cap_fd)
			CHECK(c.second != fd, "DMA buffer %d destroyed while queued", fd);
	surfs.erase(fd);
	free(p);
	surfaces_alive--;
	return 0;
}
extern "C" NvBufSurfTransform_Error NvBufSurfTransformSetSessionParams(NvBufSurfTransformConfigParams *) { return NvBufSurfTransformError_Success; }
extern "C" NvBufSurfTransform_Error NvBufSurfTransform(NvBufSurface *s, NvBufSurface *d, NvBufSurfTransformParams *)
{
	std::lock_guard<std::mutex> l(dev_mu);
	d->surfaceList[0].dataSize = s->surfaceList[0].dataSize + 1;    // touch both
	return NvBufSurfTransformError_Success;
}
extern "C" int NvBufSurfaceMap(NvBufSurface *, int, int, NvBufSurfaceMemMapFlags) { return -1; }
extern "C" int NvBufSurfaceUnMap(NvBufSurface *, int, int) { return 0; }
extern "C" int NvBufSurfaceSyncForCpu(NvBufSurface *, int, int) { return 0; }

// ---------------------------------------------------------------- the library
static void *lib;
static nvmpictx *(*p_create)(nvDecParam*);
static int (*p_put)(nvmpictx*, nvPacket*);
static int (*p_close)(nvmpictx*);
static int (*p_flush)(nvmpictx*);
static int (*p_get_fd)(nvmpictx*, int*, int*, int*, int*, int64_t*, nvmpi_frame_release_cb*, void**, bool);

static void load(const char *path)
{
	lib = dlopen(path, RTLD_NOW);
	if (!lib)
	{
		fprintf(stderr, "%s\n", dlerror());
		exit(2);
	}
	*(void**)&p_create = dlsym(lib, "nvmpi_create_decoder");
	*(void**)&p_put = dlsym(lib, "nvmpi_decoder_put_packet");
	*(void**)&p_close = dlsym(lib, "nvmpi_decoder_close");
	*(void**)&p_flush = dlsym(lib, "nvmpi_decoder_flush");
	*(void**)&p_get_fd = dlsym(lib, "nvmpi_decoder_get_frame_fd");
}

// Fail pthread_create on request (no helper thread available). Not built with
// a sanitizer, which has its own pthread_create.
static std::atomic<bool> no_threads{false};
#ifndef NO_THREAD_FAULT
extern "C" int pthread_create(pthread_t *t, const pthread_attr_t *a, void *(*f)(void*), void *arg)
{
	typedef int (*fn)(pthread_t*, const pthread_attr_t*, void *(*)(void*), void*);
	static fn real = (fn)dlsym(RTLD_NEXT, "pthread_create");
	return no_threads.load() ? EAGAIN : real(t, a, f, arg);
}
#endif

static nvmpictx *create(bool hints = false)
{
	nvDecParam p;
	memset(&p, 0, sizeof(p));
	p.frame_pool_size = 5;
	p.codingType = NV_VIDEO_CodingH264;
	p.pixFormat = NV_PIX_NV12;
	p.chunk_size = 65536;
	p.wait_timeout = 200;
	if (hints)
	{
		p.width = 64;
		p.height = 48;
	}
	return p_create(&p);
}

static void feed(nvmpictx *c, int n)
{
	static unsigned char data[3000];
	for (int i = 0; i < n; i++)
	{
		nvPacket k;
		memset(&k, 0, sizeof(k));
		k.payload = data;
		k.payload_size = sizeof(data);
		k.pts = i * 1000;
		CHECK(p_put(c, &k) == 0, "put_packet");
	}
}
static void feed_eos(nvmpictx *c)
{
	nvPacket k;
	memset(&k, 0, sizeof(k));
	CHECK(p_put(c, &k) == 0, "put EOS");
}
static int take(nvmpictx *c, int max)
{
	int n = 0, fd, w, h, pitch;
	int64_t ts;
	nvmpi_frame_release_cb rel;
	void *op;
	while (n < max && p_get_fd(c, &fd, &w, &h, &pitch, &ts, &rel, &op, true) == 0)
	{
		rel(op);
		n++;
	}
	return n;
}

static int threads()
{
	int n = 0;
	DIR *d = opendir("/proc/self/task");
	while (dirent *e = readdir(d))
		n += e->d_name[0] != '.';
	closedir(d);
	return n;
}
static int base_threads;
static void expect_clean(const char *what, int wait_ms = 5000)
{
	const Clock::time_point end = Clock::now() + std::chrono::milliseconds(wait_ms);
	int s, d, t;
	do
	{
		{
			std::lock_guard<std::mutex> l(dev_mu);
			s = surfaces_alive;
			d = (int)devs.size();
		}
		t = threads();
		if (!s && !d && t <= base_threads)
			return;
		usleep(2000);
	} while (Clock::now() < end);
	CHECK(false, "%s: left over: %d surfaces, %d devices, %d threads", what, s, d, t - base_threads);
}
static long timed_close(nvmpictx *c)
{
	const Clock::time_point t = Clock::now();
	CHECK(p_close(c) == 0, "close");
	return (long)std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - t).count();
}
static void expect_order(const char *what, const char *want)
{
	std::lock_guard<std::mutex> l(dev_mu);
	CHECK(last_order == want, "%s: order is '%s', want '%s'", what, last_order.c_str(), want);
}
#define FULL_ORDER "off-out off-cap free-out free-cap close "
#define EARLY_ORDER "off-out free-out close "

// ---------------------------------------------------------------- cases
static void t_eos()
{
	nvmpictx *c = create();
	feed(c, 4);
	feed_eos(c);
	const int n = take(c, 100);
	CHECK(n == 4, "%d frames", n);
	timed_close(c);
	expect_order("after EOS", FULL_ORDER);
	expect_clean("after EOS");
}
static void t_mid()
{
	for (int blocking = 0; blocking < 2; blocking++)
	{
		cfg_blocking = blocking;
		nvmpictx *c = create();
		feed(c, 6);
		CHECK(take(c, 2) == 2, "frames");
		feed(c, 12);                  // more than the pool holds: back-pressure
		usleep(50000);
		timed_close(c);
		expect_order(blocking ? "mid-stream, blocking DQBUF" : "mid-stream", FULL_ORDER);
		expect_clean("mid-stream");
	}
	cfg_blocking = false;
}
static void t_early()
{
	nvmpictx *c = create(true);
	timed_close(c);                       // nothing fed
	expect_order("nothing fed", EARLY_ORDER);
	cfg_no_event = true;
	c = create();
	feed(c, 3);
	timed_close(c);                       // fed, no event yet
	expect_order("before the event", EARLY_ORDER);
	c = create();
	feed(c, 3);
	feed_eos(c);
	timed_close(c);                       // EOS sent, no event yet
	expect_order("EOS before the event", EARLY_ORDER);
	cfg_no_event = false;
	expect_clean("early");
	CHECK(p_close(NULL) == -1, "NULL handle");
}
static void t_borrow()
{
	nvmpictx *c = create();
	feed(c, 4);
	int fd, w, h, pitch;
	int64_t ts;
	nvmpi_frame_release_cb rel;
	void *op;
	CHECK(p_get_fd(c, &fd, &w, &h, &pitch, &ts, &rel, &op, true) == 0, "borrow");
	timed_close(c);
	{
		std::lock_guard<std::mutex> l(dev_mu);
		CHECK(surfaces_alive == 1 && surfs.count(fd), "%d surfaces, want the borrowed one", surfaces_alive);
	}
	rel(op);
	expect_clean("borrow");
}
static void t_flush()                        // unchanged function, changed plane setup
{
	cfg_check_order = false;
	for (int i = 0; i < 40; i++)
	{
		nvmpictx *c = create();
		feed(c, 3);
		usleep(i * 300);              // the flush meets the event at any point
		p_flush(c);
		feed(c, 3);
		CHECK(take(c, 1) == 1, "no frame after flush %d", i);
		timed_close(c);
	}
	cfg_check_order = true;
	expect_clean("flush");
}
static void t_cycles(int n)
{
	unsigned seed = 1;
	long worst = 0;
	for (int i = 0; i < n; i++)
	{
		cfg_blocking = rand_r(&seed) & 1;
		nvmpictx *c = create(rand_r(&seed) & 1);
		CHECK(c, "create %d", i);
		if (!c)
			break;
		const int kind = rand_r(&seed) % 5;
		if (kind)
			feed(c, kind == 1 ? 1 : 4 + rand_r(&seed) % 10);
		if (kind == 3)
			take(c, 2);
		if (kind == 4)
		{
			feed_eos(c);
			take(c, 100);
		}
		usleep(rand_r(&seed) % 3000);   // also meets the resolution event half way
		worst = std::max(worst, timed_close(c));
	}
	cfg_blocking = false;
	expect_clean("cycles");
	printf("  %d cycles, longest close %ld ms\n", n, worst);
}
static nvmpictx *busy()
{
	nvmpictx *c = create();
	feed(c, 6);
	take(c, 1);
	return c;
}
static void t_hang()
{
	static const struct { Hang h; const char *n; } k[] = {{H_OFF_OUT, "STREAMOFF OUTPUT"}, {H_OFF_CAP, "STREAMOFF CAPTURE"},
		{H_DQBUF, "DQBUF"}, {H_REQBUFS_OUT, "REQBUFS OUTPUT"}, {H_REQBUFS_CAP, "REQBUFS CAPTURE"}, {H_CLOSE, "device close"}};
	for (auto &e : k)
	{
		nvmpictx *c = busy();
		set_hang(e.h);
		if (e.h == H_DQBUF)
			usleep(30000);        // the capture thread is inside DQBUF now
		const long ms = timed_close(c);
		CHECK(ms >= LIMIT_MS - 1 && ms < LIMIT_MS + 1500, "%s: returned after %ld ms", e.n, ms);
		if (e.h == H_CLOSE)           // as on a seek: a new decoder at once, the old one still hangs
		{
			nvmpictx *d = create();
			CHECK(d, "re-create");
			feed(d, 4);
			CHECK(take(d, 3) == 3, "frames from the new decoder");
			usleep(20000);
			set_hang(H_NONE);     // the old close ends while the new decoder runs
			feed(d, 2);
			CHECK(take(d, 2) == 2, "frames after the old close ended");
			timed_close(d);
		}
		set_hang(H_NONE);
		expect_clean(e.n);
		printf("  hang in %s: close returned after %ld ms, all released later\n", e.n, ms);
	}
}
static void t_max()
{
	set_hang(H_CLOSE);
	int made = 0;
	for (int i = 0; i < 10; i++)
	{
		nvmpictx *c = create();
		if (!c)
			break;
		made++;
		timed_close(c);
	}
	CHECK(made == 4, "%d decoders made while closes hang, want 4", made);
	set_hang(H_NONE);
	expect_clean("max");
	nvmpictx *c = create();
	CHECK(c, "create after the closes ended");
	if (c)
		timed_close(c);
	expect_clean("after max");
}
static void t_unload()
{
	nvmpictx *c = busy();
	set_hang(H_CLOSE);
	timed_close(c);
	dlclose(lib);
	set_hang(H_NONE);                     // the helper returns into the library's code
	expect_clean("unload");
}
static void t_nothread()
{
	nvmpictx *c = busy();
	no_threads = true;
	timed_close(c);
	no_threads = false;
	expect_order("no helper thread", FULL_ORDER);
	expect_clean("no helper thread");
}
static void t_exit(const char *self, const char *path)
{
	fflush(NULL);
	const Clock::time_point t = Clock::now();
	const pid_t pid = fork();
	if (pid == 0)
	{
		execl(self, self, path, "exit-child", (char*)NULL);
		_exit(99);
	}
	int st = 0;
	waitpid(pid, &st, 0);
	const long ms = (long)std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - t).count();
	CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 7, "exit with a hung close: status %x", st);
	CHECK(ms < LIMIT_MS + 5000, "exit took %ld ms", ms);
}

int main(int argc, char **argv)
{
	if (argc < 3)
		return 2;
	const std::string k = argv[2];
	load(argv[1]);
	if (k == "exit-child")                // main returns while the helper is inside the device
	{
		nvmpictx *c = busy();
		set_hang(H_CLOSE);
		timed_close(c);
		return failures ? 1 : 7;
	}
	std::thread([] {}).join();            // a sanitizer may start its own thread here
	base_threads = threads();
	if (k == "eos") t_eos();
	else if (k == "mid") t_mid();
	else if (k == "early") t_early();
	else if (k == "borrow") t_borrow();
	else if (k == "flush") t_flush();
	else if (k == "cycles") t_cycles(argc > 3 ? atoi(argv[3]) : 1000);
	else if (k == "hang") t_hang();
	else if (k == "max") t_max();
	else if (k == "unload") t_unload();
	else if (k == "nothread") t_nothread();
	else if (k == "exit") t_exit(argv[0], argv[1]);
	else return 2;
	printf("%s %s\n", failures ? "FAIL" : "PASS", k.c_str());
	return failures ? 1 : 0;
}
