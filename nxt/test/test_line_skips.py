"""Line skip points leave lines of a node's code out when it runs. Each
line left out takes the statement it is part of with it, and every other
line keeps its number.
"""
# Built-in
import json
import os
import shutil
import tempfile
import textwrap
import unittest

# Internal
from nxt import line_skips, nxt_path
from nxt.runtime import GraphError
from nxt.session import Session


def run(source, skip):
    source = textwrap.dedent(source).strip('\n')
    code, skipped = line_skips.compile_skipping(source, skip, '/node')
    found = {'ran': []}
    exec(code, found)
    return found['ran'], skipped


class LeftOut(unittest.TestCase):

    def test_a_line(self):
        ran, skipped = run('''
            ran.append(1)
            ran.append(2)
            ran.append(3)
            ''', [2])
        self.assertEqual([1, 3], ran)
        self.assertEqual([2], skipped)

    def test_any_line_of_a_statement_over_several(self):
        ran, _ = run('''
            ran.append(
                1)
            ran.append(2)
            ''', [2])
        self.assertEqual([2], ran)

    def test_the_line_that_opens_a_block_leaves_out_the_block(self):
        ran, _ = run('''
            for i in range(3):
                ran.append(i)
            ran.append('after')
            ''', [1])
        self.assertEqual(['after'], ran)

    def test_the_only_line_in_a_block(self):
        ran, _ = run('''
            if True:
                ran.append(1)
            ran.append(2)
            ''', [2])
        self.assertEqual([2], ran)

    def test_else_leaves_out_what_is_under_it(self):
        ran, _ = run('''
            if False:
                ran.append('if')
            else:
                ran.append('else')
            ran.append('after')
            ''', [3])
        self.assertEqual(['after'], ran)

    def test_elif_leaves_out_its_branch(self):
        ran, _ = run('''
            x = 2
            if x == 1:
                ran.append(1)
            elif x == 2:
                ran.append(2)
            else:
                ran.append('else')
            ''', [4])
        self.assertEqual([], ran)

    def test_except_still_catches(self):
        ran, _ = run('''
            try:
                raise ValueError
            except ValueError:
                ran.append('caught')
            finally:
                ran.append('finally')
            ''', [3])
        self.assertEqual(['finally'], ran)

    def test_finally(self):
        ran, _ = run('''
            try:
                ran.append('try')
            finally:
                ran.append('finally')
            ''', [3])
        self.assertEqual(['try'], ran)

    def test_a_decorator_leaves_out_the_function(self):
        ran, _ = run('''
            def mark(f):
                ran.append('decorated')
                return f
            @mark
            def made():
                pass
            ran.append('made' in globals())
            ''', [5])
        self.assertEqual([False], ran)

    def test_blank_lines_and_comments_have_nothing_to_leave_out(self):
        ran, skipped = run('''
            ran.append(1)

            # a comment
            ran.append(2)
            ''', [2, 3])
        self.assertEqual([1, 2], ran)
        self.assertEqual([], skipped)

    def test_every_line(self):
        ran, _ = run('''
            ran.append(1)
            ran.append(2)
            ''', [1, 2])
        self.assertEqual([], ran)


class CarriedThroughAnEdit(unittest.TestCase):
    OLD = ['a = 1', 'b = 2', 'c = 3', 'd = 4']

    def carry(self, new, lines):
        return line_skips.carry(self.OLD, new, lines)

    def test_lines_added_above_move_it_down(self):
        self.assertEqual([4], self.carry(['new', 'a = 1', 'b = 2', 'c = 3',
                                          'd = 4'], [3]))

    def test_lines_taken_out_above_move_it_up(self):
        self.assertEqual([1], self.carry(['c = 3', 'd = 4'], [3]))

    def test_its_line_changed_keeps_it(self):
        self.assertEqual([2], self.carry(['a = 1', 'b = 20', 'c = 3',
                                          'd = 4'], [2]))

    def test_its_line_taken_out_takes_it(self):
        self.assertEqual([], self.carry(['a = 1', 'c = 3', 'd = 4'], [2]))

    def test_a_blank_line_put_in_front_of_it(self):
        self.assertEqual([3], self.carry(['a = 1', '', 'b = 2', 'c = 3',
                                          'd = 4'], [2]))


WORLD = ['STAGE.ran = []', 'STAGE.ran.append("world")']
NODES = {
    '/': {'attrs': {'two_lines': {'value': 'STAGE.ran.append("a")\n'
                                           'STAGE.ran.append("b")'}},
          'code': WORLD},
    '/node': {
        'start_point': True,
        'code': ['STAGE.ran.append(1)',
                 '${/.two_lines}',
                 'STAGE.ran.append(2)',
                 'missing_name']},
}


class WhenANodeRuns(unittest.TestCase):

    def setUp(self):
        folder = tempfile.mkdtemp(prefix='nxt_line_skips_')
        self.addCleanup(shutil.rmtree, folder, True)
        self.path = os.path.join(folder, 'graph.nxt')
        with open(self.path, 'w') as fp:
            json.dump({'version': '1.17', 'alias': 'graph',
                       'nodes': NODES}, fp)
        self.stage = Session().load_file(self.path)

    def run_node(self, skips):
        runtime = self.stage.setup_runtime_layer(self.stage.build_stage(),
                                                 line_skips=skips)
        try:
            self.stage.execute_nodes(['/node'], runtime)
        except GraphError as err:
            return runtime.lookup(nxt_path.WORLD).ran, str(err)
        return runtime.lookup(nxt_path.WORLD).ran, None

    def test_lines_are_counted_as_the_code_editor_shows_them(self):
        ran, _ = self.run_node({'/node': [3, 4]})
        self.assertEqual(['world', 1, 'a', 'b'], ran)

    def test_a_line_whose_value_is_several_lines_leaves_them_all_out(self):
        ran, _ = self.run_node({'/node': [2, 4]})
        self.assertEqual(['world', 1, 2], ran)

    def test_an_error_after_a_skipped_line_keeps_its_line(self):
        _, error = self.run_node({'/node': [1]})
        _, unskipped = self.run_node(None)
        self.assertIn('missing_name', error)
        self.assertEqual(unskipped, error)

    def test_the_world_node(self):
        ran, _ = self.run_node({nxt_path.WORLD: [2], '/node': [4]})
        self.assertEqual([1, 'a', 'b', 2], ran)

    def test_given_to_execute_nodes_they_replace_the_layers(self):
        runtime = self.stage.setup_runtime_layer(
            self.stage.build_stage(), line_skips={'/node': [1, 2, 3]})
        self.stage.execute_nodes(['/node'], runtime,
                                 line_skips={'/node': [4]})
        self.assertEqual(['world', 1, 'a', 'b', 2],
                         runtime.lookup(nxt_path.WORLD).ran)

    def test_none_given_none_left_out(self):
        _, error = self.run_node(None)
        self.assertIn('missing_name', error)


if __name__ == '__main__':
    unittest.main()
