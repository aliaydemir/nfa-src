#!/usr/bin/env python3
"""The guarded YAML instance treats every document on its own.

ruamel keeps the %YAML version and the %TAG handles of the document it read
last on the instance (the scanner of older releases keeps the version too)
and reads and writes the next document with them. A writer loads and dumps
several files with one instance, and the reference scans load every host
file through it, so one file that starts with %YAML 1.1 decided how the
others were written: a plain no or off of another file came back quoted,
which is text, and true, for Ansible.

Also here: the YAML error of a file names that file, a file with CR LF line
ends keeps them when nothing changes, and what a save costs.

Everything in this file runs in memory.
"""

from __future__ import annotations

import functools
import io
import itertools
import sys
import unittest
import warnings
from pathlib import Path

import yaml as pyyaml
from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fabric_transactions as tx  # noqa: E402


V11 = "%YAML 1.1\n---\nflag:   yes\nname: a\n"
V12 = "%YAML 1.2\n---\nflag:   yes\nname: a\n"
# ruamel 0.17 builds its resolver while it reads the first document of the
# instance, with the version it holds by then: behind a comment line that is
# the one of the directive, and it stayed the version of every later document
V11_COMMENT = "%YAML 1.1\n---\n# site settings\nflag:   yes\nname: a\n"
TAGGED = "%TAG !e! tag:example.com,2000:\n---\nflag:   !e!x 1\nname: a\n"
EXPLICIT = "---\nguard:   no\nedge: off\nname: b\n"
IMPLICIT = "guard:   no\nedge: off\nname: b\n"
QUOTED = "---\nguard:   'no'\nedge: \"off\"\nname: b\n"
SOURCES = {"V11": V11, "V12": V12, "TAGGED": TAGGED, "EXPLICIT": EXPLICIT, "IMPLICIT": IMPLICIT,
           "QUOTED": QUOTED, "V11_COMMENT": V11_COMMENT}
WITH_DIRECTIVE = ("V11", "V12", "TAGGED", "V11_COMMENT")


def guarded():
    yaml = YAML()
    yaml.preserve_quotes = True
    return tx.yaml11_guard(yaml)


def dumped(yaml, document):
    stream = io.StringIO()
    yaml.dump(document, stream)
    return stream.getvalue()


@functools.lru_cache(maxsize=None)
def alone(source, change):
    """What an instance that never saw another document writes."""
    yaml = guarded()
    document = yaml.load(source)
    if change:
        document["name"] = "changed"
    return dumped(yaml, document)


