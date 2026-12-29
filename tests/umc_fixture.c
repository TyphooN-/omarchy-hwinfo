/* SPDX-License-Identifier: GPL-3.0-only */
/* Replace the syscall boundary, not the helper's device checks or decoding. */
#define _GNU_SOURCE
#include <assert.h>
#include <fcntl.h>
#include <linux/magic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <sys/sysmacros.h>
#include <unistd.h>

static struct { unsigned addr, value, reads; } words[512];
static unsigned count, opens;
static const char *fault;
#define FAULT(name) (strcmp(fault, name) == 0)

enum { SYS = 30, DEV = 31 };

static int fake_open(const char *path, int flags)
{
    assert(flags == (O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK));
    assert(++opens <= 2);
    if (!strcmp(path, "/sys/class/misc/ryzen_smu/dev"))
        return FAULT("no_sysfs") ? -1 : SYS;
    assert(!strcmp(path, "/dev/ryzen_smu") && opens == 2);
    return FAULT("no_device") ? -1 : DEV;
}

static int fake_fstat(int fd, struct stat *st)
{
    assert(fd == SYS || fd == DEV);
    st->st_mode = fd == SYS || FAULT("regular") ? S_IFREG : S_IFCHR;
    st->st_rdev = makedev(10, FAULT("swap") ? 201 : 200);
    return 0;
}

static int fake_lstat(const char *path, struct stat *st)
{
    assert(!strcmp(path, "/dev/ryzen_smu"));
    fake_fstat(DEV, st);
    st->st_rdev = makedev(10, 200);
    return 0;
}

static int fake_fstatfs(int fd, struct statfs *fs)
{
    assert(fd == SYS);
    fs->f_type = FAULT("wrong_fs") ? 0 : SYSFS_MAGIC;
    return 0;
}

static ssize_t fake_read(int fd, void *buf, size_t n)
{
    assert(fd == SYS);
    const char *s = FAULT("mismatch") ? "10:201\n" : FAULT("junk") ? "10:200\nx" : "10:200\n";
    assert(n >= strlen(s));
    memcpy(buf, s, strlen(s));
    return (ssize_t)strlen(s);
}

static int fake_close(int fd)
{
    assert(fd == SYS || fd == DEV);
    return 0;
}

static int fake_ioctl(int fd, unsigned long request, void *data)
{
    uint32_t tx[9];
    assert(fd == DEV && request == 0xc024b700UL);
    memcpy(tx, data, sizeof tx);
    assert(tx[0] == 3);
    for (unsigned i = 2; i < 9; ++i)
        assert(tx[i] == 0);
    fprintf(stderr, "%x\n", tx[1]);
    tx[2] = 1;
    tx[3] = UINT32_MAX;
    for (unsigned i = 0; i < count; ++i) {
        if (words[i].addr != tx[1])
            continue;
        tx[3] = words[i].value;
        if (words[i].reads++ && ((FAULT("changing_ps") && tx[1] == 0x50d6c) ||
                                 (FAULT("changing_cs") && tx[1] == 0x50008) ||
                                 (FAULT("changing_clock") && tx[1] == 0x50300) ||
                                 (FAULT("changing_kind") && tx[1] == 0x50100)))
            tx[3] ^= 1;
        break;
    }
    if (FAULT("bad_status") && tx[1] == 0x50304)
        tx[2] = 0xff;
    memcpy(data, tx, sizeof tx);
    return FAULT("failed_ioctl") && tx[1] == 0x50304 ? -1 : 0;
}

#define open fake_open
#define lstat fake_lstat
#define fstat fake_fstat
#define fstatfs fake_fstatfs
#define read fake_read
#define close fake_close
#define ioctl fake_ioctl
#define getuid() 1000u
#define geteuid() (FAULT("root") ? 0u : 1000u)
#define main reader_main
#include "../packaging/umc-reader.c"
#undef main

int main(int argc, char **argv)
{
    fault = getenv("FAULT");
    assert(fault);
    while (count < 512 && scanf("%x %x", &words[count].addr, &words[count].value) == 2)
        ++count;
    int rc = reader_main(argc, argv);
    if (argc != 1 || FAULT("root"))
        assert(!opens);
    return rc;
}
