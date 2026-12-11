"""Line breakpoints: a node's code stops at a line when it runs, for its
values to be looked at, and then carries on, steps a line, or stops.

Only graph code is followed: the code of the nodes, and the functions it
defines, wherever they are called from. Nothing else is traced, and nothing
at all unless there is a line breakpoint, or a step to make, see
LineDebugger.wanted.

What stopping looks like is left to whoever made the debugger: it is given
a function, pause, that is called on the thread the node runs on with a
Paused, and returns what to do next, one of COMMANDS. The editor
waits there for a button to be pressed, see nxt_editor.stage_model.
"""
# Built-in
import bisect
import contextlib
import dis
import logging
import sys
import threading
import types

logger = logging.getLogger(__name__)

CONTINUE = 'continue'
STEP = 'step'
STEP_INTO = 'step into'
STEP_OUT = 'step out'
STOP = 'stop'
COMMANDS = (CONTINUE, STEP, STEP_INTO, STEP_OUT, STOP)
# What comes after a node a step left, see LineDebugger.take_after_node:
# wait before the next node.
WAIT = 'wait'
# How code running is traced, see LineDebugger.watch_running.
_THIS_THREAD = 'this thread'
_ALL_THREADS = 'all threads'

# What every node's code is given to run with, see
# nxt.stage.Stage.setup_runtime_layer. Not worth listing as a variable.
RUNTIME_NAMES = ('__stage__', 'nxt_path', 'w', 'types', 'execute',
                 'ExitNode', 'ExitGraph', '__builtins__')


class Stopped(BaseException):
    """The build was stopped at a line, see LineDebugger.

    Not an Exception, so the node's own ``except Exception`` does not catch
    it and carry on. nxt.stage.run makes it an ExitGraph once out of the
    node's code.
    """


class Paused(object):
    """Where a node's code has stopped: its node, its line as the code
    editor counts them, and the frame, for its values.
    """

    def __init__(self, node_path, line, frame):
        self.node_path = node_path
        self.line = line
        self.frame = frame

    def variables(self):
        """The names the code can see here, by where they come from:
        the function's own when stopped in one, and the graph's.

        :return: [(section, {name: value})]
        :rtype: list
        """
        frame = self.frame
        graph = {}
        for name, value in frame.f_globals.items():
            if name.startswith('__') or name in RUNTIME_NAMES:
                continue
            graph[name] = value
        if frame.f_code.co_name == '<module>':
            return [('Graph', graph)]
        return [('Locals', dict(frame.f_locals)), ('Graph', graph)]

    def evaluate(self, expression):
        """The value of expression where the code has stopped.

        :raises Exception: whatever evaluating it raises
        """
        return eval(expression, self.frame.f_globals, self.frame.f_locals)


