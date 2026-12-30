"""Recoverable Fabric file writes. Callers must hold fabric-api.lock exclusively.

The journal is durable before the first replacement. Until the commit marker is
durable, recovery restores every original file, including after process death.
Recovery must run before reading inventory, never after building new payloads.
"""
import base64
import collections
import difflib
import functools
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import warnings

try:
    from fabric_inventory import BLOCKS, ENTRIES
except ModuleNotFoundError:
    from nfa.fabric_inventory import BLOCKS, ENTRIES

JOURNAL = ".nfa-write-journal.json"

# ruamel round-trips as YAML 1.2 and writes these strings as plain scalars.
# Ansible, NVUE and the read actions parse YAML 1.1 (PyYAML), where the same
# plain scalars are booleans and base-60 numbers.
_YAML11_BOOL = frozenset((
    "yes", "Yes", "YES", "no", "No", "NO",
    "on", "On", "ON", "off", "Off", "OFF",
))
_YAML11_BASE60 = re.compile(
    r"[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+"            # 12:30:45, 44:38:39:22:01:02
    r"|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*"  # 1:30.5
)
# The booleans of a %YAML 1.1 document, as PyYAML resolves them. ruamel takes
# the one-letter y, Y, n and N of the YAML 1.1 type list as well, which
# PyYAML, and with it Ansible, reads as text.
_PYYAML_BOOL = re.compile(
    r"^(?:yes|Yes|YES|no|No|NO|true|True|TRUE|false|False|FALSE|on|On|ON|off|Off|OFF)$")
_BOOL_TAG = "tag:yaml.org,2002:bool"
YAML11_NAME_ERROR = (
    "'{}' cannot be used as a name: Ansible and NVUE read it as a YAML "
    "boolean or number, not as text. Choose a different name."
)
# An address is what it is: there is no other one to choose
YAML11_ADDRESS_ERROR = (
    "'{}' cannot be configured: Ansible and NVUE read an address written "
    "with digits and colons only as a number, not as an address. A spelling "
    "with '::' or a letter in it is read as text."
)
# Attribute of a loaded document: where it holds keys of that kind
_YAML11_KEYS = "_nfa_yaml11_keys"
# The text a document was read from, kept on the document itself
_SOURCE_TEXT = "_nfa_source_text"
# Set on a document whose file ends every line with CR LF
_SOURCE_CRLF = "_nfa_source_crlf"
# What ruamel holds of the %YAML and %TAG directives of a document
_DIRECTIVES = "_nfa_directives"
# The name of the file a document was read from
_SOURCE_NAME = "_nfa_source_name"
# How that file is laid out, as far as ruamel can be told (_file_style)
_SOURCE_STYLE = "_nfa_source_style"
# The blocks of a document that have nothing under them (_open_blocks). What a
# port, a VRF or vlan_templates without a value means, their writers know.
_OPENED = "_nfa_opened_blocks"
_ENTRIES_AS_THEY_ARE = frozenset(("interfaces", "vrfs"))
# The keys a mapping had from a merge (<<) when it was read
_MERGED_KEYS = "_nfa_merged_keys"
# A file longer than this is written the way ruamel lays it out: comparing
# it line by line would cost more than its diff is worth
_KEEP_LAYOUT_MAX_LINES = 20000


class UnreadableYaml(ValueError):
    """What was generated for a file is not YAML for the parser Ansible reads with.

    reason and line come from that parser; name is the file, when it is known.
    """

    def __init__(self, reason, line=None, name=None):
        self.reason, self.line, self.name = reason, line, name
        where = name or "the file"
        super().__init__(
            f"Refusing to write {where}: the YAML generated for it cannot be read back ({reason}). "
            "Nothing was changed. The usual cause is a comment or blank line directly under a key "
            f"whose last entry this change removes: move or remove it in {where} and retry.")


def yaml11_retyped(value):
    """True for a plain str that a YAML 1.1 reader would not read back as text."""
    return type(value) is str and (
        value in _YAML11_BOOL or _YAML11_BASE60.fullmatch(value) is not None)


def yaml11_truth(value):
    """bool(value) the way Ansible reads a scalar that ruamel loaded.

    ruamel (YAML 1.2) returns a plain yes/no/on/off as text and Ansible reads
    a boolean. A quoted one is text for both (with preserve_quotes a subclass
    of str here) and true for a template, like any other text.
    """
    if isinstance(value, str) and value in _YAML11_BOOL and _plain_scalar(value):
        return value.lower() in ("yes", "on")
    return bool(value)


def yaml11_plain(value):
    """What a YAML 1.1 reader makes of a plain scalar that yaml11_retyped names.

    The boolean of yes/no/on/off and the number of a base-60 form, computed
    the way PyYAML does.
    """
    if value in _YAML11_BOOL:
        return value.lower() in ("yes", "on")
    digits = value.replace("_", "")
    sign = -1 if digits[0] == "-" else 1
    number = float if "." in digits else int
    result, base = number(0), 1
    for part in reversed(digits.lstrip("+-").split(":")):
        result += number(part) * base
        base *= 60
    return sign * result


