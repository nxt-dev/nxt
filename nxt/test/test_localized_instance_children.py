"""A node localized under an instance keeps the children it is instanced
with.

/right instances /left, so /right/left is a proxy of /left/left with its
children. Giving /right/left anything of its own, an attribute, code or a
child order, makes it a real node in the graph. Its instance path is then
found while the proxies are, and when no other proxy was left to make, its
children never were: they were gone from the comp.
"""
# Builtin
import json
import os
import shutil
import tempfile
import unittest

# Internal
from nxt import native
from nxt.session import Session
from nxt.nxt_node import INTERNAL_ATTRS

CHILD_ORDER = INTERNAL_ATTRS.CHILD_ORDER
INSTANCE = INTERNAL_ATTRS.INSTANCE_PATH
CO_KEY = INTERNAL_ATTRS.as_save_key(CHILD_ORDER)
INST_KEY = INTERNAL_ATTRS.as_save_key(INSTANCE)


class LocalizedInstanceChildren(unittest.TestCase):
    ENGINE = 'python'

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        engine = os.environ.get('NXT_COMP_ENGINE')
        self.addCleanup(self.set_engine, engine)
        self.set_engine(self.ENGINE)

    @staticmethod
    def set_engine(engine):
        if engine is None:
            os.environ.pop('NXT_COMP_ENGINE', None)
        else:
            os.environ['NXT_COMP_ENGINE'] = engine

    def comp(self, **top):
        """The comp of the top layer's nodes over a rig's.

        :param top: node paths, with _ for /, and their data
        """
        self.write('rig', {
            '/left': {},
            '/left/left': {CO_KEY: ['arm', 'leg']},
            '/left/left/arm': {},
            '/left/left/arm/hand': {},
            '/left/left/leg': {},
            '/right': {INST_KEY: '/left'},
        })
        nodes = {path.replace('_', '/'): data for path, data in top.items()}
        path = self.write('top', nodes, references=['rig.nxt'])
        return Session().load_file(path).build_stage()

    def write(self, name, nodes, **data):
        path = os.path.join(self.folder, name + '.nxt')
        with open(path, 'w') as f:
            json.dump(dict(data, version='1.17', alias=name, nodes=nodes), f)
        return path

    def assert_whole(self, comp, order=('arm', 'leg')):
        for path in ('/arm', '/arm/hand', '/leg'):
            node = comp.lookup('/right/left' + path)
            self.assertIsNotNone(node, '/right/left' + path)
            self.assertEqual('/left/left' + path, getattr(node, INSTANCE))
        self.assertEqual(list(order),
                         getattr(comp.lookup('/right/left'), CHILD_ORDER))

    def test_not_localized(self):
        self.assert_whole(self.comp())

    def test_an_attribute(self):
        comp = self.comp(_right_left={
            'attrs': {'side': {'type': 'raw', 'value': 'r'}}})
        self.assert_whole(comp)
        self.assertEqual('r', comp.lookup('/right/left').side)

    def test_code(self):
        self.assert_whole(self.comp(_right_left={'code': ['pass']}))

    def test_a_child_order(self):
        self.assert_whole(self.comp(_right_left={CO_KEY: ['leg', 'arm']}),
                          order=('leg', 'arm'))

    def test_an_empty_instance_path_still_cuts_it(self):
        comp = self.comp(_right_left={INST_KEY: ''})
        self.assertIsNone(comp.lookup('/right/left/arm'))

    def test_a_circular_instance_still_ends(self):
        # The path found for /right/left is dropped and found every pass.
        with self.assertLogs('nxt', 'ERROR'):
            comp = self.comp(_left_left={INST_KEY: '/right/left'},
                             _right_left={'code': ['pass']})
        self.assertIsNotNone(comp.lookup('/right/left'))


class LocalizedInstanceChildrenPlan(LocalizedInstanceChildren):
    ENGINE = 'plan'


@unittest.skipUnless(native.lib is not None and
                     hasattr(native.lib, 'comp_plan'),
                     'the native comp engine is not built')
class LocalizedInstanceChildrenNative(LocalizedInstanceChildren):
    ENGINE = 'native'


if __name__ == '__main__':
    unittest.main()
