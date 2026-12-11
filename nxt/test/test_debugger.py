"""Line breakpoints stop a node's code at a line, where its values can be
looked at, and then it carries on, steps a line at a time, or stops.
"""
# Built-in
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

# Internal
from nxt import debugger, nxt_path
from nxt.runtime import ExitGraph
from nxt.session import Session

NODES = {
    '/': {'attrs': {'two_lines': {'value': 'STAGE.ran.append("a")\n'
                                           'STAGE.ran.append("b")'}},
          'code': ['STAGE.ran = []',
                   'def helper(x):',
                   '    doubled = x * 2',
                   '    return doubled']},
    '/node': {
        'start_point': True,
        'attrs': {'made': {'value': 'None'}},
        'code': ['STAGE.ran.append(1)',
                 '${/.two_lines}',
                 'self.made = helper(2)',
                 'try:',
                 '    STAGE.ran.append(2)',
                 'except Exception:',
                 '    STAGE.ran.append("caught")',
                 'STAGE.ran.append(3)']},
}


class LineBreakpoints(unittest.TestCase):

    def setUp(self):
        folder = tempfile.mkdtemp(prefix='nxt_debugger_')
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, 'graph.nxt')
        with open(path, 'w') as fp:
            json.dump({'version': '1.17', 'alias': 'graph',
                       'nodes': NODES}, fp)
        self.stage = Session().load_file(path)
        self.stops = []
        self.commands = []
        self.debugger = debugger.LineDebugger(self.pause)

    def pause(self, paused):
        ran = list(paused.frame.f_globals['STAGE'].ran)
        self.stops.append((paused.node_path, paused.line, ran))
        self.last = paused
        if self.on_pause:
            self.on_pause(paused)
        return self.commands.pop(0) if self.commands else debugger.CONTINUE

    on_pause = None

    def run_node(self, skips=None):
        runtime = self.stage.setup_runtime_layer(self.stage.build_stage(),
                                                 line_skips=skips,
                                                 debugger=self.debugger)
        try:
            self.stage.execute_nodes(['/node'], runtime)
        except ExitGraph:
            pass
        return runtime

    def ran(self, runtime):
        return runtime.lookup(nxt_path.WORLD).ran

    def test_it_stops_at_the_line_before_running_it(self):
        self.debugger.breaks = {'/node': {3}}
        runtime = self.run_node()
        self.assertEqual([('/node', 3, [1, 'a', 'b'])], self.stops)
        self.assertEqual([1, 'a', 'b', 2, 3], self.ran(runtime))

    def test_lines_are_counted_as_the_code_editor_shows_them(self):
        # Line 2 resolves to two lines, so line 8 is the ninth compiled.
        self.debugger.breaks = {'/node': {8}}
        self.run_node()
        self.assertEqual([('/node', 8, [1, 'a', 'b', 2])], self.stops)

    def test_stepping_goes_a_line_at_a_time(self):
        self.debugger.breaks = {'/node': {4}}
        self.commands = [debugger.STEP, debugger.STEP, debugger.STEP]
        self.run_node()
        self.assertEqual([4, 5, 8], [line for _, line, _ in self.stops])

    def test_stepping_over_a_call_does_not_go_into_it(self):
        self.debugger.breaks = {'/node': {3}}
        self.commands = [debugger.STEP]
        self.run_node()
        self.assertEqual([('/node', 3), ('/node', 4)],
                         [stop[:2] for stop in self.stops])

    def test_stepping_off_the_end_waits_before_the_next_node(self):
        self.debugger.breaks = {'/node': {8}}
        self.commands = [debugger.STEP]
        self.run_node()
        self.assertEqual(debugger.WAIT, self.debugger.take_after_node())
        self.assertFalse(self.debugger.stepping)
        self.assertIsNone(self.debugger.take_after_node())

    def test_step_into_goes_into_a_function_the_graph_made(self):
        self.debugger.breaks = {'/node': {3}}
        self.commands = [debugger.STEP_INTO, debugger.STEP]
        self.run_node()
        self.assertEqual([('/node', 3), (nxt_path.WORLD, 3),
                          (nxt_path.WORLD, 4)],
                         [stop[:2] for stop in self.stops])

    def test_step_out_goes_back_to_what_called_it(self):
        self.debugger.breaks = {'/node': {3}}
        self.commands = [debugger.STEP_INTO, debugger.STEP_OUT]
        self.run_node()
        self.assertEqual([('/node', 3), (nxt_path.WORLD, 3), ('/node', 4)],
                         [stop[:2] for stop in self.stops])

    def test_step_out_of_a_node_waits_before_the_next(self):
        self.debugger.breaks = {'/node': {4}}
        self.commands = [debugger.STEP_OUT]
        runtime = self.run_node()
        self.assertEqual([4], [stop[1] for stop in self.stops])
        self.assertEqual([1, 'a', 'b', 2, 3], self.ran(runtime))
        self.assertEqual(debugger.WAIT, self.debugger.take_after_node())
        self.assertFalse(self.debugger._stepping)

    def test_stepping_into_the_next_stops_at_its_first_line(self):
        runtime = self.stage.setup_runtime_layer(self.stage.build_stage(),
                                                 debugger=self.debugger)
        self.debugger.step_into_next()
        self.stage.execute_nodes(['/node'], runtime)
        self.assertEqual([('/node', 1)], [stop[:2] for stop in self.stops])

    def test_stop_stepping_runs_to_the_next_breakpoint(self):
        self.debugger.step_into_next()
        self.debugger.stop_stepping()
        self.run_node()
        self.assertEqual([], self.stops)

    def test_a_function_the_graph_made_stops_too(self):
        self.debugger.breaks = {nxt_path.WORLD: {4}}
        self.on_pause = lambda paused: self.variables.append(
            dict(paused.variables()))
        self.variables = []
        self.run_node()
        self.assertEqual([(nxt_path.WORLD, 4)],
                         [stop[:2] for stop in self.stops])
        self.assertEqual({'x': 2, 'doubled': 4},
                         self.variables[0]['Locals'])
        self.assertIn('STAGE', self.variables[0]['Graph'])

    def test_values_can_be_looked_at(self):
        self.debugger.breaks = {'/node': {8}}
        self.on_pause = lambda paused: self.values.append(
            (paused.evaluate('self.made'), paused.evaluate('len(STAGE.ran)')))
        self.values = []
        self.run_node()
        self.assertEqual([(4, 4)], self.values)

    def test_stop_keeps_what_was_set_and_runs_no_more(self):
        self.debugger.breaks = {'/node': {5}}
        self.commands = [debugger.STOP]
        runtime = self.run_node()
        # Not caught by the node's own except Exception.
        self.assertEqual([1, 'a', 'b'], self.ran(runtime))
        self.assertEqual(4, runtime.lookup('/node').made)

    def test_stop_raises_exit_graph(self):
        self.debugger.breaks = {'/node': {1}}
        self.commands = [debugger.STOP]
        runtime = self.stage.setup_runtime_layer(self.stage.build_stage(),
                                                 debugger=self.debugger)
        with self.assertRaises(ExitGraph):
            self.stage.execute_nodes(['/node'], runtime)

    def test_ignored_breakpoints_do_not_stop(self):
        self.debugger.breaks = {'/node': {3}}
        self.debugger.ignore = True
        self.run_node()
        self.assertEqual([], self.stops)

    def test_a_skipped_line_does_not_stop(self):
        self.debugger.breaks = {'/node': {3}}
        self.run_node(skips={'/node': [3]})
        self.assertEqual([], self.stops)

    def test_nothing_is_traced_without_breakpoints(self):
        self.on_pause = None
        traced = []
        original = debugger.LineDebugger._trace_call
        self.addCleanup(setattr, debugger.LineDebugger, '_trace_call',
                        original)
        debugger.LineDebugger._trace_call = (
            lambda *args: traced.append(1) or original(*args))
        self.run_node()
        self.assertEqual([], traced)
        self.assertIsNone(sys.gettrace())


