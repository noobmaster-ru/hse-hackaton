"""Trusted container init. The host assigns each gated child its own cgroup."""
import ctypes
import json
import os
from pathlib import Path
import resource
import selectors
import shutil
import signal
import stat
import subprocess
import time

CONTROL = Path("/control")
JOB = Path("/jail/work/job")
ROLE_UID = {"reference": 61001, "submission": 61002}
FLAGS = ["-std=c++17", "-O2", "-pipe", "-fmax-errors=3"]


def publish(path, data):
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def wait(path):
    while not path.exists():
        time.sleep(.002)


def filter_ipc():
    # Docker's default filter stays active. Disallow shared kernel IPC and
    # sockets even between consecutive programs in this network namespace.
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p(lib.seccomp_init(0x7fff0000))
    if not ctx:
        raise OSError("seccomp_init")
    for name in ("socket", "socketpair", "socketcall", "shmget", "semget", "msgget",
                 "ipc", "keyctl", "add_key", "request_key", "memfd_create", "io_uring_setup"):
        nr = lib.seccomp_syscall_resolve_name(name.encode())
        if nr >= 0 and lib.seccomp_rule_add(ctx, 0x00050001, nr, 0):
            raise OSError("seccomp_rule_add")
    if lib.seccomp_load(ctx):
        raise OSError("seccomp_load")
    lib.seccomp_release(ctx)


def child(args, uid, file_limit, pipes, stdin, gate):
    try:
        os.close(gate[1])
        if os.read(gate[0], 1) != b'1':
            os._exit(126)
        for descriptor, fd in enumerate((stdin, pipes[0][1], pipes[1][1])):
            os.dup2(fd, descriptor)
        # Startup errors have a separate close-on-exec channel.
        filter_ipc()
        os.chroot("/jail")
        os.chdir("/work/job")
        os.setgroups([])
        os.setgid(uid)
        os.setuid(uid)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit, file_limit))
        os.umask(0o077)
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        os.execve(args[0], args, {"PATH": "/usr/bin:/bin", "HOME": "/work/job",
                                  "TMPDIR": "/work/job", "LANG": "C.UTF-8",
                                  "PYTHONINTMAXSTRDIGITS": "0"})
    except BaseException as exc:
        os.write(pipes[2][1], type(exc).__name__.encode())
        os._exit(126)


def perform(folder, req):
    role, lang = req["role"], req["language"]
    uid = ROLE_UID[role]
    build = req["phase"] == "build"
    prepared = CONTROL / (role + ".program")
    if JOB.exists():
        shutil.rmtree(JOB)
    JOB.mkdir()
    name = "solution." + lang if build or lang == "py" else "program"
    shutil.copyfile(folder / "source" if build else prepared, JOB / name)
    (JOB / name).chmod(0o555)
    os.chown(JOB, uid, uid)
    if build and lang == "cpp":
        args = ["/usr/bin/g++", *FLAGS, name, "-o", "program"]
    elif build:
        # Check syntax without executing the contestant or replacing their script with bytecode.
        args = ["/usr/bin/python3", "-B", "-c",
                "import sys; compile(open(sys.argv[1], 'rb').read(), sys.argv[1], 'exec')", name]
    else:
        args = ["/usr/bin/python3", "-B", name] if lang == "py" else ["/work/job/program"]
    pipes = [os.pipe() for _ in range(3)]
    gate = os.pipe()
    with (folder / "stdin").open("rb") as stdin:
        pid = os.fork()
        if not pid:
            child(args, uid, req["file_bytes"], pipes, stdin.fileno(), gate)
    for _, write in pipes:
        os.close(write)
    os.close(gate[0])
    publish(folder / "ready", {"pid": pid, "args": args})
    wait(folder / "go")
    os.write(gate[1], b'1')
    os.close(gate[1])
    caps = [req["stdout_bytes"], req["stderr_bytes"], 512]
    lengths = [0, 0, 0]
    truncated = [False, False, False]
    status = None
    with selectors.DefaultSelector() as select:
        for i, (read, _) in enumerate(pipes):
            select.register(read, selectors.EVENT_READ, i)
        with (folder / "stdout").open("wb", buffering=0) as out, (folder / "stderr").open("wb", buffering=0) as err, (folder / "startup").open("wb") as startup:
            streams = [out, err, startup]
            while status is None or select.get_map():
                for key, _ in select.select(.003):
                    i = key.data
                    data = os.read(key.fd, 65536)
                    if not data:
                        select.unregister(key.fd)
                        os.close(key.fd)
                        continue
                    chunk = data[:caps[i] - lengths[i]]
                    streams[i].write(chunk)
                    lengths[i] += len(chunk)
                    if len(chunk) < len(data) and not truncated[i]:
                        truncated[i] = True
                        (folder / "overflow").touch()
                if status is None:
                    exited, raw = os.waitpid(pid, os.WNOHANG)
                    if exited:
                        status = os.waitstatus_to_exitcode(raw)
                        (folder / "exited").touch()
    wait(folder / "drained")
    # Reap adopted descendants after the host empties the execution cgroup.
    while True:
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            break
    if build and status == 0 and not any(truncated):
        artifact = name if lang == "py" else "program"
        fd = os.open(JOB / artifact, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("invalid build output")
            with prepared.open("wb") as dest:
                shutil.copyfileobj(source, dest)
    space = os.statvfs(JOB)
    shutil.rmtree(JOB)
    return {"work_space_exhausted": not space.f_bavail or not space.f_favail,
            "exit_code": status if status >= 0 else None, "signal": -status if status < 0 else None,
            "stdout_truncated": truncated[0], "stderr_truncated": truncated[1], "args": args}


if __name__ == "__main__":
    publish(CONTROL / "versions", {name: subprocess.check_output([name, "--version"], text=True).splitlines()[0]
                                  for name in ("python3", "g++")})
    for index in range(1, 2**31):
        folder = CONTROL / str(index)
        wait(folder / "request")
        try:
            result = perform(folder, json.loads((folder / "request").read_text()))
        except Exception as exc:
            result = {"error": f"{type(exc).__name__}: {exc}"}
        publish(folder / "done", result)