def _plain_scalar(value):
    # A plain scalar that carries an anchor, and every alias of it, is not a
    # str but a PlainScalarString. The other subclasses of str are quoted or
    # block scalars: text for Ansible as well.
    if type(value) is str:
        return True
    from ruamel.yaml.scalarstring import PlainScalarString
    return isinstance(value, PlainScalarString)


def _anchored_plain11(value):
    """An anchored plain scalar that a YAML 1.1 reader does not read as text.

    yaml11_retyped tells the plain str apart. With an anchor (and for every
    alias of it) the same scalar is a PlainScalarString: text for ruamel in
    a file without a directive, a boolean or a number for Ansible.
    """
    if type(value) is str or not isinstance(value, str):
        return False
    from ruamel.yaml.scalarstring import PlainScalarString
    return isinstance(value, PlainScalarString) and (
        value in _YAML11_BOOL or _YAML11_BASE60.fullmatch(value) is not None)


def _typed11(value):
    """yaml11_plain of an anchored plain scalar, under the anchor it carries."""
    plain = yaml11_plain(value)
    try:
        anchor = value.yaml_anchor()
    except AttributeError:
        anchor = None
    name = getattr(anchor, "value", None)
    if not name:
        return plain
    if isinstance(plain, bool):
        from ruamel.yaml.scalarbool import ScalarBoolean
        return ScalarBoolean(plain, anchor=name)
    if isinstance(plain, int):
        from ruamel.yaml.scalarint import ScalarInt
        return ScalarInt(plain, anchor=name)
    return plain


def _yaml11_key_error(key):
    # No name may hold a colon, so a key with one is an address
    return (YAML11_ADDRESS_ERROR if ":" in key else YAML11_NAME_ERROR).format(key)


def yaml11_name_error(name):
    """Why a request may not add this name, or None when it reads as text.

    For what the role renders as an unquoted mapping key (VRF, bond,
    interface, peer group, BGP neighbor). Quoting the inventory key does not
    reach the rendered config, so true, null, 123 or 2024-01-02, which ruamel
    quotes by itself, fail there the same way yes/no/on/off do.
    """
    if type(name) is str and not yaml11_retyped(name):
        from ruamel.yaml import YAML
        try:
            # The way the role renders it. What ruamel reads as text here,
            # PyYAML does too, but for what yaml11_retyped tells apart.
            if list(YAML(typ="safe", pure=True).load(name + ": {}\n")) == [name]:
                return None
        except Exception:
            pass  # no key at all, or one no reader can build (2024-13-45)
    return _yaml11_key_error(str(name))


def yaml11_address_error(address):
    """Why this address may not be rendered as an unquoted key, or None."""
    return YAML11_ADDRESS_ERROR.format(address) if yaml11_retyped(address) else None


def yaml11_reference(yaml, path, section, name):
    """name, as the mapping `section` of the YAML file at path writes that key.

    A reference has to read the way the key it names reads. A profile that a
    file keys with a plain yes/no/on/off is a boolean key for Ansible, and
    only a reference that is written plain as well still finds it. yaml is
    the guarded instance that dumps the reference: the key it loads here is
    known to it as one a file holds.
    """
    if not yaml11_retyped(name):
        return name
    try:
        with open(path, "r") as handle:
            keys = yaml.load(handle).get(section)
        return next((key for key in keys if key == name), name)
    except Exception:
        return name  # no file, no mapping, not YAML: no key to match


def _pyyaml_booleans(yaml):
    """Make yaml read the booleans of a %YAML 1.1 document the way PyYAML does.

    Under that directive ruamel resolves a plain y, Y, n or N as a boolean
    and writes it back as true or false. For Ansible the scalar is text, and
    true in a template: lacp_bypass: n renders lacp-bypass until a save of
    anything else in the file turns it into false.

    The rule is replaced where the resolver collects the rules of a version.
    The class is replaced, not the resolver the instance holds: newer ruamel
    releases build a new resolver whenever the version changes.
    """
    base = getattr(yaml, "Resolver", None)
    if not hasattr(base, "add_version_implicit_resolver"):
        return

    class Resolver(base):
        def add_version_implicit_resolver(self, version, tag, regexp, first):
            if version == (1, 1) and tag == _BOOL_TAG:
                regexp = _PYYAML_BOOL
            super().add_version_implicit_resolver(version, tag, regexp, first)

    yaml.Resolver = Resolver
    # One that was built before the guard: the next document gets a new one
    vars(yaml).pop("_resolver", None)


