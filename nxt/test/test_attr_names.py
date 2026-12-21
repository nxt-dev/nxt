"""A node's instanced and inherited attribute names are worked out once
for each node up its hierarchy, not once more for every level, and file
tokens are only looked for when the file is wanted.
"""
# Built-in
import json
import os
import shutil
import tempfile
import unittest

# Internal
from nxt import stage as nxt_stage
from nxt.session import Session
from nxt.stage import determine_nxt_type

DEPTH = 12


def deep_graph():
    """A chain of nodes DEPTH deep, each a child of the one before, the
    top one an instance of a node with attributes, and each level with an
    attribute of its own."""
    nodes = {'/source': {'attrs': {'shared': {'value': '1'},
                                   'path': {'value': '${file::nothing.txt}'},
                                   'quoted': {'value': "'${file::x.txt}'"}}}}
    path = '/top'
    nodes[path] = {'instance': '/source', 'attrs': {'level0': {'value': '0'}}}
    for level in range(1, DEPTH):
        path += '/c{}'.format(level)
        nodes[path] = {'attrs': {'level{}'.format(level): {'value': '0'}}}
    return nodes, path


class DeepGraph(unittest.TestCase):

    def setUp(self):
        folder = tempfile.mkdtemp(prefix='nxt_attr_names_')
        self.addCleanup(shutil.rmtree, folder, True)
        nodes, self.deepest = deep_graph()
        path = os.path.join(folder, 'graph.nxt')
        with open(path, 'w') as fp:
            json.dump({'version': '1.17', 'alias': 'graph', 'nodes': nodes},
                      fp)
        self.stage = Session().load_file(path)
        self.comp = self.stage.build_stage()


class AttrNames(DeepGraph):

    def count_work(self):
        """How many times a node's names are worked out, from now on."""
        counted = []
        for name in ('_instanced_attr_names', '_inherited_attr_names'):
            original = getattr(nxt_stage.Stage, name)

            def counting(*args, _original=original, **kwargs):
                counted.append(1)
                return _original(*args, **kwargs)
            setattr(nxt_stage.Stage, name, counting)
            self.addCleanup(setattr, nxt_stage.Stage, name, original)
        return counted

    def test_the_names_come_from_the_instance_and_the_parents(self):
        node = self.comp.lookup(self.deepest)
        instanced = self.stage.get_node_instanced_attr_names(node, self.comp)
        inherited = self.stage.get_node_inherited_attr_names(node, self.comp)
        self.assertEqual(['path', 'quoted', 'shared'], sorted(instanced))
        self.assertEqual(['level{}'.format(i) for i in range(DEPTH - 1)],
                         sorted(inherited, key=lambda n: int(n[5:])))

    def test_each_level_is_worked_out_once(self):
        counted = self.count_work()
        node = self.comp.lookup(self.deepest)
        self.stage.get_node_instanced_attr_names(node, self.comp)
        # Each level's instanced and inherited names, once each. It was
        # twice as many for every level up.
        self.assertLessEqual(len(counted), 2 * DEPTH)

    def test_kept_names_are_not_worked_out_again(self):
        known = {}
        node = self.comp.lookup(self.deepest)
        first = self.stage.get_node_instanced_attr_names(node, self.comp,
                                                         known)
        counted = self.count_work()
        again = self.stage.get_node_instanced_attr_names(node, self.comp,
                                                         known)
        self.assertEqual(first, again)
        self.assertEqual([], counted)

    def test_what_is_given_back_can_be_changed(self):
        known = {}
        node = self.comp.lookup(self.deepest)
        names = self.stage.get_node_instanced_attr_names(node, self.comp,
                                                         known)
        names.append('changed')
        self.assertNotIn('changed', self.stage.get_node_instanced_attr_names(
            node, self.comp, known))


class FileTokensLeft(DeepGraph):

    def value(self, attr, **kwargs):
        node = self.comp.lookup('/top')
        return self.stage.get_node_attr_value(node, attr, self.comp, **kwargs)

    def test_a_file_token_is_left_unfound(self):
        self.assertEqual('${file::nothing.txt}',
                         self.value('path', find_files=False))
        # Looked for, a file that is not there is nothing.
        self.assertEqual('', self.value('path'))

    def test_the_type_is_the_same_either_way(self):
        for attr in ('path', 'quoted', 'shared'):
            self.assertEqual(
                determine_nxt_type(self.value(attr)),
                determine_nxt_type(self.value(attr, find_files=False)), attr)


if __name__ == '__main__':
    unittest.main()
