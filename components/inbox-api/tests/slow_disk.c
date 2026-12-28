/* A disk that stops (test_slow_disk.py): while the file $SLOW_DISK exists, no fsync comes back.
   What that file says is the end of the name of the only files it is so for; empty: all. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int stopped(int fd) {
    char only[64] = "", link[64], name[4096] = "";
    const char *flag = getenv("SLOW_DISK");
    int file = flag ? open(flag, O_RDONLY) : -1;
    if (file < 0) return 0;
    ssize_t n = read(file, only, sizeof only - 1);
    close(file);
    only[n > 0 ? n : 0] = 0;
    snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
    n = readlink(link, name, sizeof name - 1);
    n = n > 0 ? n : 0;
    return (size_t)n >= strlen(only) && strcmp(name + n - strlen(only), only) == 0;
}

static int wait_and_call(const char *name, int fd) {
    while (stopped(fd)) usleep(20000);
    return ((int (*)(int))dlsym(RTLD_NEXT, name))(fd);
}
int fsync(int fd) { return wait_and_call("fsync", fd); }
int fdatasync(int fd) { return wait_and_call("fdatasync", fd); }
