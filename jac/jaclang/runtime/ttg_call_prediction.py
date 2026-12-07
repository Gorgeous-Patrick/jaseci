"""Native recursive-call evidence, independent of speculative read completion.

Two forecasts have deliberately different labels. ``activation`` records
whether a native invocation passed its private guard and reached its first
read. ``continuation`` records the number of actual recursive invocations
made by that invocation. Neither label comes from a SQL row or a cache hit.
Only a successfully completed enclosing native scope contributes observations.
"""

from jaclang.runtime.ttg_sqlregion import VisitCountModel


default_call_model = VisitCountModel()


class NativeCallTrace:
    """Bounded owner-thread ledger; frame tokens never retain Python frames.

    The caller supplies tokens from *live* native frames. A new invocation may
    reuse an old frame token: it replaces the lookup, but never its saved row.
    Parent linkage is accepted only when the caller has verified the same
    certified function and receiver. Missing linkage censors the whole scope.
    """

    def __init__(self, key, target, model=default_call_model, limit=4096):
        if not isinstance(key, str) or not key:
            raise ValueError('Source-bound call key required')
        if target not in ('activation', 'continuation'):
            raise ValueError('Unknown native call forecast')
        if type(limit) is not int or not 1 <= limit <= 4096:
            raise ValueError('Invalid native call ledger limit')
        self.key, self.target, self.model, self.limit = key, target, model, limit
        self.rows, self.frames = [], {}
        self.valid, self.closed = True, False

    def enter(self, frame, parent=None):
        if self.closed:
            return
        if type(frame) is not int or (parent is not None and type(parent) is not int):
            self.invalidate()
            return
        if len(self.rows) >= self.limit:
            self.invalidate()
            return
        if parent is not None:
            row = self.frames.get(parent)
            if row is None or parent == frame:
                self.invalidate()
            else:
                row[1] += 1
                if row[1] > 4096:
                    self.invalidate()
        row = [False, 0]
        self.rows.append(row)
        self.frames[frame] = row

    def reached_read(self, frame):
        if self.closed:
            return
        row = self.frames.get(frame)
        if row is None or row[0]:
            self.invalidate()
        else:
            row[0] = True

    def invalidate(self):
        self.valid = False

    def finish(self, complete):
        if self.closed:
            return self.result
        valid = bool(complete) and self.valid
        observations = [int(row[0]) if self.target == 'activation' else row[1]
                        for row in self.rows]
        if valid:
            for value in observations:
                self.model.observe(self.key, value)
        self.result = dict(target=self.target, invocations=len(self.rows),
                           read_activations=sum(row[0] for row in self.rows),
                           recursive_calls=sum(row[1] for row in self.rows),
                           trained=len(self.rows) if valid else 0,
                           censored=not valid)
        self.rows.clear()
        self.frames.clear()
        self.closed = True
        return self.result