class NothingToRun(unittest.TestCase):
    """A breakpoint on a line with nothing to run stops at the next line
    that has, as in a code editor."""

    CODE = ['STAGE.ran = [1]',
            '',
            '# a note',
            'STAGE.ran.append(2)',
            'def later():',
            '',
            '    return 3',
            'STAGE.ran.append(later())']

    def stops_for(self, lines):
        folder = tempfile.mkdtemp(prefix='nxt_debugger_blank_')
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, 'graph.nxt')
        with open(path, 'w') as fp:
            json.dump({'version': '1.17', 'alias': 'graph', 'nodes': {
                '/node': {'start_point': True, 'code': self.CODE}}}, fp)
        stage = Session().load_file(path)
        stops = []

        def pause(paused):
            stops.append(paused.line)
            return debugger.CONTINUE
        line_debugger = debugger.LineDebugger(pause)
        line_debugger.breaks = {'/node': set(lines)}
        runtime = stage.setup_runtime_layer(stage.build_stage(),
                                            debugger=line_debugger)
        stage.execute_nodes(['/node'], runtime)
        return stops

    def test_a_blank_line(self):
        self.assertEqual([4], self.stops_for([2]))

    def test_a_comment(self):
        self.assertEqual([4], self.stops_for([3]))

    def test_a_blank_line_in_a_function(self):
        self.assertEqual([7], self.stops_for([6]))

    def test_past_the_last_line(self):
        self.assertEqual([], self.stops_for([20]))


