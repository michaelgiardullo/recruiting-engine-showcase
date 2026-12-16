"""One server-owned connection run for the app's single shared browser."""
from collections import deque
from contextlib import nullcontext
from .public_reader import AccessStop
from random import uniform
from threading import Event, RLock, Thread
from uuid import uuid4

from fastapi import HTTPException
from .remote_browser import RemoteBrowserError, IncompleteProfile


class CollectionJob:
    def __init__(self):
        self.lock = RLock()
        self.wake = Event()
        self.state = 'idle'
        self.id = ''
        self.halted = False
        self.stop_view = ''
        self.owner = ''
        self.queue = deque()
        self.issues = []
        self.latest = None
        self.saved = self.removed = self.existing = 0
        self.message = ''

    def require_browser(self):
        with self.lock:
            if self.state in ('running', 'waiting', 'pausing'):
                raise HTTPException(409, 'Pause connection collection before using the LinkedIn browser.')

    def stopped_view(self, run_id):
        with self.lock:
            if not run_id or run_id != self.id or not self.stop_view:
                raise HTTPException(404, 'The stopped page is no longer available.')
            return dict(view=self.stop_view)

    def status(self, details=False):
        with self.lock:
            return dict(id=self.id, state=self.state, halted=self.halted, owner=self.owner, saved=self.saved,
                        remaining=len(self.queue), removed=self.removed, existing=self.existing,
                        skipped=len(self.issues), message=self.message, has_view=bool(self.stop_view),
                        last_issue=self.issues[-1] if self.issues else None,
                        current=self.queue[0] if self.queue else None, latest=self.latest,
                        issues=list(self.issues) if details else [])

    def start(self, owner, items, visit, session_factory=None):
        with self.lock:
            if self.state not in ('idle','finished','stopped'):
                raise HTTPException(409, 'There is already a collection in progress. Open its progress to continue.')
            if not items:
                raise HTTPException(409, 'No missing profiles remain on this list.')
            self.id = uuid4().hex
            self.owner, self.visit = owner, visit
            self.session_factory = session_factory
            self.halted = False
            self.stop_view = ''
            self.queue, self.issues = deque(items), []
            self.latest = None
            self.saved = self.removed = self.existing = 0
            return self._launch()

    def _launch(self):
        self.state, self.message = 'running', ''
        self.wake.clear()
        Thread(target=self._work, args=(self.id, self.session_factory), daemon=True, name='connection-collection').start()
        return self.status(True)

    def control(self, run_id, action):
        with self.lock:
            if not self.id or self.id != run_id:
                raise HTTPException(409, 'The collection changed. Reopen progress.')
            if self.halted and action in ('resume', 'skip'):
                raise HTTPException(409, self.message)
            if action == 'pause' and self.state in ('running', 'waiting'):
                self.state = 'pausing'
                self.wake.set()
            elif action == 'resume' and self.state in ('paused','blocked'):
                return self._launch()
            elif action == 'skip' and self.state == 'blocked':
                self._skip(self.message)
                self.state, self.message = ('paused' if self.queue else 'finished'), ''
            elif action == 'stop' and self.state in ('paused','blocked'):
                self.state, self.message = 'stopped', ''
                self.stop_view = ''
            elif action == 'dismiss' and self.state in ('finished','stopped'):
                self.state, self.id, self.owner = 'idle', '', ''
                self.halted = False
                self.stop_view = ''
                self.queue.clear()
                self.issues.clear()
                self.latest = self.visit = None
                self.saved = self.removed = self.existing = 0
            else:
                raise HTTPException(409, 'Collection status changed. Check progress and try again.')
            return self.status(True)

    def _skip(self, reason):
        self.issues.append(dict(**self.queue.popleft(), reason=reason))

    def _work(self, run_id, factory):
        try:
            with (factory() if factory else nullcontext()) as reader:
                self._process(reader)
        except Exception:
            with self.lock:
                if self.id == run_id and self.state in ('running','pausing','waiting'):
                    self.state = 'blocked'
                    self.message = 'Could not start the public browser.'

    def _process(self, reader):
        while True:
            with self.lock:
                if not self.queue:
                    self.state = 'finished'
                    return
                if self.wake.is_set():
                    self.state = 'paused'
                    return
                self.state = 'running'
                person = self.queue[0]
            # Never hold the status lock during a browser visit or delay.
            try:
                result = self.visit(person, reader) if reader is not None else self.visit(person)
                with self.lock:
                    if result['status'] == 'restricted':
                        self._skip(result['reason'])
                    elif result['status'] == 'removed':
                        self.removed += 1
                        self.queue.popleft()
                    elif result['status'] == 'saved':
                        self.saved += 1
                        self.latest = self.queue.popleft()
                    elif result['status'] == 'already_saved':
                        self.existing += 1
                        self.queue.popleft()
                    else:
                        raise ValueError('Invalid collection result')
            except IncompleteProfile as exc:
                with self.lock:
                    self._skip(str(exc))
            except Exception as exc:
                with self.lock:
                    self.state = 'blocked'
                    self.halted = isinstance(exc, AccessStop)
                    self.stop_view = exc.view if self.halted else ''
                    self.message = (str(exc) if isinstance(exc, RemoteBrowserError) else
                                    exc.detail if isinstance(exc, HTTPException) else
                                    'Could not read or save this profile. Check the server and try again.')
                return
            with self.lock:
                if not self.queue or self.wake.is_set():
                    continue
                self.state = 'waiting'
            self.wake.wait(uniform(5, 10))