def _open_blocks(document):
    """Put an empty block where a name has nothing under it, which YAML reads
    as null: a writer adds to it. What stays empty is written as it was.
    """
    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    opened, seen, open_nodes = [], set(), [(document, False)]
    while open_nodes:
        node, entries = open_nodes.pop()
        if not isinstance(node, dict) or id(node) in seen:
            continue
        seen.add(id(node))
        for key, value in list(getattr(node, "non_merged_items", node.items)()):
            if value is None and (entries or key == "dhcp_relay" or key in BLOCKS or key in ENTRIES):
                node[key] = CommentedSeq() if key == "dhcp_relay" else CommentedMap()
                opened.append((node, key, node[key]))
            else:
                open_nodes.append((value, key in ENTRIES and key not in _ENTRIES_AS_THEY_ARE))
    return opened


def _merged_keys(node):
    """The keys of the mappings that node names in a merge (<<)."""
    from ruamel.yaml.comments import merge_attrib
    return {key for each in getattr(node, merge_attrib, None) or ()
            for key in (each[1] if isinstance(each, tuple) else each)}


def unshared(node):
    """A copy of node that shares nothing with another place of the document.

    A copy with the anchors of the original names them a second time, and
    PyYAML, which Ansible reads with, refuses such a file.
    """
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
    if isinstance(node, dict):
        own = CommentedMap((key, unshared(value)) for key, value in node.items())
    elif isinstance(node, list):
        own = CommentedSeq(unshared(value) for value in node)
    else:
        return node
    if hasattr(node, "fa") and node.fa.flow_style():
        own.fa.set_flow_style()
    return own


def _settle_merge(node):
    """Write node out when a key that it has from a merge was removed from it.

    Such a key belongs to the mapping the merge names. The save that removed
    it said so, and whoever read the file found it again.
    """
    from ruamel.yaml.comments import merge_attrib
    if not (getattr(node, _MERGED_KEYS, set()) & _merged_keys(node)).difference(node):
        return
    own = {key for key, _value in node.non_merged_items()}
    left = list(node.items())
    delattr(node, merge_attrib)
    for key, value in left:
        node[key] = value if key in own else unshared(value)


