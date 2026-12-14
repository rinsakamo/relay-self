"""One Runtime saver for normal checkpoints, daily bundles and manual requests."""

import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta
from time import time_ns

from .backup import publish


async def joined_io(fn, *args, **kwargs):
    task = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


class Persistence:
    def __init__(
        self,
        state,
        db,
        *,
        interval,
        directory=None,
        retention=7,
        daily=True,
        daily_minute=0,
        clock=datetime.now,
    ):
        self.state = state
        self.db = db
        self.interval = interval
        self.directory = directory if directory is not None else state.root / "backups"
        self.retention = retention
        self.daily = daily
        self.daily_minute = daily_minute
        self.clock = clock
        self.last_day = None
        self.request = None
        self.last = None
        self.last_normal = None
        self.last_backup = None
        self.last_error = None
        self.failures = 0
        self.serial = 0
        self.wake = asyncio.Event()
        self.busy = False

    def accept(self, operation, stopping):
        if stopping:
            return {"status": "REJECTED", "reason": "STOPPING"}
        if self.busy or self.request is not None:
            return {"status": "BUSY"}
        self.serial += 1
        self.request = (self.serial, operation)
        self.wake.set()
        return {"status": "ACCEPTED", "request_id": self.serial}

    def status(self):
        return dict(
            generation=self.state.generation,
            last=self.last,
            normal_at=self.last_normal,
            backup=self.last_backup,
            error=self.last_error,
            consecutive_failures=self.failures,
            busy=self.busy or self.request is not None,
            failure_window_seconds=self.interval * 3,
        )

    def _day(self):
        date = self.clock()
        if date.hour * 60 + date.minute < self.daily_minute:
            date -= timedelta(days=1)
        return date.strftime("%Y%m%d")

    async def checkpoint(self):
        document = self.state.snapshot()
        await joined_io(self.state.save, self.db, document)
        self.last_normal = document["saved_at"]
        self.failures = 0
        self.last_error = None

    async def _cycle(self, request, *, periodic):
        self.busy = True
        request_id, operation = request or (None, "save")
        try:
            await self.checkpoint()
        except (OSError, sqlite3.Error) as exc:
            self.last_error = str(exc)
            if periodic:
                self.failures += 1
            if request:
                self.last = dict(
                    request_id=request_id, operation=operation, status="FAILED", step="save"
                )
            logging.warning("Save Point failed (%d): %s", self.failures, exc)
            if periodic and self.failures >= 3:
                raise
        else:
            day = self._day()
            kind = (
                "manual"
                if operation == "backup"
                else ("daily" if periodic and self.daily and day != self.last_day else None)
            )
            if kind:
                try:
                    name = await joined_io(
                        publish,
                        self.state,
                        self.directory,
                        self.retention,
                        kind=kind,
                        day=day if kind == "daily" else self.clock().strftime("%Y%m%d"),
                    )
                    if kind == "daily":
                        self.last_day = day
                    if name:
                        self.last_backup = dict(
                            name=name, kind=kind, completed_at=time_ns() // 1_000_000
                        )
                except (OSError, sqlite3.Error, ValueError) as exc:
                    logging.warning("Backup failed: %s", exc)
                    self.last_backup = dict(kind=kind, error=str(exc))
                    if kind == "daily":
                        self.last_day = day  # try again at the next scheduled daily occurrence
                    if request:
                        self.last = dict(
                            request_id=request_id,
                            operation=operation,
                            status="FAILED",
                            step="backup",
                        )
                    return
            if request:
                self.last = dict(
                    request_id=request_id,
                    operation=operation,
                    status="SUCCESS",
                    generation=self.state.generation,
                    backup=self.last_backup if operation == "backup" else None,
                )
        finally:
            self.busy = False

    async def serve(self, stop):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.interval
        while True:
            if self.request:
                request, self.request = self.request, None
                self.wake.clear()
                await self._cycle(request, periodic=False)
                continue
            if stop.is_set():
                return
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), max(0, deadline - loop.time()))
            except TimeoutError:
                if self.request:
                    continue
                if stop.is_set():
                    return
                await self._cycle(None, periodic=True)
                deadline = loop.time() + self.interval
