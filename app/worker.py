"""Worker processes. Start with: python -m app.worker"""

import logging
import multiprocessing as mp
import signal
import time

from .config import settings
from .db import close_pool, migrate

IDLE_SECONDS = 0.3


def work(stop) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the parent decides when to stop
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(processName)s %(levelname)s %(message)s")
    from . import jobs
    from .pipeline import run_job

    while not stop.is_set():
        try:
            job = jobs.claim()
            if job is None:
                stop.wait(IDLE_SECONDS)
                continue
            run_job(job)
        except Exception:
            logging.getLogger("docintel").exception("worker error, continuing")
            stop.wait(2)
    close_pool()


def main() -> None:
    migrate()
    ctx = mp.get_context("spawn")
    stop = ctx.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    def start(n: int):
        process = ctx.Process(target=work, args=(stop,), name=f"worker-{n}")
        process.start()
        return process

    workers = [start(n) for n in range(settings.workers)]
    print(f"{len(workers)} workers running", flush=True)
    while not stop.is_set():
        time.sleep(0.5)
        for n, process in enumerate(workers):
            if not process.is_alive() and not stop.is_set():
                print(f"worker-{n} exited with code {process.exitcode}, restarting", flush=True)
                workers[n] = start(n)
    for process in workers:
        process.join(timeout=30)
        if process.is_alive():
            process.kill()


if __name__ == "__main__":
    main()
