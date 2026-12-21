"""Saving a build part way through, to carry on from later.

A build keeps what it has done in its runtime layer: the values node code
set on its nodes, what it put on STAGE, the variables it made ``global``,
and the cached values the editor's Cached view shows. A build state is all
of that in a file. Restored into a runtime layer made from the graph as it
is now, the next nodes run as if the build had never stopped, with any code
changed since.

What a build did outside nxt, in a Maya scene for instance, is not part of
it: save the scene with the state, and open it with the state.

The file is a pickle, and so are the values in it, each on its own. What
pickle can not save is saved another way where there is one:

- A module, by its name, imported again.
- A class made by the graph's code to keep values on, such as one set as
  ``__main__.STAGE``, as the values on it. They are put back on the class
  the graph's code makes again, wherever it is kept.
- A function made by the graph's code, by its name, found again among
  what the graph's code makes.
- A Maya node, as PyMEL or OpenMaya holds it, by its name, found again in
  the scene.
- A dict, list, tuple or set with something in it that can not be saved,
  without that thing.

Anything else that can not be saved, an open file say, is left out and
listed rather than failing the rest. Loading a state runs whatever its
pickles name, as opening a graph runs its code, so only load states you
trust.
"""
# Built-in
import copy
import importlib
import io
import logging
import os
import pickle
import sys
import time
import types

# Internal
from nxt import nxt_layer, nxt_path
from nxt.nxt_node import INTERNAL_ATTRS, META_ATTRS

logger = logging.getLogger(__name__)

EXTENSION = '.nxtstate'
FORMAT = 1
# Told apart from any other pickle.
MAGIC = 'nxt build state'

#: The graph's globals every runtime layer makes for itself.
STANDARD_GLOBALS = frozenset(('STAGE', '__stage__', 'nxt_path', 'w', 'types',
                              'self', 'execute', 'ExitNode', 'ExitGraph',
                              '__builtins__', '__name__', '__doc__'))

# Kinds of saved value.
_PICKLED = 'pickled'
_MODULE = 'module'
_TEXT = 'text'  # a cached value that could not be pickled, as it read
_NAMESPACE = 'namespace'  # a class of the graph's, as the values on it
_FUNCTION = 'function'  # a function of the graph's, by its name
_DICT = 'dict'
_SEQUENCE = 'sequence'

# Inside a pickle, for persistent_id.
_ID_MODULE = 'module'
_ID_FUNCTION = 'function'
_ID_PYMEL = 'pymel'
_ID_OM2 = 'om2'

_SEQUENCES = {list: 'list', tuple: 'tuple', set: 'set',
              frozenset: 'frozenset'}
_SEQUENCE_TYPES = {name: kind for kind, name in _SEQUENCES.items()}
# How deep into dicts and lists a value is followed for what can be saved.
_MAX_DEPTH = 32

_MISSING = object()


class BuildStateError(Exception):
    """A file that is not a build state, or one too new to read."""


class BuildState(object):
    """What a build had done, ready to save or restore.

    :ivar graph_path: the graph it was built from
    :ivar saved: when it was saved, seconds since the epoch
    :ivar last_node: the last node that ran, or None
    :ivar build_order: the nodes the build was running, in order
    :ivar nodes: {node path: {attr: saved value}}
    :ivar globals: {name: saved value}
    :ivar kept: {'module.attr': saved value}, the graph's classes kept on
        modules, such as __main__.STAGE, that no global names
    :ivar cache: {node path: {attr: saved value}}, the Cached view's
    :ivar cache_times: {node path: [[enter, exit], ...]}
    :ivar skipped: [(where, why)] values that could not be saved
    """

    def __init__(self):
        self.format = FORMAT
        self.nxt_version = _nxt_version()
        self.graph_path = None
        self.saved = None
        self.last_node = None
        self.build_order = []
        self.nodes = {}
        self.globals = {}
        self.kept = {}
        self.cache = {}
        self.cache_times = {}
        self.skipped = []

    def value_count(self):
        return (sum(len(attrs) for attrs in self.nodes.values()) +
                len(self.globals) + len(self.kept))


