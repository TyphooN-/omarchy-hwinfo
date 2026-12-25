/* Run the reader's real device checks and publication on synthetic configuration files.
 * Every access is printed, so the tests can prove which registers were touched.
 */
#define _GNU_SOURCE
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/statfs.h>
#include <sys/types.h>
#include <unistd.h>

static ssize_t fixture_pread(int fd, void *buffer, size_t size, off_t offset);
static int fixture_fstatfs(int fd, struct statfs *fs);

#define pread fixture_pread
#define fstatfs fixture_fstatfs
#define main memory_service_main
#include "../packaging/memory-reader.c"
#undef main
#undef fstatfs
#undef pread

static ssize_t fixture_pread(int fd, void *buffer, size_t size, off_t offset)
{
    printf("%d %#jx %zu\n", fd, (intmax_t)offset, size);
    return pread(fd, buffer, size, offset);
}

static int fixture_fstatfs(int fd, struct statfs *fs)
{
    int result = fstatfs(fd, fs);
    fs->f_type = SYSFS_MAGIC;
    return result;
}

int main(int argc, char **argv)
{
    /* OUTPUT [+]BUS=FILE... The plus sign opens a file for writing too. */
    char names[1024] = "";
    int count = 0;
    if (argc < 2)
        return 2;
    for (int i = 2; i < argc; ++i) {
        bool writable = argv[i][0] == '+';
        char *bus = argv[i] + writable;
        char *path = strchr(bus, '=');
        if (!path || strlen(names) + strlen(bus) + 2 > sizeof names)
            return 2;
        *path++ = '\0';
        /* systemd passes its files in order, from descriptor 3. */
        if (open(path, writable ? O_RDWR : O_RDONLY) != FIRST_FD + count)
            return 2;
        if (count++)
            strcat(names, ":");
        strcat(names, bus);
    }
    int output = open(argv[1], DIRECTORY_FLAGS);
    if (output < 0)
        return 2;
    int result = publish(output, count, names);
    close(output);
    return result;
}
