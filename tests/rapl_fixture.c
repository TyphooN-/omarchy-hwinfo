/* Test the sampler's real discovery, arithmetic and publication on synthetic files.
 * Only this test entry point can take fixture paths and advance the clock.
 */
#define _GNU_SOURCE
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <time.h>
#include <x86intrin.h>

static int fixture_clock_gettime(clockid_t clock, struct timespec *ts);
static int fixture_openat(int directory, const char *name, int flags, ...);
static uint64_t fixture_rdtsc(void);

static int advance_clock(const struct timespec *interval);
#define clock_nanosleep(clock, flags, interval, remaining) advance_clock(interval)
#define clock_gettime fixture_clock_gettime
#define openat fixture_openat
#define __rdtsc fixture_rdtsc
#define main rapl_service_main
#include "../packaging/rapl-sampler.c"
#undef main
#undef __rdtsc
#undef openat
#undef clock_gettime
#undef clock_nanosleep

#define FIXTURE_TSC_KHZ 2290118

static int64_t fixture_ms = 1000;
static int64_t fixture_asleep_ms;
static bool fixture_tsc_reset;
static int64_t raw_correction_ms;
static bool delay_final_reads;

static int advance_clock(const struct timespec *interval)
{
    fixture_ms += interval->tv_sec * 1000 + interval->tv_nsec / 1000000;
    return 0;
}

static int fixture_clock_gettime(clockid_t clock, struct timespec *ts)
{
    int64_t ms = fixture_ms;
    if (clock == CLOCK_MONOTONIC_RAW) {
        ms -= fixture_asleep_ms + raw_correction_ms;  /* Unlike the boot clock, it stops during suspend. */
    } else if (clock != CLOCK_BOOTTIME) {
        errno = EINVAL;
        return -1;
    }
    ts->tv_sec = ms / 1000;
    ts->tv_nsec = (ms % 1000) * 1000000;
    return 0;
}

static uint64_t fixture_rdtsc(void)
{
    return fixture_tsc_reset ? 0 : (uint64_t)(fixture_ms - raw_correction_ms) * FIXTURE_TSC_KHZ;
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
    unsigned tenths = 0;
    if (!delta_deciwatts(10, 0, 99, 2000, &tenths) &&
        delta_deciwatts(95000000, 5000000, 100000000, 2000, &tenths) && tenths == 50 &&
        delta_deciwatts(5000000, 5000000, 100000000, 2000, &tenths) && tenths == 0 &&
        delta_deciwatts(5000000, 31299999, 100000000, 2000, &tenths) && tenths == 131 &&
        delta_deciwatts(5000000, 31300000, 100000000, 2000, &tenths) && tenths == 132 &&
        delta_deciwatts(0, 20000000000, UINT64_MAX, 2000, &tenths) && tenths == 100000 &&
        !delta_deciwatts(0, 20000000001, UINT64_MAX, 2000, &tenths) &&
        !delta_deciwatts(5000000, 0, 100000000, 2000, &tenths) &&
        !delta_deciwatts(1, 2, 100, 1999, &tenths) &&
        !delta_deciwatts(1, 2, 100, 4001, &tenths) &&
        !delta_deciwatts(1, UINT64_MAX - 1, UINT64_MAX, 2000, &tenths))
        return 0;
    fputs("energy interval oracle failed\n", stderr);
    return 1;
}

int main(int argc, char **argv)
{
    if (argc == 2 && strcmp(argv[1], "delta") == 0)
        return check_arithmetic();
    if (argc != 4 && argc != 5)
        return 2;
    const char *mode = argc == 5 ? argv[4] : "";
    int tree = open(argv[1], DIRECTORY_FLAGS);
    int output = open(argv[2], DIRECTORY_FLAGS);
    int uncore = open(argv[3], DIRECTORY_FLAGS);  /* Not every host has this driver. */
    if (tree < 0 || output < 0)
        return 2;
    struct zone zones[MAX_SAMPLES];
    size_t count = start_zones(tree, zones);
    struct tick start;
    if (!read_tick(&start))
        return 2;
    printf("%zu\n", count);
    fflush(stdout);
    int result = 2;
    if (getchar() == '\n') {
        if (strcmp(mode, "suspend") == 0) {
            fixture_ms += 1500;
            fixture_asleep_ms = 1500;
        }
        raw_correction_ms = strcmp(mode, "slew") == 0 ? 1 : 0;
        fixture_tsc_reset = strcmp(mode, "tsc-reset") == 0;
        delay_final_reads = strcmp(mode, "delayed-final-reads") == 0;
        result = sample_interval(output, uncore, zones, count, &start);
    }
    close_zones(zones, count);
    if (uncore >= 0)
        close(uncore);
    close(output);
    close(tree);
    return result;
}