def _nxt_version():
    from nxt.constants import API_VERSION
    return API_VERSION.VERSION_STR


def is_user_attr(attr):
    """Whether attr is one a graph made, not nxt's own."""
    if attr.startswith('__') or attr in INTERNAL_ATTRS.PROTECTED:
        return False
    return not attr.endswith(META_ATTRS._suffix)


def _own_attrs(node):
    """The node's own values, not those it inherits."""
    return {attr: value for attr, value in vars(node).items()
            if is_user_attr(attr)}


def _class_attrs(cls):
    """The values kept on a class, not its methods or Python's own."""
    return {attr: value for attr, value in vars(cls).items()
            if not attr.startswith('__')}


def _importable(obj):
    """Whether pickle can find obj again by its module and name."""
    module = sys.modules.get(getattr(obj, '__module__', None) or '')
    if module is None:
        return False
    target = module
    for part in getattr(obj, '__qualname__', '').split('.'):
        target = getattr(target, part, None)
        if target is None:
            return False
    return target is obj


# Set on a class made by Python code, not on one built into Python.
_HEAP_TYPE = 1 << 9


def _graph_class(obj):
    """Whether obj is a class made by the graph's code, which pickle can
    not find again by its name."""
    return (isinstance(obj, type) and bool(obj.__flags__ & _HEAP_TYPE) and
            not _importable(obj))


# Maya ------------------------------------------------------------------------

def _maya_id(obj):
    """A Maya node or plug, by name, or None for anything else."""
    module = type(obj).__module__ or ''
    if module.startswith('pymel.'):
        for getter in ('fullPath', 'longName', 'name'):
            get = getattr(obj, getter, None)
            if get is None:
                continue
            try:
                return (_ID_PYMEL, str(get()))
            except Exception:
                continue
        return None
    if module.startswith('OpenMaya') or module.startswith('maya.api'):
        kind = type(obj).__name__
        try:
            if kind == 'MDagPath':
                return (_ID_OM2, kind, obj.fullPathName())
            if kind == 'MObject':
                from maya.api import OpenMaya as om
                if obj.isNull():
                    return None
                if obj.hasFn(om.MFn.kDagNode):
                    return (_ID_OM2, kind,
                            om.MFnDagNode(obj).fullPathName())
                return (_ID_OM2, kind, om.MFnDependencyNode(obj).name())
        except Exception:
            return None
    return None


def _maya_find(pid):
    if pid[0] == _ID_PYMEL:
        import pymel.core as pm
        return pm.PyNode(pid[1])
    _, kind, name = pid
    from maya.api import OpenMaya as om
    selection = om.MSelectionList()
    selection.add(name)
    if kind == 'MDagPath':
        return selection.getDagPath(0)
    return selection.getDependNode(0)


# Saving ----------------------------------------------------------------------

class _CanNotPickle(Exception):
    """Something in a value pickle can not save, found part way in."""


class _Pickler(pickle.Pickler):
    """Pickles what can be saved by name, by name."""

    def persistent_id(self, obj):
        if isinstance(obj, types.ModuleType):
            return (_ID_MODULE, obj.__name__)
        if isinstance(obj, types.FunctionType) and not _importable(obj):
            return (_ID_FUNCTION, obj.__name__)
        if _graph_class(obj):
            # Saved as the values on it, by _Packer.
            raise _CanNotPickle(obj)
        if type(obj).__module__ in ('builtins', None):
            return None
        return _maya_id(obj)


def _dumps(value):
    buffer = io.BytesIO()
    _Pickler(buffer, protocol=4).dump(value)
    return buffer.getvalue()


