/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * File owners for an image root that is built without root.
 *
 * The packages of the image are installed by a normal user in a user namespace that knows one user only, so a real
 * chown to another user is impossible. This library is preloaded there. It keeps the owner a program asks for in the
 * extended attribute user.jnr.owner ("UID:GID") of the file and reports it back in the stat calls. With JNR_FIXED_INODES
 * in the environment, directory entries get inode numbers made from their names: GLib reads files in inode order, and
 * without this the order inside the AppStream cache differs from build to build.
 *
 * mke2fs is started with a build of the same file for the host (-DFOR_MKE2FS). It then writes the recorded owners into
 * the file system, reads every directory in name order and takes all three time stamps from the modification time, so
 * the file system does not depend on the machine it is made on.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/xattr.h>
#include <unistd.h>

#define ATTR "user.jnr.owner"
#define REAL(ret, name, ...) \
    static ret (*real)(__VA_ARGS__); \
    if (!real) real = (ret (*)(__VA_ARGS__))dlsym(RTLD_NEXT, name)

/* A file is named by a path (with or without following a last link) or by a descriptor. */
struct ref { const char *path; int fd; int follow; };

/* The attribute calls refuse a descriptor opened with O_PATH (systemd-tmpfiles uses these): take its name in /proc. */
static const char *fd_name(int fd, char *b, size_t size)
{
    snprintf(b, size, "/proc/self/fd/%d", fd);
    return b;
}

static int get_owner(struct ref r, uid_t *u, gid_t *g)
{
    char name[40];
    char b[48];
    int e = errno;
    ssize_t n = r.path ? (r.follow ? getxattr(r.path, ATTR, b, sizeof b - 1) : lgetxattr(r.path, ATTR, b, sizeof b - 1))
                       : fgetxattr(r.fd, ATTR, b, sizeof b - 1);
    if (n < 0 && errno == EBADF && !r.path)
        n = getxattr(fd_name(r.fd, name, sizeof name), ATTR, b, sizeof b - 1);
    unsigned a, c;
    errno = e;
    if (n <= 0) return 0;
    b[n] = 0;
    if (sscanf(b, "%u:%u", &a, &c) != 2) return 0;
    *u = a;
    *g = c;
    return 1;
}

/* An *at() call with a directory descriptor: name the file through /proc. */
static struct ref at_ref(int dir, const char *path, int flags, char *buf, size_t size)
{
    struct ref r = { path, -1, !(flags & AT_SYMLINK_NOFOLLOW) };
    if (!path || !*path) {
        r.path = NULL;
        r.fd = dir;
        if (dir == AT_FDCWD) r.path = ".";
    } else if (dir != AT_FDCWD && *path != '/') {
        snprintf(buf, size, "/proc/self/fd/%d/%s", dir, path);
        r.path = buf;
    }
    return r;
}

static void fix(struct ref r, struct stat *s)
{
    if (!S_ISREG(s->st_mode) && !S_ISDIR(s->st_mode)) goto times;
    get_owner(r, &s->st_uid, &s->st_gid);
times:
#ifdef FOR_MKE2FS
    s->st_mtim.tv_nsec = 0;
    s->st_atim = s->st_ctim = s->st_mtim;
#endif
    return;
}

int stat(const char *p, struct stat *s)
{
    REAL(int, "stat", const char *, struct stat *);
    int r = real(p, s);
    if (!r) fix((struct ref){ p, -1, 1 }, s);
    return r;
}
int lstat(const char *p, struct stat *s)
{
    REAL(int, "lstat", const char *, struct stat *);
    int r = real(p, s);
    if (!r) fix((struct ref){ p, -1, 0 }, s);
    return r;
}
int fstat(int fd, struct stat *s)
{
    REAL(int, "fstat", int, struct stat *);
    int r = real(fd, s);
    if (!r) fix((struct ref){ NULL, fd, 1 }, s);
    return r;
}
int fstatat(int d, const char *p, struct stat *s, int f)
{
    REAL(int, "fstatat", int, const char *, struct stat *, int);
    char b[4200];
    int r = real(d, p, s, f);
    if (!r) fix(at_ref(d, p, f, b, sizeof b), s);
    return r;
}
/* struct stat and struct stat64 are the same on 64-bit systems */
int stat64(const char *p, struct stat64 *s) { return stat(p, (struct stat *)s); }
int lstat64(const char *p, struct stat64 *s) { return lstat(p, (struct stat *)s); }
int fstat64(int fd, struct stat64 *s) { return fstat(fd, (struct stat *)s); }
int fstatat64(int d, const char *p, struct stat64 *s, int f) { return fstatat(d, p, (struct stat *)s, f); }
int statx(int d, const char *restrict p, int f, unsigned m, struct statx *restrict s)
{
    REAL(int, "statx", int, const char *, int, unsigned, struct statx *);
    char b[4200];
    int r = real(d, p, f, m, s);
    if (!r && (S_ISREG(s->stx_mode) || S_ISDIR(s->stx_mode))) {
        uid_t u;
        gid_t g;
        if (get_owner(at_ref(d, p, f, b, sizeof b), &u, &g)) {
            s->stx_uid = u;
            s->stx_gid = g;
        }
    }
    return r;
}

