"""Referencing a graph leaves its files as they are.

Adding a layer saved it, and each layer it references, every time, so
files no one had changed were written again, some in another order, and
showed as changed in version control and in the editor.
"""
# Built-in
import json
import logging
import os
import shutil
import tempfile
import unittest

# Internal
from nxt import nxt_io
from nxt.stage import Stage

logging.getLogger('nxt').propagate = False


class ReferenceLeavesFiles(unittest.TestCase):

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix='nxt_ref_')
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        # Written by hand, as no save would write them: keys out of the
        # order a save puts them in.
        self.write('leaf.nxt', {'nodes': {'/b': {}, '/a': {}},
                                'version': '1.17'})
        self.write('mid.nxt', {'references': ['leaf.nxt'],
                               'nodes': {'/m': {}}, 'version': '1.17'})

    def write(self, name, data):
        path = os.path.join(self.folder, name)
        with open(path, 'w') as handle:
            json.dump(data, handle)
        return path

    def contents(self):
        found = {}
        for name in os.listdir(self.folder):
            with open(os.path.join(self.folder, name), 'rb') as handle:
                found[name] = handle.read()
        return found

    def test_a_graph_referenced_and_its_references_are_not_written(self):
        before = self.contents()
        stage = Stage()
        layer_data = nxt_io.load_file_data(
            os.path.join(self.folder, 'mid.nxt'))
        stage.new_sublayer(layer_data=layer_data, idx=0)
        # The same file, however its path is spelled: a temp folder can
        # be a short name on Windows, or behind a link on macOS.
        leaf = os.path.join(self.folder, 'leaf.nxt')
        self.assertTrue(any(os.path.samefile(layer.real_path, leaf)
                            for layer in stage._sub_layers
                            if layer.real_path))
        self.assertEqual(before, self.contents())

    def test_a_layer_with_no_file_yet_is_made_one(self):
        path = os.path.join(self.folder, 'new.nxt')
        stage = Stage()
        stage.new_sublayer(layer_data={'real_path': path, 'filepath': path},
                           idx=0)
        self.assertTrue(os.path.isfile(path))


if __name__ == '__main__':
    unittest.main()
