#define _GNU_SOURCE
#include <errno.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

int main(int argc, char** argv) {
    int arg_idx = 1;
    int pin_cpu = -1;
    if (arg_idx + 1 < argc && strcmp(argv[arg_idx], "--cpu") == 0) {
        pin_cpu = atoi(argv[arg_idx + 1]);
        arg_idx += 2;
    }
    if (arg_idx >= argc) {
        fprintf(stderr, "usage: measure_rss [--cpu CORE] CMD [ARGS...]\n");
        return 2;
    }

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    pid_t pid = fork();
    if (pid < 0) {
        perror("fork");
        return 1;
    }
    if (pid == 0) {
        if (pin_cpu >= 0) {
            cpu_set_t set;
            CPU_ZERO(&set);
            CPU_SET(pin_cpu, &set);
            if (sched_setaffinity(0, sizeof(set), &set) != 0) {
                perror("sched_setaffinity");
                _exit(126);
            }
        }
        execvp(argv[arg_idx], &argv[arg_idx]);
        perror("execvp");
        _exit(127);
    }

    int status = 0;
    struct rusage ru;
    if (wait4(pid, &status, 0, &ru) < 0) {
        perror("wait4");
        return 1;
    }
    clock_gettime(CLOCK_MONOTONIC, &t1);

    long long wall_ns = (long long)(t1.tv_sec - t0.tv_sec) * 1000000000LL + (t1.tv_nsec - t0.tv_nsec);
    double user_s = (double)ru.ru_utime.tv_sec + (double)ru.ru_utime.tv_usec * 1e-6;
    double sys_s = (double)ru.ru_stime.tv_sec + (double)ru.ru_stime.tv_usec * 1e-6;

    fprintf(stderr, "RB_WALL_NS=%lld\n", wall_ns);
    fprintf(stderr, "RB_PEAK_RSS_KB=%ld\n", ru.ru_maxrss);
    fprintf(stderr, "RB_USER_S=%.6f\n", user_s);
    fprintf(stderr, "RB_SYS_S=%.6f\n", sys_s);
    fprintf(stderr, "RB_MINFLT=%ld\n", ru.ru_minflt);
    fprintf(stderr, "RB_MAJFLT=%ld\n", ru.ru_majflt);

    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 1;
}