class _Packer(object):
    """Saves values, leaving out and listing what can not be saved."""

    def __init__(self, graph_globals, skipped):
        self.graph_globals = graph_globals
        self.skipped = skipped
        # Where each of the graph's classes is kept in a module, such as
        # __main__.STAGE, to put it back there.
        self.homes = {}
        self.home_classes = {}
        modules = [module for name, module in graph_globals.items()
                   if isinstance(module, types.ModuleType) and
                   name not in STANDARD_GLOBALS]
        main = sys.modules.get('__main__')
        if main is not None:
            modules.append(main)
        for module in modules:
            for attr, value in list(vars(module).items()):
                if _graph_class(value):
                    self.homes.setdefault(id(value), set()).add(
                        (module.__name__, attr))
                    self.home_classes[id(value)] = value

    def pack(self, value, where, depth=0):
        """value as saved, or None when none of it could be."""
        if isinstance(value, types.ModuleType):
            return (_MODULE, value.__name__)
        if _graph_class(value):
            return self.pack_namespace(value, where, depth)
        if isinstance(value, types.FunctionType) and not _importable(value):
            return (_FUNCTION, value.__name__)
        try:
            return (_PICKLED, _dumps(value))
        except _CanNotPickle:
            why = None
        except Exception as err:
            why = '{}: {}'.format(type(value).__name__, err)
        if depth < _MAX_DEPTH:
            if type(value) is dict:
                return self.pack_dict(value, where, depth)
            if type(value) in _SEQUENCES:
                return self.pack_sequence(value, where, depth)
        self.skipped.append((where, why or type(value).__name__))
        return None

    def pack_namespace(self, cls, where, depth):
        attrs = {}
        for attr, value in sorted(_class_attrs(cls).items()):
            if isinstance(value, (types.FunctionType, classmethod,
                                  staticmethod, property)):
                # Its methods come with the class the graph makes again.
                continue
            packed = self.pack(value, '{}.{}'.format(where, attr), depth + 1)
            if packed is not None:
                attrs[attr] = packed
        homes = sorted(self.homes.get(id(cls), ()))
        return (_NAMESPACE, cls.__name__, attrs, homes)

    def pack_dict(self, value, where, depth):
        items = []
        for key, item in value.items():
            try:
                packed_key = _dumps(key)
            except Exception as err:
                self.skipped.append(('{}[{!r}]'.format(where, key),
                                     'its key: {}'.format(err)))
                continue
            packed = self.pack(item, '{}[{!r}]'.format(where, key),
                               depth + 1)
            if packed is not None:
                items.append((packed_key, packed))
        return (_DICT, items)

    def pack_sequence(self, value, where, depth):
        items = []
        for index, item in enumerate(value):
            packed = self.pack(item, '{}[{}]'.format(where, index),
                               depth + 1)
            if packed is not None:
                items.append(packed)
        return (_SEQUENCE, _SEQUENCES[type(value)], items)


# Restoring -------------------------------------------------------------------

class _Unpickler(pickle.Unpickler):

    def __init__(self, data, unpacker):
        super(_Unpickler, self).__init__(io.BytesIO(data))
        self.unpacker = unpacker

    def persistent_load(self, pid):
        return self.unpacker.find(pid)