def yaml11_guard(yaml):
    """Make a ruamel round-trip instance safe for YAML 1.1 readers.

    A string of that kind which a request adds is written double-quoted as a
    value or list item and refused as a mapping key. Scalars that were read
    from a file and left in place are written back exactly as they were.

    A document that a writer loads and dumps without changing it is written
    as the text it was read from. ruamel lays a file out its own way on the
    first write (the leading ---, aligned values and indented lists go), so
    a save that changes nothing would otherwise show the file, and its
    device, as modified in git.

    Every document is read and written with its own %YAML and %TAG
    directives. ruamel keeps those of the document it read last on the
    instance, so one file that starts with %YAML 1.1 had the plain no and
    off of the files written after it quoted, which makes them text, and
    true, for Ansible.

    A plain y or n of a %YAML 1.1 document is read as the text it is for
    PyYAML (see _pyyaml_booleans), and so written back as it stands.

    A document that did change keeps the layout of its file where the change
    did not reach: ruamel is told to write the --- and the list indentation
    the file has, and the lines the change left alone are taken from the
    file as they are (_keep_layout), so the diff of a save shows what the
    save changed. The result is used only when it reads back as the data of
    the document; otherwise the output of ruamel is written, as before.

    What a dump writes is read back first, by the parser Ansible reads with.
    ruamel writes some documents in a way that no parser reads (an emptied
    block below a comment, at column 0 on ruamel 0.17), and half of the
    writers put the text straight into the file: text that is refused raises
    UnreadableYaml before the first byte reaches the stream.

    A plain yes/no/on/off or base-60 scalar is text for ruamel in a file
    without a directive and a boolean or a number in one with %YAML 1.1. One
    that a writer copies from the first kind of file into the second (Assign
    VRF copies the stanza of another device) is written there as the value
    Ansible reads in the file it comes from. ruamel would quote it as the
    text it took it for.
    """
    if getattr(yaml, "_nfa_yaml11_guarded", False):
        return yaml
    from ruamel.yaml.scalarstring import DoubleQuotedScalarString

    _pyyaml_booleans(yaml)

    # The scalars of that kind a file held: id -> the object itself (the
    # reference keeps the id from being reused). Only these scalars are kept,
    # never a document: the reference scans load the whole inventory through
    # the instance of a writer, once per VLAN when a profile is deleted.
    on_disk = {}
    # Those of them that a document with %YAML 1.1 held. A plain one is no
    # str there, so these were written as text some other way (a tag, or
    # quotes that the instance does not preserve) and stay text.
    text11 = {}
    # What an anchored plain scalar became in the dump that is under way:
    # id -> (the scalar, its value), so that every alias of it stays one
    typed = {}
    load, dump = yaml.load, yaml.dump

    def added(value):
        return yaml11_retyped(value) and on_disk.get(id(value)) is not value

    def keep(value, as11):
        on_disk[id(value)] = value
        if as11:
            text11[id(value)] = value

    def plain_elsewhere(value):
        # Read as text from a file without %YAML 1.1, where a YAML 1.1
        # reader takes the same plain scalar for a boolean or a number
        return text11.get(id(value)) is not value

    def anchored(value, writing, as11):
        # None when value is no anchored plain scalar of that kind, else
        # what the document holds in its place (the scalar itself when
        # nothing changes). In a document with %YAML 1.1 ruamel would quote
        # it as the text it took it for, like the plain str above.
        if not _anchored_plain11(value):
            return None
        if not writing:
            if as11:
                text11[id(value)] = value
        elif as11 and plain_elsewhere(value):
            if typed.get(id(value), (None,))[0] is not value:
                typed[id(value)] = (value, _typed11(value))
            return typed[id(value)][1]
        return value

    def walk(node, places, writing, seen, path, as11):
        # as11: the document is read, or is written, with %YAML 1.1
        # places: (mapping keys...) -> key, where the document holds such a
        # key. A writer that rebuilds a mapping sends the key of an existing
        # entry as a new object, which only its place identifies.
        # path is None below a list: an index does not identify an entry
        if id(node) in seen:
            return
        if isinstance(node, dict):
            seen.add(id(node))
            if writing:
                _settle_merge(node)
            elif _merged_keys(node):
                setattr(node, _MERGED_KEYS, _merged_keys(node))
            # The keys a merge (<<) brings in belong to the mapping it names
            own = getattr(node, "non_merged_items", node.items)
            for key, value in list(own()):
                below = path + (key,) if path is not None else None
                if yaml11_retyped(key):
                    if not writing:
                        keep(key, as11)
                        if below is not None:
                            places[below] = key
                    elif added(key) and below not in places:
                        raise ValueError(_yaml11_key_error(key))
                held = anchored(value, writing, as11)
                if held is not None:
                    if held is not value:
                        node[key] = held
                elif not yaml11_retyped(value):
                    walk(value, places, writing, seen, below, as11)
                elif not writing:
                    keep(value, as11)
                elif added(value):
                    node[key] = DoubleQuotedScalarString(value)
                elif as11 and plain_elsewhere(value):
                    node[key] = yaml11_plain(value)
        elif isinstance(node, list):
            seen.add(id(node))
            for index, value in enumerate(node):
                held = anchored(value, writing, as11)
                if held is not None:
                    if held is not value:
                        node[index] = held
                elif not yaml11_retyped(value):
                    walk(value, places, writing, seen, None, as11)
                elif not writing:
                    keep(value, as11)
                elif added(value):
                    node[index] = DoubleQuotedScalarString(value)
                elif as11 and plain_elsewhere(value):
                    node[index] = yaml11_plain(value)

    def directives():
        # The scanner of older ruamel releases keeps the version as well
        scanner = getattr(yaml, "_scanner", None)
        return (yaml.version, yaml.tags, getattr(scanner, "yaml_version", None))

    def use(state):
        yaml.version, yaml.tags = state[0], state[1]
        scanner = getattr(yaml, "_scanner", None)
        if hasattr(scanner, "yaml_version"):
            scanner.yaml_version = state[2]
        # ruamel 0.17 builds one resolver, while it reads the first document
        # of the instance, and gives it the version it holds by then as the
        # version of every document that names none
        resolver = getattr(yaml, "_resolver", None)
        if hasattr(resolver, "_loader_version"):
            resolver._loader_version = state[0]

    def emit(data, stream, *args, **kwargs):
        # ruamel leaves the writer of a dump that failed on the instance. The
        # next dump then goes to the stream of the failed one, and the stream
        # it was given stays empty: a writer that goes on to the next device
        # would write an empty file.
        try:
            return dump(data, stream, *args, **kwargs)
        except BaseException:
            for name in ("_context_manager", "_output"):
                if hasattr(yaml, name):
                    setattr(yaml, name, None)
            for name in ("_serializer", "_emitter"):
                vars(yaml).pop(name, None)
            representer = vars(yaml).get("_representer")
            if hasattr(representer, "represented_objects"):
                representer.represented_objects = {}
                representer.object_keeper = []
                representer.alias_key = None
            raise

    def is11(state):
        return (1, 1) in (state[0], state[2])

    def layout():
        return (yaml.explicit_start, yaml.map_indent, yaml.sequence_indent, yaml.sequence_dash_offset)

    def lay_out(as_set):
        yaml.explicit_start, yaml.map_indent, yaml.sequence_indent, yaml.sequence_dash_offset = as_set

    def layout_of(style, default):
        # The --- and the list indentation of the file; what the file does
        # not show (no list in it) stays as the writer configured it
        if style is None:
            return default
        explicit, offset = style
        start = True if explicit else default[0]
        if offset is None:
            return (start,) + default[1:]
        return (start, default[1], 4, 2) if offset else (start, default[1], None, 0)

    plain = directives()  # what a document without a directive is read with

    def guarded_load(stream=None, *args, **kwargs):
        # A stream is read here so that its text can be kept. ruamel is
        # given the text: after an error in a stream it reads no other one
        text = stream.read() if hasattr(stream, "read") else stream
        use(plain)
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                document = load(text, *args, **kwargs)
        except Exception as exc:
            _name_source(exc, stream)
            raise
        for warning in caught:
            _warn_again(warning, stream)
        if document is None and isinstance(text, str):
            document = _only_comments(yaml, text)
        places = {}
        own = directives()
        opened = _open_blocks(document)
        walk(document, places, False, set(), (), is11(own))
        kept = [(_DIRECTIVES, own), (_OPENED, opened)]
        if places:
            # Kept on the document, so they are dropped together with it
            kept.append((_YAML11_KEYS, places))
        if isinstance(getattr(stream, "name", None), str):
            kept.append((_SOURCE_NAME, os.path.basename(stream.name)))
        if isinstance(text, str):
            if not isinstance(document, _blank_map()):
                kept.append((_SOURCE_TEXT, text))
            kept.append((_SOURCE_STYLE, _file_style(text)))
            # A text stream hands \r\n over as \n and tells which it read
            if getattr(stream, "newlines", None) == "\r\n":
                kept.append((_SOURCE_CRLF, True))
        try:
            for name, value in kept:
                setattr(document, name, value)
        except AttributeError:
            pass  # a scalar or an empty document carries nothing
        return document

    def guarded_dump(data, stream=None, *args, **kwargs):
        still_empty = [(node, key, block) for node, key, block in getattr(data, _OPENED, ())
                       if not block and node.get(key) is block]
        for node, key, _block in still_empty:
            node[key] = None
        try:
            return dump_document(data, stream, *args, **kwargs)
        finally:
            for node, key, block in still_empty:
                node[key] = block

    def dump_document(data, stream, *args, **kwargs):
        held, own = directives(), getattr(data, _DIRECTIVES, plain)
        configured = layout()
        # Raises before the first byte is written
        typed.clear()
        walk(data, getattr(data, _YAML11_KEYS, {}), True, set(), (), is11(own))
        try:
            use(own)
            lay_out(layout_of(getattr(data, _SOURCE_STYLE, None), configured))
            source = getattr(data, _SOURCE_TEXT, None)
            if not isinstance(source, str) or not hasattr(stream, "write") or args or kwargs:
                return emit(data, stream, *args, **kwargs)
            written = io.StringIO()
            emit(data, written)
            text = written.getvalue()
            if not text:
                # No document is written as nothing. Not judged below: both
                # texts would be empty, and the file would be kept as it is
                # although the document changed.
                raise RuntimeError("The YAML writer returned no text. Nothing was written.")
            unchanged = text == source
            relaid = None  # the file as ruamel lays it out, when that was needed
            if not unchanged:
                # Unchanged means: written the way a fresh copy of the same
                # text is written. Only a document that is dumped, and that
                # ruamel does not lay out the way its file is, pays for the
                # second load.
                try:
                    use(plain)
                    fresh = load(source)
                    use(own)
                    untouched = io.StringIO()
                    emit(fresh, untouched)
                    relaid = untouched.getvalue()
                    unchanged = text == relaid
                except Exception:
                    unchanged = False
            laid_out = text
            as_file = unchanged
            # \r\n line ends: a text stream told which it read; a text
            # given as str holds them itself
            crlf = bool(getattr(data, _SOURCE_CRLF, False))
            in_text = not crlf and "\r\n" in source and "\n" not in source.replace("\r\n", "")
            if unchanged:
                text = source
            elif relaid is not None:
                kept = _keep_layout(source.replace("\r\n", "\n") if in_text else source, relaid, text)
                as_file = kept == text  # ruamel lays the file out the way it stands
                if kept is not None and not as_file:
                    try:
                        use(plain)
                        as_file = _same_data(load(kept), data)
                    except Exception:
                        as_file = False
                    use(own)
                if as_file:
                    text = kept.replace("\n", "\r\n") if in_text else kept
            if as_file and crlf:
                text = text.replace("\n", "\r\n")
            problem = _parse_problem(text)
            if problem is not None and text is not laid_out:
                # The text of an unchanged document is its file as it is, and
                # ruamel reads some files that the parser of Ansible does not
                # (a NEL character inside a value). Such a file is written
                # the way ruamel lays it out, as every document was that
                # changed.
                text = laid_out
                problem = _parse_problem(text)
            if problem is not None:
                raise UnreadableYaml(problem[0], problem[1], getattr(data, _SOURCE_NAME, None))
        finally:
            use(held)
            lay_out(configured)
        try:
            stream.write(text)
        except TypeError:
            stream.write(text.encode("utf-8"))  # a stream opened for bytes
        return None

    yaml.load, yaml.dump = guarded_load, guarded_dump
    yaml._nfa_yaml11_guarded = True
    return yaml


