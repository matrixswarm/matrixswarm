# Authored by Daniel F MacDonald and ChatGPT
"""Bounded FIFO admission and concurrency for one running email relay."""
from collections import deque
import threading


class EmailQueueManager:
    MAX_ACTIVE = 10
    MAX_QUEUE = 128
    MAX_BYTES = 8 * 1024 * 1024

    def __init__(self, log, thread_launcher):
        self.log = log
        self.thread_launcher = thread_launcher
        self.queue = deque()
        self.active = set()
        self.buffered = 0
        self.rejected = 0
        self.peak = 0
        self.condition = threading.Condition()
        self.running = True
        self.manager = threading.Thread(target=self._loop, name="email-queue", daemon=True)
        self.manager.start()

    def enqueue(self, payload):
        # Only retain scalar SMTP fields, never a reference to the whole agent.
        fields = {k: payload[k] for k in (
            "smtp_server", "smtp_port", "encryption", "from_addr", "to_addr",
            "password", "subject", "body")}
        if any(type(v) not in (int, str) for v in fields.values()):
            raise ValueError("Invalid SMTP fields")
        size = sum(len(str(v).encode("utf-8")) for v in fields.values())
        with self.condition:
            if (self.running and len(self.queue) < self.MAX_QUEUE
                    and self.buffered + size <= self.MAX_BYTES):
                self.queue.append((fields, size))
                self.buffered += size
                self.peak = max(self.peak, len(self.queue))
                self.condition.notify()
                return True
            self.rejected += 1
            count = self.rejected
        self.log(f"[EMAIL_QUEUE] Admission refused. New message rejected. Total={count}", level="ERROR")
        return False

    def _completed(self, record):
        # The launcher's finally block also runs when worker construction fails.
        with self.condition:
            self.active.discard(record["thread_id"])
            self.condition.notify()

    def _loop(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: not self.running or
                                        (self.queue and len(self.active) < self.MAX_ACTIVE))
                if not self.running:
                    return
                fields, size = self.queue.popleft()
                self.buffered -= size
                try:
                    # Register before the completion callback can acquire the lock.
                    # A slow send keeps its slot until the worker really exits.
                    worker_id = self.thread_launcher.launch(
                        "email_send.factory.email_sender_thread.EmailSenderThread",
                        context={"payload": fields}, persist=False, on_complete=self._completed)
                    self.active.add(worker_id)
                except Exception as exc:
                    self.log(f"[EMAIL_QUEUE] Send could not start ({type(exc).__name__}).", level="ERROR")
                finally:
                    del fields