#ifndef FOR_MKE2FS
static int set_owner(struct ref r, uid_t u, gid_t g)
{
    struct stat s;
    char b[48], name[40];
    if (r.path ? (r.follow ? stat(r.path, &s) : lstat(r.path, &s)) : fstat(r.fd, &s)) return -1;
    /* links and device nodes cannot carry the attribute; in an image they belong to root */
    if (!S_ISREG(s.st_mode) && !S_ISDIR(s.st_mode)) return 0;
    if (u == (uid_t)-1) u = s.st_uid;
    if (g == (gid_t)-1) g = s.st_gid;
    int n = snprintf(b, sizeof b, "%u:%u", u, g), e = errno, rc;
    if (!u && !g) {
        rc = r.path ? (r.follow ? removexattr(r.path, ATTR) : lremovexattr(r.path, ATTR)) : fremovexattr(r.fd, ATTR);
        if (rc && errno == EBADF && !r.path) rc = removexattr(fd_name(r.fd, name, sizeof name), ATTR);
        if (rc && errno == ENODATA) rc = 0;
    } else {
        rc = r.path ? (r.follow ? setxattr(r.path, ATTR, b, n, 0) : lsetxattr(r.path, ATTR, b, n, 0))
                    : fsetxattr(r.fd, ATTR, b, n, 0);
        if (rc && errno == EBADF && !r.path) rc = setxattr(fd_name(r.fd, name, sizeof name), ATTR, b, n, 0);
    }
    /* /proc, /dev and the like: nothing of them goes into the image */
    if (rc && (errno == EOPNOTSUPP || errno == EROFS)) rc = 0;
    if (!rc) errno = e;
    return rc;
}
int chown(const char *p, uid_t u, gid_t g) { return set_owner((struct ref){ p, -1, 1 }, u, g); }
int lchown(const char *p, uid_t u, gid_t g) { return set_owner((struct ref){ p, -1, 0 }, u, g); }
int fchown(int fd, uid_t u, gid_t g) { return set_owner((struct ref){ NULL, fd, 1 }, u, g); }
int fchownat(int d, const char *p, uid_t u, gid_t g, int f)
{
    char b[4200];
    return set_owner(at_ref(d, p, f, b, sizeof b), u, g);
}
/* package scripts that switch to a service user keep running as the only user there is */
int setuid(uid_t u) { (void)u; return 0; }
int setgid(gid_t g) { (void)g; return 0; }
int seteuid(uid_t u) { (void)u; return 0; }
int setegid(gid_t g) { (void)g; return 0; }
int setreuid(uid_t a, uid_t b) { (void)a; (void)b; return 0; }
int setregid(gid_t a, gid_t b) { (void)a; (void)b; return 0; }
int setresuid(uid_t a, uid_t b, uid_t c) { (void)a; (void)b; (void)c; return 0; }
int setresgid(gid_t a, gid_t b, gid_t c) { (void)a; (void)b; (void)c; return 0; }
int setgroups(size_t n, const gid_t *l) { (void)n; (void)l; return 0; }
int initgroups(const char *u, gid_t g) { (void)u; (void)g; return 0; }

struct dirent *readdir(DIR *d)
{
    REAL(struct dirent *, "readdir", DIR *);
    struct dirent *e = real(d);
    if (e && getenv("JNR_FIXED_INODES")) {
        ino_t h = 14695981039346656037u;                /* FNV-1a */
        for (const char *p = e->d_name; *p; p++) h = (h ^ (unsigned char)*p) * 1099511628211u;
        e->d_ino = h ? h : 1;
    }
    return e;
}
struct dirent64 *readdir64(DIR *d) { return (struct dirent64 *)readdir(d); }
#else
/* The attribute itself stays out of the file system. */
ssize_t llistxattr(const char *p, char *list, size_t size)
{
    REAL(ssize_t, "llistxattr", const char *, char *, size_t);
    char *all, *to;
    ssize_t n = real(p, NULL, 0), out = 0;
    if (n <= 0) return n;
    if (!(all = malloc(n))) return -1;
    n = real(p, all, n);
    to = list;
    for (char *q = all; n > 0 && q < all + n; q += strlen(q) + 1) {
        size_t l = strlen(q) + 1;
        if (!strcmp(q, ATTR)) continue;
        if (size) {
            if (out + l > size) { free(all); errno = ERANGE; return -1; }
            memcpy(to + out, q, l);
        }
        out += l;
    }
    free(all);
    return n < 0 ? n : out;
}

/* Directories in name order. */
struct sorted { DIR *dir; struct dirent **ent; size_t n, at; struct sorted *next; };
static struct sorted *open_dirs;
static int by_name(const void *a, const void *b)
{
    return strcmp((*(struct dirent *const *)a)->d_name, (*(struct dirent *const *)b)->d_name);
}
struct dirent *readdir(DIR *d)
{
    REAL(struct dirent *, "readdir", DIR *);
    struct sorted *s;
    for (s = open_dirs; s && s->dir != d; s = s->next) ;
    if (!s) {
        struct dirent *e;
        size_t cap = 0;
        if (!(s = calloc(1, sizeof *s))) return NULL;
        s->dir = d;
        while ((e = real(d))) {
            if (s->n == cap && !(s->ent = realloc(s->ent, (cap = cap ? 2 * cap : 64) * sizeof *s->ent))) abort();
            if (!(s->ent[s->n] = malloc(e->d_reclen))) abort();
            memcpy(s->ent[s->n++], e, e->d_reclen);
        }
        if (s->n) qsort(s->ent, s->n, sizeof *s->ent, by_name);
        s->next = open_dirs;
        open_dirs = s;
    }
    return s->at < s->n ? s->ent[s->at++] : NULL;
}
struct dirent64 *readdir64(DIR *d) { return (struct dirent64 *)readdir(d); }
int closedir(DIR *d)
{
    REAL(int, "closedir", DIR *);
    for (struct sorted **p = &open_dirs; *p; p = &(*p)->next)
        if ((*p)->dir == d) {
            struct sorted *s = *p;
            *p = s->next;
            for (size_t i = 0; i < s->n; i++) free(s->ent[i]);
            free(s->ent);
            free(s);
            break;
        }
    return real(d);
}
#endif