class SetWhileRunning(unittest.TestCase):
    """A breakpoint set on code already running, with none set when it
    started, stops it at that line all the same."""

    NODES = {'/node': {'start_point': True,
                       'code': ['STAGE.ran = [1]',
                                'hook()',
                                'STAGE.ran.append(2)',
                                'STAGE.ran.append(3)']}}

    def setUp(self):
        folder = tempfile.mkdtemp(prefix='nxt_debugger_running_')
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, 'graph.nxt')
        with open(path, 'w') as fp:
            json.dump({'version': '1.17', 'alias': 'graph',
                       'nodes': self.NODES}, fp)
        self.stage = Session().load_file(path)
        self.stops = []
        self.debugger = debugger.LineDebugger(self.pause)
        self.runtime = self.stage.setup_runtime_layer(
            self.stage.build_stage(), debugger=self.debugger)

    def pause(self, paused):
        self.stops.append((paused.node_path, paused.line,
                           list(paused.frame.f_globals['STAGE'].ran)))
        return debugger.CONTINUE

    def run_with_hook(self, hook):
        self.runtime._console.globals['hook'] = hook
        self.stage.execute_nodes(['/node'], self.runtime)

    def set_one(self):
        self.debugger.breaks = {'/node': {4}}
        return self.debugger.watch_running()

    def test_from_the_thread_running_it(self):
        # As in a host, where the UI is the code's own thread.
        watched = []
        self.run_with_hook(lambda: watched.append(self.set_one()))
        self.assertEqual([True], watched)
        self.assertEqual([('/node', 4, [1, 2])], self.stops)
        self.assertIsNone(sys.gettrace())

    @unittest.skipUnless(hasattr(threading, 'settrace_all_threads'),
                         'Python 3.12 or later')
    def test_from_another_thread(self):
        watched = []

        def hook():
            other = threading.Thread(
                target=lambda: watched.append(self.set_one()))
            other.start()
            other.join()
        self.run_with_hook(hook)
        self.assertEqual([True], watched)
        self.assertEqual([('/node', 4, [1, 2])], self.stops)

    @unittest.skipIf(hasattr(threading, 'settrace_all_threads'),
                     'Python before 3.12')
    def test_from_another_thread_before_3_12_it_waits(self):
        watched = []

        def hook():
            other = threading.Thread(
                target=lambda: watched.append(self.set_one()))
            other.start()
            other.join()
        self.run_with_hook(hook)
        self.assertEqual([False], watched)
        self.assertEqual([], self.stops)
        # The next time the node runs, it stops.
        self.run_with_hook(lambda: None)
        self.assertEqual([('/node', 4, [1, 2])], self.stops)


if __name__ == '__main__':
    unittest.main()