class EveryDocumentOnItsOwnTest(unittest.TestCase):
    def test_reference_is_what_the_file_means(self):
        # The comparison below is against these, so they are pinned. The
        # lines the change did not reach are the lines of the file.
        self.assertEqual(alone(EXPLICIT, True), "---\nguard:   no\nedge: off\nname: changed\n")
        self.assertEqual(alone(IMPLICIT, True), "guard:   no\nedge: off\nname: changed\n")
        self.assertEqual(alone(QUOTED, True), "---\nguard:   'no'\nedge: \"off\"\nname: changed\n")
        self.assertEqual(alone(V11, True), "%YAML 1.1\n---\nflag:   yes\nname: changed\n")
        for name, source in SOURCES.items():
            with self.subTest(source=name):
                self.assertEqual(alone(source, False), source)
                before = pyyaml.safe_load(source) if name != "TAGGED" else None
                after = pyyaml.safe_load(alone(source, True)) if name != "TAGGED" else None
                if before is not None:
                    before["name"] = "changed"
                self.assertEqual(after, before)

    def cases(self, size):
        for names in itertools.permutations(SOURCES, size):
            if not set(names) & set(WITH_DIRECTIVE):
                continue  # nothing that could reach another document
            for changes in itertools.product((False, True), repeat=size):
                # Three documents: in the order they were loaded and against it
                orders = list(itertools.permutations(range(size)))
                for order in orders if size == 2 else (orders[0], orders[-1]):
                    yield names, changes, order

    def check(self, size):
        count = 0
        for names, changes, order in self.cases(size):
            yaml = guarded()
            documents = [yaml.load(SOURCES[name]) for name in names]
            for document, change in zip(documents, changes):
                if change:
                    document["name"] = "changed"
            for index in order:
                count += 1
                with self.subTest(loaded=names, changed=changes, dump_order=order, document=names[index]):
                    self.assertEqual(dumped(yaml, documents[index]),
                                     alone(SOURCES[names[index]], changes[index]))
        return count

    def test_two_documents_in_every_order(self):
        self.assertGreater(self.check(2), 300)

    def test_three_documents_in_every_order(self):
        self.assertGreater(self.check(3), 5000)

    def test_document_read_again_between_the_load_and_the_dump(self):
        # The reference scans read the whole inventory through the instance
        # of a writer after it loaded the file it writes
        for scanned in WITH_DIRECTIVE:
            for change in (False, True):
                with self.subTest(scanned=scanned, change=change):
                    yaml = guarded()
                    document = yaml.load(EXPLICIT)
                    for _ in range(3):
                        yaml.load(SOURCES[scanned])
                    if change:
                        document["name"] = "changed"
                    text = dumped(yaml, document)
                    self.assertEqual(text, alone(EXPLICIT, change))
                    self.assertIs(pyyaml.safe_load(text)["guard"], False)
                    self.assertIs(pyyaml.safe_load(text)["edge"], False)

    def test_new_document_takes_nothing_from_the_file_read_before_it(self):
        for name in WITH_DIRECTIVE:
            with self.subTest(read=name):
                yaml = guarded()
                yaml.load(SOURCES[name])
                self.assertEqual(dumped(yaml, {"vlan_profiles": {"P1": {"id": 10}}}),
                                 "vlan_profiles:\n  P1:\n    id: 10\n")

    def test_word_a_request_adds_is_quoted_next_to_any_directive(self):
        for name in SOURCES:
            with self.subTest(read=name):
                yaml = guarded()
                first, second = yaml.load(SOURCES[name]), yaml.load(EXPLICIT)
                second["added"] = "no"
                dumped(yaml, first)
                text = dumped(yaml, second)
                self.assertIn('added: "no"\n', text)
                self.assertIn("guard:   no\n", text)
                self.assertEqual(pyyaml.safe_load(text),
                                 {"guard": False, "edge": False, "name": "b", "added": "no"})

    def test_dump_leaves_the_instance_as_it_was(self):
        for name in SOURCES:
            with self.subTest(dumped=name):
                yaml = guarded()
                document = yaml.load(SOURCES[name])
                yaml.load(V11)
                before = (yaml.version, yaml.tags)
                dumped(yaml, document)
                self.assertEqual((yaml.version, yaml.tags), before)
                self.assertIs(yaml.tags, before[1])

    def test_instance_is_guarded_once(self):
        yaml = guarded()
        load, dump = yaml.load, yaml.dump
        self.assertIs(tx.yaml11_guard(yaml), yaml)
        self.assertIs(yaml.load, load)
        self.assertIs(yaml.dump, dump)


class NamedStream(io.StringIO):
    def __init__(self, text, name):
        super().__init__(text)
        self.name = name


BROKEN = {
    "scanner": "profiles:\n  A:\n    descr: a: b\n",
    "tab": "profiles:\n  broken:\tvalue\n",
    "duplicate": "profiles:\n  A: 1\n  A: 2\n",
    "alias": "profiles:\n  A: *missing\n",
    "reader": "profiles:\n  A: \x07\n",
}


