/* PC self-test of jnr_nvmpi_stdout_guard.cpp (scripts/nano_reborn_sdk/ffmpeg.py guard_selftest).
 *
 * fake_plugin_open() stands in for the device open: it prints the same 26 bytes to stdio stdout.
 * Modes:
 *   guarded    stdout gets exactly "PRE|DUP|T2|POST|": data buffered before the window stays on stdout, a write
 *              through an earlier dup() of fd 1 (FFmpeg's pipe protocol) is unaffected, another thread's stdio output
 *              waits for the window, fd 1 is the same file afterwards, errno of the guarded call survives; the banner
 *              is on stderr.
 *   unguarded  the same without the guard (control: the banner lands on stdout).
 *   closed     fd 1 closed: occupied during the window, closed again afterwards.
 *   nested     begin/begin/end/end: fd 1 restored. */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

extern "C" int jnr_stdout_guard_begin(void);
extern "C" void jnr_stdout_guard_end(int saved);

static sem_t in_window;

static void fake_plugin_open(void)
{
	puts("Opening in BLOCKING MODE ");
}

static void *other_thread(void *)
{
	sem_wait(&in_window);
	fputs("T2|", stdout);
	return NULL;
}

static int same_file(const struct stat *a)
{
	struct stat b;
	return fstat(1, &b) == 0 && a->st_dev == b.st_dev && a->st_ino == b.st_ino;
}

int main(int argc, char **argv)
{
	const char *mode = argc > 1 ? argv[1] : "guarded";
	int guarded = strcmp(mode, "unguarded") != 0;
	if (!strcmp(mode, "closed")) {
		close(1);
		int g = jnr_stdout_guard_begin();
		int occupied = fcntl(1, F_GETFD) >= 0;
		fake_plugin_open();
		jnr_stdout_guard_end(g);
		fprintf(stderr, "\nOCCUPIED=%d CLOSED_AGAIN=%d\n", occupied, fcntl(1, F_GETFD) < 0);
		return 0;
	}
	struct stat before;
	fstat(1, &before);
	if (!strcmp(mode, "nested")) {
		int a = jnr_stdout_guard_begin();
		int b = jnr_stdout_guard_begin();
		fake_plugin_open();
		jnr_stdout_guard_end(b);
		jnr_stdout_guard_end(a);
		fputs("NESTED|", stdout);
		fprintf(stderr, "\nFD1_RESTORED=%d\n", same_file(&before));
		return 0;
	}
	int ffout = dup(1);                 /* FFmpeg pipe_open: fd_dup(h, 1) when the output is opened */
	sem_init(&in_window, 0, 0);
	pthread_t t;
	pthread_create(&t, NULL, other_thread, NULL);
	fputs("PRE|", stdout);              /* buffered (stdout is a pipe or file) */
	int g = guarded ? jnr_stdout_guard_begin() : -3;
	sem_post(&in_window);
	usleep(200000);                     /* the other thread is now blocked on the stdout lock (guarded) */
	fake_plugin_open();
	if (write(ffout, "DUP|", 4) != 4)
		return 2;
	errno = ENODEV;
	if (guarded)
		jnr_stdout_guard_end(g);
	int kept = errno == ENODEV;
	pthread_join(t, NULL);
	fputs("POST|", stdout);
	fprintf(stderr, "\nFD1_RESTORED=%d ERRNO_KEPT=%d\n", same_file(&before), kept);
	return 0;
}