class LineDebugger(object):
    """Stops a node's code at its line breakpoints, and steps through it.

    STEP goes to the next line, running a call whole. STEP_INTO goes into a
    call of a function the graph made, and STEP_OUT runs the rest of the
    function, or node, it is in. A step that goes past a node's last line,
    or out of its own code, waits before the next node, which runs whole
    unless it has a breakpoint, see take_after_node.

    :param pause: called with a Paused where the code stops, on the thread
        the code runs on, and returns one of COMMANDS
    """

    def __init__(self, pause):
        self._pause = pause
        # {node path: set of lines}, lines counted from 1 as the code editor
        # shows the node's own code.
        self._breaks = {}
        # {node path: sorted lines of its own code that have something to
        # run}, see code_compiled, and where its breakpoints stop, see
        # _stop_lines.
        self.code_lines = {}
        self.skipped = {}
        self._stop_lines = {}
        # Runs go through the breakpoints while True, which are kept.
        self.ignore = False
        # For each node path, the first line of the compiled code each of
        # its own lines became, see nxt.stage.Stage.get_node_code.
        self.starts = {}
        self._warned = False
        self.paused = None
        # While graph code runs, the thread running it and how it is
        # traced, see tracing and watch_running.
        self._running = False
        self._thread = None
        self._traced = None
        self.stop_stepping()

    def stop_stepping(self):
        """Forget any step, so the code runs to the next breakpoint."""
        self._stepping = False
        # Stop at the next line of this frame, see _trace_line.
        self._step_frame = None
        # Stop at the next line of any graph code.
        self._step_any = False
        # Stop at the next line after this frame returns.
        self._out_of = None
        # Set when a step left a node, see take_after_node.
        self._after_node = None

    @property
    def stepping(self):
        """Whether a step is under way, to stop at the next line it is
        for."""
        return self._stepping

    def step_into_next(self):
        """Stop at the first line of graph code that runs next, the next
        node's when the build waits between nodes."""
        self.stop_stepping()
        self._stepping = True
        self._step_any = True

    def wanted(self):
        """Whether code has to be traced to stop where asked."""
        if self._stepping:
            return True
        if self.ignore:
            return False
        return any(self.breaks.values())

    def take_after_node(self):
        """Once after a step left a node, past its last line or out of its
        own code, WAIT, for the build to wait before the next node and step
        a node at a time again, or None.
        """
        after, self._after_node = self._after_node, None
        return after

    @property
    def breaks(self):
        return self._breaks

    @breaks.setter
    def breaks(self, breaks):
        self._breaks = breaks
        self._stop_lines = {}

    def code_compiled(self, node_path, starts, code=None, skipped=()):
        """The node's code was compiled to run, see self.starts.

        :param code: the compiled code, for which lines have something to
            run, see stop_lines
        :param skipped: the lines with a line skip point, see
            nxt.line_skips, where a breakpoint does not stop
        """
        self.starts[node_path] = list(starts)
        self.skipped[node_path] = set(skipped or ())
        if code is not None:
            self.code_lines[node_path] = sorted(
                {self.own_line(node_path, line)
                 for line in _run_lines(code)})
        self._stop_lines.pop(node_path, None)

    def stop_lines(self, node_path):
        """The lines of the node's code its breakpoints stop at. A
        breakpoint on a line with nothing to run, a blank line, a comment,
        stops at the next line that has. One on a skipped line does not
        stop, the skip comes first.

        :rtype: frozenset
        """
        found = self._stop_lines.get(node_path)
        if found is not None:
            return found
        skipped = self.skipped.get(node_path, ())
        wanted = [line for line in self._breaks.get(node_path, ())
                  if line not in skipped]
        code_lines = self.code_lines.get(node_path)
        if not code_lines:
            found = frozenset(wanted)
        else:
            found = set()
            for line in wanted:
                index = bisect.bisect_left(code_lines, line)
                if index < len(code_lines):
                    found.add(code_lines[index])
            found = frozenset(found)
        self._stop_lines[node_path] = found
        return found

    @contextlib.contextmanager
    def tracing(self):
        """Stop at breakpoints in graph code run in this. Code run in it
        without them, as none were set when it started, is watched from
        the moment one is, see watch_running."""
        self._thread = threading.get_ident()
        self._traced = None
        if self.wanted():
            self._trace_here()
        self._running = True
        try:
            yield
        finally:
            self._running = False
            if self._traced == _THIS_THREAD:
                sys.settrace(None)
            elif self._traced == _ALL_THREADS:
                threading.settrace_all_threads(None)
            self._traced = None
            if self._stepping:
                # Stepped past the end: back to stepping nodes.
                self.stop_stepping()
                self._after_node = WAIT

    def _trace_here(self):
        """Trace graph code on this thread, the one running it."""
        if sys.gettrace() is not None:
            # Another debugger, an IDE's, already follows this code.
            if not self._warned:
                logger.warning('Line breakpoints are off while another '
                               'debugger is attached.')
                self._warned = True
            return False
        sys.settrace(self._trace_call)
        self._traced = _THIS_THREAD
        return True

    def watch_running(self):
        """Breakpoints were set while graph code runs that is not watched,
        as there were none when it started: watch it from its next line.

        From the thread running it, as in a host, where a click is only
        seen while the code lets the UI update, this is always possible.
        From another, the editor's while a node runs on a thread of its
        own, only from Python 3.12.

        :return: False when the code goes on unwatched until it next runs
        :rtype: bool
        """
        if not self._running or self._traced or not self.wanted():
            return True
        if threading.get_ident() == self._thread:
            frame = sys._getframe(1)
            if not self._trace_here():
                return False
        else:
            settrace_all = getattr(threading, 'settrace_all_threads', None)
            frame = sys._current_frames().get(self._thread)
            if settrace_all is None or frame is None:
                return False
            settrace_all(self._trace_call)
            self._traced = _ALL_THREADS
        # The frames already running are only traced when told to be.
        while frame is not None:
            if frame.f_code.co_filename in self.starts:
                frame.f_trace = self._trace_line
            frame = frame.f_back
        return True

    def own_line(self, node_path, compiled_line):
        """The line of the node's own code a line of its compiled code came
        from. The compiled code has a blank line first."""
        starts = self.starts.get(node_path)
        if not starts:
            return max(compiled_line - 1, 1)
        return max(bisect.bisect_right(starts, compiled_line - 2), 1)

    def _trace_call(self, frame, event, arg):
        if frame.f_code.co_filename not in self.starts:
            return None
        return self._trace_line

    def _trace_line(self, frame, event, arg):
        node_path = frame.f_code.co_filename
        if event == 'line':
            line = self.own_line(node_path, frame.f_lineno)
            if self._stops_at(frame, node_path, line):
                self._stop(frame, node_path, line)
        elif event == 'return' and frame in (self._step_frame,
                                             self._out_of):
            # Out of where it was stepping: on at the next line of what
            # called it, if that is graph code too.
            stepped_out = frame is self._out_of
            self._out_of = None
            caller = frame.f_back
            if caller is not None and caller.f_code.co_filename in \
                    self.starts:
                self._step_frame = caller
                caller.f_trace = self._trace_line
            elif stepped_out:
                # Out of the node's own code: back to stepping nodes.
                self.stop_stepping()
                self._after_node = WAIT
            else:
                self._step_frame = None
        return self._trace_line

    def _stops_at(self, frame, node_path, line):
        if self._stepping and (self._step_any or frame is self._step_frame):
            return True
        if self.ignore:
            return False
        return line in self.stop_lines(node_path)

    def _stop(self, frame, node_path, line):
        self.paused = Paused(node_path, line, frame)
        try:
            command = self._pause(self.paused)
        finally:
            self.paused = None
        self.stop_stepping()
        if command == STOP:
            raise Stopped('Stopped at line {} of {}'.format(line, node_path))
        if command == CONTINUE:
            return
        self._stepping = True
        if command == STEP:
            self._step_frame = frame
        elif command == STEP_INTO:
            self._step_any = True
        elif command == STEP_OUT:
            self._out_of = frame