class ErrorNamesTheFileTest(unittest.TestCase):
    PATH = "/srv/project/inventory/group_vars/all/sw_port_profiles.yaml"

    def error(self, yaml, text, name=PATH):
        with self.assertRaises(Exception) as caught:
            yaml.load(NamedStream(text, name))
        return str(caught.exception)

    def test_error_names_the_file_and_not_the_text(self):
        for kind, text in BROKEN.items():
            with self.subTest(kind=kind):
                message = self.error(guarded(), text)
                self.assertIn('"%s"' % self.PATH, message)
                self.assertNotIn("<unicode string>", message)
                self.assertNotIn("<file>", message)

    def test_error_reads_as_ruamel_writes_it_for_the_stream(self):
        # No line of the file is copied into the message
        for kind, text in BROKEN.items():
            with self.subTest(kind=kind):
                plain = YAML()
                plain.preserve_quotes = True
                with self.assertRaises(Exception) as caught:
                    plain.load(NamedStream(text, self.PATH))
                self.assertEqual(self.error(guarded(), text), str(caught.exception))

    def test_instance_reads_the_next_file_after_an_error(self):
        for kind, text in BROKEN.items():
            with self.subTest(kind=kind):
                yaml = guarded()
                self.error(yaml, text)
                document = yaml.load(NamedStream(EXPLICIT, "/srv/project/other.yaml"))
                self.assertEqual(dumped(yaml, document), EXPLICIT)

    def test_text_without_a_file_keeps_its_own_name(self):
        with self.assertRaises(Exception) as caught:
            guarded().load(BROKEN["scanner"])
        self.assertIn("<unicode string>", str(caught.exception))

    def test_stream_without_a_usable_name_is_left_alone(self):
        for name in (None, 7, b"bytes"):
            with self.subTest(name=name):
                message = self.error(guarded(), BROKEN["scanner"], name)
                self.assertIn("mapping values are not allowed", message)


class FailedDumpTest(unittest.TestCase):
    """ruamel keeps the writer of a dump that failed on the instance and sends
    the next document to the stream of the failed one: the stream it was
    given stays empty. A writer that goes on to the next device (bulk create,
    a cascade) wrote an empty file that way."""

    def failed(self, yaml):
        broken = yaml.load(EXPLICIT)
        broken["bad"] = object()  # nothing ruamel can represent
        with self.assertRaises(Exception):
            yaml.dump(broken, io.StringIO())

    def test_plain_ruamel_writes_nothing_after_a_failed_dump(self):
        # If this fails, ruamel no longer does it and the recovery can go
        yaml = YAML()
        document = yaml.load(EXPLICIT)
        self.failed(yaml)
        self.assertEqual(dumped(yaml, document), "")

    def test_changed_document_is_written_after_a_failed_dump(self):
        yaml = guarded()
        document = yaml.load(EXPLICIT)
        self.failed(yaml)
        document["name"] = "changed"
        self.assertEqual(dumped(yaml, document), "---\nguard:   no\nedge: off\nname: changed\n")

    def test_unchanged_document_keeps_its_text_after_a_failed_dump(self):
        yaml = guarded()
        document = yaml.load(EXPLICIT)
        self.failed(yaml)
        self.assertEqual(dumped(yaml, document), EXPLICIT)
        self.assertEqual(dumped(yaml, yaml.load(V11)), V11)

    def test_stream_that_fails_leaves_the_instance_usable(self):
        class Full(io.StringIO):
            def write(self, text):
                raise OSError("No space left on device")

        yaml = guarded()
        document = yaml.load(EXPLICIT)
        document["name"] = "changed"
        with self.assertRaises(OSError):
            yaml.dump(document, Full())
        self.assertEqual(dumped(yaml, document), "---\nguard:   no\nedge: off\nname: changed\n")


TWICE_ANCHORED = "a: &x 1\nb: &x 2\nc: *x\n"


class WarningNamesTheFileTest(unittest.TestCase):
    PATH = "/srv/project/inventory/host_vars/leaf-01.yaml"

    def warned(self, stream):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            document = guarded().load(stream)
        self.assertEqual(dict(document), {"a": 1, "b": 2, "c": 2})
        return [str(warning.message) for warning in caught]

    def test_warning_names_the_file_and_copies_no_line_of_it(self):
        messages = self.warned(NamedStream(TWICE_ANCHORED, self.PATH))
        self.assertEqual(len(messages), 1, messages)
        self.assertIn("found duplicate anchor", messages[0])
        self.assertEqual(messages[0].count('in "%s", line' % self.PATH), 2)
        self.assertNotIn("<unicode string>", messages[0])
        self.assertNotIn("&x", messages[0])
        self.assertNotIn("^", messages[0])

    def test_warning_for_a_text_without_a_file_is_left_as_it_is(self):
        messages = self.warned(TWICE_ANCHORED)
        self.assertEqual(len(messages), 1, messages)
        self.assertIn("<unicode string>", messages[0])


def text_stream(data):
    """A stream as open(path) gives one: universal newlines."""
    return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8")