@functools.lru_cache(maxsize=None)
def _blank_map():
    from ruamel.yaml.comments import CommentedMap

    class BlankMap(CommentedMap):
        """An empty document with comments. True, so that load(f) or {} keeps it."""

        def __bool__(self):
            return True

    return BlankMap


def _only_comments(yaml, text):
    """The mapping to add to in a file that has only comments so far, None for any other empty document.

    ruamel returns None for such a file. A writer begins with a mapping of its own then, and with
    the first key all that the comments said was gone ("ask the NOC before you enter it").
    """
    lines = [line for line in text.splitlines() if line.strip() not in ("---", "...")]
    if not any(line.strip() for line in lines) or any(line.strip() and not line.lstrip().startswith("#") for line in lines):
        return None
    from ruamel.yaml.error import CommentMark
    from ruamel.yaml.tokens import CommentToken
    document = _blank_map()()
    document.ca.comment = [None, [CommentToken("\n".join(lines).strip("\n") + "\n", CommentMark(0), None)]]
    yaml.representer.add_representer(_blank_map(), type(yaml.representer).represent_dict)
    return document


def _file_style(text):
    """How the file of text is laid out, as far as ruamel can be told.

    (starts with ---, how far a list stands in from its key: 2, 0, or None
    when no list in the file shows it).
    """
    explicit = None
    offsets = collections.Counter()
    key_indent = None
    for line in text.split("\n"):
        stripped = line.lstrip(" ")
        if not stripped or stripped[0] in "#%":
            continue
        if explicit is None:
            explicit = stripped.rstrip() == "---" or stripped.startswith("--- ")
        indent = len(line) - len(stripped)
        if stripped.startswith("- ") or stripped.rstrip() == "-":
            if key_indent is not None and indent - key_indent in (0, 2):
                offsets[indent - key_indent] += 1
        elif stripped.split(" #")[0].rstrip().endswith(":"):
            key_indent = indent  # a key that opens a block
        else:
            key_indent = None
    if not offsets:
        return (bool(explicit), None)
    return (bool(explicit), 2 if offsets[2] > offsets[0] else 0)


