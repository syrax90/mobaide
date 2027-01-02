"""Send Ctrl+C to every process on another process's Windows console.

``git_exec`` runs this file as a script: a process can be attached to one
console only, so the agent cannot do it itself. Arguments: a process id on that
console, and the seconds to wait. Exit code 0: all of them have ended. Any that
are left after the wait are killed, by console and not by process tree, because
MSYS programs (the shell of a git hook and its children) leave the tree.
"""
import ctypes
import sys
import time

_CTRL_C_EVENT = 0
_PROCESS_TERMINATE = 1
_MAX_PROCESSES = 1024


def main() -> int:
    pid, grace = int(sys.argv[1]), float(sys.argv[2])
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.FreeConsole()
    if not kernel32.AttachConsole(pid):
        return 1
    # This process is now on the console too, and must outlive the event.
    kernel32.SetConsoleCtrlHandler(None, True)
    if not kernel32.GenerateConsoleCtrlEvent(_CTRL_C_EVENT, 0):
        return 1
    attached = (ctypes.c_ulong * _MAX_PROCESSES)()
    deadline = time.monotonic() + grace
    while True:
        count = kernel32.GetConsoleProcessList(attached, _MAX_PROCESSES)
        if count <= 1:
            return 0
        if time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    own = kernel32.GetCurrentProcessId()
    for other in attached[: min(count, _MAX_PROCESSES)]:
        if other == own:
            continue
        handle = kernel32.OpenProcess(_PROCESS_TERMINATE, False, other)
        if handle:
            kernel32.TerminateProcess(handle, 1)
            kernel32.CloseHandle(handle)
    return 1


if __name__ == "__main__":
    sys.exit(main())
