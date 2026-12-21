"""A build saved part way through carries on, once restored, as if it had
never stopped: the values its code set on nodes and STAGE, its global
variables and its cached values are all back.
"""
# Built-in
import json
import os
import pickle
import shutil
import sys
import tempfile
import unittest

# Internal
from nxt import build_state, nxt_path
from nxt.session import Session

WORLD_CODE = ['import os', 'STAGE.prefix = "rig_"']

NODES = {
    '/': {'attrs': {'side': {'value': 'L'}}, 'code': WORLD_CODE},
    '/first': {
        'start_point': True,
        'attrs': {'joints': {'value': '[]'}},
        'code': ['self.joints = ["shoulder", "elbow"]',
                 'STAGE.made = {"count": 1}',
                 'global counter',
                 'global lock',
                 'global path_module',
                 'counter = 5',
                 'import threading',
                 'lock = threading.Lock()',
                 'path_module = os.path']},
    '/second': {
        'execute_in': '/first',
        'attrs': {'result': {'value': '0'}, 'names': {'value': '[]'}},
        'code': ['STAGE.made["count"] += counter',
                 'self.result = STAGE.made["count"]',
                 'self.names = [STAGE.prefix + j for j in '
                 '${/first.joints}]',
                 'self.joined = path_module.join("a", "b")']},
}


def write_graph(folder, nodes):
    path = os.path.join(folder, 'build.nxt')
    with open(path, 'w') as fp:
        json.dump({'version': '1.17', 'alias': 'build', 'nodes': nodes}, fp)
    return path


class BuildStateCase(unittest.TestCase):

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix='nxt_build_state_')
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = write_graph(self.folder, NODES)
        self.state_path = os.path.join(self.folder, 'stopped.nxtstate')

    def runtime(self):
        stage = Session().load_file(self.path)
        base = stage.build_stage()
        runtime = stage.setup_runtime_layer(stage.build_stage())
        return stage, base, runtime

    def stop_after_first(self):
        stage, base, runtime = self.runtime()
        stage.execute_nodes(['/first'], runtime)
        state = build_state.capture(runtime, base_layer=base,
                                    graph_path=self.path,
                                    build_order=['/first', '/second'],
                                    last_node='/first')
        build_state.save(state, self.state_path)
        return state

    def carry_on(self):
        stage, _, runtime = self.runtime()
        state = build_state.load(self.state_path)
        report = build_state.restore(state, runtime)
        stage.execute_nodes(['/second'], runtime)
        return runtime, report


class SaveAndRestore(BuildStateCase):

    def test_carrying_on_gets_what_running_through_does(self):
        stage, _, straight = self.runtime()
        stage.execute_nodes(['/first', '/second'], straight)
        self.stop_after_first()
        resumed, report = self.carry_on()
        self.assertEqual([], report.missing_nodes)
        self.assertEqual([], report.failed)
        for attr in ('result', 'names'):
            self.assertEqual(getattr(straight.lookup('/second'), attr),
                             getattr(resumed.lookup('/second'), attr))
        self.assertEqual(6, resumed.lookup('/second').result)
        self.assertEqual(['rig_shoulder', 'rig_elbow'],
                         resumed.lookup('/second').names)
        self.assertEqual(['shoulder', 'elbow'],
                         resumed.lookup('/first').joints)
        self.assertEqual({'count': 6}, resumed.lookup(nxt_path.WORLD).made)
        # joined is not an attr of /second, so only the cache has it.
        self.assertEqual(os.path.join('a', 'b'),
                         resumed.cache_layer.lookup('/second').joined)

    def test_globals_come_back_and_modules_by_name(self):
        state = self.stop_after_first()
        self.assertIn('counter', state.globals)
        self.assertEqual(('module', os.path.__name__),
                         state.globals['path_module'])
        stage, _, runtime = self.runtime()
        build_state.restore(build_state.load(self.state_path), runtime)
        self.assertEqual(5, runtime._console.globals['counter'])
        self.assertIs(os.path, runtime._console.globals['path_module'])

    def test_a_value_that_cannot_be_saved_is_listed_and_the_rest_is_saved(
            self):
        state = self.stop_after_first()
        self.assertEqual(['lock'], [where for where, _ in state.skipped])
        self.assertNotIn('lock', state.globals)
        self.assertIn('counter', state.globals)

    def test_the_cached_view_has_the_run_nodes(self):
        self.stop_after_first()
        _, _, runtime = self.runtime()
        build_state.restore(build_state.load(self.state_path), runtime)
        cached = runtime.cache_layer.lookup('/first')
        self.assertEqual(['shoulder', 'elbow'], cached.joints)
        self.assertEqual(1, len(runtime.cache_layer.node_time_map['/first']))
        self.assertIsNone(runtime.cache_layer.lookup('/second'))

    def test_stage_values_the_graph_gave_are_left_to_the_graph(self):
        state = self.stop_after_first()
        world = state.nodes[nxt_path.WORLD]
        # Set by code: saved.
        self.assertIn('made', world)
        self.assertIn('prefix', world)
        # The graph's own value, unchanged: not saved, so a new value in
        # the graph is not put back over.
        self.assertNotIn('side', world)

    def test_where_it_stopped_is_saved(self):
        self.stop_after_first()
        state = build_state.load(self.state_path)
        self.assertEqual('/first', state.last_node)
        self.assertEqual(['/first', '/second'], state.build_order)
        self.assertEqual(self.path, state.graph_path)