class _Unpacker(object):
    """Restores saved values, listing what could not be."""

    def __init__(self, graph_globals, failed):
        self.graph_globals = graph_globals
        self.failed = failed
        self.where = ''

    def find(self, pid):
        """A thing saved by name, or None when it is not there now."""
        kind = pid[0]
        try:
            if kind == _ID_MODULE:
                return importlib.import_module(pid[1])
            if kind == _ID_FUNCTION:
                return self.function(pid[1])
            return _maya_find(pid)
        except Exception as err:
            self.failed.append((self.where, '{} {}: {}'.format(
                kind, pid[-1], err)))
            return None

    def function(self, name):
        found = self.graph_globals.get(name)
        if not isinstance(found, types.FunctionType):
            raise LookupError('the graph code that makes it has not run')
        return found

    def unpack(self, saved, where):
        """The value saved, raising when it can not be read back."""
        self.where = where
        kind = saved[0]
        if kind == _PICKLED:
            return _Unpickler(saved[1], self).load()
        if kind == _MODULE:
            return importlib.import_module(saved[1])
        if kind == _FUNCTION:
            return self.function(saved[1])
        if kind == _NAMESPACE:
            return self.namespace(saved, where)
        if kind == _DICT:
            result = {}
            for packed_key, item in saved[1]:
                key = _Unpickler(packed_key, self).load()
                item_where = '{}[{!r}]'.format(where, key)
                try:
                    result[key] = self.unpack(item, item_where)
                except Exception as err:
                    self.failed.append((item_where, str(err)))
            return result
        if kind == _SEQUENCE:
            items = []
            for index, item in enumerate(saved[2]):
                item_where = '{}[{}]'.format(where, index)
                try:
                    items.append(self.unpack(item, item_where))
                except Exception as err:
                    self.failed.append((item_where, str(err)))
            return _SEQUENCE_TYPES[saved[1]](items)
        if kind == _TEXT:
            return saved[1]
        raise ValueError('an unknown kind of value, {}'.format(kind))

    def namespace(self, saved, where):
        """The graph's class to put the values back on: the one where it
        was kept, such as __main__.STAGE, if it is still there, else the
        one the graph's code made again, else a new one."""
        _, name, attrs, homes = saved
        target = None
        for module_name, attr in homes:
            module = sys.modules.get(module_name)
            found = getattr(module, attr, None) if module else None
            if isinstance(found, type):
                target = found
                break
        if target is None:
            found = self.graph_globals.get(name)
            if isinstance(found, type):
                target = found
        if target is None:
            target = type(name, (), {})
        # As it was saved: values put there since are taken off.
        for attr, value in list(_class_attrs(target).items()):
            if attr not in attrs and not isinstance(
                    value, (types.FunctionType, classmethod, staticmethod,
                            property)):
                delattr(target, attr)
        for attr, packed in attrs.items():
            attr_where = '{}.{}'.format(where, attr)
            try:
                setattr(target, attr, self.unpack(packed, attr_where))
            except Exception as err:
                self.failed.append((attr_where, str(err)))
        for module_name, attr in homes:
            module = sys.modules.get(module_name)
            if module is not None:
                setattr(module, attr, target)
        return target


def _differs(value, base):
    if base is _MISSING:
        return True
    if value is base:
        return False
    try:
        return bool(value != base)
    except Exception:
        return True


def _graph_globals(runtime_layer):
    console = getattr(runtime_layer, '_console', None)
    return getattr(console, 'globals', None) or {}


