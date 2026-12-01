"""Recoverable Fabric file writes. Callers must hold fabric-api.lock exclusively.

The journal is durable before the first replacement. Until the commit marker is
durable, recovery restores every original file, including after process death.
Recovery must run before reading inventory, never after building new payloads.
"""
import base64
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import warnings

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
                if not yaml11_retyped(value):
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
                if not yaml11_retyped(value):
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
        places = {}
        own = directives()
        walk(document, places, False, set(), (), is11(own))
        kept = [(_DIRECTIVES, own)]
        if places:
            # Kept on the document, so they are dropped together with it
            kept.append((_YAML11_KEYS, places))
        if isinstance(getattr(stream, "name", None), str):
            kept.append((_SOURCE_NAME, os.path.basename(stream.name)))
        if isinstance(text, str):
            kept.append((_SOURCE_TEXT, text))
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
        held, own = directives(), getattr(data, _DIRECTIVES, plain)
        # Raises before the first byte is written
        walk(data, getattr(data, _YAML11_KEYS, {}), True, set(), (), is11(own))
        try:
            use(own)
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
                    unchanged = text == untouched.getvalue()
                except Exception:
                    unchanged = False
            laid_out = text
            if unchanged:
                text = source
                if getattr(data, _SOURCE_CRLF, False):
                    text = text.replace("\n", "\r\n")
            problem = _parse_problem(text)
            if problem is not None and unchanged:
                # The text of an unchanged document is its file as it is, and
                # ruamel reads some files that the parser of Ansible does not
                # (a NEL character inside a value). Such a file is written
                # the way ruamel lays it out, as every document is that
                # changed.
                text = laid_out
                problem = _parse_problem(text)
            if problem is not None:
                raise UnreadableYaml(problem[0], problem[1], getattr(data, _SOURCE_NAME, None))
        finally:
            use(held)
        try:
            stream.write(text)
        except TypeError:
            stream.write(text.encode("utf-8"))  # a stream opened for bytes
        return None

    yaml.load, yaml.dump = guarded_load, guarded_dump
    yaml._nfa_yaml11_guarded = True
    return yaml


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
    message = str(warning.message)
    name = getattr(stream, "name", None)
    if isinstance(name, str) and "<unicode string>" in message:
        message = _MARK_SNIPPET.sub(r"\1", message.replace("<unicode string>", name))
    warnings.warn_explicit(message, warning.category, warning.filename, warning.lineno)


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

    Only the syntax is checked: nothing is constructed, so a tagged scalar
    (!vault) needs no constructor, and the check costs no round-trip load.
    """
    import yaml
    try:
        for _ in yaml.parse(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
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
            mode = stat.st_mode & 0o777 if stat else 0o644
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