def written_bytes(yaml, document):
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="utf-8")
    yaml.dump(document, stream)
    stream.flush()
    return raw.getvalue()


class LineEndsTest(unittest.TestCase):
    CRLF = EXPLICIT.replace("\n", "\r\n").encode()

    def test_unchanged_crlf_file_keeps_every_byte(self):
        yaml = guarded()
        document = yaml.load(text_stream(self.CRLF))
        self.assertEqual(written_bytes(yaml, document), self.CRLF)
        # and through the text the atomic writer encodes
        self.assertEqual(dumped(yaml, document).encode(), self.CRLF)

    def test_unchanged_crlf_file_that_ruamel_lays_out_the_same_way(self):
        data = b"guard: no\r\nname: b\r\n"
        yaml = guarded()
        self.assertEqual(written_bytes(yaml, yaml.load(text_stream(data))), data)

    def test_changed_crlf_file_keeps_its_line_ends(self):
        # The lines the change did not reach are the lines of the file, and
        # the line it wrote ends the way they do
        yaml = guarded()
        document = yaml.load(text_stream(self.CRLF))
        document["name"] = "changed"
        self.assertEqual(written_bytes(yaml, document), b"---\r\nguard:   no\r\nedge: off\r\nname: changed\r\n")

    def test_lf_file_is_not_given_other_line_ends(self):
        yaml = guarded()
        document = yaml.load(text_stream(EXPLICIT.encode()))
        self.assertEqual(written_bytes(yaml, document), EXPLICIT.encode())

    def test_mixed_line_ends_are_not_claimed_to_be_kept(self):
        # The text that was read is not the file: it is written with \n, as
        # ruamel writes every file
        data = b"---\r\nguard:   no\nname: b\r\n"
        yaml = guarded()
        document = yaml.load(text_stream(data))
        self.assertEqual(written_bytes(yaml, document), b"---\nguard:   no\nname: b\n")

    def test_crlf_inside_a_text_given_as_str_is_not_touched(self):
        yaml = guarded()
        self.assertEqual(dumped(yaml, yaml.load(EXPLICIT)), EXPLICIT)


class CountingYAML(YAML):
    """Counts the round-trip loads and dumps of the instance below the guard."""

    def __init__(self):
        super().__init__()
        self.loads = self.dumps = 0

    def load(self, stream):
        self.loads += 1
        return super().load(stream)

    def dump(self, data, stream=None, **kwargs):
        self.dumps += 1
        return super().dump(data, stream, **kwargs)


class CostTest(unittest.TestCase):
    def counted(self, source, change):
        yaml = CountingYAML()
        yaml.preserve_quotes = True
        tx.yaml11_guard(yaml)
        document = yaml.load(source)
        if change:
            document["name"] = "changed"
        yaml.loads = yaml.dumps = 0
        text = dumped(yaml, document)
        return text, yaml.loads, yaml.dumps

    def test_unchanged_file_in_the_layout_of_ruamel_costs_no_load(self):
        # Every file NFA wrote once is laid out that way
        text, loads, dumps = self.counted("guard: no\nname: b\n", False)
        self.assertEqual((text, loads, dumps), ("guard: no\nname: b\n", 0, 1))

    def test_other_documents_cost_one_load_and_one_dump_more(self):
        for source, change in ((EXPLICIT, False), ("guard: no\nname: b\n", True)):
            with self.subTest(source=source, change=change):
                _, loads, dumps = self.counted(source, change)
                self.assertEqual((loads, dumps), (1, 2))

    def test_changed_document_in_a_layout_of_its_own_costs_one_load_more(self):
        # The text that keeps the lines of the file is read back once, to
        # make sure it holds the data of the document
        text, loads, dumps = self.counted(EXPLICIT, True)
        self.assertEqual(text, "---\nguard:   no\nedge: off\nname: changed\n")
        self.assertEqual((loads, dumps), (2, 2))

    def test_document_that_is_only_read_costs_nothing(self):
        yaml = CountingYAML()
        tx.yaml11_guard(yaml)
        for _ in range(5):
            yaml.load(EXPLICIT)
        self.assertEqual((yaml.loads, yaml.dumps), (5, 0))


if __name__ == "__main__":
    unittest.main()