class GraphChangedSince(BuildStateCase):

    def test_a_node_gone_since_is_reported(self):
        self.stop_after_first()
        nodes = dict(NODES)
        nodes['/renamed'] = nodes.pop('/first')
        nodes['/second'] = dict(nodes['/second'], execute_in='/renamed')
        nodes['/second']['code'] = ['self.result = counter']
        write_graph(self.folder, nodes)
        stage, _, runtime = self.runtime()
        report = build_state.restore(build_state.load(self.state_path),
                                     runtime)
        self.assertEqual(['/first'], report.missing_nodes)
        stage.execute_nodes(['/second'], runtime)
        self.assertEqual(5, runtime.lookup('/second').result)

    def test_code_changed_since_is_what_runs(self):
        self.stop_after_first()
        nodes = json.loads(json.dumps(NODES))
        nodes['/second']['code'] = ['self.result = counter * 100']
        write_graph(self.folder, nodes)
        resumed, _ = self.carry_on()
        self.assertEqual(500, resumed.lookup('/second').result)


HOME = 'NXT_BUILD_STATE_TEST_STAGE'

# As the Maya rig templates keep values: on a class of the graph's own,
# set on __main__ so it is there between builds.
NAMESPACE_NODES = {
    '/': {'code': ['import __main__ as M',
                   'if not hasattr(M, "{}"):'.format(HOME),
                   '    class M_STAGE:',
                   '        pass',
                   '    M.{} = M_STAGE'.format(HOME),
                   'def helper():',
                   '    return 7']},
    '/first': {
        'start_point': True,
        'code': ['import threading',
                 'M.{}.joints = ["hip", "knee"]'.format(HOME),
                 'M.{}.data = {{"ok": 1, "lock": threading.Lock(), '
                 '"nested": [1, threading.Lock(), 3]}}'.format(HOME),
                 'global callbacks',
                 'callbacks = {"build": helper}']},
    '/second': {
        'execute_in': '/first',
        'attrs': {'result': {'value': 'None'}},
        'code': ['self.result = (M.{0}.joints, M.{0}.data, '
                 'callbacks["build"]())'.format(HOME)]},
}


class GraphNamespaces(BuildStateCase):
    """Values kept on a class the graph made, and functions it made."""

    def setUp(self):
        super(GraphNamespaces, self).setUp()
        self.path = write_graph(self.folder, NAMESPACE_NODES)
        main = sys.modules['__main__']
        self.addCleanup(lambda: hasattr(main, HOME) and
                        delattr(main, HOME))
        if hasattr(main, HOME):
            delattr(main, HOME)

    def test_the_values_on_it_are_saved_without_what_can_not_be(self):
        state = self.stop_after_first()
        skipped = sorted(where for where, _ in state.skipped)
        self.assertEqual(["M_STAGE.data['lock']",
                          "M_STAGE.data['nested'][1]"], skipped)

    def expected(self):
        return (['hip', 'knee'], {'ok': 1, 'nested': [1, 3]}, 7)

    def test_a_new_session_gets_them_back(self):
        self.stop_after_first()
        # A new Maya: nothing on __main__ until the graph makes it.
        delattr(sys.modules['__main__'], HOME)
        resumed, report = self.carry_on()
        self.assertEqual([], report.failed)
        self.assertEqual(self.expected(), resumed.lookup('/second').result)

    def test_a_later_build_in_the_session_saves_them_too(self):
        # The class is on __main__ from an earlier build, so this build's
        # graph code makes no global for it.
        stage, _, earlier = self.runtime()
        stage.execute_nodes(['/first'], earlier)
        state = self.stop_after_first()
        self.assertNotIn('M_STAGE', state.globals)
        self.assertEqual(['__main__.' + HOME], list(state.kept))
        delattr(sys.modules['__main__'], HOME)
        resumed, report = self.carry_on()
        self.assertEqual([], report.failed)
        self.assertEqual(self.expected(), resumed.lookup('/second').result)

    def test_the_same_session_gets_them_back_as_they_were(self):
        self.stop_after_first()
        kept = getattr(sys.modules['__main__'], HOME)
        kept.joints = ['changed']
        kept.later = 'set after saving'
        resumed, report = self.carry_on()
        self.assertEqual([], report.failed)
        self.assertEqual(self.expected(), resumed.lookup('/second').result)
        # Back on the class that was there, without what came since.
        self.assertIs(kept, getattr(sys.modules['__main__'], HOME))
        self.assertFalse(hasattr(kept, 'later'))


class NotAState(BuildStateCase):

    def test_another_file_is_refused(self):
        with self.assertRaises(build_state.BuildStateError):
            build_state.load(self.path)
        other = os.path.join(self.folder, 'other.pickle')
        with open(other, 'wb') as fp:
            pickle.dump({'some': 'thing'}, fp)
        with self.assertRaises(build_state.BuildStateError):
            build_state.load(other)

    def test_a_newer_format_is_refused(self):
        self.stop_after_first()
        with open(self.state_path, 'rb') as fp:
            data = pickle.load(fp)
        data['format'] = build_state.FORMAT + 1
        with open(self.state_path, 'wb') as fp:
            pickle.dump(data, fp)
        with self.assertRaises(build_state.BuildStateError):
            build_state.load(self.state_path)


if __name__ == '__main__':
    unittest.main()