def capture(runtime_layer, base_layer=None, graph_path=None,
            build_order=(), last_node=None):
    """What runtime_layer has done, as a BuildState.

    :param runtime_layer: CompLayer a build ran in
    :param base_layer: CompLayer the runtime layer was made from, before
        anything ran. The world node's values that are the same as on it
        are not saved, so a value changed in the graph since is not put
        back over by an old one. Without it, they all are.
    :param graph_path: the graph's file, to say where the state came from
    :param build_order: the nodes the build was running, in order
    :param last_node: the last of them that ran
    :rtype: BuildState
    """
    state = BuildState()
    state.graph_path = graph_path or getattr(runtime_layer, 'real_path', None)
    state.saved = time.time()
    state.build_order = list(build_order)
    state.last_node = last_node or last_run_node(runtime_layer)
    graph_globals = _graph_globals(runtime_layer)
    packer = _Packer(graph_globals, state.skipped)

    def keep(store, key, where, value):
        packed = packer.pack(value, where)
        if packed is not None:
            store[key] = packed

    # Nodes: the values code changed, see nxt.stage.run.
    code_set = getattr(runtime_layer, 'code_set_attrs', {})
    for node_path, attrs in sorted(code_set.items()):
        node = runtime_layer.lookup(node_path)
        if node is None:
            continue
        saved = {}
        for attr in sorted(attrs):
            if attr in vars(node):
                keep(saved, attr, '{}.{}'.format(node_path, attr),
                     vars(node)[attr])
        if saved:
            state.nodes[node_path] = saved
    # STAGE: the world node is written to directly, so what is on it now
    # is compared with what the graph gave it.
    world = runtime_layer.lookup(nxt_path.WORLD)
    if world is not None:
        base_world = (base_layer.lookup(nxt_path.WORLD)
                      if base_layer is not None else None)
        base_attrs = _own_attrs(base_world) if base_world is not None else {}
        saved = state.nodes.get(nxt_path.WORLD, {})
        for attr, value in sorted(_own_attrs(world).items()):
            if attr in saved:
                continue
            if base_world is not None and not _differs(
                    value, base_attrs.get(attr, _MISSING)):
                continue
            keep(saved, attr, 'STAGE.{}'.format(attr), value)
        if saved:
            state.nodes[nxt_path.WORLD] = saved
    # Globals.
    for name, value in sorted(graph_globals.items()):
        if name in STANDARD_GLOBALS:
            continue
        keep(state.globals, name, name, value)
    # The graph's classes kept on modules: a later build in the same
    # session finds __main__.STAGE there and makes no global for it.
    saved_ids = set(id(value) for value in graph_globals.values())
    for class_id, cls in packer.home_classes.items():
        if class_id in saved_ids:
            continue
        home = sorted(packer.homes[class_id])[0]
        where = '.'.join(home)
        keep(state.kept, where, where, cls)
    # The Cached view's values. One that can not be saved is kept as it
    # read, so the view still shows it.
    cache_layer = getattr(runtime_layer, 'cache_layer', None)
    if cache_layer is not None:
        quiet = _Packer(graph_globals, [])
        for node_path, frame in cache_layer.nodes.items():
            saved = {}
            for attr, value in vars(frame).items():
                if attr.startswith('__'):
                    continue
                packed = None
                if not isinstance(value, type):
                    packed = quiet.pack(value, attr)
                saved[attr] = packed or (_TEXT, _readable(value))
            state.cache[node_path] = saved
        state.cache_times = copy.deepcopy(cache_layer.node_time_map)
    return state


def last_run_node(runtime_layer):
    """The node that last started running in runtime_layer, or None."""
    cache_layer = getattr(runtime_layer, 'cache_layer', None)
    latest, latest_path = None, None
    for node_path, runs in getattr(cache_layer, 'node_time_map', {}).items():
        if node_path == nxt_path.WORLD:
            continue
        for enter, _ in runs:
            if latest is None or enter > latest:
                latest, latest_path = enter, node_path
    return latest_path


def _readable(value):
    try:
        return repr(value)
    except Exception:
        return '<{}>'.format(type(value).__name__)


def save(state, filepath):
    """Write a BuildState to a file.

    :param state: BuildState
    :param filepath: where, ending in EXTENSION by convention
    """
    data = {'magic': MAGIC, 'format': state.format,
            'nxt_version': state.nxt_version,
            'graph_path': state.graph_path, 'saved': state.saved,
            'last_node': state.last_node,
            'build_order': state.build_order, 'nodes': state.nodes,
            'globals': state.globals, 'kept': state.kept,
            'cache': state.cache,
            'cache_times': state.cache_times, 'skipped': state.skipped}
    folder = os.path.dirname(os.path.abspath(filepath))
    if not os.path.isdir(folder):
        os.makedirs(folder)
    # Written next to it and moved over, so a failed save never leaves
    # half a file where a good one was.
    temp = filepath + '.saving'
    with open(temp, 'wb') as fp:
        pickle.dump(data, fp, protocol=4)
    os.replace(temp, filepath)


