// Container PID 1. Observe the child directly so exit(137) and SIGKILL stay distinct.
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <cstring>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>

using Clock = std::chrono::steady_clock;

static long long counter(const char* path, const std::string& key) {
    std::ifstream input(path);
    std::string name;
    long long value;
    while (input >> name >> value) {
        if (name == key) return value;
    }
    throw std::runtime_error(std::string("missing cgroup v2 counter: ") + path);
}

struct Capture {
    int fd;
    std::string data;
    bool overflow = false;

    void drain(size_t limit) {
        std::array<char, 8192> buf;
        // Bound work per poll; an infinite stream cannot starve the deadline.
        for (int i = 0; i < 32 && fd >= 0; ++i) {
            ssize_t n = read(fd, buf.data(), buf.size());
            if (n == 0) {
                close(fd);
                fd = -1;
            } else if (n < 0 && errno == EINTR) {
                continue;
            } else if (n < 0 && errno == EAGAIN) {
                break;
            } else if (n < 0) {
                throw std::runtime_error("pipe read failed");
            } else {
                size_t take = std::min(static_cast<size_t>(n), limit - data.size());
                data.append(buf.data(), take);
                if (take < static_cast<size_t>(n)) {
                    overflow = true;
                    break;
                }
            }
        }
    }
};

static void launch(const std::string& phase, bool python) {
    if (phase == "compile" && python) {
        execl("/usr/bin/python3", "python3", "-IB", "-c",
              "import py_compile; py_compile.compile('/job/main.py', cfile='/tmp/program', doraise=True)", nullptr);
    } else if (phase == "compile") {
        execl("/usr/bin/g++", "g++", "-std=gnu++17", "-O2", "-pipe", "-DONLINE_JUDGE",
              "/job/main.cpp", "-o", "/tmp/program", nullptr);
    } else if (phase == "gcc_warnings" || phase == "gcc_analyzer") {
        const bool analyzer = phase == "gcc_analyzer";
        execl("/usr/bin/g++", "g++", "-std=gnu++17", "-DONLINE_JUDGE", analyzer ? "-O0" : "-O2",
              analyzer ? "-fanalyzer" : "-Warray-bounds",
              "-Wall", "-Wextra", "-Wduplicated-cond", "-Wbool-compare", "-fdiagnostics-format=json",
              "-c", "/job/main.cpp", "-o", "/dev/null", nullptr);
    } else if (phase == "materialize") {
        execl("/usr/bin/python3", "python3", "-IB", "/usr/local/lib/v2_materialize.py", nullptr);
    } else if (phase == "validator") {
        execl("/usr/bin/python3", "python3", "-IB", "/usr/local/lib/v2_validate.py", nullptr);
    } else if (phase == "validator_input") {
        execl("/usr/bin/python3", "python3", "-IB", "/usr/local/lib/v2_validate.py", "--input", nullptr);
    } else if (phase == "validator_syntax") {
        execl("/usr/bin/python3", "python3", "-IB", "/usr/local/lib/v2_validate.py", "--syntax-only", nullptr);
    } else if (phase == "execute" && python) {
        execl("/usr/bin/python3", "python3", "-IB", "/job/program.pyc", nullptr);
    } else if (phase == "execute") {
        execl("/job/program", "/job/program", nullptr);
    }
}

