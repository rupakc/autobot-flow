"""Claim unfinished runs from the store and drive them.

The database is the queue: a run that is ``running`` (queued, or stopped before it could save its
status) or ``waiting`` with every item answered is ready to resume. This module never answers an
item, never forgets a call and never marks a step. A held item stays held until a person answers.
"""

from __future__ import annotations

import logging
import threading
import time

from autobot_flow.app.workflow import Workflow

__all__ = ["Dispatcher"]

log = logging.getLogger("autobot_flow.service")


class Dispatcher:
    def __init__(
        self,
        workflow: Workflow,
        *,
        workers: int = 2,
        max_claims: int = 3,
        poll_seconds: float = 1.0,
    ) -> None:
        self.workflow = workflow
        self.workers = workers
        self.max_claims = max_claims
        self.poll_seconds = poll_seconds
        self._lock = threading.Lock()
        self._wake = threading.Condition()
        self._claimed: set[str] = set()
        self._stuck: set[str] = set()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    @property
    def draining(self) -> bool:
        return self._stop.is_set()

    @property
    def active(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._claimed)

    def held_items(self) -> int:
        return len(self.workflow.store.open_items())

    def claim_next(self) -> str | None:
        """Take the next unfinished run that nobody here holds, or None."""
        store = self.workflow.store
        with self._lock:
            for run_id in store.resumable():
                if run_id in self._claimed or run_id in self._stuck:
                    continue
                if store.claims_since_progress(run_id) >= self.max_claims:
                    store.log(run_id, "quarantined", "service")
                    store.finish(run_id, "failed")
                    log.warning(
                        "run %s quarantined after %d unfinished claims", run_id, self.max_claims
                    )
                    continue
                store.log(run_id, "claimed", "service")
                self._claimed.add(run_id)
                return run_id
        return None

    def run_one(self, run_id: str) -> str:
        """Drive one claimed run and release the claim. Returns the status it ended with."""
        store = self.workflow.store
        status = "error"
        try:
            status = self.workflow.resume(run_id).status
            store.log(run_id, "finished", "service", {"status": status})
            if status == "waiting" and not store.open_items(run_id):
                # Nothing a person could answer: don't hand it out again in this process.
                with self._lock:
                    self._stuck.add(run_id)
                log.warning("run %s is waiting with nothing to answer", run_id)
            elif status == "waiting":
                log.info("run %s is held for a person", run_id)
        except Exception as exc:
            # Not a "finished" entry: repeated errors count toward quarantine. Only the type
            # name is kept, since the message could hold input or token text.
            store.log(run_id, "error", "service", {"type": type(exc).__name__})
            log.error("run %s stopped with %s", run_id, type(exc).__name__)
        finally:
            with self._lock:
                self._claimed.discard(run_id)
        return status

    def requeue(self, run_id: str) -> bool:
        """Put a ``failed`` run back in the queue, keeping its original limits."""
        store = self.workflow.store
        with self._lock:
            if run_id in self._claimed or store.run(run_id).status != "failed":
                return False
            store.log(run_id, "resumed", "operate")
            store.finish(run_id, "running")
            self._stuck.discard(run_id)
        self.wake()
        return True

    def wake(self) -> None:
        with self._wake:
            self._wake.notify_all()

    def start(self) -> None:
        for number in range(self.workers):
            thread = threading.Thread(target=self._work, name=f"worker-{number}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def _work(self) -> None:
        while not self._stop.is_set():
            try:
                run_id = self.claim_next()
            except Exception as exc:
                log.error("could not read the queue: %s", type(exc).__name__)
                run_id = None
            if run_id is not None:
                self.run_one(run_id)
                continue
            with self._wake:
                if not self._stop.is_set():
                    self._wake.wait(self.poll_seconds)

    def stop(self, drain_seconds: float) -> bool:
        """Stop claiming. True if every worker finished within ``drain_seconds``."""
        self._stop.set()
        self.wake()
        deadline = time.monotonic() + drain_seconds
        for thread in self._threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        return not any(thread.is_alive() for thread in self._threads)
