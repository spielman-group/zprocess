# Known issues

- `clientserver.py`, ROUTER tasks/REP periodic callbacks: deadlines run only when polling finds no socket events, so sustained traffic can starve lock-lease expiry, log closure and remote-process cleanup (source review; not traffic-tested).
- `remote/server.py` and `remote/__init__.py`, expired process records: the server's no-such-process error string is accepted as returncode by RemoteChildProxy.poll/wait instead of producing an explicit failure (source review).

- A full suite run has once ended in a native crash dump with no test summary, and an identical rerun passed. Cause unknown; a macOS crash report shows a SIGSEGV in libzmq's own I/O thread (`zmq::io_thread_t::in_event`), possibly the same.