def _run_lines(code):
    """Every line of compiled code, and of the functions and classes in it,
    that has something to run: those a line event can be for."""
    found = set()
    stack = [code]
    while stack:
        current = stack.pop()
        found.update(line for _, line in dis.findlinestarts(current)
                     if line is not None)
        stack.extend(const for const in current.co_consts
                     if isinstance(const, types.CodeType))
    return found


def main_thread():
    """Whether this is the main thread, where a host's UI runs."""
    return threading.current_thread() is threading.main_thread()


def members(value, limit=500):
    """What is inside value, to look through while code is stopped: a
    dict's items, a list's, tuple's or set's, or an object's own values,
    the graph's values on a node without nxt's own.

    :return: [(name, value)], no more than limit
    :rtype: list
    """
    from .build_state import is_user_attr
    if isinstance(value, dict):
        found = [(repr(key), item) for key, item in value.items()]
    elif isinstance(value, (list, tuple)):
        found = [('[{}]'.format(index), item)
                 for index, item in enumerate(value)]
    elif isinstance(value, (set, frozenset)):
        found = [('', item) for item in sorted(value, key=repr)]
    elif isinstance(value, (types.ModuleType, types.FunctionType,
                            types.BuiltinFunctionType, types.MethodType)):
        found = []
    else:
        try:
            own = vars(value)
        except TypeError:
            own = {}
        found = sorted((name, item) for name, item in own.items()
                       if is_user_attr(name) and not callable(item))
    return found[:limit]
