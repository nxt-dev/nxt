# Builtin
import unittest
import os
import json
import subprocess
import sys

# Internal
import nxt
from nxt.session import Session
from nxt.test import get_test_file_path


class CLI(unittest.TestCase):
    '''The test graph writes /cli_test.my_attr to the location specified by
    The env var $_TEST_WRITE_PATH, allowing verification of paramter overrides
    by reading the resulting file.'''
    test_graph = get_test_file_path('cli_test.nxt')

    def setUp(self):
        self.test_path = get_test_file_path('delete_me')
        # Test graph writes a file to the location of this env var.
        self.test_env = os.environ.copy()
        self.test_env.update({'_TEST_WRITE_PATH': self.test_path})

    def tearDown(self):
        try:
            os.remove(self.test_path)
        except FileNotFoundError:
            pass

    def read_test_path(self):
        with open(self.test_path, 'r') as fp:
            return fp.read()

    def test_basic_cli_exec(self):
        """Basic call proves test graph works as expected"""
        ret = subprocess.call([sys.executable, '-m', 'nxt.cli', 'exec',
                               self.test_graph], env=self.test_env)
        self.assertEqual(0, ret)
        self.assertTrue(self.read_test_path() == 'default')

    def test_cli_parameters(self):
        """Overwriting attributes from the cli"""
        subprocess.call([sys.executable, '-m', 'nxt.cli', 'exec',
                        self.test_graph, '-p', '/cli_test.my_attr',
                        'from_cli'], env=self.test_env)
        self.assertTrue(self.read_test_path() == 'from_cli')

    def test_file_parameters(self):
        """Overwriting attributes from parameters file"""
        tmp_params_path = get_test_file_path('test_params')
        with open(tmp_params_path, "w+") as fp:
            json.dump({'/cli_test.my_attr': 'from_file'}, fp)
        subprocess.call([sys.executable, '-m', 'nxt.cli', 'exec',
                        self.test_graph, '-p', tmp_params_path],
                        env=self.test_env)
        os.remove(tmp_params_path)
        self.assertTrue(self.read_test_path() == 'from_file')


class EnvOnTheCommandLine(CLI):
    """--env-file and -e say where the test graph writes, in place of the
    variable being set before nxt starts."""
    # Those are about the variable set outside.
    test_basic_cli_exec = test_cli_parameters = test_file_parameters = None

    def setUp(self):
        super(EnvOnTheCommandLine, self).setUp()
        self.test_env.pop('_TEST_WRITE_PATH')
        self.env_file = get_test_file_path('delete_me_env.json')
        self.addCleanup(self.remove, self.env_file)

    @staticmethod
    def remove(path):
        if os.path.isfile(path):
            os.remove(path)

    def write_env_file(self, write_path):
        with open(self.env_file, 'w') as fp:
            json.dump({'variables': {'_TEST_WRITE_PATH': write_path}}, fp)

    def call(self, *args):
        return subprocess.call([sys.executable, '-m', 'nxt.cli', 'exec',
                                self.test_graph] + list(args),
                               env=self.test_env)

    def test_a_variable_given_with_e(self):
        self.assertEqual(0, self.call('-e', '_TEST_WRITE_PATH=' +
                                      self.test_path))
        self.assertEqual('default', self.read_test_path())

    def test_an_env_file_given_for_the_run(self):
        self.write_env_file(self.test_path)
        self.assertEqual(0, self.call('--env-file', self.env_file))
        self.assertEqual('default', self.read_test_path())

    def test_e_wins_over_a_file(self):
        self.write_env_file(self.test_path + '_not_this_one')
        self.addCleanup(self.remove, self.test_path + '_not_this_one')
        self.assertEqual(0, self.call(
            '--env-file', self.env_file, '-e',
            '_TEST_WRITE_PATH=' + self.test_path, '-p', '/cli_test.my_attr',
            'with_both'))
        self.assertEqual('with_both', self.read_test_path())
        self.assertFalse(os.path.isfile(self.test_path + '_not_this_one'))

    def test_what_is_not_name_equals_value_is_refused(self):
        self.assertEqual(2, self.call('-e', 'no_equals_sign'))

    def test_a_given_file_that_cannot_be_read_stops_the_run(self):
        self.assertEqual(2, self.call('--env-file',
                                      self.env_file + '_missing'))
        with open(self.env_file, 'w') as fp:
            fp.write('{not json')
        self.assertEqual(2, self.call(
            '--env-file', self.env_file, '-e',
            '_TEST_WRITE_PATH=' + self.test_path))
        self.assertFalse(os.path.isfile(self.test_path))


class PythonEntry(unittest.TestCase):

    graph_path = get_test_file_path("StageRuntimeScope.nxt")

    def test_simple_python_entry(self):
        nxt.execute_graph(self.graph_path)

    def test_python_entry(self):
        my_session = Session()
        rtl = my_session.execute_graph(self.graph_path)
        self.assertIsNotNone(rtl)