def load(filepath):
    """Read a BuildState from a file. Its values are read as they are
    restored.

    :raises BuildStateError: when it is not one, or is too new
    :rtype: BuildState
    """
    with open(filepath, 'rb') as fp:
        try:
            data = pickle.load(fp)
        except Exception as err:
            raise BuildStateError('{} is not a build state: {}'.format(
                filepath, err))
    if not isinstance(data, dict) or data.get('magic') != MAGIC:
        raise BuildStateError('{} is not a build state.'.format(filepath))
    if data.get('format', 0) > FORMAT:
        raise BuildStateError(
            '{} was saved by a newer nxt ({}), update to load it.'.format(
                filepath, data.get('nxt_version') or 'unknown'))
    state = BuildState()
    for key in ('format', 'nxt_version', 'graph_path', 'saved', 'last_node',
                'build_order', 'nodes', 'globals', 'kept', 'cache',
                'cache_times', 'skipped'):
        if key in data:
            setattr(state, key, data[key])
    return state


class RestoreReport(object):
    """How a restore went.

    :ivar restored: how many values were put back
    :ivar missing_nodes: nodes the state has that the graph no longer does
    :ivar failed: [(where, why)] values that could not be read back
    """

    def __init__(self):
        self.restored = 0
        self.missing_nodes = []
        self.failed = []


def restore(state, runtime_layer):
    """Put a BuildState back into a runtime layer, made fresh from the
    graph, see nxt.stage.Stage.setup_runtime_layer. Running nodes in it
    carries on from where the state was saved.

    :param state: BuildState
    :param runtime_layer: CompLayer, a runtime layer nothing has run in
    :rtype: RestoreReport
    """
    report = RestoreReport()
    graph_globals = _graph_globals(runtime_layer)
    unpacker = _Unpacker(graph_globals, report.failed)
    code_set = getattr(runtime_layer, 'code_set_attrs', None)
    if code_set is None:
        code_set = runtime_layer.code_set_attrs = {}
    # Globals first: a class of the graph's that is a global, and kept on
    # STAGE or a node as well, is then the same class there.
    console = getattr(runtime_layer, '_console', None)
    if console is not None:
        for name, saved in state.globals.items():
            try:
                console.globals[name] = unpacker.unpack(saved, name)
            except Exception as err:
                report.failed.append((name, str(err)))
                continue
            report.restored += 1
    for where, saved in state.kept.items():
        try:
            unpacker.unpack(saved, where)
        except Exception as err:
            report.failed.append((where, str(err)))
            continue
        report.restored += 1
    for node_path, attrs in state.nodes.items():
        node = runtime_layer.lookup(node_path)
        if node is None:
            report.missing_nodes.append(node_path)
            continue
        where_prefix = ('STAGE.' if node_path == nxt_path.WORLD
                        else node_path + '.')
        for attr, saved in attrs.items():
            try:
                value = unpacker.unpack(saved, where_prefix + attr)
            except Exception as err:
                report.failed.append((where_prefix + attr, str(err)))
                continue
            setattr(node, attr, value)
            report.restored += 1
            if node_path != nxt_path.WORLD:
                code_set.setdefault(node_path, set()).add(attr)
    cache = nxt_layer.CacheLayer()
    quiet = _Unpacker(graph_globals, [])
    for node_path, attrs in state.cache.items():
        frame = type('frame', (), {})
        for attr, saved in attrs.items():
            try:
                value = quiet.unpack(saved, attr)
            except Exception:
                value = '<could not be read>'
            setattr(frame, attr, value)
        setattr(frame, INTERNAL_ATTRS.NODE_PATH, node_path)
        cache.add_node(node_path, frame)
    cache.node_time_map = copy.deepcopy(state.cache_times)
    cache.node_times = sorted(
        (times for runs in cache.node_time_map.values() for times in runs),
        key=lambda times: times[0])
    runtime_layer.cache_layer = cache
    return report
