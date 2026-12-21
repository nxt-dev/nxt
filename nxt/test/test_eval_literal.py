"""A list, tuple, set or dict with arithmetic of numbers in it is read as
one, not as text.

(-90 * ${side_multiplier}, 0, 0) resolves to (-90 * -1, 0, 0), which
literal_eval does not read, so a node's attribute was the string
"(-90 * -1, 0, 0)" when it ran. Its numbers are worked out now, and only
numbers: names, calls and powers are still text.
"""
# Builtin
import json
import os
import shutil
import tempfile
import unittest

# Internal
from nxt.session import Session
from nxt.stage import determine_nxt_type, eval_literal


class EvalLiteral(unittest.TestCase):

    def test_literals_are_read_as_literal_eval_reads_them(self):
        for text in ('5', "'a'", '[1, 2]', '(1,)', '{1}', "{'a': None}"):
            self.assertEqual(eval_literal(text), eval(text), text)

    def test_arithmetic_of_numbers_is_worked_out(self):
        self.assertEqual(eval_literal('(-90 * -1, 0, 0)'), (90, 0, 0))
        self.assertEqual(eval_literal("{'a': 2 * 0.5, 'b': 7 // 2 % 2}"),
                         {'a': 1.0, 'b': 1})
        self.assertEqual(eval_literal('[1, 2] + [3]'), [1, 2, 3])

    def test_nothing_else_is_run(self):
        for text in ('[foo]', '[len([])]', '[2 ** 9]', '[1 / 0]',
                     '[().__class__]', '[x for x in ()]', "['a' - 1]"):
            with self.assertRaises((ValueError, SyntaxError), msg=text):
                eval_literal(text)

    def test_only_a_list_tuple_set_or_dict_gets_a_type_from_it(self):
        self.assertEqual(determine_nxt_type('(-90*-1, 0, 0)'), 'tuple')
        self.assertEqual(determine_nxt_type('[2 * 3]'), 'list')
        self.assertEqual(determine_nxt_type("{'a': -2 * 3}"), 'dict')
        # A value of its own stays as it was.
        self.assertEqual(determine_nxt_type('-90*-1'), 'raw')
        self.assertEqual(determine_nxt_type('[a]'), 'raw')
        self.assertEqual(determine_nxt_type('(-90*${m}, 0, 0)'), 'raw')


class ReadAtRun(unittest.TestCase):

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def test_a_tuple_from_a_token_is_a_tuple_when_it_runs(self):
        path = os.path.join(self.folder, 'graph.nxt')
        attrs = {'side_multiplier': {'value': '-1'},
                 'offset': {'value': '(-90 * ${side_multiplier}, 0, 0) '},
                 'table': {'value': "{'turn': 2 * ${side_multiplier}}"}}
        nodes = {'/node': {'attrs': attrs, 'start_point': True,
                           'code': ['self.got = (self.offset, self.table)']}}
        with open(path, 'w') as f:
            json.dump({'version': '1.17', 'alias': 'graph',
                       'nodes': nodes}, f)
        stage = Session().load_file(path)
        runtime = stage.execute('/node', stage.build_stage())
        node = runtime.cache_layer.lookup('/node')
        self.assertEqual(getattr(node, 'got'), ((90, 0, 0), {'turn': -2}))


if __name__ == '__main__':
    unittest.main()
