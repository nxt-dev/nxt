"""Line skip points: lines of a node's code left out when it runs.

A skipped line leaves out the statement it is part of. A statement over
several lines is left out whole, whichever of its lines is skipped. The line
that opens a block, such as an ``if``, ``for``, ``with`` or ``def``, leaves
out the whole block. The line of an ``else``, ``except`` or ``finally``
leaves out what is under it. A blank line or a comment has nothing to leave
out.

The code is compiled from its syntax tree with the statements taken out, so
every line keeps its number: errors and tracebacks still point at the line
shown in the code editor.
"""
# Built-in
import ast
import difflib

# Clause headers that are not statements of their own.
_CLAUSES = ('else', 'finally', 'except')
# Statement lists that may be left empty.
_MAY_BE_EMPTY = ('orelse',)


def _bodies(node):
    """The statement lists of node, as (field name, list) pairs."""
    for field in ('body', 'orelse', 'finalbody', 'handlers', 'cases'):
        value = getattr(node, field, None)
        if isinstance(value, list) and value:
            yield field, value


def _start(node):
    """The first line of node, counting its decorators."""
    lines = [node.lineno]
    for decorator in getattr(node, 'decorator_list', ()):
        lines.append(decorator.lineno)
    return min(lines)


def _span(node):
    if not hasattr(node, 'lineno'):
        # A match case keeps its line on its pattern.
        pattern = node.pattern
        return pattern.lineno, node.body[-1].end_lineno
    return _start(node), node.end_lineno


def _find(parent, line):
    """The innermost node under parent holding line, with the list it is
    in and that list's field name, or None.

    :rtype: tuple(ast.AST, list, str) or None
    """
    for field, items in _bodies(parent):
        for item in items:
            first, last = _span(item)
            if first <= line <= last:
                inner = _find(item, line)
                if inner is not None:
                    return inner
                return item, items, field
    return None


def _clause_after(node, line):
    """The statement list of node that starts nearest after line: the one
    an else, except or finally line at line opens."""
    found = None
    for field, items in _bodies(node):
        first = _span(items[0])[0]
        if first > line and (found is None or first < found[1]):
            found = (items, first, field)
    return found


def _leave_out(source_lines, tree, line):
    """Take the statement at line out of tree.

    :return: True when something was left out
    """
    text = source_lines[line - 1].strip() if line <= len(source_lines) else ''
    if not text or text.startswith('#'):
        return False
    found = _find(tree, line)
    if found is None:
        return False
    node, owner, field = found
    if isinstance(node, (ast.ExceptHandler,)) or not hasattr(node, 'lineno'):
        # An except or case line: what it runs is left out, it still
        # catches or matches.
        if line >= _first_child_line(node):
            return False
        node.body[:] = [_pass(node.body[0])]
        return True
    first_child = _first_child_line(node)
    if first_child is not None and line >= first_child:
        # Inside a block but on none of its statements: an else, finally
        # line, or the part of a block header after its first statement.
        if not text.startswith(_CLAUSES):
            return False
        clause = _clause_after(node, line)
        if clause is None:
            return False
        items, _, clause_field = clause
        items[:] = [] if clause_field in _MAY_BE_EMPTY else [_pass(items[0])]
        return True
    owner.remove(node)
    if not owner and field not in _MAY_BE_EMPTY:
        owner.append(_pass(node))
    return True


def _first_child_line(node):
    lines = [_span(items[0])[0] for _, items in _bodies(node)]
    return min(lines) if lines else None


def _pass(where):
    stmt = ast.Pass()
    stmt.lineno = stmt.end_lineno = where.lineno
    stmt.col_offset = stmt.end_col_offset = getattr(where, 'col_offset', 0)
    return stmt


def carry(old_lines, new_lines, lines):
    """Where lines of old_lines are in new_lines, after an edit: so a point
    set on a line stays on it as lines are added or taken out above it.

    A line changed in place keeps its point. A line taken out takes its
    point with it. A line split in two, or joined, leaves it on the first.

    :param old_lines: the code before, as a list of lines
    :param new_lines: the code after
    :param lines: line numbers in old_lines, counted from 1
    :return: their numbers in new_lines, sorted
    :rtype: list
    """
    wanted = {line - 1 for line in lines}
    if not wanted:
        return []
    if old_lines == new_lines:
        return sorted(line + 1 for line in wanted if line < len(new_lines))
    carried = set()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines,
                                      autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'insert':
            continue
        for old in range(i1, i2):
            if old not in wanted:
                continue
            if tag == 'equal':
                carried.add(j1 + old - i1)
            elif tag == 'replace':
                # Changed lines keep their points, in order, as far as
                # there are new lines for them.
                carried.add(min(j1 + old - i1, j2 - 1))
    return sorted(line + 1 for line in carried)


def compile_skipping(source, lines, filename):
    """Compile source as compile(source, filename, 'exec') would, with the
    statements on the given lines left out.

    :param source: python code
    :type source: str
    :param lines: line numbers to skip, counted from 1 as compile does
    :type lines: iterable
    :param filename: the name tracebacks give the code
    :type filename: str
    :return: the code, and the lines that left something out
    :rtype: tuple(code, list)
    :raises SyntaxError: when source is not valid python
    """
    tree = ast.parse(source, filename, 'exec')
    source_lines = source.split('\n')
    skipped = []
    # From the bottom up, so a skipped line inside a skipped block is found
    # before the block is taken out.
    for line in sorted(set(lines), reverse=True):
        if _leave_out(source_lines, tree, line):
            skipped.append(line)
    if not tree.body:
        tree.body.append(_pass(ast.Pass(lineno=1, col_offset=0)))
    return compile(tree, filename, 'exec'), sorted(skipped)