def _layout_key(line):
    # What a line says, without how it is laid out: alignment spaces and
    # indentation do not count
    return " ".join(line.split())


def _line_changes(left, right):
    """The opcodes of difflib for two lists of lines.

    A save changes a few lines of a file: the lines both lists start and
    end with are set aside first, so that difflib, which takes seconds for
    some thousand lines, only sees what lies between them.
    """
    head, limit = 0, min(len(left), len(right))
    while head < limit and left[head] == right[head]:
        head += 1
    tail = 0
    while tail < limit - head and left[len(left) - 1 - tail] == right[len(right) - 1 - tail]:
        tail += 1
    if head:
        yield "equal", 0, head, 0, head
    matcher = difflib.SequenceMatcher(None, left[head:len(left) - tail], right[head:len(right) - tail],
                                      autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        yield tag, i1 + head, i2 + head, j1 + head, j2 + head
    if tail:
        yield "equal", len(left) - tail, len(left), len(right) - tail, len(right)


def _keep_layout(source, relaid, written):
    """written, with the lines the change did not reach as source has them.

    source is the text of the file, relaid what ruamel makes of that text
    unchanged, written what it makes of the changed document. The lines
    that relaid and written share are the ones the change left alone: for
    them the lines of the file are taken, byte for byte; what the change
    added or rewrote comes from written. Returns None when the lines of
    source and relaid cannot be told apart safely; the caller checks that
    the result reads back as the document.
    """
    src, old, new = (text.splitlines(keepends=True) for text in (source, relaid, written))
    if not src or len(src) > _KEEP_LAYOUT_MAX_LINES:
        return None
    # 1. Where in the file each line of relaid begins and ends
    begins, ends, folded = {}, {}, []
    for tag, i1, i2, j1, j2 in _line_changes([_layout_key(line) for line in src],
                                             [_layout_key(line) for line in old]):
        if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
            # replace: the same lines, written another way ([a,b] and [a, b])
            for step in range(j2 - j1):
                begins[j1 + step] = i1 + step
                ends[j1 + step] = i1 + step + 1
        elif tag == "delete":
            # Lines only the file has: the document start and end, comment
            # and blank lines that ruamel drops. They stay where they are.
            if any(_layout_key(line) not in ("", "---", "...") and not line.lstrip().startswith(("#", "%"))
                   for line in src[i1:i2]):
                return None
        elif tag == "replace":
            # ruamel lays these lines out over another number of lines (a
            # long line it folds, a flow collection that spans lines): they
            # stay or go together
            begins[j1] = i1
            ends[j2 - 1] = i2
            folded.append(range(j1, j2))
        else:
            return None  # lines the file does not have
    # 2. What the change did, read off the two texts of ruamel: each line of
    # relaid stays or goes, each line only written has comes in
    steps = []
    for tag, j1, j2, n1, n2 in _line_changes(old, new):
        if tag == "equal":
            steps += [(j1 + step, n1 + step) for step in range(j2 - j1)]
        else:
            steps += [(line, None) for line in range(j1, j2)] + [(None, line) for line in range(n1, n2)]
    stays = {j for j, n in steps if j is not None and n is not None}
    for lines in folded:
        if not stays.issuperset(lines):
            stays.difference_update(lines)
    out, at, first_line = [], 0, True  # at: the next line of the file that has not been dealt with

    def take(lines):
        for line in lines:
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"  # the file ended without a line end here
            out.append(line)

    for j, n in steps:
        if j is None:
            if first_line and old:
                # In front of the first line: after the document start and
                # what else only the file has there
                head = begins.get(0, at)
                take(src[at:head])
                at = max(at, head)
            take(new[n:n + 1])
            continue
        first_line = False
        if j in begins:
            if begins[j] < at:
                return None
            take(src[at:begins[j]])  # lines only the file has in front of this one
            at = begins[j]
        if j in stays:
            if j in ends:
                take(src[at:ends[j]])
                at = ends[j]
            continue
        if n is not None:
            take(new[n:n + 1])  # a line of a folded stretch that changed elsewhere
        if j in ends:
            at = max(at, ends[j])
    take(src[at:])  # what only the file has at its end
    return "".join(out)


def _data_kind(value):
    if value is None:
        return "null"
    for kind in (bool, int, float, str):
        if isinstance(value, kind):
            return kind.__name__
    return type(value).__name__


def _same_data(left, right, depth=0):
    """True when two documents hold the same data, whatever their layout,
    quoting and comments."""
    if depth > 200:
        return False
    if isinstance(left, dict) or isinstance(right, dict):
        if not (isinstance(left, dict) and isinstance(right, dict)) or len(left) != len(right):
            return False
        for (lk, lv), (rk, rv) in zip(left.items(), right.items()):
            if _data_kind(lk) != _data_kind(rk) or lk != rk or not _same_data(lv, rv, depth + 1):
                return False
        return True
    if isinstance(left, (list, tuple)) or isinstance(right, (list, tuple)):
        if not (isinstance(left, (list, tuple)) and isinstance(right, (list, tuple))) or len(left) != len(right):
            return False
        return all(_same_data(lv, rv, depth + 1) for lv, rv in zip(left, right))
    if _data_kind(left) != _data_kind(right):
        return False
    if _data_kind(left) in ("null", "bool", "int", "float", "str"):
        return left == right
    # A tagged scalar (!vault) and whatever else ruamel builds an object for
    return (str(getattr(left, "tag", "")) == str(getattr(right, "tag", ""))
            and getattr(left, "value", left) == getattr(right, "value", right))


def _name_source(exc, stream):
    """Name the file in a YAML error that was raised for its text.

    ruamel names the stream it reads in the error. The guard reads the file
    itself and hands over the text, for which that name is <unicode string>:
    with two files read by one action the message no longer told which one
    is broken.
    """
    name = getattr(stream, "name", None)
    if not isinstance(name, str):
        return
    for holder in (exc, getattr(exc, "context_mark", None), getattr(exc, "problem_mark", None)):
        if getattr(holder, "name", None) == "<unicode string>":
            try:
                holder.name = name
                if holder is not exc:
                    holder.buffer = None  # as for a stream: no line of the file
            except AttributeError:
                pass


_MARK_SNIPPET = re.compile(r"(, line \d+, column \d+):\n[^\n]*\n *\^[^\n]*")


def _warn_again(warning, stream):
    """Issue a warning of ruamel for a file with the name of that file.

    As for an error (_name_source): the text the guard hands over has no
    name, and ruamel copies the lines of such a text into the message, which
    the web server writes to its error log.
    """
    again = warning.message
    message = str(again)
    name = getattr(stream, "name", None)
    if isinstance(name, str) and "<unicode string>" in message:
        again = _warning_of(
            warning.category,
            _MARK_SNIPPET.sub(r"\1", message.replace("<unicode string>", name)))
    # The warning itself and not its text: a class of ruamel may take more
    # than a message (MantissaNoDotYAML1_1Warning, for 1e3 under %YAML 1.1),
    # and building it from the text alone fails the save of the whole file.
    warnings.warn_explicit(again, warning.category, warning.filename, warning.lineno)


def _warning_of(category, message):
    """A warning of that class with this text, whatever its class is built from."""
    try:
        return category(message)
    except TypeError:
        named = type(category.__name__, (category,), {
            "__init__": lambda self, text: Warning.__init__(self, text),
            "__str__": lambda self: self.args[0],
        })
        return named(message)


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _stage(path, content, mode, owner=None):
    fd, temporary = tempfile.mkstemp(prefix=".nfa-write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            if owner:
                try:
                    os.fchown(handle.fileno(), *owner)
                except PermissionError:
                    pass
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        return Path(temporary)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _replace(path, content, mode, owner=None):
    staged = _stage(path, content, mode, owner)
    try:
        os.replace(staged, path)
        _sync_dir(path.parent)
    finally:
        staged.unlink(missing_ok=True)


def _encode(content):
    return None if content is None else base64.b64encode(content).decode("ascii")


def _decode(content):
    return None if content is None else base64.b64decode(content, validate=True)


def recover(root):
    """Finish a committed transaction or roll back an interrupted one."""
    root = Path(root).resolve()
    journal = root / JOURNAL
    if not journal.exists():
        return
    data = json.loads(journal.read_text())
    if data.get("state") not in ("prepared", "committed"):
        raise RuntimeError("Invalid Fabric transaction journal; recovery required")
    entries = data["entries"]
    if data["state"] == "prepared":
        # Check every destination first; never silently overwrite a change by
        # an external writer that does not participate in the Fabric lock.
        for entry in entries:
            path = root / entry["path"]
            if not path.resolve().is_relative_to(root):
                raise RuntimeError("Transaction destination is outside inventory")
            current = path.read_bytes() if path.exists() else None
            if current not in (_decode(entry["old"]), _decode(entry["new"])):
                raise RuntimeError(f"External change at {path}; recovery required")
        for entry in entries:
            path = root / entry["path"]
            original = _decode(entry["old"])
            if original is None:
                path.unlink(missing_ok=True)
                _sync_dir(path.parent)
            elif not path.exists() or path.read_bytes() != original:
                _replace(path, original, entry["mode"], entry.get("owner"))
    # Staged siblings may survive a killed worker. Only remove paths recorded
    # by this journal, after data recovery has succeeded.
    for entry in entries:
        staged = root / entry["staged"]
        if staged.resolve().is_relative_to(root):
            staged.unlink(missing_ok=True)
    journal.unlink()
    _sync_dir(root)


def _parse_problem(text):
    """Why the parser Ansible reads with refuses text, as (reason, line), or None.

    Nothing is constructed, so a tagged scalar (!vault) needs no constructor,
    and the check costs no round-trip load.
    """
    import yaml
    try:
        for _ in yaml.compose_all(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
            pass
    except Exception as exc:
        mark = getattr(exc, "problem_mark", None)
        return (getattr(exc, "problem", None) or type(exc).__name__,
                mark.line + 1 if mark is not None else None)
    return None


def _require_loadable(text, destination):
    """Refuse a document that YAML readers cannot read back.

    ruamel writes an emptied mapping or list that still carries a comment as
    {} / [] at column 0.
    """
    problem = _parse_problem(text)
    if problem is not None:
        raise UnreadableYaml(problem[0], problem[1], os.path.basename(str(destination)))


def atomic_write_many(yaml, writes, root):
    serialized = []
    # A guarded instance reads back what it dumps
    guarded = getattr(yaml, "_nfa_yaml11_guarded", False)
    for data, destination in writes:
        stream = io.StringIO()
        # Every document is checked before the first file is staged
        try:
            yaml.dump(data, stream)
        except UnreadableYaml as exc:
            # Named after the file it is meant for: a new document has none yet
            raise UnreadableYaml(exc.reason, exc.line, os.path.basename(str(destination))) from exc
        if not guarded:
            _require_loadable(stream.getvalue(), destination)
        serialized.append((stream.getvalue().encode("utf-8"), destination))
    atomic_write_bytes(serialized, root)


def atomic_write_bytes(writes, root):
    root = Path(root).resolve()
    journal = root / JOURNAL
    if journal.exists():
        raise RuntimeError("Pending Fabric transaction: recover before reading inventory")
    entries, staged_files = [], []
    try:
        seen = set()
        for content, destination in writes:
            path = Path(destination).resolve()
            if not path.is_relative_to(root) or path in seen:
                raise ValueError(f"Invalid or duplicate transaction destination: {path}")
            seen.add(path)
            stat = path.stat() if path.exists() else None
            mode = stat.st_mode & 0o777 if stat else 0o664  # a shell of the same project changes it, too
            owner = [stat.st_uid, stat.st_gid] if stat else None
            staged = _stage(path, content, mode | 0o644, owner)
            staged_files.append(staged)
            entries.append({"path": str(path.relative_to(root)),
                            "staged": str(staged.relative_to(root)),
                            "mode": mode, "owner": owner,
                            "old": _encode(path.read_bytes() if stat else None),
                            "new": _encode(content)})
        if not entries:
            return
        transaction = {"state": "prepared", "entries": entries}
        _replace(journal, json.dumps(transaction).encode(), 0o660)
        for entry, staged in zip(entries, staged_files):
            destination = root / entry["path"]
            os.replace(staged, destination)
            _sync_dir(destination.parent)
        transaction["state"] = "committed"
        _replace(journal, json.dumps(transaction).encode(), 0o660)
    except BaseException:
        if journal.exists():
            recover(root)  # Fail closed and retain journal if rollback fails.
        raise
    else:
        recover(root)
    finally:
        for staged in staged_files:
            staged.unlink(missing_ok=True)


if __name__ == "__main__":
    recover(sys.argv[1])