static int run(int argc, char** argv) {
    const bool python = argc == 7 && std::string(argv[6]) == "py";
    if (argc != 6 && !python) throw std::runtime_error("invalid monitor arguments");
    const std::string phase = argv[1];
    const double seconds = std::stod(argv[2]);
    const size_t limit = std::stoul(argv[3]);
    const size_t binary_limit = std::stoul(argv[4]);
    const size_t output_limit = std::stoul(argv[5]);
    if (prctl(PR_SET_DUMPABLE, 0) != 0) throw std::runtime_error("could not protect monitor");
    const char* memory_path = "/sys/fs/cgroup/memory.events";
    const char* process_path = "/sys/fs/cgroup/pids.events";
    auto oom_before = counter(memory_path, "oom_kill");
    auto pids_before = counter(process_path, "max");
    int input = open(phase == "execute" ? "/job/input" : "/dev/null", O_RDONLY | O_CLOEXEC);
    int out[2], err[2], startup[2];
    if (input < 0 || pipe2(out, O_CLOEXEC) || pipe2(err, O_CLOEXEC) || pipe2(startup, O_CLOEXEC))
        throw std::runtime_error("could not prepare input or output");
    pid_t child = fork();
    if (child == 0) {
        setpgid(0, 0);
        if (dup2(input, 0) != -1 && dup2(out[1], 1) != -1 && dup2(err[1], 2) != -1)
            launch(phase, python);
        int failure = errno;
        (void)!write(startup[1], &failure, sizeof(failure));
        _exit(127);
    }
    if (child < 0) throw std::runtime_error("fork failed");
    close(input); close(out[1]); close(err[1]); close(startup[1]);
    if (fcntl(out[0], F_SETFL, O_NONBLOCK) < 0 || fcntl(err[0], F_SETFL, O_NONBLOCK) < 0)
        throw std::runtime_error("could not monitor output");
    Capture output_capture{out[0], "", false}, stderr_capture{err[0], "", false};
    // The CLOEXEC pipe closes on successful exec. Container startup and fork are outside the wall limit.
    struct pollfd ready{startup[0], POLLIN, 0};
    if (poll(&ready, 1, 10000) <= 0) throw std::runtime_error("child startup deadline");
    auto start = Clock::now();
    int status = 0;
    struct rusage usage{};
    bool timeout = false;
    double elapsed = 0;
    for (;;) {
        struct pollfd fds[] = {{output_capture.fd, POLLIN, 0}, {stderr_capture.fd, POLLIN, 0}};
        if (poll(fds, 2, 2) < 0 && errno != EINTR) throw std::runtime_error("poll failed");
        output_capture.drain(output_limit);
        stderr_capture.drain(limit);
        auto waited = wait4(child, &status, WNOHANG, &usage);
        elapsed = std::chrono::duration<double>(Clock::now() - start).count();
        if (waited == child) break;
        if (waited < 0 && errno != EINTR) throw std::runtime_error("wait failed");
        if (elapsed >= seconds) timeout = true;
        if (timeout || output_capture.overflow || stderr_capture.overflow) {
            kill(child, SIGKILL);
            kill(-child, SIGKILL);
        }
    }
    // Detach surviving descendants. The container namespace ends with PID 1.
    kill(-child, SIGKILL);
    output_capture.drain(output_limit); stderr_capture.drain(limit);
    int startup_errno = 0;
    if (read(startup[0], &startup_errno, sizeof(startup_errno)) < 0)
        throw std::runtime_error("could not observe exec");
    close(startup[0]);
    int exit_code = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
    int signal_number = WIFSIGNALED(status) ? WTERMSIG(status) : 0;
    std::string binary;
    bool oversized_binary = false;
    if (phase == "compile" && exit_code == 0 && !output_capture.overflow && !stderr_capture.overflow) {
        std::ifstream program("/tmp/program", std::ios::binary | std::ios::ate);
        if (!program || program.tellg() < 1) throw std::runtime_error("missing build artifact");
        auto size = static_cast<size_t>(program.tellg());
        oversized_binary = size > binary_limit;
        if (!oversized_binary) {
            binary.resize(size);
            program.seekg(0);
            if (!program.read(binary.data(), size)) throw std::runtime_error("incomplete build artifact");
        }
    }
    std::cout << "{\"phase\":\"" << phase << "\",\"exit_status\":" << exit_code
              << ",\"signal\":" << signal_number << ",\"exec_errno\":" << startup_errno
              << ",\"elapsed_seconds\":" << elapsed << ",\"peak_rss_kib\":" << usage.ru_maxrss
              << ",\"output_bytes\":" << output_capture.data.size()
              << ",\"stderr_bytes\":" << stderr_capture.data.size()
              << ",\"binary_bytes\":" << binary.size() << std::boolalpha
              << ",\"wall_timeout\":" << timeout << ",\"output_truncated\":" << output_capture.overflow
              << ",\"stderr_truncated\":" << stderr_capture.overflow << ",\"oversized_binary\":" << oversized_binary
              << ",\"oom_kill\":" << (counter(memory_path, "oom_kill") > oom_before)
              << ",\"pids_exhausted\":" << (counter(process_path, "max") > pids_before) << "}\n"
              << output_capture.data << stderr_capture.data << binary;
    return 0;
}

int main(int argc, char** argv) {
    try {
        return run(argc, argv);
    } catch (const std::exception& error) {
        std::cerr << "monitor: " << error.what() << '\n';
        return 2;
    }
}
