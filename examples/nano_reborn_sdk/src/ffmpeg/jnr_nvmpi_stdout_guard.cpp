/* Nano Reborn SDK kit: keep the message of NVIDIA's libv4l2 plugin off stdout.
 *
 * On the Nano, opening the R36 decoder device printed the line "Opening in BLOCKING MODE " on stdout.  libnvmpi opens
 * that device in two places only: NvVideoDecoder::createVideoDecoder() (nvmpi_dec_init.cpp) and v4l2_open() of the
 * codec query (nvmpi_query.cpp).  `ffmpeg-nvmpi ... -f rawvideo -` or any other piped stdout therefore got 26 foreign
 * bytes.
 *
 * jnr_stdout_guard_begin()/end() bracket exactly those two calls:
 *   begin: process mutex (recursive), flockfile(stdout) so no other thread's stdio output to stdout can land in the
 *          window, fflush(stdout) so data already buffered goes to the real fd 1, save fd 1 (F_DUPFD_CLOEXEC >= 3),
 *          dup2(2, 1) (/dev/null when fd 2 is not open).  If fd 1 was closed it is occupied for the window too, so
 *          the plugin's device fd can never become fd 1.
 *   end:   fflush(stdout) (the message goes to stderr), restore fd 1 (or close it again), funlockfile, unlock.
 *   Both keep errno: the callers read errno of the guarded call right after end().
 * FFmpeg's own pipe output is unaffected: its pipe protocol writes through a dup() of fd 1 made when the output was
 * opened (libavformat/file.c pipe_open, fd_dup), before any decoder is opened.  Residual: a raw write(1, ...) from
 * another thread inside the window would go to stderr; neither FFmpeg nor libnvmpi does that. */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <unistd.h>

static pthread_mutex_t jnr_guard_lock = PTHREAD_RECURSIVE_MUTEX_INITIALIZER_NP;

#define JNR_GUARD_CLOSED (-2)    /* fd 1 was closed: occupied for the window, closed again at the end */
#define JNR_GUARD_NOOP   (-3)    /* fd 1 open but could not be saved (EMFILE): leave it alone */

extern "C" int jnr_stdout_guard_begin(void)
{
	int err = errno;
	pthread_mutex_lock(&jnr_guard_lock);
	flockfile(stdout);
	fflush(stdout);
	int was_open = fcntl(1, F_GETFD) >= 0;
	int saved = was_open ? fcntl(1, F_DUPFD_CLOEXEC, 3) : -1;
	if (was_open && saved < 0) {
		errno = err;
		return JNR_GUARD_NOOP;
	}
	int src = fcntl(2, F_GETFD) >= 0 ? 2 : -1;
	int nul = -1;
	if (src < 0)
		src = nul = open("/dev/null", O_WRONLY | O_CLOEXEC);   /* lands on fd 1 itself when fd 1 is closed */
	if (src >= 0 && src != 1) {
		while (dup2(src, 1) < 0 && errno == EINTR)
			;
	}
	if (nul >= 0 && nul != 1)
		close(nul);
	errno = err;
	return was_open ? saved : JNR_GUARD_CLOSED;
}

extern "C" void jnr_stdout_guard_end(int saved)
{
	int err = errno;
	fflush(stdout);
	if (saved >= 0) {
		while (dup2(saved, 1) < 0 && errno == EINTR)
			;
		close(saved);
	} else if (saved == JNR_GUARD_CLOSED) {
		close(1);
	}
	funlockfile(stdout);
	pthread_mutex_unlock(&jnr_guard_lock);
	errno = err;
}
