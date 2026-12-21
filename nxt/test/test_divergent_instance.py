"""An instance path saved relative is the same instance as the comp's
expanded one, so it is no divergence.

A rig saves /joints/right instancing "../left". The comp holds that as
"/joints/left". The check for a lower layer giving a node a different
instance compared the two as text, so every relative instance path warned
"Divergent instance detected" whenever a value was looked up in a lower
layer.
"""
# Builtin
import json
import logging
import os
import shutil
import tempfile
import unittest

# Internal
from nxt.session import Session
from nxt.stage import Stage
from nxt.nxt_node import INTERNAL_ATTRS

INST_KEY = INTERNAL_ATTRS.as_save_key(INTERNAL_ATTRS.INSTANCE_PATH)


class DivergentInstance(unittest.TestCase):

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def write(self, name, nodes, **data):
        path = os.path.join(self.folder, name + '.nxt')
        with open(path, 'w') as f:
            json.dump(dict(data, version='1.17', alias=name, nodes=nodes), f)
        return path

    def stage(self, top_instance=None):
        """The stage and comp of a top layer over a rig where /joints/right
        instances "../left", the top giving it `top_instance` if any."""
        self.write('rig', {
            '/joints': {},
            '/joints/left': {},
            '/joints/left/arm': {},
            '/joints/right': {INST_KEY: '../left'},
        })
        top = {'/joints/right/arm': {'code': ['pass']}}
        if top_instance is not None:
            top['/joints/right'] = {INST_KEY: top_instance}
            top['/joints/other'] = {}
            top['/joints/other/arm'] = {}
        path = self.write('top', top, references=['rig.nxt'])
        stage = Session().load_file(path)
        return stage, stage.build_stage()

    def diverges(self, top_instance=None):
        stage, comp = self.stage(top_instance)
        return Stage._check_if_inst_diverges('/joints/right/arm', comp,
                                             stage._sub_layers)

    def test_a_relative_instance_path_does_not_diverge(self):
        self.assertIsNone(self.diverges())

    def test_the_same_path_written_absolute_does_not_diverge(self):
        self.assertIsNone(self.diverges('/joints/left'))

    def test_another_instance_still_diverges(self):
        node, comp_inst, layer_inst, _ = self.diverges('/joints/other')
        self.assertEqual(('/joints/right', '/joints/other', '../left'),
                         (node, comp_inst, layer_inst))

    def warnings(self, stage, comp, times):
        with self.assertLogs('nxt', 'WARNING') as logs:
            for _ in range(times):
                # As each node of a run does: its own lookups, not cached.
                stage._inferred_comp_cache.clear()
                stage.infer_lower_comp(comp.lookup('/joints/right/arm'), comp)
            # assertLogs needs one record; this one is not counted.
            logging.getLogger('nxt.stage').warning('end')
        return [r.getMessage() for r in logs.records if r.getMessage() != 'end']

    def test_a_divergence_is_told_once_a_run_in_one_message(self):
        stage, comp = self.stage('/joints/other')
        told = self.warnings(stage, comp, 3)
        self.assertEqual(1, len(told), told)
        self.assertIn('"/joints/right" instance diverges from '
                      '"/joints/other" to "../left" on', told[0])
        self.assertIn('historical values may yield unexpected results',
                      told[0])

    def test_a_new_comp_tells_it_again(self):
        stage, comp = self.stage('/joints/other')
        self.warnings(stage, comp, 1)
        comp = stage.build_stage()
        self.assertEqual(1, len(self.warnings(stage, comp, 1)))

    def test_a_relative_instance_path_is_not_told(self):
        stage, comp = self.stage()
        self.assertEqual([], self.warnings(stage, comp, 2))


if __name__ == '__main__':
    unittest.main()
