/* Test the sampler's real discovery, arithmetic and publication on synthetic files.
 * Only this test entry point can take fixture paths and advance the clock.
 */
#define _GNU_SOURCE
#include <fcntl.h>
#include <stdarg.h>
#include <time.h>

static int fixture_clock_gettime(clockid_t clock, struct timespec *ts);
static int fixture_openat(int directory, const char *name, int flags, ...);

#define clock_gettime fixture_clock_gettime
#define openat fixture_openat
#define main rapl_service_main
#include "../packaging/rapl-sampler.c"
#undef main
#undef openat
#undef clock_gettime

static int64_t fixture_ms = 1000;
static bool delay_final_reads;

static int fixture_clock_gettime(clockid_t clock, struct timespec *ts)
{
    if (clock != CLOCK_BOOTTIME) {
        errno = EINVAL;
        return -1;
    }
    ts->tv_sec = fixture_ms / 1000;
    ts->tv_nsec = (fixture_ms % 1000) * 1000000;
    return 0;
}

static int fixture_openat(int directory, const char *name, int flags, ...)
{
    if (delay_final_reads && strcmp(name, "energy_uj") == 0) {
        static const int delays[] = {0, 1000, 1001};
        static size_t reads;
        if (reads < sizeof delays / sizeof delays[0])
            fixture_ms += delays[reads++];
    }
    if (flags & O_CREAT) {
        va_list args;
        va_start(args, flags);
        int mode = va_arg(args, int);
        va_end(args);
        return openat(directory, name, flags, mode);
    }
    return openat(directory, name, flags);
}

static int check_arithmetic(void)
{
    unsigned watts = 0;
    if (!delta_watts(10, 0, 99, 2000, &watts) &&
        delta_watts(95000000, 5000000, 100000000, 2000, &watts) && watts == 5 &&
        delta_watts(5000000, 5000000, 100000000, 2000, &watts) && watts == 0 &&
        delta_watts(5000000, 31200000, 100000000, 2000, &watts) && watts == 13 &&
        !delta_watts(5000000, 0, 100000000, 2000, &watts) &&
        !delta_watts(1, 2, 100, 1999, &watts) &&
        !delta_watts(1, 2, 100, 4001, &watts) &&
        !delta_watts(1, UINT64_MAX - 1, UINT64_MAX, 2000, &watts))
        return 0;
    fputs("energy interval oracle failed\n", stderr);
    return 1;
}

int main(int argc, char **argv)
{
    if (argc == 2 && strcmp(argv[1], "delta") == 0)
        return check_arithmetic();
    if (argc != 3 && !(argc == 4 && strcmp(argv[3], "delayed-final-reads") == 0))
        return 2;
    int tree = open(argv[1], DIRECTORY_FLAGS);
    int output = open(argv[2], DIRECTORY_FLAGS);
    if (tree < 0 || output < 0)
        return 2;
    struct zone zones[MAX_ZONES];
    size_t count = start_zones(tree, zones);
    printf("%zu\n", count);
    fflush(stdout);
    int result = 2;
    if (getchar() == '\n') {
        if (count)
            fixture_ms += SAMPLE_MS;
        delay_final_reads = argc == 4;
        result = finish_zones(output, zones, count, boot_millis());
    }
    close_zones(zones, count);
    close(output);
    close(tree);
    return result;
}
